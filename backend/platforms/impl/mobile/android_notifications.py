# impl/mobile/android_notifications.py
"""安卓系统通知：收到文件 / 笔记时在通知栏提醒。

Android 13（API 33）起通知是运行时权限（POST_NOTIFICATIONS），不申请的话
notify() 会被系统静默丢弃，所以启动时要先申请；Android 8+ 必须先创建
NotificationChannel 才能弹出。
"""
from __future__ import annotations

import itertools

_CHANNEL_ID = 'moetransfer_received'
_CHANNEL_NAME = '接收通知'
_REQUEST_CODE = 0x5A22

_notify_ids = itertools.count(1000)
_last_error = None


def last_error():
    return _last_error


def _android_env():
    from jnius import autoclass  # type: ignore
    activity = autoclass('org.kivy.android.PythonActivity').mActivity
    return activity, autoclass


def _sdk_int(autoclass) -> int:
    try:
        return int(autoclass('android.os.Build$VERSION').SDK_INT)
    except Exception:
        return 0


def ensure_channel() -> None:
    """Android 8+ 先注册通知渠道，重复调用无副作用。"""
    try:
        activity, autoclass = _android_env()
        if activity is None or _sdk_int(autoclass) < 26:
            return
        NotificationManager = autoclass('android.app.NotificationManager')
        NotificationChannel = autoclass('android.app.NotificationChannel')
        manager = activity.getSystemService('notification')
        if manager is None:
            return
        importance = NotificationManager.IMPORTANCE_HIGH
        channel = NotificationChannel(_CHANNEL_ID, _CHANNEL_NAME, importance)
        channel.setDescription('其他设备发来文件或笔记时提醒')
        manager.createNotificationChannel(channel)
    except Exception:
        pass


def _has_permission() -> bool:
    try:
        activity, autoclass = _android_env()
        if activity is None:
            return False
        if _sdk_int(autoclass) < 33:
            return True
        # PackageManager.PERMISSION_GRANTED == 0
        return int(activity.checkSelfPermission('android.permission.POST_NOTIFICATIONS')) == 0
    except Exception:
        return False


def request_notification_permission() -> bool:
    """已授权返回 True；未授权时发起申请并返回 False。"""
    if _has_permission():
        return True

    def _request() -> None:
        try:
            activity, autoclass = _android_env()
            if activity is None:
                return
            # 优先用 p4a 的 android.permissions（较新版本带 POST_NOTIFICATIONS）
            try:
                from android.permissions import (  # type: ignore
                    Permission, check_permission, request_permissions,
                )
                perm = getattr(Permission, 'POST_NOTIFICATIONS', None)
                if perm is not None:
                    if not check_permission(perm):
                        request_permissions([perm])
                    return
            except Exception:
                pass
            # 旧版 p4a 没有这个枚举，直接走 JNI 申请
            try:
                from jnius import jarray  # type: ignore
                perms = jarray('java.lang.String')(['android.permission.POST_NOTIFICATIONS'])
                activity.requestPermissions(perms, _REQUEST_CODE)
                return
            except Exception:
                pass
            try:
                String = autoclass('java.lang.String')
                Array = autoclass('java.lang.reflect.Array')
                arr = Array.newInstance(String, 1)
                Array.set(arr, 0, 'android.permission.POST_NOTIFICATIONS')
                activity.requestPermissions(arr, _REQUEST_CODE)
            except Exception:
                pass
        except Exception:
            pass

    try:
        from backend.platforms.impl.mobile.android_impl import _run_on_ui_thread
        _run_on_ui_thread(_request)
    except Exception:
        try:
            _request()
        except Exception:
            pass
    return False


def notify(title: str, body: str) -> bool:
    """弹一条系统通知；任何失败都返回 False，不影响收文件主流程。"""
    global _last_error
    step = 'init'
    try:
        activity, autoclass = _android_env()
        if activity is None:
            _last_error = 'activity is None'
            return False
        if not _has_permission():
            # 没授权时至少尝试申请一次，用户同意后后续通知就能出来
            request_notification_permission()
            _last_error = 'no POST_NOTIFICATIONS permission'
            return False

        step = 'ensure_channel'
        ensure_channel()
        sdk = _sdk_int(autoclass)
        step = 'get_service'
        NotificationManager = autoclass('android.app.NotificationManager')
        manager = activity.getSystemService('notification')
        if manager is None:
            _last_error = 'notification manager is None'
            return False

        step = 'new_builder'
        Builder = autoclass('android.app.Notification$Builder')
        if sdk >= 26:
            builder = Builder(activity, _CHANNEL_ID)
        else:
            builder = Builder(activity)

        step = 'small_icon'
        # 小图标：优先用本应用的启动图标资源，拿不到再退到系统信息图标
        icon_id = 0
        try:
            icon_id = int(activity.getApplicationInfo().icon)
        except Exception:
            icon_id = 0
        if not icon_id:
            try:
                icon_id = int(activity.getResources().getIdentifier(
                    'icon', 'mipmap', str(activity.getPackageName())))
            except Exception:
                icon_id = 0
        if not icon_id:
            try:
                icon_id = int(autoclass('android.R$drawable').stat_notify_sync)
            except Exception:
                icon_id = 0
        if icon_id:
            builder.setSmallIcon(icon_id)

        step = 'set_text'
        builder.setContentTitle(str(title or 'MoeTransfer'))
        builder.setContentText(str(body or ''))
        builder.setAutoCancel(True)
        try:
            builder.setWhen(int(__import__('time').time() * 1000))
        except Exception:
            pass

        step = 'pending_intent'
        # 点通知回到应用
        try:
            Intent = autoclass('android.content.Intent')
            PendingIntent = autoclass('android.app.PendingIntent')
            launch = activity.getPackageManager().getLaunchIntentForPackage(
                str(activity.getPackageName()))
            if launch is not None:
                launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP)
                flags = PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
                pending = PendingIntent.getActivity(activity, 0, launch, flags)
                builder.setContentIntent(pending)
        except Exception:
            pass

        if sdk < 26:
            try:
                builder.setPriority(autoclass('android.app.Notification').PRIORITY_HIGH)
            except Exception:
                pass

        step = 'build'
        notification = builder.build()
        step = 'notify'
        manager.notify(next(_notify_ids), notification)
        _last_error = None
        return True
    except Exception as exc:
        _last_error = f'{step}: {exc.__class__.__name__}: {exc}'
        return False
