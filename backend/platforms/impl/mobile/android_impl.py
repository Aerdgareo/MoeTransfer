# impl/mobile/android_impl.py
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from backend.platforms.interface.service import PlatformService
from backend.utils.api_errors import PermissionDeniedError
from backend.utils.utils import APP_DIR_NAME, ensure_dir, first_writable_dir

# ---------- Android 目录探测（AndroidService 路径方法的内部实现） ----------
# Android 的可写目录全部与**包名**绑定：
#   - 私有目录 /data/user/0/<pkg>/files（/data/data/<pkg> 的同义链接）
#   - 外部目录 /sdcard/Android/data/<pkg>/files
# 而包名由构建配置（buildozer 的 package.domain / package.name）决定，写死包名在
# 构建配置变更后会静默失效：路径指向另一个应用的私有目录，mkdir 直接抛
# PermissionError。因此下面全部改成运行时探测，任何一步失败都安静返回 None，
# 由 first_writable_dir 兜住。

# p4a 注入、形如 /data/user/0/<pkg>/files[/app] 的环境变量
_APP_DIR_ENV_VARS = ('ANDROID_APP_PATH', 'ANDROID_ARGUMENT', 'ANDROID_UNPACK')
# p4a 注入、形如 /data/user/0/<pkg>/files 的环境变量
_FILES_DIR_ENV_VARS = ('ANDROID_PRIVATE',)
# 外部存储根（不同 ROM 下取值不同）
_EXTERNAL_STORAGE_ENV_VARS = ('EXTERNAL_STORAGE', 'ANDROID_EXTERNAL_STORAGE')

_dir_cache: Dict[str, Optional[object]] = {}


def _split(raw: str) -> List[str]:
    """拆分路径，去掉空段，统一分隔符"""
    return [part for part in str(raw).replace('\\', '/').split('/') if part]


def _package_from_path(raw: str) -> Optional[str]:
    """从 /data/user/0/<pkg>/files[/app] 这类路径里取出包名"""
    parts = _split(raw)
    for anchor, offset in (('files', 1), ('app', 2)):
        if anchor in parts:
            index = parts.index(anchor)
            if index >= offset:
                candidate = parts[index - offset]
                # 包名形如 com.xxx.yyy，至少包含一个点
                if '.' in candidate:
                    return candidate
    return None


def _activity() -> Optional[object]:
    """通过 jnius 拿到当前 Activity；非 Android 或获取失败时返回 None"""
    try:
        from jnius import autoclass  # type: ignore
    except Exception:
        return None

    try:
        return autoclass('org.kivy.android.PythonActivity').mActivity
    except Exception:
        return None


def request_storage_permissions(callback: Optional[Callable[..., None]] = None) -> bool:
    """申请外部存储权限。

    Android 9 上读写 /storage/emulated/0 需要运行时授权。buildozer 只在 manifest
    里声明权限，不会自动弹窗；不主动申请的话收件目录会静默退回应用私有目录。
    返回 True 表示已经全部 granted，False 表示弹了窗、不支持或暂时没授权。
    """
    try:
        from android.permissions import Permission, check_permission, request_permissions  # type: ignore
    except Exception:
        return False

    needed = [Permission.READ_EXTERNAL_STORAGE, Permission.WRITE_EXTERNAL_STORAGE]
    try:
        missing = [item for item in needed if not check_permission(item)]
    except Exception:
        missing = list(needed)
    if not missing:
        return True

    try:
        if callback is not None:
            request_permissions(missing, callback)
        else:
            request_permissions(missing)
    except TypeError:
        # 老版 p4a 的 request_permissions 不支持 callback
        try:
            request_permissions(missing)
        except Exception:
            return False
    except Exception:
        return False
    return False


_multicast_lock = None


def _run_on_ui_thread(func: Callable[[], Any]) -> None:
    """在 Android 主线程执行；拿不到 runnable 就直接执行。"""
    try:
        from android.runnable import run_on_ui_thread  # type: ignore
        run_on_ui_thread(func)()
    except Exception:
        try:
            func()
        except Exception:
            pass


def has_all_files_access() -> bool:
    """是否已拿到「所有文件访问权限」。

    Android 11+ 的分区存储会拦掉对 /storage/emulated/0 下任意目录的直接写入
    （Errno 1 Operation not permitted），需要 MANAGE_EXTERNAL_STORAGE 运行时授权。
    Android 10 及以下没有这个限制，方法不存在时按已授权处理。
    """
    try:
        from jnius import autoclass  # type: ignore
        Environment = autoclass('android.os.Environment')
        checker = getattr(Environment, 'isExternalStorageManager', None)
        if checker is None:
            return True
        return bool(checker())
    except Exception:
        return True


