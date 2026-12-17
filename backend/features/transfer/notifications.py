"""接收通知中心。

两个通道同时工作：

1. 页面内轮询 `/api/notifications?since=<id>`：桌面端起窗口、手机在应用内时
   弹出提示条并自动刷新列表；
2. 安卓系统通知：应用切到后台或锁屏时也能在通知栏收到提醒（需要 Android 13+
   的 POST_NOTIFICATIONS 运行时权限，见 android_notifications.py）。

服务端只在本机收到**其他设备**发来的文件 / 笔记时调用 publish，本机自己保存
的东西不会触发通知。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Tuple


class NotificationCenter:
    def __init__(self, max_events: int = 50) -> None:
        self._lock = threading.Lock()
        self._events: Deque[Dict[str, Any]] = deque(maxlen=max_events)
        self._next_id = 1
        self.last_system_result: Dict[str, Any] = {'ok': None, 'error': ''}

    def publish(self, kind: str, title: str, body: str, **extra: Any) -> Dict[str, Any]:
        with self._lock:
            event = {
                'id': self._next_id,
                'kind': kind,
                'title': title,
                'body': body,
                'created_at': time.time(),
            }
            event.update(extra)
            self._next_id += 1
            self._events.append(event)
        self._system_notify(title, body)
        return event

    def since(self, after: Optional[int] = None) -> Tuple[List[Dict[str, Any]], int]:
        """返回 (after 之后的事件列表, 当前最新事件 id)。

        after 为 None 表示首次连接：只告诉客户端当前游标，不回放已有事件。
        """
        with self._lock:
            latest = self._next_id - 1
            if after is None:
                return [], latest
            events = [event for event in self._events if event['id'] > after]
            return events, latest

    def _system_notify(self, title: str, body: str) -> None:
        try:
            from backend.features.transfer.discovery import platform_label
            if platform_label() == 'Android':
                from backend.platforms.impl.mobile import android_notifications
                ok = android_notifications.notify(title, body)
                self.last_system_result = {
                    'ok': bool(ok), 'error': android_notifications.last_error() or '',
                }
                return
            # 桌面端：窗口可能最小化在托盘里，用托盘气泡提示（有托盘时）
            from backend import globals as app_globals
            icon = getattr(app_globals, 'tray_icon', None)
            if icon is not None:
                icon.notify(body, title)
                self.last_system_result = {'ok': True, 'error': ''}
            else:
                self.last_system_result = {'ok': False, 'error': 'no tray icon'}
        except Exception as exc:
            # 通知失败绝不影响接收文件本身
            self.last_system_result = {'ok': False, 'error': f'{exc.__class__.__name__}: {exc}'}
