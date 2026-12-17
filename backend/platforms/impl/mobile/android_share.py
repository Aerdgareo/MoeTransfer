"""Android 端接收「其他应用分享给 MoeTransfer」的内容。

系统相册、文件管理器、浏览器等应用的「分享」面板里会出现 MoeTransfer
（由 buildozer.spec 的 intent_filters 注入 ACTION_SEND / ACTION_SEND_MULTIPLE
声明）。用户分享文件或文本进来后：

- 文件/图片：从 content:// 复制到应用缓存，再按「本机的文件」入库，
  打开「文件」页就能选中设备后发送；
- 纯文本：保存为一条笔记，可在「笔记」页查看或发送。

意图可能在应用冷启动时带着（``activity.getIntent()``），也可能在应用
运行中通过 ``onNewIntent`` 到达（需要 launch_mode=singleTask）。两种情况
统一交给后台线程复制文件，不阻塞界面。

与 android_file_picker 一样：import android.activity 会创建 PythonJavaClass
代理，必须在 UI 线程进行，所以初始化与解绑、以及读取 Intent 都放在
``run_on_ui_thread`` 里；复制 content:// 和入库放在普通工作线程里做。
"""
from __future__ import annotations

import os
import queue
import threading
from typing import Any, Callable, Dict, List, Optional

_ACTION_SEND = 'android.intent.action.SEND'
_ACTION_SEND_MULTIPLE = 'android.intent.action.SEND_MULTIPLE'

_started = False
_lock = threading.Lock()


def _log(logger: Any, level: str, message: str) -> None:
    try:
        if logger is not None:
            getattr(logger, level)(message)
    except Exception:
        pass


def _extract_job(intent: Any, autoclass: Any) -> Optional[Dict[str, Any]]:
    """把 Intent 里的分享信息抽成纯 Python 结构（Uri 对象原样保留）。

    只在 UI 线程调用，避免跨线程 jnius 取 Parcelable 的问题。
    """
    Intent = autoclass('android.content.Intent')
    try:
        action = str(intent.getAction() or '')
    except Exception:
        return None
    if action not in (_ACTION_SEND, _ACTION_SEND_MULTIPLE):
        return None

    uris: List[Any] = []
    try:
        if action == _ACTION_SEND_MULTIPLE:
            extra = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM)
            if extra is not None:
                for index in range(int(extra.size())):
                    uri = extra.get(index)
                    if uri is not None:
                        uris.append(uri)
        else:
            uri = intent.getParcelableExtra(Intent.EXTRA_STREAM)
            if uri is not None:
                uris.append(uri)
    except Exception:
        pass

    # 有些应用把多张图放在 ClipData 里而不给 EXTRA_STREAM
    try:
        clip = intent.getClipData()
        if clip is not None:
            for index in range(int(clip.getItemCount())):
                uri = clip.getItemAt(index).getUri()
                if uri is not None:
                    uris.append(uri)
    except Exception:
        pass

    # 去重（同一个 Uri 可能在 EXTRA_STREAM 和 ClipData 里各出现一次）
    unique: List[Any] = []
    seen = set()
    for uri in uris:
        key = str(uri)
        if key and key not in seen:
            seen.add(key)
            unique.append(uri)

    text = ''
    subject = ''
    try:
        text = str(intent.getStringExtra(Intent.EXTRA_TEXT) or '')
    except Exception:
        pass
    try:
        subject = str(intent.getStringExtra(Intent.EXTRA_SUBJECT) or '')
    except Exception:
        pass

    if not unique and not text.strip():
        return None
    return {'uris': unique, 'text': text.strip(), 'subject': subject.strip(),
            'mime': str(getattr(intent, 'getType', lambda: '')() or '')}


def _note_title(subject: str, text: str) -> str:
    title = ' '.join((subject or '').split()).strip()
    if title:
        return title[:60]
    first = next((line.strip() for line in text.splitlines() if line.strip()), '')
    return first[:40]


