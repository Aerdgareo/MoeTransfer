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
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

from backend.config import (APP_NAME, APP_VERSION, AUTHOR_NAME, AUTHOR_URL,
                            DEFAULT_HTTP_PORT, PROJECT_URL)
from backend.features.transfer import sender, storage
from backend.features.transfer.discovery import Discovery, local_ip, platform_label
from backend.features.transfer.notifications import NotificationCenter
from backend.features.transfer.store import TransferStore

API_PREFIX = '/api/'
DOWNLOAD_CHUNK = 256 * 1024


def _friendly_save_error(exc: Exception) -> str:
    """把落盘失败翻译成用户能看懂、知道怎么修的话。"""
    import errno

    code = getattr(exc, 'errno', None)
    if isinstance(exc, PermissionError) or code in (errno.EACCES, errno.EPERM, errno.EROFS):
        if platform_label() == 'Android':
            return ('没有写入权限：请在系统设置里给 MoeTransfer 打开「所有文件访问权限」，'
                    '或在设置里换一个储存目录')
        return f'没有写入权限，请换一个储存目录：{exc}'
    if code == errno.ENOSPC:
        return '磁盘空间不足，保存失败'
    return f'保存失败：{exc}'


def _downloads_dir() -> Path:
    """系统「下载」目录：安卓是共享存储根下的 Download，桌面取 ~/Downloads。"""
    if platform_label() == 'Android':
        return Path('/storage/emulated/0/Download')
    return Path.home() / 'Downloads'


def _unique_path(directory: Path, filename: str) -> Path:
    """重名自动加序号：名字 (1).ext"""
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem, dot, suffix = filename.rpartition('.')
    if not dot:
        stem, suffix = filename, ''
    index = 1
    while True:
        name = f'{stem} ({index})' + ('.' + suffix if suffix else '')
        candidate = directory / name
        if not candidate.exists():
            return candidate
        index += 1


def _browse_roots(store: TransferStore) -> List[Path]:
    """目录浏览允许到达的根。

    界面上的「选择储存目录」要能一路点到用户想放文件的地方，所以圈定几个
    合理起点：当前/默认/隐私收件目录、用户主目录（安卓是共享存储根），
    Windows 再补上其它盘符。

    注意这里只约束「能浏览到哪里」；真正读取文件内容的 /api/browse-file
    另有一道更严的校验，必须落在储存目录内部。
    """
    label = platform_label()
    desc = storage.describe(store.get_setting('save_root'), store.root)
    candidates = [desc['path'], desc['default'], desc['private']]
    if label == 'Android':
        candidates += ['/storage/emulated/0', '/sdcard', str(store.root)]
    else:
        candidates.append(str(Path.home()))
        if os.name == 'nt':
            for letter in 'CDEFGHIJKLMNOPQRSTUVWXYZ':
                candidates.append(letter + ':/')
    roots: List[Path] = []
    for raw in candidates:
        try:
            path = Path(raw).expanduser().resolve()
            if path.is_dir() and path not in roots:
                roots.append(path)
        except OSError:
            continue
    return roots