def request_all_files_access() -> bool:
    """已授权返回 True；未授权则跳到系统「所有文件访问权限」页并返回 False。"""
    if has_all_files_access():
        return True
    opened = {'value': False}

    def _open() -> None:
        try:
            from jnius import autoclass  # type: ignore
            activity = autoclass('org.kivy.android.PythonActivity').mActivity
            Intent = autoclass('android.content.Intent')
            Settings = autoclass('android.provider.Settings')
            Uri = autoclass('android.net.Uri')
            intent = Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION)
            intent.setData(Uri.parse('package:' + str(activity.getPackageName())))
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            activity.startActivity(intent)
            opened['value'] = True
            try:
                Toast = autoclass('android.widget.Toast')
                Toast.makeText(
                    activity,
                    '请打开「允许访问所有文件」，否则无法保存到储存目录',
                    Toast.LENGTH_LONG,
                ).show()
            except Exception:
                pass
        except Exception:
            opened['value'] = False

    _run_on_ui_thread(_open)
    # 跳到设置页后由用户自己开关，这里只能报告「还没授权」
    return False


def open_folder_externally(path: str) -> bool:
    """尝试用外部文件管理器打开目录。

    系统文档界面（DocumentsUI）接受 content://…/document/primary%3A路径
    加上 vnd.android.document/directory 类型，会直接定位到该目录。
    华为/小米等自带文件管理器通常也注册了这个入口。没有应用能处理时返回
    False，由调用方退回应用内浏览页。
    """
    raw = str(path or '').replace('\\', '/').rstrip('/')
    prefix = '/storage/emulated/0'
    if not raw.startswith(prefix):
        return False
    rel = raw[len(prefix):].lstrip('/')
    result = {'ok': False}

    def _open() -> None:
        try:
            from urllib.parse import quote
            from jnius import autoclass  # type: ignore
            activity = autoclass('org.kivy.android.PythonActivity').mActivity
            Intent = autoclass('android.content.Intent')
            Uri = autoclass('android.net.Uri')
            doc_id = 'primary:' + rel if rel else 'primary:'
            uri = Uri.parse(
                'content://com.android.externalstorage.documents/document/'
                + quote(doc_id, safe='')
            )
            intent = Intent(Intent.ACTION_VIEW)
            intent.setDataAndType(uri, 'vnd.android.document/directory')
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            activity.startActivity(intent)
            result['ok'] = True
        except Exception:
            result['ok'] = False

    _run_on_ui_thread(_open)
    if not result['ok']:
        # 某些 p4a 版本里 run_on_ui_thread 是投递式，等一小会看结果
        import time
        for _ in range(10):
            time.sleep(0.05)
            if result['ok']:
                break
    return bool(result['ok'])


def acquire_multicast_lock() -> bool:
    """持有 WifiManager.MulticastLock，保证设备发现能收到 UDP 广播。

    Android 默认为了省电会过滤掉发给应用的广播/组播包，息屏或切后台后尤其明显，
    表现就是「附近设备」始终为 0 而电脑端却能看到手机。清单里已声明
    CHANGE_WIFI_MULTICAST_STATE，但必须运行时 acquire 才生效。锁要留全局引用，
    否则被 GC 回收后等于没拿。
    """
    global _multicast_lock
    if _multicast_lock is not None:
        return True
    try:
        from jnius import autoclass  # type: ignore

        activity = autoclass('org.kivy.android.PythonActivity').mActivity
        if activity is None:
            return False
        Context = autoclass('android.content.Context')
        manager = activity.getSystemService(Context.WIFI_SERVICE)
        if manager is None:
            return False
        lock = manager.createMulticastLock('MoeTransferDiscovery')
        lock.setReferenceCounted(False)
        lock.acquire()
        _multicast_lock = lock
        return True
    except Exception:
        # 拿不到不致命：announce 与受限广播仍可能工作
        return False


