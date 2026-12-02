"""互传应用的 HTTP 服务。

一个进程同时干三件事：

    1. 伺服前端页面，桌面窗口和手机浏览器加载的是同一份
    2. 提供本机数据的读写接口（笔记、文件、设置）
    3. 跨设备传输：页面直接向对端发请求，两边都是同一套接口

每次请求先过配对码。配对码在设置里留空时全部放行，适合自己家的信任网络；
填了之后所有写操作和文件下载都要求带 X-Pairing-Code 头。
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

from backend.features.transfer import sender, storage
from backend.features.transfer.discovery import Discovery, local_ip, platform_label
from backend.features.transfer.store import TransferStore

API_PREFIX = '/api/'
DOWNLOAD_CHUNK = 256 * 1024


class _LimitedReader:
    """把请求体包成定长的只读流。

    上传走原始字节而不是 multipart，前端用 XHR 直接发 File 对象即可，
    省掉服务端解析表单的麻烦，也方便边收边写盘。
    """

    def __init__(self, rfile: Any, length: int) -> None:
        self._rfile = rfile
        self._remaining = length

    def read(self, size: int = -1) -> bytes:
        if self._remaining <= 0:
            return b''
        if size < 0 or size > self._remaining:
            size = self._remaining
        chunk = self._rfile.read(size)
        if not chunk:
            self._remaining = 0
            return b''
        self._remaining -= len(chunk)
        return chunk


class _Handler(BaseHTTPRequestHandler):
    server_version = 'LanTransfer/1.0'
    protocol_version = 'HTTP/1.1'

    # 由 TransferServer 在构造时注入
    store: TransferStore
    discovery: Discovery
    static_dir: Optional[Path]
    version: str
    trust_local: bool = True

    # ---------------- 通用 ----------------

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        # 默认实现往 stderr 打日志，桌面窗口下没有终端，转发给应用日志
        logger = getattr(self.server, 'app_logger', None)
        if logger:
            logger.debug('[HTTP] ' + (fmt % args))

    def _cors(self) -> None:
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, DELETE, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-Pairing-Code')
        self.send_header('Access-Control-Max-Age', '86400')

    def _json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, message: str) -> None:
        self._json({'ok': False, 'error': message}, status)

    def _check_code(self) -> bool:
        expected = self.store.pairing_code()
        if not expected:
            return True
        # 本机自己的界面不受配对码约束。桌面窗口和手机上的页面都从 127.0.0.1
        # 进来，而且下载走的是普通链接，没法附加自定义请求头。
        if self.trust_local and self.client_address[0] in ('127.0.0.1', '::1'):
            return True
        return self.headers.get('X-Pairing-Code', '') == expected

    def _read_json(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            return {}
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode('utf-8'))
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    # ---------------- 路由 ----------------

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self._cors()
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        query = parse_qs(urlparse(self.path).query)

        if path == '/api/info':
            # 发现设备时需要拿到对端的基本信息，这一项不校验配对码
            self._json({
                'ok': True,
                'app': 'moetransfer',
                'version': self.version,
                'name': self.store.device_name(),
                'device_id': self.store.device_id(),
                'platform': platform_label(),
                'host': local_ip(),
                'port': getattr(self.server, 'server_address', ('', 0))[1],
                'requires_code': bool(self.store.pairing_code()),
                'data_dir': str(self.store.root),
                'save_root': storage.describe(self.store.get_setting('save_root'), self.store.root),
                'can_reveal': platform_label() != 'Android',
                'stats': self.store.stats(),
            })
            return

        if not path.startswith(API_PREFIX):
            self._serve_static(path)
            return

        if not self._check_code():
            self._error(401, '配对码不正确')
            return

        if path == '/api/devices':
            self._json({'ok': True, 'devices': self.discovery.probe()})
            return
        if path == '/api/notes':
            since = (query.get('since') or [None])[0]
            self._json({'ok': True, 'notes': self.store.list_notes(since)})
            return
        if path == '/api/files':
            self._json({'ok': True, 'files': self.store.list_files()})
            return
        if path == '/api/settings':
            setting = self.store.get_setting('save_root')
            self._json({
                'ok': True,
                'device_name': self.store.device_name(),
                'pairing_code': self.store.pairing_code(),
                'save_root': setting,
                'save_root_info': storage.describe(setting, self.store.root),
            })
            return
        if path.startswith('/api/files/') and path.endswith('/download'):
            file_id = path[len('/api/files/'):-len('/download')]
            self._download(file_id)
            return

        self._error(404, '接口不存在')

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        query = parse_qs(urlparse(self.path).query)

        if not self._check_code():
            self._error(401, '配对码不正确')
            return

        if path == '/api/notes':
            data = self._read_json()
            if not (data.get('title') or data.get('content')):
                self._error(400, '笔记内容为空')
                return
            self._json({'ok': True, 'note': self.store.upsert_note(data)})
            return

        if path == '/api/files':
            filename = unquote((query.get('name') or ['unnamed'])[0])
            peer = unquote((query.get('peer') or [''])[0])
            try:
                length = int(self.headers.get('Content-Length') or 0)
            except ValueError:
                length = 0
            if length <= 0:
                self._error(411, '缺少内容长度')
                return
            try:
                record = self.store.save_stream(
                    _LimitedReader(self.rfile, length), filename, size=length, peer=peer
                )
            except Exception as exc:  # 磁盘满、权限不足等
                self._error(500, f'保存失败: {exc}')
                return
            self._json({'ok': True, 'file': record})
            return

        if path == '/api/reveal':
            self._reveal_data_dir()
            return

        if path == '/api/send':
            self._do_send()
            return

        if path == '/api/settings':
            data = self._read_json()
            if 'device_name' in data:
                self.store.set_device_name(str(data.get('device_name') or ''))
                self.discovery.device_name = self.store.device_name()
            if 'pairing_code' in data:
                code = str(data.get('pairing_code') or '').strip()[:12]
                self.store.set_setting('pairing_code', code)
            if 'save_root' in data:
                raw = str(data.get('save_root') or '').strip()
                if raw and raw != storage.PRIVATE_MARK:
                    raw = str(Path(raw).expanduser())
                    # 提前建一层，用户填了个不存在的路径也能立刻知道行不行
                    try:
                        Path(raw).mkdir(parents=True, exist_ok=True)
                    except OSError as exc:
                        self._error(400, f'这个位置不可写：{exc}')
                        return
                # 先确认目录建得出来再落库，避免存下一个用不了的位置
                try:
                    storage.ensure_layout(storage.resolve(raw, self.store.root))
                except OSError as exc:
                    self._error(400, f'这个位置不可用：{exc}')
                    return
                self.store.set_setting('save_root', raw)
            setting = self.store.get_setting('save_root')
            self._json({
                'ok': True,
                'device_name': self.store.device_name(),
                'pairing_code': self.store.pairing_code(),
                'save_root': setting,
                'save_root_info': storage.describe(setting, self.store.root),
            })
            return

        self._error(404, '接口不存在')

    def do_DELETE(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if not self._check_code():
            self._error(401, '配对码不正确')
            return
        if path.startswith('/api/notes/'):
            ok = self.store.delete_note(path[len('/api/notes/'):])
            self._json({'ok': ok})
            return
        if path.startswith('/api/files/'):
            ok = self.store.delete_file(path[len('/api/files/'):])
            self._json({'ok': ok})
            return
        self._error(404, '接口不存在')

    # ---------------- 具体动作 ----------------

    def _reveal_data_dir(self) -> None:
        """在文件管理器里打开数据目录。

        只允许本机调用：这是个能拉起系统程序的动作，不能让局域网里的设备触发。
        安卓没有「文件管理器定位到某路径」的通用能力，直接拒绝。
        """
        if self.client_address[0] not in ('127.0.0.1', '::1'):
            self._error(403, '只允许本机调用')
            return
        if platform_label() == 'Android':
            self._error(400, '移动端无法打开文件夹')
            return

        target = str(self.store.save_root())
        try:
            import subprocess
            import sys

            if sys.platform == 'win32':
                os.startfile(target)  # noqa: S606 - 这是既定动作，不是外部输入
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', target])
            else:
                subprocess.Popen(['xdg-open', target])
        except Exception as exc:
            self._error(500, f'打开文件夹失败: {exc}')
            return
        self._json({'ok': True, 'path': target})

    def _do_send(self) -> None:
        """把本地的文件或笔记推给对端。

        由服务端自己发，而不是让浏览器直连对端：大文件不占浏览器内存，
        也不受跨域限制影响。
        """
        data = self._read_json()
        target = str(data.get('target') or '')
        code = str(data.get('code') or '')
        me = self.store.device_name()

        try:
            file_id = str(data.get('file_id') or '')
            if file_id:
                record = self.store.get_file(file_id)
                path = self.store.file_path(file_id)
                if not record or not path:
                    self._error(404, '本地找不到这个文件')
                    return
                sender.send_file(target, path, record['name'], code=code, peer=me)
                self._json({'ok': True, 'sent': 'file', 'name': record['name']})
                return

            note_id = str(data.get('note_id') or '')
            if note_id:
                note = self.store.get_note(note_id)
                if not note:
                    self._error(404, '本地找不到这条笔记')
                    return
                payload = {k: note[k] for k in ('id', 'title', 'content', 'created_at', 'updated_at')}
                payload['peer'] = me

                # 先把笔记里的图片推过去，再发笔记本体。
                # 对端会给图片分配自己的 id，所以要按返回的新 id 重写引用，
                # 否则对端收到一条指向不存在文件的笔记。
                remote_images = []
                for file_id in note.get('images') or []:
                    path = self.store.file_path(file_id)
                    record = self.store.get_file(file_id)
                    if not path or not record:
                        continue
                    result = sender.send_file(target, path, record['name'], code=code, peer=me)
                    new_id = (result.get('file') or {}).get('id')
                    if new_id:
                        remote_images.append(new_id)
                payload['images'] = remote_images

                sender.send_note(target, payload, code=code)
                self._json({
                    'ok': True,
                    'sent': 'note',
                    'title': note['title'],
                    'images': len(remote_images),
                })
                return

            title = str(data.get('title') or '')
            content = str(data.get('content') or '')
            if not (title or content):
                self._error(400, '没有要发送的内容')
                return
            sender.send_note(target, {'title': title, 'content': content, 'peer': me}, code=code)
            self._json({'ok': True, 'sent': 'note'})
        except sender.SendError as exc:
            self._error(502, str(exc))

    def _download(self, file_id: str) -> None:
        path = self.store.file_path(file_id)
        record = self.store.get_file(file_id)
        if not path or not record:
            self._error(404, '文件不存在')
            return
        size = path.stat().st_size
        ctype = mimetypes.guess_type(record['name'])[0] or 'application/octet-stream'
        # 图片要能在页面里直接显示，不能按附件处理；其他类型仍走下载
        disposition = 'inline' if ctype.startswith('image/') else 'attachment'
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(size))
        self.send_header(
            'Content-Disposition',
            f"{disposition}; filename*=UTF-8''" + _quote_filename(record['name']),
        )
        self._cors()
        self.end_headers()
        try:
            with open(path, 'rb') as fh:
                while True:
                    chunk = fh.read(DOWNLOAD_CHUNK)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _serve_static(self, path: str) -> None:
        """把前端目录当静态站点伺服，不额外引入框架"""
        if not self.static_dir:
            self._error(404, '前端资源未配置')
            return

        rel = 'index.html' if path in ('', '/') else unquote(path).lstrip('/')
        target = (self.static_dir / rel).resolve()
        try:
            target.relative_to(self.static_dir.resolve())
        except ValueError:
            self._error(403, '路径越界')
            return
        if not target.is_file():
            self._error(404, '资源不存在')
            return

        data = target.read_bytes()
        ctype = mimetypes.guess_type(str(target))[0] or 'application/octet-stream'
        if ctype.startswith('text/') or ctype in ('application/javascript', 'application/json'):
            ctype += '; charset=utf-8'
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        # 开发期不做强缓存，避免改了页面看不到
        self.send_header('Cache-Control', 'no-cache')
        self._cors()
        self.end_headers()
        self.wfile.write(data)


def _quote_filename(name: str) -> str:
    from urllib.parse import quote
    return quote(name, safe='')


class TransferServer:
    """HTTP 服务的启停封装。"""

    def __init__(self, store: TransferStore, static_dir: Optional[Path] = None,
                 port: int = 8787, version: str = '1.0.0', trust_local: bool = True) -> None:
        self.store = store
        self.trust_local = trust_local
        self.static_dir = Path(static_dir) if static_dir else None
        self.port = port
        self.version = version
        self.discovery = Discovery(port, store.device_name(), store.device_id())
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.port}/'

    def start(self, logger: Any = None) -> Tuple[bool, str]:
        """启动服务。端口被占用时依次往后试几个，避免和别的程序打架。"""
        handler = type('BoundHandler', (_Handler,), {
            'store': self.store,
            'discovery': self.discovery,
            'static_dir': self.static_dir,
            'version': self.version,
            'trust_local': self.trust_local,
        })

        last_error = ''
        for candidate in range(self.port, self.port + 6):
            try:
                httpd = ThreadingHTTPServer(('0.0.0.0', candidate), handler)
                httpd.daemon_threads = True
                httpd.app_logger = logger
                self._httpd = httpd
                self.port = candidate
                self.discovery.http_port = candidate
                break
            except OSError as exc:
                last_error = str(exc)
                continue
        else:
            return False, f'端口 {self.port} 起不来: {last_error}'

        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name='http')
        self._thread.start()
        started = self.discovery.start()
        hint = '' if started else '（发现端口被占用，其他设备可能扫不到本机）'
        return True, f'服务已启动 {local_ip()}:{self.port}{hint}'

    def stop(self) -> None:
        self.discovery.stop()
        if self._httpd:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
