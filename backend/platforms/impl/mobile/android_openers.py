# impl/mobile/android_openers.py
"""安卓上用系统自带的「打开方式」打开目录 / 文件。

早期版本为了把文件管理器列表凑齐，由应用自己用 PackageManager 枚举应用并弹窗，
再按包名显式启动。这套做法在 Android 11+（尤其是 Android 13）会失败：
系统默认隐藏未在 <queries> 里声明的包，queryIntentActivities /
getLaunchIntentForPackage 都拿不到结果，界面就会提示「没有可用的应用 / 文件管理器」。

现在改为直接抛隐式 ACTION_VIEW 给系统，由系统解析应用并弹出原生的「打开方式」：

- 文件：用 androidx.core.content.FileProvider 生成 content:// 授权 URI
  （authority = <包名>.fileprovider，配置见 buildozer.spec 的 p4a.extra_args
  与 scripts/config/file_paths.xml），再配合 FLAG_GRANT_READ_URI_PERMISSION。
  Android 13+ 上第三方应用无法再直接授权 ExternalStorageProvider 的文档 URI
  （会抛 SecurityException: UID ... does not have permission to
  content://com.android.externalstorage.documents/...），FileProvider 是可靠且
  无需申请存储权限的方式。
- 目录：系统文档界面 / 文件管理器本来就持有文档 URI 权限，不需要额外授权，
  直接 VIEW 目录 URI 即可（加 GRANT 反而会因为无权转授而失败）。
"""
from __future__ import annotations

from typing import Tuple
from urllib.parse import quote

_EXTERNAL_PREFIX = '/storage/emulated/0'
_DIR_MIME = 'vnd.android.document/directory'
_AUTHORITY_SUFFIX = '.fileprovider'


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
    return activity, Intent, autoclass


def _file_uri(activity, autoclass, path: str):
    """用 FileProvider 生成可授权给其他应用的 content:// URI。"""
    FileProvider = autoclass('androidx.core.content.FileProvider')
    File = autoclass('java.io.File')
    authority = str(activity.getPackageName()) + _AUTHORITY_SUFFIX
    return FileProvider.getUriForFile(activity, authority, File(str(path)))


def open_with_system(path: str, mime: str = '') -> Tuple[bool, str]:
    """交给 Android 自带的打开方式。

    mime 为空表示打开目录（目录 URI 类型），否则按文件 MIME 匹配应用。
    返回 (是否已拉起, 失败原因)。
    """
    try:
        activity, Intent, autoclass = _android_env()
        if activity is None:
            return False, '当前界面不可用'

        if not mime:
            # 打开目录：不需要（也不能）转授 URI 权限，系统文件管理器自带权限
            rel = _rel_path(path)
            if rel is None:
                return False, '这个位置不能交给其他应用打开'
            intent = Intent(Intent.ACTION_VIEW)
            intent.setDataAndType(_doc_uri(rel), _DIR_MIME)
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            try:
                activity.startActivity(intent)
                return True, ''
            except Exception as exc:
                if 'ActivityNotFound' in exc.__class__.__name__:
                    return False, '这台设备上没有可用的文件管理器'
                return False, f'打开失败：{exc}'

        # 打开文件：优先 FileProvider（Android 13+ 必需）
        provider_error = None
        try:
            uri = _file_uri(activity, autoclass, path)
            intent = Intent(Intent.ACTION_VIEW)
            intent.setDataAndType(uri, mime)
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            activity.startActivity(intent)
            return True, ''
        except Exception as exc:
            provider_error = exc

        # 兼容未配置 FileProvider 的旧安装包（本地增量补丁包）：退回文档 URI
        rel = _rel_path(path)
        if rel is not None:
            try:
                intent = Intent(Intent.ACTION_VIEW)
                intent.setDataAndType(_doc_uri(rel), mime)
                intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                activity.startActivity(intent)
                return True, ''
            except Exception as exc:
                provider_error = exc

        name = provider_error.__class__.__name__ if provider_error else ''
        if 'ActivityNotFound' in name:
            return False, '这台设备上没有能打开这种文件的应用'
        return False, f'打开失败：{provider_error}'
    except Exception as exc:
        return False, f'打开失败：{exc}'
