"""Android 端文件选择（Storage Access Framework）。

Android 自带的 WebView 不实现 ``WebChromeClient.onShowFileChooser``，页面里的
``<input type="file">`` 点了不会弹系统选择器，所以安卓端要走原生 SAF：

    ACTION_GET_CONTENT → 系统或第三方文件管理器/图库 → ContentResolver 复制
    content:// 到应用缓存 → 得到普通文件路径，交给 store.save_stream 入库。

GET_CONTENT 天然会弹出应用选择列表，第三方文件管理器也在其中；传 'image/*'
时系统直接给图片来源，用于笔记的「加图片」。SAF 不需要存储权限，也绕开了
分区存储限制。本模块只在 Android 上被调用。
"""
from __future__ import annotations

import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

REQUEST_CODE_PICK_FILES = 0x5A11
_CACHE_SUBDIR = 'picked_files'
_COPY_CHUNK_SIZE = 256 * 1024
_CACHE_TTL_SECONDS = 2 * 24 * 3600


class PickerCancelled(Exception):
    """用户取消了选择。"""


class PickerUnavailable(Exception):
    """当前环境无法拉起系统文件选择器。"""


class PickerError(Exception):
    """选到了文件但处理失败。"""


def _load_jnius() -> Any:
    try:
        from jnius import autoclass  # type: ignore
    except Exception as exc:
        raise PickerUnavailable(
            f'无法打开文件选择器（jnius 不可用）：{exc.__class__.__name__}: {exc}'
        ) from exc
    return autoclass


def _get_activity() -> Any:
    from jnius import autoclass  # type: ignore

    try:
        activity = autoclass('org.kivy.android.PythonActivity').mActivity
    except Exception as exc:
        raise PickerUnavailable('无法唤起系统文件选择器') from exc
    if activity is None:
        raise PickerUnavailable('无法唤起系统文件选择器')
    return activity


def _run_on_ui_thread(func: Any) -> None:
    try:
        from android.runnable import run_on_ui_thread  # type: ignore
    except Exception:
        func()
        return
    run_on_ui_thread(func)()


def _sanitize(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]', '_', str(name or 'file')).strip(' .')
    return cleaned[:120] or 'file'


def _collect_uris(data: Any) -> List[Any]:
    uris: List[Any] = []
    if data is None:
        return uris
    try:
        clip = data.getClipData()
    except Exception:
        clip = None
    if clip is not None:
        try:
            for index in range(clip.getItemCount()):
                uri = clip.getItemAt(index).getUri()
                if uri is not None:
                    uris.append(uri)
        except Exception:
            uris = []
    if not uris:
        try:
            uri = data.getData()
        except Exception:
            uri = None
        if uri is not None:
            uris.append(uri)
    return uris


def _query_metadata(resolver: Any, uri: Any, autoclass: Any) -> tuple:
    name: Optional[str] = None
    size = 0
    OpenableColumns = autoclass('android.provider.OpenableColumns')
    cursor = None
    try:
        cursor = resolver.query(uri, None, None, None, None)
        if cursor is not None and cursor.moveToFirst():
            name_index = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
            if name_index >= 0 and not cursor.isNull(name_index):
                name = cursor.getString(name_index)
            size_index = cursor.getColumnIndex(OpenableColumns.SIZE)
            if size_index >= 0 and not cursor.isNull(size_index):
                size = int(cursor.getLong(size_index))
    except Exception:
        pass
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
    if not name:
        raw = str(uri)
        tail = raw.rsplit('/', 1)[-1].rsplit(':', 1)[-1]
        name = tail if tail and tail != raw else 'file'
    return name, size


def _cache_dir(activity: Any) -> Path:
    root = Path(str(activity.getCacheDir().getAbsolutePath())) / _CACHE_SUBDIR
    root.mkdir(parents=True, exist_ok=True)
    return root


def _cleanup_cache(activity: Any) -> None:
    try:
        directory = _cache_dir(activity)
    except Exception:
        return
    deadline = time.time() - _CACHE_TTL_SECONDS
    for entry in directory.iterdir():
        try:
            if entry.is_file() and entry.stat().st_mtime < deadline:
                entry.unlink()
        except OSError:
            continue


def _copy_uri(activity: Any, uri: Any, autoclass: Any) -> Dict[str, Any]:
    resolver = activity.getContentResolver()
    name, reported_size = _query_metadata(resolver, uri, autoclass)
    target = _cache_dir(activity) / f'{uuid.uuid4().hex[:8]}_{_sanitize(name)}'
    stream = resolver.openInputStream(uri)
    if stream is None:
        raise PickerError(f'无法读取所选文件：{name}')

    written = 0
    try:
        try:
            Files = autoclass('java.nio.file.Files')
            Paths = autoclass('java.nio.file.Paths')
            StandardCopyOption = autoclass('java.nio.file.StandardCopyOption')
            Files.copy(stream, Paths.get(str(target)), StandardCopyOption.REPLACE_EXISTING)
            written = target.stat().st_size if target.exists() else 0
        except Exception:
            # 不依赖 jarray（部分 pyjnius 版本不导出它），直接用 Java 字节数组类型
            ByteArray = autoclass('[B')
            buffer = ByteArray(_COPY_CHUNK_SIZE)
            with open(target, 'wb') as handle:
                while True:
                    count = stream.read(buffer)
                    if count is None or count <= 0:
                        break
                    handle.write(bytes(value & 0xFF for value in buffer[:count]))
                    written += int(count)
    except Exception as exc:
        raise PickerError(f'复制文件失败：{name}') from exc
    finally:
        try:
            stream.close()
        except Exception:
            pass

    return {'path': str(target), 'name': name, 'size': written or reported_size}


