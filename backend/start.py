"""互传应用的启动入口。

启动顺序：

    1. 准备好数据目录与 HTTP 服务（同时把前端页面伺服出去）
    2. 建窗口，先显示加载页，避免白屏
    3. 服务起来后把窗口指到 http://127.0.0.1:<port>/

窗口加载的是一个地址而不是本地文件，这样桌面端和手机端跑的是同一个页面、
同一套接口，不需要再维护一份 pywebview 的桥接代码。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Optional

import webview

from backend.config import APP_VERSION, DEFAULT_HTTP_PORT
from backend.features.transfer import TransferServer, TransferStore
from backend.features.transfer.discovery import local_ip
from backend.platforms.core.factory import get_platform_service, is_mobile_platform
from backend.storage.paths import get_default_storage_dir

service = get_platform_service()
backend_logger = service.backend_logger()

# 默认端口。被占用时服务端会自动往后找，实际端口以服务返回为准。
# 不用 8787：Windows 上它可能落在系统保留端口段（如 Hyper-V/WSL 保留的
# 8714-8813），bind() 会抛 WinError 10013，而往后试的 8788~8792 同样在保留段，
# 整个自动避让机制失效，表现为界面能开但所有 API 都连不上。换到保留段之外。
DEFAULT_PORT = DEFAULT_HTTP_PORT

# 兜底加载页：读不到启动图时用它，保证窗口任何情况下都不是白屏
LOADING_HTML = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
background:#16181c;color:#9aa1ab;font:14px -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.box{text-align:center}
.spin{width:32px;height:32px;border:3px solid #2c3037;border-top-color:#4c84ff;border-radius:50%;
margin:0 auto 14px;animation:r .9s linear infinite}
@keyframes r{to{transform:rotate(360deg)}}
</style></head><body><div class="box"><div class="spin"></div><div>正在启动 MoeTransfer…</div></div></body></html>"""