def start(
    store: Any,
    notifications: Any,
    logger: Any = None,
    on_imported: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> bool:
    """注册分享接收：处理启动 Intent，并监听运行中的 onNewIntent。

    返回是否成功初始化；非安卓或 jnius 不可用时返回 False，不抛异常。
    """
    global _started
    with _lock:
        if _started:
            return True
        _started = True

    try:
        from jnius import autoclass  # type: ignore
        from backend.platforms.impl.mobile.android_file_picker import (
            _cleanup_cache,
            _copy_uri,
            _get_activity,
            _run_on_ui_thread,
        )
    except Exception as exc:
        _log(logger, 'warning', f'分享接收不可用：{exc.__class__.__name__}: {exc}')
        _started = False
        return False

    jobs: 'queue.Queue[Dict[str, Any]]' = queue.Queue()
    state: Dict[str, Any] = {}
    activity_ref: Dict[str, Any] = {}

    def _import_job(job: Dict[str, Any]) -> None:
        """后台线程：复制文件、入库、保存文本笔记，最后发通知。"""
        activity = activity_ref.get('activity')
        autoclass_obj = activity_ref.get('autoclass')
        imported: List[Dict[str, Any]] = []
        failed = 0
        if activity is not None and autoclass_obj is not None and job['uris']:
            try:
                _cleanup_cache(activity)
            except Exception:
                pass
            for uri in job['uris']:
                try:
                    item = _copy_uri(activity, uri, autoclass_obj)
                except Exception as exc:
                    failed += 1
                    _log(logger, 'warning', f'导入分享文件失败: {exc}')
                    continue
                try:
                    with open(item['path'], 'rb') as handle:
                        record = store.save_stream(
                            handle, item['name'], size=item.get('size', 0),
                            direction='out', peer='',
                        )
                    imported.append(record)
                except Exception as exc:
                    failed += 1
                    _log(logger, 'warning', f'保存分享文件失败: {exc}')
                finally:
                    try:
                        os.unlink(item['path'])
                    except OSError:
                        pass

        note = None
        if job['text']:
            try:
                note = store.upsert_note({
                    'title': _note_title(job['subject'], job['text']),
                    'content': job['text'],
                })
            except Exception as exc:
                _log(logger, 'warning', f'保存分享文本失败: {exc}')

        parts: List[str] = []
        if imported:
            parts.append(f'{len(imported)} 个文件已导入「文件」页，可选择设备后发送')
        if note:
            parts.append('分享的文本已保存为笔记')
        if failed and not parts:
            parts.append('导入失败，文件可能已被移走或没有读取权限')
        body = '；'.join(parts) or '没有可导入的内容'
        try:
            if notifications is not None:
                notifications.publish(
                    'share', '已从其他应用导入', body,
                    files=len(imported), notes=1 if note else 0,
                    file_names=[record.get('name', '') for record in imported],
                    note_id=(note or {}).get('id', ''),
                )
        except Exception as exc:
            _log(logger, 'warning', f'发送导入通知失败: {exc}')
        if on_imported is not None:
            try:
                on_imported({'files': imported, 'note': note, 'failed': failed})
            except Exception:
                pass

    def _worker() -> None:
        while True:
            job = jobs.get()
            try:
                _import_job(job)
            except Exception as exc:
                _log(logger, 'warning', f'处理分享内容出错: {exc}')

    def _queue_intent(intent: Any) -> None:
        try:
            job = _extract_job(intent, state.get('autoclass'))
            if job:
                jobs.put(job)
        except Exception as exc:
            _log(logger, 'warning', f'解析分享 Intent 失败: {exc}')

    def _setup_on_ui() -> None:
        try:
            activity = _get_activity()
            from android import activity as android_activity  # type: ignore

            state['autoclass'] = autoclass
            state['activity'] = activity
            activity_ref['activity'] = activity
            activity_ref['autoclass'] = autoclass

            def _on_new_intent(intent: Any) -> None:
                _queue_intent(intent)

            android_activity.bind(on_new_intent=_on_new_intent)
            state['android_activity'] = android_activity

            # 冷启动时带着分享 Intent：处理完后把 action 改掉，
            # 避免 Activity 重建（旋转屏幕、切后台回来）时重复导入。
            try:
                launch = activity.getIntent()
                if launch is not None:
                    Intent = autoclass('android.content.Intent')
                    action = str(launch.getAction() or '')
                    if action in (_ACTION_SEND, _ACTION_SEND_MULTIPLE):
                        _queue_intent(launch)
                        launch.setAction(Intent.ACTION_MAIN)
            except Exception as exc:
                _log(logger, 'warning', f'读取启动 Intent 失败: {exc}')
            state['ready'] = True
        except Exception as exc:
            state['error'] = exc

    threading.Thread(target=_worker, daemon=True, name='android-share').start()
    _run_on_ui_thread(_setup_on_ui)

    # _run_on_ui_thread 在 p4a 下是异步 post 到主线程的，等它完成再判断结果，
    # 但不无限等：超时就当作初始化失败（不影响应用其余功能）。
    deadline = threading.Event()
    for _ in range(50):
        if state.get('ready') or state.get('error') is not None:
            break
        deadline.wait(0.05)
    if state.get('error') is not None:
        _log(logger, 'warning', f'注册分享接收失败: {state["error"]}')
        _started = False
        return False
    _log(logger, 'info', '已注册分享接收（ACTION_SEND / ACTION_SEND_MULTIPLE）')
    return bool(state.get('ready'))
