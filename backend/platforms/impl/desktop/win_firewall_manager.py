# impl/desktop/win_firewall_manager.py
"""Windows 防火墙放行管理。

为什么需要这一套：手机要能连进来（TCP）和发现电脑（UDP 广播），Windows 防火墙
必须放行对应端口。而 Windows 在用户点过「取消/阻止」之后，会为**该 exe 文件**
自动生成一条 Inbound Block 规则（TCP/Any + UDP/Any），Block 优先级高于 Allow，
表现为「程序里一切正常，但手机就是找不到电脑、也连不上」。升级换名后的 exe
会再生成一条新的 Block，所以这个问题会反复出现。

实现上的两个教训：
1. 读规则不要走 PowerShell。部分机器上（受执行策略/沙箱限制）`powershell
   -EncodedCommand` 会安静地返回空，旧实现据此误判成「需要修复」，于是每次启动
   都弹 UAC 并阻塞 30 秒，用户看到的就是「exe 启动不了」。这里改用 Windows
   防火墙 COM 接口（HNetCfg.FwPolicy2），语言无关、无子进程、读取很快。
2. 修复动作（必要时一次 UAC）不能在启动路径上同步等待。由调用方放到后台线程，
   窗口先正常显示；拿不到权限就安静记录，不阻塞也不反复弹。

放行规则按**端口**而不是按程序名绑定：按程序绑的话，用户升级到新版本 exe 后规则
就失效了，又会弹一次 UAC。
"""
import os
import subprocess
import tempfile
from typing import Any, Dict, List, Optional, Tuple

from backend.utils.logger import LogManager

DEFAULT_UDP_PORTS = (8788,)
ALLOW_RULE_NAME = 'MoeTransfer'
ALLOW_RULE_NAME_UDP = 'MoeTransfer Discovery'

# 防火墙 COM 常量
_NET_FW_ACTION_BLOCK = 0
_NET_FW_ACTION_ALLOW = 1
_NET_FW_DIRECTION_IN = 1
_PROTOCOL_NAMES = {6: 'tcp', 17: 'udp', 256: 'any'}


def is_admin() -> bool:
    """当前进程是否有管理员权限。"""
    try:
        import ctypes
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