def loading_html() -> str:
    """桌面端加载页：显示与安卓一致的启动图。

    用 base64 内嵌而不是 file:// 引用，避免打包后相对路径和 WebView 的
    base URL 差异导致图片加载不出来；图只有几十 KB，内嵌代价可以忽略。
    """
    try:
        import base64

        image = code_dir() / 'frontend' / 'assets' / 'splash.jpg'
        data = base64.b64encode(image.read_bytes()).decode('ascii')
    except Exception:
        return LOADING_HTML
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
body{{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
background:#fefefe;color:#8b93a1;font:14px -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}}
.box{{text-align:center}}
.splash{{max-width:min(92vw,520px);max-height:74vh;object-fit:contain;display:block;margin:0 auto 18px}}
.spin{{width:24px;height:24px;border:3px solid #e6ebf2;border-top-color:#7ba7e8;border-radius:50%;
margin:0 auto 10px;animation:r .9s linear infinite}}
@keyframes r{{to{{transform:rotate(360deg)}}}}
</style></head><body><div class="box">
<img class="splash" src="data:image/jpeg;base64,{data}" alt="">
<div class="spin"></div><div>正在启动 MoeTransfer…</div></div></body></html>"""

ERROR_HTML = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
background:#16181c;color:#e6e8eb;font:14px -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;padding:24px}
.box{max-width:560px;background:#1e2126;border-radius:10px;padding:20px}
h3{margin:0 0 10px;color:#ef6b6b;font-size:15px}
p{margin:0;color:#9aa1ab;line-height:1.6;word-break:break-all}
</style></head><body><div class="box"><h3>MoeTransfer 启动失败</h3><p>%s</p></div></body></html>"""


def code_dir() -> Path:
    """只读的代码目录，打包后指向解压出的资源根"""
    return Path(service.get_code_dir())


def storage_root() -> Path:
    """数据放在 <可写目录>/data 下，和代码目录分开，便于备份和清理。"""
    root = Path(get_default_storage_dir()) / 'data'
    root.mkdir(parents=True, exist_ok=True)
    return root


def _show_error(window: Any, message: str) -> None:
    escaped = (message or '未知错误').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    try:
        window.load_html(ERROR_HTML % escaped)
    except Exception as exc:
        backend_logger.error(f'展示错误页面失败: {exc}')


def start_app(start_keyboard: Optional[Callable[[], None]] = None) -> None:
    """创建窗口并启动服务。start_keyboard 参数保留以对齐平台层调用约定。"""
    import backend.globals

    backend_logger.info('=' * 60)
    backend_logger.info(f'MoeTransfer 启动，版本 {APP_VERSION}')
    backend_logger.info('=' * 60)

    window = webview.create_window(
        'MoeTransfer',
        html=loading_html(),
        **service.get_window_geometry(),
        text_select=True,
        resizable=True,
    )
    backend.globals.window = window

    def on_closing() -> bool:
        """桌面端点关闭时收进托盘，服务继续跑，别的设备还能往里发东西。"""
        if is_mobile_platform():
            return True
        try:
            window.hide()
        except Exception as exc:
            backend_logger.error(f'隐藏窗口失败: {exc}')
        return False

    window.events.closing += on_closing

    def lazy_initialize(win: Any) -> None:
        root = storage_root()
        backend_logger.info(f'数据目录: {root}')

        try:
            store = TransferStore(root)
        except Exception as exc:
            backend_logger.error(f'数据目录初始化失败: {exc}', exc_info=True)
            _show_error(win, f'数据目录不可写：{exc}\n目录：{root}')
            return

        server = TransferServer(
            store,
            static_dir=code_dir() / 'frontend',
            port=DEFAULT_PORT,
            version=APP_VERSION,
        )
        ok, message = server.start(logger=backend_logger)
        if not ok:
            backend_logger.error(f'服务启动失败: {message}')
            _show_error(win, message)
            return

        backend.globals.server = server
        backend.globals.store = store
        backend_logger.info(f'服务地址 http://{local_ip()}:{server.port}/')

        from backend.features.transfer import storage

        if is_mobile_platform():
            # 权限框可能在服务起来之后才点完，授权成功时把之前回退到私有目录的
            # 设置改回默认位置，避免用户必须重启一次才生效。
            from backend.platforms.impl.mobile.android_impl import request_storage_permissions

            def _on_storage_permission(_permissions: Any, grants: Any) -> None:
                try:
                    if not grants or not all(grants):
                        return
                    if store.get_setting('save_root') != storage.PRIVATE_MARK:
                        return
                    store.set_setting('save_root', '')
                    root = storage.ensure_layout(store.save_root())
                    backend_logger.info(f'授权后收件目录切换为: {root}')
                except Exception as exc:
                    backend_logger.warning(f'授权后切换收件目录失败: {exc}')

            request_storage_permissions(_on_storage_permission)

            # 其他应用「分享」给 MoeTransfer 的文件/文本（相册、文件管理器等）
            try:
                from backend.platforms.impl.mobile import android_share
                android_share.start(store, server.notifications, backend_logger)
            except Exception as exc:
                backend_logger.warning(f'初始化分享接收失败: {exc}')

        try:
            # 把收件目录和分类子目录一次建好，用户打开时能直接看到结构
            save_root = storage.ensure_layout(store.save_root())
            backend_logger.info(
                f'收件目录: {save_root}（{storage.kind_of(store.get_setting("save_root"))}）'
            )
        except OSError as exc:
            backend_logger.warning(f'收件目录不可用（{exc}），将使用应用私有目录')
            store.set_setting('save_root', storage.PRIVATE_MARK)
            backend_logger.info(f'收件目录: {storage.ensure_layout(store.save_root())}')

        try:
            win.set_title(f'MoeTransfer · {local_ip()}:{server.port}')
            win.load_url(server.url)
        except Exception as exc:
            backend_logger.error(f'加载界面失败: {exc}', exc_info=True)
            _show_error(win, f'界面加载失败：{exc}')

        # 防火墙检查放到窗口显示之后的后台线程：必要时会弹 UAC 并等用户点击，
        # 放在启动路径上同步等会让用户以为「exe 启动不了」。
        if not is_mobile_platform():
            import threading

            def _setup_firewall() -> None:
                try:
                    granted, note = service.add_firewall_rule(server.port)
                    backend_logger.info(f'防火墙: {"已放行" if granted else "未放行"} {note}')
                except Exception as exc:
                    backend_logger.warning(f'配置防火墙失败（不影响本机使用）: {exc}')

            threading.Thread(target=_setup_firewall, daemon=True,
                             name='firewall-setup').start()

    try:
        webview.start(lazy_initialize, window, private_mode=False, debug=False)
    finally:
        backend_logger.info('正在停止服务…')
        server = getattr(backend.globals, 'server', None)
        if server is not None:
            server.stop()
        store = getattr(backend.globals, 'store', None)
        if store is not None:
            store.close()
        backend_logger.info('MoeTransfer 已退出')
        backend_logger.info('=' * 60)
