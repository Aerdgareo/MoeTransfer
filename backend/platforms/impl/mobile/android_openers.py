# impl/mobile/android_openers.py
"""安卓上用外部应用打开目录 / 文件。

系统自己的选择器会把不少文件管理器折叠到第二页甚至漏掉（实测华为手机上
MT 管理器、ZArchiver、自带文件管理都可能不显示在首页），用户看到的就是
「打开储存目录的应用不全」。所以这里不在安卓侧直接 startActivity，而是：
1. list_openers() 由后端枚举「所有能处理该 URI 的应用 + 已知文件管理器」，
   带回应用内弹窗列出，保证齐全、能看到图标对应的名字；
2. 用户点选后 launch_opener(package) 按包名显式启动，选哪个开哪个。
拿不到任何可用应用时返回空列表，由界面退回应用内浏览页。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from urllib.parse import quote

_EXTERNAL_PREFIX = '/storage/emulated/0'
_DIR_MIME = 'vnd.android.document/directory'

# 常见文件管理器：有的只注册了启动入口、不声明目录 URI，这里按包名补上，
# 点了就直接打开应用本身（它自己会停在最近浏览的目录或首页）
_KNOWN_FILE_MANAGERS = (
    'com.android.documentsui',          # 原生文件管理 / 系统文档界面
    'com.huawei.filemanager',           # 华为文件管理
    'com.hihonor.filemanager',          # 荣耀文件管理
    'com.miui.fileexplorer',            # 小米文件管理
    'com.android.fileexplorer',
    'com.coloros.filemanager',          # OPPO
    'com.oppo.filemanager',
    'com.iqoo.filemanager',             # vivo
    'com.vivo.filemanager',
    'com.sec.android.app.myfiles',      # 三星
    'bin.mt.plus',                      # MT 管理器
    'bin.mt.plus.canary',
    'ru.zdevs.zarchiver',               # ZArchiver
    'ru.zdevs.zarchiver.pro',
    'com.estrongs.android.pop',         # ES 文件浏览器
    'com.estrongs.android.pop.pro',
    'com.rarlab.rar',                   # RAR
)


def _rel_path(path: str) -> Optional[str]:
    raw = str(path or '').replace('\\', '/')
    if not raw.startswith(_EXTERNAL_PREFIX):
        return None
    return raw[len(_EXTERNAL_PREFIX):].lstrip('/')


def _doc_uri(rel: str):
    from jnius import autoclass  # type: ignore
    Uri = autoclass('android.net.Uri')
    doc_id = 'primary:' + rel if rel else 'primary:'
    return Uri.parse(
        'content://com.android.externalstorage.documents/document/'
        + quote(doc_id, safe='')
    )


def _android_env():
    from jnius import autoclass  # type: ignore
    activity = autoclass('org.kivy.android.PythonActivity').mActivity
    Intent = autoclass('android.content.Intent')
    return activity, Intent


def _label(pm: Any, package: str) -> str:
    try:
        app_info = pm.getApplicationInfo(package, 0)
        return str(pm.getApplicationLabel(app_info))
    except Exception:
        return package


def list_openers(path: str, mime: str = '') -> List[Dict[str, str]]:
    """列出可打开该目录/文件的应用；无可用应用返回空列表。

    mime 为空表示「打开目录」（用目录 URI 类型），否则按文件 MIME 找应用。
    """
    rel = _rel_path(path)
    if rel is None:
        return []
    try:
        activity, Intent = _android_env()
        pm = activity.getPackageManager()
        uri = _doc_uri(rel)
        base = Intent(Intent.ACTION_VIEW)
        base.setDataAndType(uri, mime or _DIR_MIME)
        base.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)

        found: Dict[str, str] = {}

        # 1) 声明了能处理该 URI 的应用（相册、WPS、音乐播放器等）
        try:
            for info in pm.queryIntentActivities(base, 0):
                try:
                    pkg = str(info.activityInfo.packageName)
                    if pkg and pkg not in found:
                        try:
                            label = str(info.loadLabel(pm))
                        except Exception:
                            label = _label(pm, pkg)
                        found[pkg] = label
                except Exception:
                    continue
        except Exception:
            pass

        # 2) 打开目录时，把常见文件管理器补全（即使它们没声明目录 URI）
        if not mime:
            for pkg in _KNOWN_FILE_MANAGERS:
                if pkg in found:
                    continue
                try:
                    launch = pm.getLaunchIntentForPackage(pkg)
                    if launch is not None:
                        found[pkg] = _label(pm, pkg)
                except Exception:
                    continue

        # 文件管理器（打开目录场景）排前面，其余保持发现顺序
        items = list(found.items())
        if not mime:
            known_order = {pkg: i for i, pkg in enumerate(_KNOWN_FILE_MANAGERS)}
            items.sort(key=lambda kv: (known_order.get(kv[0], 999), kv[1]))
        return [{'package': pkg, 'label': label} for pkg, label in items]
    except Exception:
        return []


def launch_opener(package: str, path: str, mime: str = '') -> bool:
    """用指定包的应用打开目录/文件；失败返回 False。"""
    rel = _rel_path(path)
    if rel is None or not package:
        return False
    try:
        activity, Intent = _android_env()
        pm = activity.getPackageManager()
        uri = _doc_uri(rel)

        # 先按包名起一个带 URI 的 VIEW：若是 WPS/相册这类处理具体文件类型的应用，
        # 可以直接打开到该文件；包内没有对应 Activity 时会抛异常，再退回启动入口。
        try:
            intent = Intent(Intent.ACTION_VIEW)
            intent.setDataAndType(uri, mime or _DIR_MIME)
            if package == 'com.android.documentsui':
                # 系统文件管理的 VIEW 入口常被它自己立刻 finish；显式指定列表页组件
                intent.setClassName(
                    package, 'com.android.documentsui.files.FilesActivity')
            else:
                intent.setPackage(package)
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            activity.startActivity(intent)
            return True
        except Exception:
            pass

        # 退回启动应用本身（MT 管理器、ZArchiver 等文件管理器走这里）
        launch = pm.getLaunchIntentForPackage(package)
        if launch is None:
            return False
        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        activity.startActivity(launch)
        return True
    except Exception:
        return False