def pick_files(timeout: Optional[float] = None, mime: str = '*/*') -> List[Dict[str, Any]]:
    """拉起系统文件选择器，返回 [{'path', 'name', 'size'}, ...]。

    timeout 默认 None 表示一直等到用户选完或取消：之前写死 180 秒，用户
    在相册/文件管理器里翻找久了再回来选，就会收到「等待文件选择结果超时」，
    而系统选择器其实还开着。现在不设上限，取消或返回时会照常结束。

    本函数由 HTTP 服务线程调用。pyjnius/android.activity 的所有 JNI 操作都必须
    在主线程执行：android.activity 模块在 import 时就会 autoclass
    PythonActivity 并定义引用 `PythonActivity$ActivityResultListener` 的 Java
    代理类，而子线程的 JNIEnv 没 attach 到 app ClassLoader，会抛
    ClassNotFoundException（真机上表现为「选择文件」弹这个错误）。因此把
    import / bind / autoclass / startActivityForResult 全部塞进 UI 线程，
    HTTP 线程只负责等待结果事件。
    """
    state: Dict[str, Any] = {}
    done = threading.Event()

    def _on_activity_result(request_code: int, result_code: int, intent: Any) -> None:
        if request_code != REQUEST_CODE_PICK_FILES:
            return
        state['result_code'] = result_code
        state['data'] = intent
        done.set()

    def _prepare_and_launch() -> None:
        """在 UI 线程里完成全部 JNI 操作。"""
        try:
            autoclass = _load_jnius()
            activity = _get_activity()

            # 必须在 UI 线程 import：模块级会 autoclass PythonActivity 并
            # 创建 PythonJavaClass 代理，子线程没有 app ClassLoader 会失败。
            from android import activity as android_activity  # type: ignore

            Intent = autoclass('android.content.Intent')

            # 用 ACTION_GET_CONTENT 直接拉起：它本身就会弹出一个应用选择列表，
            # 系统文件管理器和所有声明了该 intent 的第三方文件管理器都会出现，
            # 正是「支持用其他文件管理 app 选择」要的效果。
            #
            # 之前用 ACTION_OPEN_DOCUMENT + Intent.createChooser(intent, '选择文件')
            # 把 GET_CONTENT 塞进 EXTRA_ALTERNATE_INTENTS，但 createChooser 的第二
            # 参数签名是 CharSequence，pyjnius 不把 Python str 转过去，真机报
            # No static methods called createChooser matching your arguments。
            # 手动 ACTION_CHOOSER 又涉及 Parcelable / Intent[] 重载，同样易踩坑。
            # GET_CONTENT 单一路径最稳，选中的 content:// 一样走 ContentResolver 复制。
            intent = Intent(Intent.ACTION_GET_CONTENT)
            intent.addCategory(Intent.CATEGORY_OPENABLE)
            # 'image/*' 时系统直接给图库/图片来源，用于笔记「加图片」
            intent.setType(mime or '*/*')
            intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, True)
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)

            android_activity.bind(on_activity_result=_on_activity_result)
            state['android_activity'] = android_activity
            state['activity'] = activity
            state['autoclass'] = autoclass

            activity.startActivityForResult(intent, REQUEST_CODE_PICK_FILES)
        except Exception as exc:
            state['error'] = exc
            done.set()

    _run_on_ui_thread(_prepare_and_launch)
    # timeout 为 None 时 Event.wait 会一直阻塞，直到 _on_activity_result 置位
    if timeout is not None and not done.wait(timeout):
        raise PickerError('等待文件选择结果超时')
    done.wait()

    # 解绑也在 UI 线程完成，避免同样的 JNI 线程问题。
    android_activity = state.get('android_activity')
    if android_activity is not None:
        def _unbind() -> None:
            try:
                android_activity.unbind(on_activity_result=_on_activity_result)
            except Exception:
                pass
        _run_on_ui_thread(_unbind)

    if state.get('error') is not None:
        exc = state['error']
        raise PickerUnavailable(f'无法唤起系统文件选择器：{exc}')

    if state.get('result_code') != -1:
        raise PickerCancelled('用户取消了文件选择')

    uris = _collect_uris(state.get('data'))
    if not uris:
        raise PickerCancelled('用户取消了文件选择')

    activity = state['activity']
    autoclass = state['autoclass']
    _cleanup_cache(activity)
    return [_copy_uri(activity, uri, autoclass) for uri in uris]
