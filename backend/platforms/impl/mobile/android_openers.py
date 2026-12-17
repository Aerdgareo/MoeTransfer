# impl/mobile/android_openers.py
"""安卓上用系统自带的「打开方式」打开目录 / 文件。

早期版本为了把文件管理器列表凑齐，由应用自己用 PackageManager 枚举应用并弹窗，
再按包名显式启动。这套做法在 Android 11+（尤其是 Android 13）会失败：
系统默认隐藏未在 <queries> 里声明的包，queryIntentActivities /
getLaunchIntentForPackage 都拿不到结果，界面就会提示「没有可用的应用 / 文件管理器」。

现在改为直接抛隐式 ACTION_VIEW 给系统，由系统解析应用并弹出原生的「打开方式」：

- 文件：Android 10+ 先把文件副本写入 MediaStore.Downloads（Download/MoeTransfer/），
  用该媒体项的 content:// URI 配合 FLAG_GRANT_READ_URI_PERMISSION 打开。
  Android 13+ 上第三方应用无法再直接授权 ExternalStorageProvider 的文档 URI
  （会抛 SecurityException: UID ... does not have permission to
  content://com.android.externalstorage.documents/...），而自己写入 MediaStore
  的条目可以合法授权，也不需要申请存储权限。Android 9 及以下仍走文档 URI。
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


# 进程内缓存「源文件 → MediaStore URI」，避免重复打开同一文件产生多份副本
_media_uri_cache: dict = {}


def _media_collection(autoclass, mime: str):
    """按 MIME 选择 MediaStore 集合与落盘目录：图片进图库，视频/音频进对应集合，
    其余文件进下载，这样系统打开方式里才会出现相册 / 音乐 / 浏览器等应用。"""
    mime = (mime or '').lower()
    if mime.startswith('image/'):
        return autoclass('android.provider.MediaStore$Images$Media'), 'Pictures/MoeTransfer/'
    if mime.startswith('video/'):
        return autoclass('android.provider.MediaStore$Video$Media'), 'Movies/MoeTransfer/'
    if mime.startswith('audio/'):
        return autoclass('android.provider.MediaStore$Audio$Media'), 'Music/MoeTransfer/'
    return autoclass('android.provider.MediaStore$Downloads'), 'Download/MoeTransfer/'


def _mediastore_uri(activity, autoclass, path: str, mime: str):
    """把文件导出到共享下载目录并拿到 MediaStore content:// URI。

    Android 10+ 分区存储 + Android 13/14 的 URI 授权校验下，普通应用无法
    把 ExternalStorageProvider 的文档 URI 转授给第三方应用（会抛
    SecurityException: UID ... does not have permission）。而把文件副本写入
    MediaStore.Downloads 后，这个 URI 属于本应用写入的媒体项，可以正常带
    FLAG_GRANT_READ_URI_PERMISSION 交给系统打开方式，无需任何存储权限。
    """
    import os

    st = os.stat(path)
    key = (str(path), st.st_mtime_ns, st.st_size, mime)
    cached = _media_uri_cache.get(key)
    Uri = autoclass('android.net.Uri')
    if cached:
        return Uri.parse(cached)

    try:
        MediaCollection, relative_path = _media_collection(autoclass, mime)
        ContentValues = autoclass('android.content.ContentValues')
        resolver = activity.getContentResolver()
        collection = MediaCollection.getContentUri('external_primary')
    except Exception as exc:
        raise RuntimeError(f'init_ms: {exc}')
    try:
        values = ContentValues()
        values.put('_display_name', os.path.basename(path))
        values.put('mime_type', mime)
        values.put('relative_path', relative_path)
    except Exception as exc:
        raise RuntimeError(f'values: {exc}')
    try:
        uri = resolver.insert(collection, values)
    except Exception as exc:
        raise RuntimeError(f'insert: {exc}')
    if uri is None:
        raise RuntimeError('系统媒体库拒绝写入')
    try:
        pfd = None
        fos = None
        try:
            pfd = resolver.openFileDescriptor(uri, 'w')
            if pfd is None:
                raise RuntimeError('系统媒体库没有返回文件描述符')
            File = autoclass('java.io.File')
            Files = autoclass('java.nio.file.Files')
            FileOutputStream = autoclass('java.io.FileOutputStream')
            fos = FileOutputStream(pfd.getFileDescriptor())
            # 用 Java NIO 在原生侧直接复制，避免在 Python/JNI 间搬字节
            Files.copy(File(str(path)).toPath(), fos)
            fos.flush()
        except Exception as exc:
            raise RuntimeError(f'copy: {exc}')
        finally:
            if fos is not None:
                try:
                    fos.close()
                except Exception:
                    pass
            if pfd is not None:
                try:
                    pfd.close()
                except Exception:
                    pass
    except Exception:
        # 失败时删掉半成品，避免下载目录里留下空文件
        try:
            resolver.delete(uri, None, None)
        except Exception:
            pass
        raise
    _media_uri_cache[key] = str(uri)
    return uri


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

        # 打开文件：Android 10+ 走 MediaStore 副本 URI（可正常授权给第三方应用），
        # Android 9 及以下外部存储文档 URI 仍可授权，保持旧路径
        sdk = 0
        try:
            sdk = int(autoclass('android.os.Build$VERSION').SDK_INT)
        except Exception:
            sdk = 0
        provider_error = None
        if sdk >= 29:
            try:
                uri = _mediastore_uri(activity, autoclass, path, mime)
            except Exception as exc:
                return False, f'media: {exc}'
            try:
                intent = Intent(Intent.ACTION_VIEW)
                intent.setDataAndType(uri, mime)
                intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                activity.startActivity(intent)
                return True, ''
            except Exception as exc:
                return False, f'launch: {exc.__class__.__name__}: {exc}'

        # Android 9：ExternalStorageProvider 文档 URI（Android 10+ 不能回退，否则会掩盖真实错误）
        rel = _rel_path(path)
        if rel is not None and sdk < 29:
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
