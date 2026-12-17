"""把本机的东西送给对端。

文件不走浏览器：页面只发一个「把这个文件发给那台设备」的指令，本进程自己
把数据流过去。这样再大的文件也不会整个读进内存，手机上也不会因为内存不足
被杀进程。笔记很小，也走同一条路，省一套代码。
"""

from __future__ import annotations

import errno
import http.client
import json
import socket
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote, urlparse

from backend.config import DEFAULT_HTTP_PORT

SEND_CHUNK = 256 * 1024


class SendError(Exception):
    """发送失败，消息可以直接展示给用户"""


def _errno_of(exc: BaseException) -> int:
    """取底层 errno：OSError 的 errno / winerror，或包装在其 __cause__ 里的。"""
    for item in (exc, getattr(exc, '__cause__', None)):
        if item is None:
            continue
        code = getattr(item, 'errno', None) or getattr(item, 'winerror', None)
        if code:
            return int(code)
    return 0


def _friendly_net_error(exc: BaseException, host: str, port: int) -> str:
    """把底层 socket 错误翻成用户能照着排查的提示。

    最常见的三种：No route to host（不在同一网络 / 对方离线）、
    Connection refused（对方程序没开或端口不对）、超时（防火墙或 AP 隔离）。
    """
    if isinstance(exc, socket.gaierror):
        return f'找不到主机 {host}，请检查地址是否写错'
    code = _errno_of(exc)
    # Windows 的 winerror 10065 / 10051 分别对应 Linux 的 EHOSTUNREACH / ENETUNREACH
    if code in (113, 10065, 10064, errno.EHOSTUNREACH):
        return (f'连不上 {host}:{port}（No route to host）：对方设备不在线、换了 IP，'
                '或两台设备不在同一个网络（比如一台连 WiFi、另一台用移动数据或连了别的 WiFi）。'
                '请确认两台连着同一个 WiFi/热点，然后重新扫描附近设备再发。')
    if code in (101, 10051, errno.ENETUNREACH):
        return (f'连不上 {host}:{port}：本机当前网络没有到对方的路由。'
                '检查本机 WiFi 是否断开，或两台设备是否在同一网段。')
    if code in (111, 10061, errno.ECONNREFUSED):
        return (f'连不上 {host}:{port}：对方拒绝连接。对方上的 MoeTransfer 可能没有打开，'
                f'或端口不是 {port}（被占用时程序会自动换端口，以对方界面顶部显示的地址为准）。')
    if code in (110, 10060, 11001, errno.ETIMEDOUT):
        return (f'连接 {host}:{port} 超时：对方可能被防火墙拦住，或路由器开启了「AP 隔离 / 访客网络」'
                '导致设备之间不能直连。先确认对方应用在前台，并放行防火墙后再试。')
    return f'连不上 {host}:{port}（{exc}）'


def parse_target(target: str) -> Tuple[str, int]:
    """接受 http://ip:port、ip:port 或纯 ip 三种写法"""
    raw = (target or '').strip().rstrip('/')
    if not raw:
        raise SendError('没有指定目标设备')
    if '://' not in raw:
        raw = 'http://' + raw
    parsed = urlparse(raw)
    host = parsed.hostname
    if not host:
        raise SendError(f'目标地址无法解析: {target}')
    port = parsed.port or DEFAULT_HTTP_PORT
    return host, port


def _request(host: str, port: int, method: str, path: str,
             body: Optional[bytes] = None, headers: Optional[Dict[str, str]] = None,
             timeout: float = 30.0) -> Dict[str, Any]:
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
    except OSError as exc:
        raise SendError(_friendly_net_error(exc, host, port)) from exc
    finally:
        conn.close()

    try:
        payload = json.loads(raw.decode('utf-8')) if raw else {}
    except Exception:
        payload = {}
    if status == 401:
        raise SendError('对方设置了配对码，请在设置里填上')
    if status >= 400:
        raise SendError(payload.get('error') or f'对方返回 {status}')
    return payload if isinstance(payload, dict) else {}


def send_note(target: str, note: Dict[str, Any], code: str = '') -> Dict[str, Any]:
    host, port = parse_target(target)
    body = json.dumps(note, ensure_ascii=False).encode('utf-8')
    headers = {'Content-Type': 'application/json'}
    if code:
        headers['X-Pairing-Code'] = code
    return _request(host, port, 'POST', '/api/notes', body=body, headers=headers)


def send_file(target: str, path: Path, name: str, code: str = '',
              peer: str = '', timeout: float = 600.0, role: str = '') -> Dict[str, Any]:
    """把本地文件流式推给对端。

    Content-Length 必须给准，对端按定长读取请求体；这里用 stat 的大小。
    """
    host, port = parse_target(target)
    path = Path(path)
    if not path.exists():
        raise SendError('文件已不在本地')

    size = path.stat().st_size
    query = f'?name={quote(name)}&peer={quote(peer)}'
    if role == 'note':
        query += '&role=note'
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest('POST', '/api/files' + query)
        conn.putheader('Content-Type', 'application/octet-stream')
        conn.putheader('Content-Length', str(size))
        if code:
            conn.putheader('X-Pairing-Code', code)
        conn.endheaders()
        with open(path, 'rb') as fh:
            while True:
                chunk = fh.read(SEND_CHUNK)
                if not chunk:
                    break
                conn.send(chunk)
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
    except OSError as exc:
        raise SendError('传输中断：' + _friendly_net_error(exc, host, port)) from exc
    finally:
        conn.close()

    try:
        payload = json.loads(raw.decode('utf-8')) if raw else {}
    except Exception:
        payload = {}
    if status == 401:
        raise SendError('对方设置了配对码，请在设置里填上')
    if status >= 400:
        raise SendError(payload.get('error') or f'对方返回 {status}')
    return payload if isinstance(payload, dict) else {}