def _within_roots(path: Path, roots: List[Path]) -> bool:
    for root in roots:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _root_entries(store: TransferStore, roots: List[Path]) -> List[Dict[str, str]]:
    """给界面用的起始位置列表，带中文名，避免一眼全是长路径。"""
    desc = storage.describe(store.get_setting('save_root'), store.root)
    labels: Dict[str, str] = {}
    for key, name in (('path', '当前储存目录'), ('default', '默认位置'),
                      ('private', '本机私有目录')):
        try:
            labels[str(Path(desc[key]).resolve())] = name
        except OSError:
            continue
    try:
        labels[str(Path.home().resolve())] = '用户主目录'
    except OSError:
        pass

    entries: List[Dict[str, str]] = []
    seen = set()
    for root in roots:
        key = str(root)
        if key in seen:
            continue
        seen.add(key)
        name = labels.get(key)
        if not name:
            if platform_label() == 'Android' and key.startswith('/storage/emulated'):
                name = '手机存储'
            elif len(key) == 3 and key[1] == ':' and key[2] in '\\/':
                name = key[0].upper() + ' 盘'
            else:
                name = key
        entries.append({'name': name, 'path': key})
    return entries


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
    notifications: NotificationCenter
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
                'app_name': APP_NAME,
                'homepage': PROJECT_URL,
                'author': AUTHOR_NAME,
                'author_url': AUTHOR_URL,
                'name': self.store.device_name(),
                'device_id': self.store.device_id(),
                'platform': platform_label(),
                'host': local_ip(),
                'port': getattr(self.server, 'server_address', ('', 0))[1],
                'requires_code': bool(self.store.pairing_code()),
                'data_dir': str(self.store.root),
                'save_root': storage.describe(self.store.get_setting('save_root'), self.store.root),
                'can_reveal': True,
                'can_pick_file': platform_label() == 'Android',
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
        if path == '/api/notifications':
            # 页面内提示条轮询用，只允许本机
            if self.client_address[0] not in ('127.0.0.1', '::1'):
                self._error(403, '只允许本机调用')
                return
            raw_since = (query.get('since') or [None])[0]
            after: Optional[int] = None
            if raw_since is not None:
                try:
                    after = int(raw_since)
                except (TypeError, ValueError):
                    after = None
            events, latest = self.notifications.since(after)
            self._json({'ok': True, 'events': events, 'latest': latest,
                        'system': self.notifications.last_system_result})
            return
        if path == '/api/update':
            self._check_update()
            return
        if path == '/api/notes':
            since = (query.get('since') or [None])[0]
            self._json({'ok': True, 'notes': self.store.list_notes(since)})
            return
        if path == '/api/notes/export':
            self._export_notes(save_to_downloads=bool(query.get('save')))
            return
        if path == '/api/files':
            direction = (query.get('direction') or [None])[0]
            self._json({'ok': True, 'files': self.store.list_files(direction=direction)})
            return
        if path == '/api/browse':
            self._browse()
            return
        if path == '/api/browse-file':
            self._browse_file()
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
            note = self.store.upsert_note(data)
            # 带 peer 的是别的设备推过来的；本机保存不带 peer
            if data.get('peer'):
                title = (note.get('title') or '').strip()
                body = title or next(
                    (line.strip() for line in (note.get('content') or '').splitlines()
                     if line.strip()), '')[:60] or '新笔记'
                self.notifications.publish(
                    'note', '收到笔记', body,
                    note_id=note.get('id', ''), peer=str(data.get('peer') or ''),
                )
            self._json({'ok': True, 'note': note})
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
                # 前端本地上传/选择带 direction=out；对端推过来的不带，默认 in
                direction = (query.get('direction') or ['in'])[0]
                if direction not in ('in', 'out'):
                    direction = 'in'
                # role=note：笔记引用的图片，收下来后只挂在笔记上，不进文件列表
                role = (query.get('role') or [''])[0]
                record = self.store.save_stream(
                    _LimitedReader(self.rfile, length), filename, size=length,
                    direction=direction, peer=peer, role=role,
                )
            except Exception as exc:  # 磁盘满、权限不足等
                self._error(500, _friendly_save_error(exc))
                return
            # 只提示真正「收到」的文件；笔记图片（role=note）随笔记提醒，不单独弹
            if direction == 'in' and role != 'note':
                suffix = f'（来自 {peer}）' if peer else ''
                self.notifications.publish(
                    'file', '收到文件', f'{record["name"]}{suffix}',
                    file_id=record.get('id', ''), peer=peer,
                )
            self._json({'ok': True, 'file': record})
            return

        if path == '/api/pick-file':
            self._pick_file()
            return

        if path.startswith('/api/files/') and path.endswith('/save'):
            file_id = path[len('/api/files/'):-len('/save')]
            self._save_file_copy(file_id)
            return

        if path == '/api/open-file':
            self._open_file()
            return

        if path == '/api/browse/mkdir':
            self._mkdir()
            return

        if path == '/api/open-url':
            self._open_url()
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

    def _open_url(self) -> None:
        """用系统浏览器打开链接。

        只放行 GitHub 的页面：这个接口能从本机拉起浏览器，白名单外的一律拒绝，
        免得被当成任意 URL 的执行入口。
        """
        if self.client_address[0] not in ('127.0.0.1', '::1'):
            self._error(403, '只允许本机调用')
            return

        data = self._read_json()
        url = str(data.get('url') or '').strip()
        parsed = urlparse(url)
        if parsed.scheme != 'https' or parsed.hostname not in ('github.com', 'www.github.com'):
            self._error(400, '只允许打开 GitHub 页面')
            return

        try:
            import webbrowser

            webbrowser.open(url)
        except Exception as exc:
            self._error(500, f'打开链接失败: {exc}')
            return
        self._json({'ok': True})

    def _check_update(self) -> None:
        """查一下 GitHub 上有没有新版本。

        网络不通、被墙、触发限流都算正常情况，不该让界面报错，所以统一返回
        一个带 message 的结果，由前端平铺展示。
        """
        current = APP_VERSION
        payload = {
            'ok': True,
            'current': current,
            'latest': '',
            'has_update': False,
            'url': PROJECT_URL + '/releases',
            'published_at': '',
            'notes': '',
            'message': '',
        }

        try:
            import json as _json
            import urllib.request

            # https://github.com/o/r → https://api.github.com/repos/o/r
            api = PROJECT_URL.replace('https://github.com/',
                                      'https://api.github.com/repos/') + '/releases/latest'
            request = urllib.request.Request(api, headers={
                'Accept': 'application/vnd.github+json',
                'User-Agent': f'{APP_NAME}/{current}',
            })
            with urllib.request.urlopen(request, timeout=8,
                                        context=_update_ssl_context()) as response:
                release = _json.loads(response.read().decode('utf-8'))
        except Exception as exc:
            payload['message'] = _friendly_net_error(exc)
            self._json(payload)
            return

        payload.update(_parse_release(release, current, payload['url']))
        self._json(payload)

    def _pick_file(self) -> None:
        """安卓端拉起系统文件选择器，选完直接入库。

        WebView 自己不实现 file chooser，所以前端的 <input type=file> 在安卓上
        点了没反应；这里改用 SAF 拿到 content:// 对应的真实文件。
        """
        if platform_label() != 'Android':
            self._error(400, '只有安卓端支持系统文件选择器')
            return

        data = self._read_json()
        kind = str(data.get('kind') or '').strip().lower()
        role = 'note' if str(data.get('role') or '') == 'note' else ''
        mime = 'image/*' if kind == 'image' else '*/*'
        try:
            from backend.platforms.impl.mobile.android_file_picker import (
                PickerCancelled,
                pick_files,
            )
            picked = pick_files(mime=mime)
        except PickerCancelled:
            self._json({'ok': True, 'files': [], 'cancelled': True})
            return
        except Exception as exc:
            self._error(400, str(exc) or str(exc.__class__.__name__))
            return

        records = []
        for item in picked:
            try:
                with open(item['path'], 'rb') as handle:
                    record = self.store.save_stream(
                        handle, item['name'], size=item.get('size', 0),
                        direction='out', peer='', role=role,
                    )
                records.append(record)
            except Exception as exc:
                self._error(500, _friendly_save_error(exc))
                return
            finally:
                try:
                    os.unlink(item['path'])
                except OSError:
                    pass

        self._json({'ok': True, 'files': records})

    def _reveal_data_dir(self) -> None:
        """打开储存目录：桌面用系统文件管理器，安卓尝试唤起外部文件管理器。

        只允许本机调用：这是个能拉起系统程序的动作，不能让局域网里的设备触发。
        安卓无法保证一定有能定位到某目录的文件管理器，尝试失败时返回
        opened=False，由界面退回应用内浏览页。
        """
        if self.client_address[0] not in ('127.0.0.1', '::1'):
            self._error(403, '只允许本机调用')
            return

        data = self._read_json()
        requested = str(data.get('path') or '').strip()
        root = self.store.save_root().resolve()
        target = str(root)
        file_id = str(data.get('file_id') or '').strip()
        if file_id:
            # 打开某个文件所在的目录
            path = self.store.file_path(file_id)
            if not path or not path.exists():
                self._error(404, '本地找不到这个文件')
                return
            try:
                folder = path.resolve().parent
                folder.relative_to(root)
            except (OSError, ValueError):
                # 历史文件落在应用私有目录，外部文件管理器进不去，交给应用内浏览
                try:
                    folder.relative_to(self.store.root.resolve())
                except (OSError, ValueError):
                    self._error(400, '这个文件不在应用管理的目录里')
                    return
                self._json({'ok': True, 'path': str(folder), 'opened': False,
                            'message': '这个文件在应用私有目录里，已切换到应用内浏览'})
                return
            target = str(folder)
            requested = ''
        if requested:
            try:
                candidate = Path(requested).expanduser().resolve()
                candidate.relative_to(root)
                if not candidate.is_dir():
                    raise ValueError('not a directory')
                target = str(candidate)
            except (OSError, ValueError):
                self._error(400, '只能打开当前储存目录里的位置')
                return

        if platform_label() == 'Android':
            # 交给 Android 自带的「打开方式」：隐式 ACTION_VIEW 由系统解析应用并弹出
            # 原生选择器，不再由应用自己枚举包名（Android 11+ 包可见性会让列表变空）
            from backend.platforms.impl.mobile import android_openers
            ok, message = android_openers.open_with_system(target)
            self._json({'ok': True, 'path': target, 'opened': ok,
                        'message': message})
            return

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
        self._json({'ok': True, 'path': target, 'opened': True})

    def _browse_target(self, raw: str):
        """把请求里的路径收敛到允许范围；返回 (目标, 根列表)，非法时返回 (False, 根列表)。"""
        roots = _browse_roots(self.store)
        if not raw:
            return None, roots
        try:
            target = Path(raw).expanduser().resolve()
        except (OSError, ValueError):
            self._error(400, '路径格式不对')
            return False, roots
        if not _within_roots(target, roots):
            self._error(400, '这个位置不在允许浏览的范围内')
            return False, roots
        return target, roots

    def _browse(self) -> None:
        """给「选择储存目录」页面列目录，也用于安卓上查看当前储存目录。

        只列名字和大小，不返回任何文件内容；只允许本机调用。
        """
        if self.client_address[0] not in ('127.0.0.1', '::1'):
            self._error(403, '只允许本机调用')
            return
        query = parse_qs(urlparse(self.path).query)
        raw = unquote((query.get('path') or [''])[0]).strip()
        target, roots = self._browse_target(raw)
        if target is False:
            return
        entries = _root_entries(self.store, roots)
        if target is None:
            self._json({'ok': True, 'path': '', 'parent': '', 'dirs': [],
                        'files': [], 'roots': entries})
            return
        if not target.is_dir():
            self._error(400, '这不是一个目录')
            return
        # 类别目录按 storage 定义的顺序排在前面，其余目录随后按名字排
        category_order = {name: index for index, name in enumerate(storage.all_categories())}
        try:
            children = sorted(
                target.iterdir(),
                key=lambda p: (not p.is_dir(),
                               category_order.get(p.name, len(category_order)),
                               p.name.lower()),
            )
        except OSError as exc:
            self._error(400, f'读不了这个目录：{exc}')
            return
        dirs: List[Dict[str, Any]] = []
        files: List[Dict[str, Any]] = []
        for child in children[:1000]:
            # 符号链接可能指到允许范围外，直接跳过
            if child.is_symlink():
                continue
            try:
                if child.is_dir():
                    dirs.append({'name': child.name, 'path': str(child)})
                elif child.is_file():
                    files.append({'name': child.name, 'size': child.stat().st_size,
                                  'path': str(child)})
            except OSError:
                continue
        parent = str(target.parent) if target.parent != target else ''
        self._json({'ok': True, 'path': str(target), 'parent': parent,
                    'dirs': dirs, 'files': files, 'roots': entries})

    def _browse_file(self) -> None:
        """目录浏览页里点文件时使用。

        浏览可以走到盘符根（不然选不到主目录以外的位置），但**读取内容**只
        允许在储存目录内部，否则这个接口就成了任意文件读取器。
        """
        if self.client_address[0] not in ('127.0.0.1', '::1'):
            self._error(403, '只允许本机调用')
            return
        query = parse_qs(urlparse(self.path).query)
        raw = unquote((query.get('path') or [''])[0]).strip()
        if not raw:
            self._error(400, '缺少文件路径')
            return
        try:
            target = Path(raw).expanduser().resolve()
            target.relative_to(self.store.save_root().resolve())
        except (OSError, ValueError):
            self._error(403, '只能查看储存目录里的文件')
            return
        if not target.is_file():
            self._error(404, '文件不存在')
            return
        self._send_path(target, target.name)

    def _mkdir(self) -> None:
        """目录选择页里「新建文件夹」。

        只允许本机调用；父目录必须落在允许浏览的范围内，名字里不允许出现
        路径分隔符等非法字符，避免被拿来在其他位置创建目录。
        """
        if self.client_address[0] not in ('127.0.0.1', '::1'):
            self._error(403, '只允许本机调用')
            return
        data = self._read_json()
        parent_raw = str(data.get('parent') or '').strip()
        name = str(data.get('name') or '').strip()
        if not name:
            self._error(400, '请输入文件夹名称')
            return
        if (len(name) > 80 or any(ch in name for ch in '<>:"/\\|?*\x00\x1f')
                or name in ('.', '..') or name.strip() != name):
            self._error(400, '文件夹名称不合法（不能包含 / \\ : * ? " < > |）')
            return
        target, _roots = self._browse_target(parent_raw)
        if target is False:
            return
        if target is None or not target.is_dir():
            self._error(400, '先进入一个目录，再新建文件夹')
            return
        new_dir = target / name
        try:
            new_dir.mkdir(exist_ok=False)
        except FileExistsError:
            self._error(400, '同名文件夹已存在')
            return
        except OSError as exc:
            self._error(400, f'新建文件夹失败：{exc}')
            return
        self._json({'ok': True, 'path': str(new_dir)})

    def _build_notes_zip(self) -> tuple:
        """生成笔记导出 zip 临时文件；返回 (路径, 时间戳)。"""
        import tempfile
        import time
        import zipfile

        notes = self.store.list_notes()
        stamp = time.strftime('%Y%m%d-%H%M')
        tmp = tempfile.NamedTemporaryFile(prefix='moetransfer_notes_', suffix='.zip',
                                          delete=False)
        tmp_path = tmp.name
        tmp.close()

        def _safe_filename(text: str, fallback: str) -> str:
            cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', text or '').strip('. ')
            return (cleaned or fallback)[:48]

        try:
            with zipfile.ZipFile(tmp_path, 'w', zipfile.ZIP_DEFLATED) as zf:
                if not notes:
                    zf.writestr('说明.txt', '还没有笔记，所以这里是空的。\n')
                used: set = set()
                for index, note in enumerate(notes, 1):
                    content = note.get('content') or ''
                    title = (note.get('title') or '').strip()
                    first_line = next((line.strip() for line in content.splitlines()
                                       if line.strip()), '')
                    display = title or first_line[:30] or '无标题'
                    stem = f'{index:03d}-{_safe_filename(display, "无标题")}'
                    name = stem + '.txt'
                    suffix = 2
                    while name in used:
                        name = f'{stem}-{suffix}.txt'
                        suffix += 1
                    used.add(name)

                    images = note.get('images') or []
                    lines = [f'标题：{display}']
                    when = note.get('updated_at') or note.get('created_at') or ''
                    if when:
                        lines.append(f'时间：{when}')
                    if note.get('peer'):
                        lines.append(f'来源：{note["peer"]}')
                    lines.append('')
                    lines.append(content)
                    if images:
                        lines.append('')
                        lines.append('图片：')
                        for fid in images:
                            record = self.store.get_file(fid)
                            if record:
                                lines.append(f'  images/{record["name"]}')
                    zf.writestr(name, '\n'.join(lines) + '\n')

                    for fid in images:
                        record = self.store.get_file(fid)
                        path = self.store.file_path(fid) if record else None
                        if not record or not path or not path.is_file():
                            continue
                        arc = 'images/' + _safe_filename(record['name'], 'image')
                        suffix = 2
                        while arc in used:
                            arc = f'images/{suffix}-{_safe_filename(record["name"], "image")}'
                            suffix += 1
                        used.add(arc)
                        zf.write(path, arc)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise
        return tmp_path, stamp

    def _export_notes(self, save_to_downloads: bool = False) -> None:
        """把全部笔记导出成一个 zip：每条笔记一个 txt，引用的图片放进 images/。

        save_to_downloads=True 时不回传字节流，而是把 zip 存到系统「下载」目录并
        返回 JSON——安卓 WebView 不处理 <a download>，点了会毫无反应。
        """
        tmp_path = ''
        try:
            tmp_path, stamp = self._build_notes_zip()
            filename = f'MoeTransfer-notes-{stamp}.zip'
            if save_to_downloads:
                target_dir = _downloads_dir() / 'MoeTransfer'
                try:
                    target_dir.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    self._error(500, _friendly_save_error(exc))
                    return
                target = _unique_path(target_dir, filename)
                import shutil
                try:
                    shutil.copyfile(tmp_path, target)
                except OSError as exc:
                    self._error(500, _friendly_save_error(exc))
                    return
                self._json({'ok': True, 'path': str(target)})
                return

            size = os.path.getsize(tmp_path)
            self.send_response(200)
            self.send_header('Content-Type', 'application/zip')
            self.send_header('Content-Length', str(size))
            self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
            self._cors()
            self.end_headers()
            with open(tmp_path, 'rb') as handle:
                while True:
                    chunk = handle.read(DOWNLOAD_CHUNK)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except Exception as exc:
            self._error(500, f'导出失败：{exc}')
        finally:
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def _save_file_copy(self, file_id: str) -> None:
        """把某个文件另存一份到系统「下载」目录（安卓 WebView 不能自己下载）。"""
        path = self.store.file_path(file_id)
        record = self.store.get_file(file_id)
        if not path or not record or not path.is_file():
            self._error(404, '本地找不到这个文件')
            return
        target_dir = _downloads_dir() / 'MoeTransfer'
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            target = _unique_path(target_dir, record['name'])
            import shutil
            shutil.copyfile(path, target)
        except OSError as exc:
            self._error(500, _friendly_save_error(exc))
            return
        self._json({'ok': True, 'path': str(target), 'name': target.name})

    def _open_file(self) -> None:
        """用系统默认应用打开文件（只允许本机调用，且文件必须在储存目录内）。"""
        if self.client_address[0] not in ('127.0.0.1', '::1'):
            self._error(403, '只允许本机调用')
            return
        data = self._read_json()
        file_id = str(data.get('file_id') or '').strip()
        path = self.store.file_path(file_id) if file_id else None
        record = self.store.get_file(file_id) if file_id else None
        if not path or not record or not path.is_file():
            self._error(404, '本地找不到这个文件')
            return
        # 只允许打开本应用管理的数据：当前储存目录，或历史版本落在应用私有目录里的文件
        resolved = path.resolve()
        allowed = False
        for base in (self.store.save_root(), self.store.root):
            try:
                resolved.relative_to(base.resolve())
                allowed = True
                break
            except (OSError, ValueError):
                continue
        if not allowed:
            self._error(403, '只能打开应用管理的文件')
            return

        mime = mimetypes.guess_type(record['name'])[0] or 'application/octet-stream'
        if platform_label() == 'Android':
            # 系统自带的打开方式（隐式 ACTION_VIEW），Android 13 也能正常弹出应用列表
            from backend.platforms.impl.mobile import android_openers
            ok, message = android_openers.open_with_system(str(path), mime)
            if not ok:
                self._error(400, message or '打开失败')
                return
            self._json({'ok': True, 'path': str(path)})
            return

        try:
            import subprocess
            import sys

            if sys.platform == 'win32':
                os.startfile(str(path))  # noqa: S606
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', str(path)])
            else:
                subprocess.Popen(['xdg-open', str(path)])
        except Exception as exc:
            self._error(500, f'打开文件失败：{exc}')
            return
        self._json({'ok': True, 'path': str(path)})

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
                    result = sender.send_file(target, path, record['name'], code=code,
                                              peer=me, role='note')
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
        self._send_path(path, record['name'])

    def _send_path(self, path: Path, name: str) -> None:
        """按路径回一个文件，图片内联、其他类型按附件下载。"""
        size = path.stat().st_size
        ctype = mimetypes.guess_type(name)[0] or 'application/octet-stream'
        # 图片要能在页面里直接显示，不能按附件处理；其他类型仍走下载
        disposition = 'inline' if ctype.startswith('image/') else 'attachment'
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(size))
        self.send_header(
            'Content-Disposition',
            f"{disposition}; filename*=UTF-8''" + _quote_filename(name),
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


def _parse_release(release: dict, current: str, fallback_url: str) -> dict:
    """把 GitHub 的 release 响应翻译成界面要的结论。

    抽成纯函数是为了能拿伪造的响应测——本机网络到不了 GitHub，
    但这段判断逻辑必须验证。
    """
    tag = str(release.get('tag_name') or '').lstrip('vV')
    result = {
        'latest': tag,
        'url': str(release.get('html_url') or fallback_url),
        'published_at': str(release.get('published_at') or '')[:10],
        'notes': str(release.get('body') or '')[:600],
        'has_update': False,
        'message': '',
    }
    if not tag:
        result['message'] = '没能识别对方的版本号'
    elif _version_parts(tag) > _version_parts(current):
        result['has_update'] = True
        result['message'] = f'有新版本 {tag}'
    else:
        result['message'] = '已经是最新版本'
    return result


def _version_parts(value: str) -> tuple:
    """把 1.2.3 / v1.2.3-rc1 这类字符串取成可比较的元组"""
    numbers = re.findall(r'\d+', value or '')
    return tuple(int(n) for n in numbers[:3]) or (0,)


def _update_ssl_context() -> Any:
    """给检查更新用的 TLS 上下文。

    Android 上 Python 找不到系统 CA 证书，直接 urlopen 会报
    CERTIFICATE_VERIFY_FAILED；p4a 打包时已带 certifi，优先用它。
    """
    import ssl
    try:
        import certifi  # type: ignore
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    try:
        return ssl.create_default_context(capath='/system/etc/security/cacerts')
    except Exception:
        return ssl.create_default_context()


def _friendly_net_error(exc: Exception) -> str:
    """把网络异常翻译成人能看懂的一句话"""
    text = str(exc) or exc.__class__.__name__
    lowered = text.lower()
    if 'certificate' in lowered or 'ssl' in lowered or 'cert_verify' in lowered:
        return '证书校验失败，无法确认 GitHub 站点，请稍后重试'
    if 'timed out' in lowered or 'timeout' in lowered:
        return '连接 GitHub 超时，稍后再试'
    if 'getaddrinfo' in lowered or 'name or service' in lowered or 'temporary failure' in lowered:
        return '解析不了 GitHub 域名，检查网络或代理'
    if '403' in text:
        return '请求太频繁，被 GitHub 限流了，过一会儿再试'
    if '404' in text:
        return '还没发布过版本'
    return f'查询失败：{text[:80]}'


def _quote_filename(name: str) -> str:
    from urllib.parse import quote
    return quote(name, safe='')


class TransferServer:
    """HTTP 服务的启停封装。"""

    def __init__(self, store: TransferStore, static_dir: Optional[Path] = None,
                 port: int = DEFAULT_HTTP_PORT, version: str = '1.0.0',
                 trust_local: bool = True) -> None:
        self.store = store
        self.trust_local = trust_local
        self.static_dir = Path(static_dir) if static_dir else None
        self.port = port
        self.version = version
        self.discovery = Discovery(port, store.device_name(), store.device_id())
        self.notifications = NotificationCenter()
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
            'notifications': self.notifications,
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
