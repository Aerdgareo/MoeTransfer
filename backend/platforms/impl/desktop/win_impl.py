# impl/desktop/win_impl.py
import os
import sys
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

from backend.platforms.impl.desktop.common.common_impl import DesktopCommonService
from backend.platforms.impl.desktop.win_firewall_manager import FirewallManager

class WindowsService(DesktopCommonService):
    def __init__(self):
        super().__init__()
        self._mutex_handle = None  # 用于保存互斥体句柄

    def shortcut_handler(self, shortcut: str, handler: Callable[[], None]) -> Optional[Any]:
        try:
            import backend.globals
            from pynput import keyboard
            listener = keyboard.GlobalHotKeys({shortcut: handler})
            listener.start()
            self.backend_logger().info(f"【系统日志】快捷键监听成功挂载！当前在 Mac 下的标准热键为: {shortcut}")
            return None
        except Exception as e:
            self.backend_logger().error(f"【系统日志】快捷键挂载失败: {e}")

    def force_kill_process_tree(self, pid: int) -> None:
        """强制结束当前进程及其所有子进程的统一接口"""
        import subprocess
        import time
        import win32api

        if self._mutex_handle:
            win32api.CloseHandle(self._mutex_handle)
        # --- Windows ---
        # 优雅终止 (SIGTERM)
        subprocess.run(f'taskkill /PID {pid} /T', shell=True)
        time.sleep(2)
        # 强制终止 (SIGKILL)
        subprocess.run(f'taskkill /F /T /PID {pid}', shell=True, capture_output=True)

    def get_config_dir(self) -> Path:
        """Windows 惯例：%APPDATA%/MoeTransfer"""
        from backend.utils.utils import APP_DIR_NAME, ensure_dir
        return ensure_dir(Path(os.environ.get('APPDATA') or Path.home()) / APP_DIR_NAME)

    def _packaged_data_dir(self) -> Path:
        """打包后数据与配置同根，放 %APPDATA%/MoeTransfer"""
        return self.get_config_dir()

    def _packaged_log_dir(self) -> Path:
        """打包后写 exe 同级目录（用户通常对该目录有写权限）"""
        return Path(sys.executable).parent / 'logs'

    def get_app_icon(self, base_path: Path) -> Path:
        """获取应用图标的统一接口"""
        return base_path / 'app_icon.ico'

    def activate_existing_window(self) -> bool:
        """把已有实例的主窗口显示出来并置于前台。

        不能用 FindWindow(None, 'MoeTransfer')：前端启动后会把标题改成
        「设备名 · MoeTransfer」，精确匹配永远落空，表现就是「再点一次 exe 没反应」。
        改为枚举顶层窗口，同时要求「标题含应用名」且「进程是 MoeTransfer」，
        既避开标题变化，也不会误伤同名的其他程序。
        """
        import os

        import win32api
        import win32con
        import win32gui
        import win32process

        targets: list = []

        def _collect(hwnd, _):
            title = win32gui.GetWindowText(hwnd)
            if not title or self.APP_NAME not in title:
                return True
            # GDI+ 会注册一个同名隐藏辅助窗口，不能被当成主窗口
            if 'GDI+' in title:
                return True
            # 快捷键/托盘用的辅助窗口不进任务栏，也不是主窗口
            if win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOOLWINDOW:
                return True
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                handle = win32api.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
                try:
                    exe_path = win32process.GetModuleFileNameEx(handle, 0)
                finally:
                    win32api.CloseHandle(handle)
            except Exception:
                return True
            if os.path.basename(exe_path or '').lower().startswith('moetransfer'):
                targets.append(hwnd)
            return True

        try:
            win32gui.EnumWindows(_collect, None)
        except Exception as exc:
            self.backend_logger().error(f'枚举窗口失败: {exc}')
            return False

        if not targets:
            self.backend_logger().warning('没有找到已有实例的主窗口')
            return False

        def _score(hwnd: int):
            """可见的优先，其次按窗口面积从大到小"""
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            area = max(0, right - left) * max(0, bottom - top)
            return (0 if win32gui.IsWindowVisible(hwnd) else 1, -area)

        targets.sort(key=_score)
        hwnd = targets[0]
        try:
            # 收进托盘时窗口只是 hide，先还原再显示
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            if not win32gui.IsWindowVisible(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        except Exception as exc:
            self.backend_logger().error(f'显示窗口失败: {exc}')

        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            # 后台进程抢前台会被系统的前台锁拒绝，先模拟一次 ALT 按键解除
            try:
                import time

                win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
                win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
                time.sleep(0.05)
                win32gui.SetForegroundWindow(hwnd)
            except Exception as exc:
                self.backend_logger().warning(f'置前失败（窗口已显示）: {exc}')

        try:
            win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                                  win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)
            win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0,
                                  win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)
        except Exception:
            pass

        self.backend_logger().info('已激活已有实例的主窗口')
        return True

    def hide_taskbar_icon(self, window: Any) -> None:
        """将快捷键窗口从 Windows 任务栏中隐藏，任务栏只保留主窗口"""
        try:
            native = getattr(window, 'native', None)
            if native is None:
                return

            # 注意：native.Handle 是 pythonnet 的 IntPtr，ctypes 无法直接识别，必须先转成 int
            hwnd = native.Handle.ToInt32()
            if not hwnd:
                return

            import ctypes

            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_APPWINDOW = 0x00040000

            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001
            SWP_NOZORDER = 0x0004
            SWP_NOACTIVATE = 0x0010
            SWP_FRAMECHANGED = 0x0020

            user32 = ctypes.windll.user32
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            # 添加 WS_EX_TOOLWINDOW 并移除 WS_EX_APPWINDOW，使窗口不在任务栏显示
            ex_style = (ex_style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style)
            # 通知系统窗口扩展样式已变更
            user32.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
            )
            self.backend_logger().info("快捷键窗口已从任务栏隐藏，仅保留主窗口任务栏图标")
        except Exception as e:
            self.backend_logger().error(f"隐藏快捷键窗口任务栏图标失败: {e}")

    def start_prepare(self) -> None:
        """应用启动前准备工作的统一接口"""
        import sys
        import win32event
        import win32api
        import winerror

        try:
            mutex = win32event.CreateMutex(None, False, self.APP_NAME)
            last_error = win32api.GetLastError()
            if last_error == winerror.ERROR_ALREADY_EXISTS:
                self.backend_logger().info("检测到已有实例，尝试激活窗口...")
                self.activate_existing_window()
                sys.exit(0)
            else:
                # 首次启动，保存互斥体句柄
                self._mutex_handle = mutex
                self.backend_logger().info("首次启动，已创建互斥体并保存句柄")
        except Exception as e:
            self.backend_logger().error(f"互斥体操作失败: {e}")
            # 如果创建失败，仍然允许启动，但可能导致多实例

    def add_firewall_rule(self, port: int) -> Tuple[bool, str]:
        """添加防火墙策略规则的统一接口"""
        firewall_manager = FirewallManager(port=port)
        return firewall_manager.add_rule()

    def remove_firewall_rule(self, port: int) -> Tuple[bool, str]:
        """移除防火墙策略规则的统一接口"""
        firewall_manager = FirewallManager(port=port)
        return firewall_manager.remove_rule()

    def _enable_auto_start_impl(self) -> bool:
        """启用开机自启动"""
        from backend.utils import utils
        app_path = utils.get_app_path(self)

        try:
            import winreg

            # 启动命令
            launch_cmd = utils.get_launch_command(self)

            # 注册表路径
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"

            # 打开注册表键
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_WRITE) as key:
                # 设置注册表值
                winreg.SetValueEx(key, self.APP_NAME, 0, winreg.REG_SZ, launch_cmd)

            self.backend_logger().info(f"Windows开机自启动已启用: {launch_cmd}")
            return True

        except ImportError:
            # 备用方案：使用启动文件夹
            startup_folder = Path(
                os.environ.get('APPDATA', '')) / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / 'Startup'
            startup_folder.mkdir(parents=True, exist_ok=True)

            # 创建快捷方式
            shortcut_path = startup_folder / f"{self.APP_NAME}.lnk"

            # 使用Python创建快捷方式
            import pythoncom
            from win32com.client import Dispatch

            shell = Dispatch('WScript.Shell')
            shortcut = shell.CreateShortcut(str(shortcut_path))
            shortcut.Targetpath = app_path
            shortcut.WorkingDirectory = str(Path(app_path).parent)

            shortcut.save()

            self.backend_logger().warning(f"Windows启动文件夹快捷方式已创建: {shortcut_path}")

            return True
        except Exception as e:
            self.backend_logger().error(f"启用开机自启动失败: {e}")
            return False

    def _disable_auto_start_impl(self) -> bool:
        """禁用开机自启动"""
        try:
            import winreg

            # 注册表路径
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"

            # 尝试删除注册表项
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_WRITE) as key:
                    winreg.DeleteValue(key, self.APP_NAME)
            except FileNotFoundError:
                # 注册表项不存在，继续检查启动文件夹
                pass

            # 删除启动文件夹中的快捷方式和批处理文件
            startup_folder = Path(
                os.environ.get('APPDATA', '')) / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / 'Startup'

            # 删除快捷方式
            shortcut_path = startup_folder / f"{self.APP_NAME}.lnk"
            if shortcut_path.exists():
                shortcut_path.unlink()

            # 删除批处理文件
            bat_path = startup_folder / f"{self.APP_NAME}.bat"
            if bat_path.exists():
                bat_path.unlink()

            self.backend_logger().info("Windows开机自启动已禁用")
            return True

        except Exception as e:
            self.backend_logger().error(f"Windows禁用自启动失败: {e}")
            return False

# 用于给工厂注册的导出变量
ExportService = WindowsService
