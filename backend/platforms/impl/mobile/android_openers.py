# impl/mobile/android_openers.py
"""安卓上用系统自带的「打开方式」打开目录 / 文件。

早期版本为了把文件管理器列表凑齐，由应用自己用 PackageManager 枚举应用并弹窗，
再按包名显式启动。这套做法在 Android 11+（尤其是 Android 13）会失败：
系统默认隐藏未在 <queries> 里声明的包，queryIntentActivities /
getLaunchIntentForPackage 都拿不到结果，界面就会提示「没有可用的应用 / 文件管理器」。

改成直接抛一个隐式 ACTION_VIEW Intent 给系统：
- 系统自己解析所有能处理的 Activity，并弹出原生的「打开方式」选择器；
- 文件 / 目录使用 ExternalStorageProvider 的 document URI（content://），
  配合 FLAG_GRANT_READ_URI_PERMISSION 把临时读权限授给目标应用；
- 不需要在清单里声明 <queries>，也不受包可见性限制。
"""
from __future__ import annotations

from typing import Tuple
from urllib.parse import quote

_EXTERNAL_PREFIX = '/storage/emulated/0'
_DIR_MIME = 'vnd.android.document/directory'


def _rel_path(path: str):
    raw = str(path or '').replace('\\', '/')
    # /sdcard 与 /storage/emulated/0 是同一个位置，统一成后者
    for prefix in (_EXTERNAL_PREFIX, '/sdcard', '/storage/self/primary'):
        if raw == prefix or raw.startswith(prefix + '/'):
            return raw[len(prefix):].lstrip('/')
    return None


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


def open_with_system(path: str, mime: str = '') -> Tuple[bool, str]:
    """交给 Android 自带的打开方式。

    mime 为空表示打开目录（目录 URI 类型），否则按文件 MIME 匹配应用。
    返回 (是否已拉起, 失败原因)。
    """
    rel = _rel_path(path)
    if rel is None:
        return False, '这个位置不能交给其他应用打开'
    try:
        activity, Intent = _android_env()
        if activity is None:
            return False, '当前界面不可用'
        uri = _doc_uri(rel)
        intent = Intent(Intent.ACTION_VIEW)
        intent.setDataAndType(uri, mime or _DIR_MIME)
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        activity.startActivity(intent)
        return True, ''
    except Exception as exc:
        name = exc.__class__.__name__
        if 'ActivityNotFound' in name:
            if mime:
                return False, '这台设备上没有能打开这种文件的应用'
            return False, '这台设备上没有可用的文件管理器'
        return False, f'打开失败：{exc}'