def _get_package_name() -> Optional[str]:
    """当前应用的包名；无法判定返回 None"""
    if 'package' in _dir_cache:
        return _dir_cache['package']  # type: ignore[return-value]

    package: Optional[str] = None
    for name in _FILES_DIR_ENV_VARS + _APP_DIR_ENV_VARS:
        value = os.environ.get(name)
        if value:
            package = _package_from_path(value)
            if package:
                break

    if not package:
        # 退路：p4a 启动后 cwd 与 sys.prefix 通常就是 <...>/<pkg>/files/app
        for value in (os.getcwd(), getattr(sys, 'prefix', '')):
            package = _package_from_path(value) if value else None
            if package:
                break

    if not package:
        activity = _activity()
        if activity is not None:
            try:
                package = activity.getPackageName()
            except Exception:
                package = None

    _dir_cache['package'] = package
    return package


def _get_app_files_dir() -> Optional[Path]:
    """应用私有 files 目录（/data/user/0/<pkg>/files）"""
    if 'files' in _dir_cache:
        return _dir_cache['files']  # type: ignore[return-value]

    path: Optional[Path] = None

    for name in _FILES_DIR_ENV_VARS:
        value = os.environ.get(name)
        if value:
            path = Path(value)
            break

    if path is None:
        for name in _APP_DIR_ENV_VARS:
            value = os.environ.get(name)
            if value:
                # .../files/app -> .../files
                candidate = Path(value)
                path = candidate.parent if candidate.name == 'app' else candidate
                break

    _dir_cache['files'] = path
    return path


def _get_app_data_dir() -> Optional[Path]:
    """应用私有根目录（/data/user/0/<pkg>），databases / shared_prefs 的传统落点"""
    if 'data' in _dir_cache:
        return _dir_cache['data']  # type: ignore[return-value]

    path: Optional[Path] = None
    files_dir = _get_app_files_dir()
    if files_dir is not None and files_dir.name == 'files':
        path = files_dir.parent

    _dir_cache['data'] = path
    return path


def _external_app_dir_from_jni() -> Optional[Path]:
    activity = _activity()
    if activity is None:
        return None
    try:
        external_files = activity.getExternalFilesDir(None)
        if external_files is None:
            return None
        # .../Android/data/<pkg>/files -> .../Android/data/<pkg>
        return Path(external_files.getAbsolutePath()).parent
    except Exception:
        return None


def _get_external_app_dir() -> Optional[Path]:
    """外部存储上的应用专属目录（/sdcard/Android/data/<pkg>）"""
    if 'external' in _dir_cache:
        return _dir_cache['external']  # type: ignore[return-value]

    path = _external_app_dir_from_jni()

    if path is None:
        package = _get_package_name()
        if package:
            base = None
            for name in _EXTERNAL_STORAGE_ENV_VARS:
                value = os.environ.get(name)
                if value:
                    base = Path(value)
                    break
            if base is None:
                base = Path('/sdcard')
            path = base / 'Android' / 'data' / package

    _dir_cache['external'] = path
    return path


def _get_external_files_dir() -> Optional[Path]:
    """外部存储上的 files 目录（/sdcard/Android/data/<pkg>/files）"""
    base = _get_external_app_dir()
    return base / 'files' if base is not None else None