class FirewallManager(LogManager):
    """检查并放行 MoeTransfer 需要的入站端口。"""

    def __init__(self, rule_name: str = ALLOW_RULE_NAME, port: int = 5353,
                 udp_ports: Optional[Tuple[int, ...]] = None) -> None:
        super().__init__()
        self.rule_name = rule_name
        self.port = port
        self.udp_ports = tuple(udp_ports) if udp_ports else DEFAULT_UDP_PORTS

    # ---------------- 读取现状（COM，语言无关） ----------------

    def _snapshot(self) -> Optional[Dict[str, List[Any]]]:
        """只收集与本应用相关的入站规则。

        先看名字再做其它 COM 属性访问：规则总数上千条，逐条读全部属性会明显变慢。
        Windows 为 exe 生成的阻止规则名就是 exe 文件名，含 moetransfer。
        返回 None 表示读取失败（此时不触发任何修复动作）。
        """
        try:
            import win32com.client  # type: ignore
            policy = win32com.client.Dispatch('HNetCfg.FwPolicy2')
            rules = policy.Rules
        except Exception as exc:
            self.get_logger.info(
                f'[防火墙] 读取规则不可用（{exc.__class__.__name__}），跳过自动放行')
            return None

        block: List[str] = []
        allow: List[Dict[str, Any]] = []
        try:
            for rule in rules:
                try:
                    name = str(rule.Name or '')
                except Exception:
                    continue
                if 'moetransfer' not in name.lower():
                    continue
                try:
                    if int(rule.Direction or 0) != _NET_FW_DIRECTION_IN:
                        continue
                    action = int(rule.Action)
                    enabled = bool(rule.Enabled)
                except Exception:
                    continue
                if not enabled:
                    continue
                if action == _NET_FW_ACTION_BLOCK:
                    block.append(name)
                elif action == _NET_FW_ACTION_ALLOW:
                    try:
                        protocol = _PROTOCOL_NAMES.get(int(rule.Protocol or 256), 'any')
                    except Exception:
                        protocol = 'any'
                    ports = str(getattr(rule, 'LocalPorts', '') or '')
                    allow.append({
                        'name': name,
                        'enabled': enabled,
                        'protocol': protocol,
                        'ports': ports,
                    })
        except Exception as exc:
            self.get_logger.info(
                f'[防火墙] 遍历规则失败（{exc.__class__.__name__}），跳过自动放行')
            return None
        return {'block': sorted(set(block)), 'allow': allow}

    @staticmethod
    def _ports_of(rule: Dict[str, Any]) -> List[str]:
        raw = str(rule.get('ports') or '')
        return [part.strip() for part in raw.split(',') if part.strip()]

    def _allowed(self, state: Dict[str, List[Any]]) -> Tuple[bool, bool]:
        """返回 (TCP 端口已放行, UDP 端口已放行)。"""
        tcp_ok = False
        udp_ports = {str(p) for p in self.udp_ports}
        udp_hit = set()
        for rule in state.get('allow', []):
            if not rule.get('enabled'):
                continue
            ports = set(self._ports_of(rule))
            protocol = str(rule.get('protocol') or '').lower()
            if str(self.port) in ports and protocol in ('tcp', 'any'):
                tcp_ok = True
            if protocol in ('udp', 'any'):
                udp_hit |= ports & udp_ports
        return tcp_ok, udp_ports.issubset(udp_hit)

    def _needs_fix(self) -> Tuple[bool, str]:
        """是否需要修复；读取失败时按「不需要」处理，避免无意义的 UAC。"""
        state = self._snapshot()
        if state is None:
            return False, '无法读取防火墙规则，跳过自动放行'
        if state['block']:
            return True, '存在阻止规则: ' + ', '.join(state['block'][:3])
        tcp_ok, udp_ok = self._allowed(state)
        if not tcp_ok:
            return True, f'TCP {self.port} 未放行'
        if not udp_ok:
            return True, 'UDP 发现端口未放行: ' + ', '.join(str(p) for p in self.udp_ports)
        return False, '已放行'

    # ---------------- 修复 ----------------

    @staticmethod
    def _safe_name(name: str) -> str:
        return ''.join(ch for ch in str(name) if ch not in '"\r\n%&|<>^')

    @staticmethod
    def _write_batch(lines: List[str]) -> str:
        """写一个纯 ASCII 批处理，避免任何编码/引号问题。"""
        handle, path = tempfile.mkstemp(prefix='moetransfer_fw_', suffix='.bat')
        with os.fdopen(handle, 'w', encoding='ascii', errors='replace') as fh:
            fh.write('@echo off\r\n')
            for line in lines:
                fh.write(line + '\r\n')
        return path

    def _fix_lines(self) -> List[str]:
        lines: List[str] = []
        state = self._snapshot() or {'block': [], 'allow': []}
        # 1. 删掉针对本应用的入站阻止规则（Block 优先于 Allow，必须先删）
        for name in state.get('block', []):
            lines.append(
                f'netsh advfirewall firewall delete rule name="{self._safe_name(name)}" >nul 2>&1')
        # 2. 删掉旧的放行规则（端口可能已变）
        lines.append(
            f'netsh advfirewall firewall delete rule name="{self._safe_name(self.rule_name)}" >nul 2>&1')
        lines.append(
            f'netsh advfirewall firewall delete rule name="{self._safe_name(ALLOW_RULE_NAME_UDP)}" >nul 2>&1')
        # 3. 按当前端口重建
        lines.append(
            f'netsh advfirewall firewall add rule name="{self._safe_name(self.rule_name)}" '
            f'dir=in action=allow protocol=TCP localport={int(self.port)} profile=any >nul 2>&1')
        udp_list = ','.join(str(int(p)) for p in self.udp_ports)
        lines.append(
            f'netsh advfirewall firewall add rule name="{self._safe_name(ALLOW_RULE_NAME_UDP)}" '
            f'dir=in action=allow protocol=UDP localport={udp_list} profile=any >nul 2>&1')
        return lines

    @staticmethod
    def _run_hidden(bat_path: str) -> None:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
        subprocess.run(['cmd', '/c', bat_path], startupinfo=startupinfo,
                       capture_output=True, timeout=30)

    def _run_elevated(self, bat_path: str) -> Tuple[bool, str]:
        """以管理员身份运行批处理（弹一次 UAC）。"""
        import ctypes
        from ctypes import wintypes

        shell_execute = ctypes.windll.shell32.ShellExecuteW
        shell_execute.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                  wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.INT]
        shell_execute.restype = wintypes.HINSTANCE
        self.get_logger.info('[防火墙] 需要管理员权限，正在弹出 UAC 提示…')
        # 窗口可见：用户点了「是」之后能知道动作执行过了
        result = shell_execute(None, 'runas', 'cmd.exe', f'/c "{bat_path}"', None, 1)
        if result <= 32:
            return False, f'未能获取管理员权限（代码 {result}）'
        return True, '已提交管理员操作'

    def ensure_rules(self) -> Tuple[bool, str]:
        """确保 TCP/UDP 均已放行；必要时请求一次 UAC。可在后台线程调用。"""
        needed, reason = self._needs_fix()
        if not needed:
            self.get_logger.info(
                f'[防火墙] {reason}（TCP {self.port} / UDP '
                f'{",".join(str(p) for p in self.udp_ports)}）')
            return True, '防火墙已放行'

        self.get_logger.info(f'[防火墙] 需要修复：{reason}')
        bat_path = self._write_batch(self._fix_lines())
        try:
            if is_admin():
                self._run_hidden(bat_path)
            else:
                ok, message = self._run_elevated(bat_path)
                if not ok:
                    self.get_logger.warning(f'[防火墙] {message}')
                    return False, message

            # 等用户在 UAC 上点「是」并让规则落地：轮询而不是固定 sleep
            import time
            still_needed, after = True, ''
            for _ in range(15):
                time.sleep(3)
                still_needed, after = self._needs_fix()
                if not still_needed:
                    break
            if still_needed:
                self.get_logger.warning(f'[防火墙] 修复后仍不满足：{after}')
                return False, f'防火墙未生效（{after}）'
            self.get_logger.info('[防火墙] [OK] 已放行 TCP/UDP')
            return True, '防火墙已放行'
        finally:
            try:
                os.remove(bat_path)
            except OSError:
                pass

    # ---------------- 兼容旧接口 ----------------

    def is_rule_exists(self) -> bool:
        return not self._needs_fix()[0]

    def add_rule(self) -> Tuple[bool, str]:
        return self.ensure_rules()

    def remove_rule(self) -> Tuple[bool, str]:
        """删除本应用的放行规则（卸载/排障用）。"""
        lines = [
            f'netsh advfirewall firewall delete rule name="{self._safe_name(self.rule_name)}" >nul 2>&1',
            f'netsh advfirewall firewall delete rule name="{self._safe_name(ALLOW_RULE_NAME_UDP)}" >nul 2>&1',
        ]
        bat_path = self._write_batch(lines)
        try:
            if is_admin():
                self._run_hidden(bat_path)
            else:
                ok, message = self._run_elevated(bat_path)
                if not ok:
                    return False, message
                import time
                time.sleep(3)
            return True, '防火墙规则已删除'
        finally:
            try:
                os.remove(bat_path)
            except OSError:
                pass

    def get_rule_info(self) -> Dict[str, Any]:
        needed, reason = self._needs_fix()
        return {
            'rule_name': self.rule_name,
            'port': self.port,
            'udp_ports': list(self.udp_ports),
            'is_windows': True,
            'exists': not needed,
            'can_manage': is_admin(),
            'message': '已放行' if not needed else reason,
        }