class AndroidService(PlatformService):
    # ---------- 路径 ----------
    # 与桌面端最大的不同：可写目录全部与包名绑定，且外部存储需要运行时授权，
    # 因此每个目录都走「按优先级挑第一个可写」的逻辑，而不是写死一个位置。
    # 目录探测函数在同文件上方。

    def get_code_dir(self) -> Path:
        """应用资源根（p4a 下即 <app> 目录）"""
        root = self.PROJECT_ROOT
        return root if root.is_dir() else Path(os.getcwd())

    def get_log_dir(self) -> Path:
        return ensure_dir(self.get_code_dir() / 'logs')

    def get_config_dir(self) -> Path:
        candidates = [base / '.config' / APP_DIR_NAME
                      for base in self.get_writable_dirs()]

        chosen = first_writable_dir(*candidates)
        if chosen is not None:
            return chosen

        # 兜底：进程当前目录（p4a 下即应用私有 app 目录），必然可写
        return ensure_dir(Path(os.getcwd()) / APP_DIR_NAME)

    def get_writable_dirs(self) -> List[Path]:
        """候选可写根目录：应用私有 → 外部存储 → 用户目录 → 当前目录"""
        candidates: List[Path] = []

        files_dir = _get_app_files_dir()
        if files_dir is not None:
            candidates.append(files_dir)

        external_files = _get_external_files_dir()
        if external_files is not None:
            candidates.append(external_files)

        home = Path.home()
        if home.is_absolute():
            candidates.append(home / '.moetransfer')

        candidates.append(Path(os.getcwd()))
        return candidates

    def get_legacy_data_files(self) -> List[Path]:
        """旧版本数据文件位置（按优先级排列）"""
        candidates: List[Path] = []

        app_data_dir = _get_app_data_dir()
        if app_data_dir is not None:
            candidates.append(app_data_dir / 'databases' / 'todo.db')

        external_app_dir = _get_external_app_dir()
        if external_app_dir is not None:
            candidates.append(external_app_dir / 'databases' / 'todo.db')

        candidates.append(self.get_fallback_data_file())
        return candidates

    def get_fallback_data_file(self) -> Path:
        return self.get_code_dir() / 'data' / 'todo.db'

    def shortcut_handler(self, shortcut: str, handler: Callable[[], None]) -> Optional[Any]:
        pass

    def force_kill_process_tree(self, pid: int) -> None:
        pass

    def get_app_icon(self, base_path: Path) -> Path:
        return base_path / 'app_icon.ico'

    def get_window_geometry(self) -> Dict[str, int]:
        """移动端不返回任何几何参数

        Android 下 pywebview 的 get_screens() 返回空列表，且 create_window 会忽略
        x/y/width/height（WebView 由系统布局铺满屏幕），因此这里返回空字典，
        调用方不会向 create_window 传入位置与尺寸参数。
        """
        return {}

    def is_default_hide(self) -> bool:
        return True

    def icon_exit(self) -> None:
        pass

    def start_prepare(self) -> None:
        # 建窗口之前先弹权限框：授权完成后 lazy_initialize 才会去解析收件目录，
        # 这样首次安装就能用 /storage/emulated/0/MoeTransfer 而不是私有目录。
        request_storage_permissions()
        acquire_multicast_lock()
        # Android 11+ 还需要「所有文件访问权限」才写得进 /storage/emulated/0 下的
        # 普通目录（用户自定义储存目录就落在这里）。先让位给上面的权限弹窗，
        # 2 秒后再跳系统设置页；已授权时什么都不会发生。
        if not has_all_files_access():
            import threading
            threading.Timer(2.0, request_all_files_access).start()

    def start_keyboard(self) -> None:
        pass

    def start_desktop_task_reminder(self, is_start: bool, event: Any = None) -> None:
        pass

    def add_new_desktop_task_reminder(self) -> None:
        pass

    def refresh_task_reminder(self, task_id: str, due_date: Optional[str] = None,
                              old_due_date: Optional[str] = None) -> None:
        """任务提醒：互传没有任务概念，保留空实现以对齐接口。"""
        pass

    def check_calendar_permission(self) -> Dict[str, bool]:
        """互传不写系统日历，视为无需权限。"""
        return {'granted': True, 'requested': False}

    def add_task_reminder_to_calendar(self, title: str, desc: str,
                                      start_time_ms: Union[int, float]) -> None:
        pass

    def sync_reminder_to_calendar(self, sync_start_time: Union[int, float],
                                  sync_end_time: Union[int, float]) -> None:
        pass

    def add_firewall_rule(self, port: int) -> Tuple[bool, str]:
        """添加防火墙策略规则的统一接口"""
        return True, "非Windows系统，无需配置防火墙"

    def remove_firewall_rule(self, port: int) -> Tuple[bool, str]:
        """移除防火墙策略规则的统一接口"""
        return True, "非Windows系统，无需操作防火墙"

    def start_app(self) -> None:
        """启动应用的统一接口"""
        from backend import start
        start.start_app()

    def frontend_logger(self) -> Any:
        """前端日志的统一接口"""
        from backend.utils.logger import setup_logger
        # 创建默认的logger实例
        return setup_logger(self, 'frontend')

    def backend_logger(self) -> Any:
        """后端日志的统一接口"""
        from backend.utils.logger import setup_logger
        # 创建默认的logger实例
        return setup_logger(self, 'backend')

    def export_tasks_excel(self, db: Any = None, priority: Optional[str] = None,
                           status: Optional[str] = None, year: Optional[int] = None,
                           month: Optional[int] = None, category_id: Optional[str] = None,
                           tag_ids: Optional[List[str]] = None) -> None:
        """后端数据导出的统一接口"""
        raise PermissionDeniedError('当前系统不支持')

# 用于给工厂注册的导出变量
ExportService = AndroidService
