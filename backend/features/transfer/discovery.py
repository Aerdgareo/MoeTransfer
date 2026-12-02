"""同网段设备发现。

用 UDP 广播做，不需要任何中心服务：

    A 向 255.255.255.255:8788 发一包 probe
    在线的实例收到后单播回一包 here，带上自己的名字、平台和 HTTP 端口

这样双方的 IP 都不需要手输。广播包很小，一次探活 1.5 秒左右。
"""

from __future__ import annotations

import json
import platform
import socket
import threading
import time
from typing import Any, Dict, List, Optional

APP_TAG = 'moetransfer'
DISCOVERY_PORT = 8788

# 探活等待时长：局域网内响应通常在 50ms 内，1.5s 足够覆盖到慢速设备
PROBE_WINDOW = 1.5


def local_ip() -> str:
    """本机在局域网内的地址。

    用 UDP connect 触发路由选择，不会真的发包，比遍历网卡简单可靠。
    """
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(('8.8.8.8', 80))
            return sock.getsockname()[0]
        finally:
            sock.close()
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return '127.0.0.1'


def platform_label() -> str:
    system = platform.system()
    if system == 'Windows':
        return 'Windows'
    if system == 'Darwin':
        return 'macOS'
    if system == 'Linux':
        import os
        return 'Android' if 'ANDROID_ROOT' in os.environ else 'Linux'
    return system or 'unknown'


class Discovery:
    """负责应答别人的 probe，同时也能主动发起 probe。"""

    def __init__(self, http_port: int, device_name: str, device_id: str,
                 port: int = DISCOVERY_PORT) -> None:
        self.http_port = http_port
        self.device_name = device_name
        self.device_id = device_id
        self.port = port
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._lock = threading.Lock()

    # ---------------- 生命周期 ----------------

    def start(self) -> bool:
        """开始应答广播。端口被占用时返回 False，不影响主流程。"""
        if self._running:
            return True
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(('', self.port))
            sock.settimeout(1.0)
        except OSError:
            return False

        self._sock = sock
        self._running = True
        self._thread = threading.Thread(target=self._serve, daemon=True, name='discovery')
        self._thread.start()
        return True

    def stop(self) -> None:
        self._running = False
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def _serve(self) -> None:
        while self._running and self._sock:
            try:
                data, addr = self._sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                message = json.loads(data.decode('utf-8'))
            except Exception:
                continue
            if message.get('app') != APP_TAG or message.get('type') != 'probe':
                continue
            reply = {
                'app': APP_TAG,
                'type': 'here',
                'id': self.device_id,
                'name': self.device_name,
                'platform': platform_label(),
                'port': self.http_port,
            }
            try:
                self._sock.sendto(json.dumps(reply).encode('utf-8'), addr)
            except OSError:
                continue

    # ---------------- 主动探活 ----------------

    def probe(self, window: float = PROBE_WINDOW) -> List[Dict[str, Any]]:
        """广播一轮，返回在这段时间内应答的设备（不含自己）。"""
        found: Dict[str, Dict[str, Any]] = {}
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.settimeout(0.25)
            probe = json.dumps({'app': APP_TAG, 'type': 'probe', 'id': self.device_id})
            payload = probe.encode('utf-8')
            for target in self._broadcast_targets():
                try:
                    sock.sendto(payload, (target, self.port))
                except OSError:
                    continue

            deadline = time.monotonic() + window
            while time.monotonic() < deadline:
                try:
                    data, addr = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    message = json.loads(data.decode('utf-8'))
                except Exception:
                    continue
                if message.get('app') != APP_TAG or message.get('type') != 'here':
                    continue
                device_id = str(message.get('id') or addr[0])
                if device_id == self.device_id:
                    continue
                found[device_id] = {
                    'id': device_id,
                    'name': message.get('name') or addr[0],
                    'platform': message.get('platform') or 'unknown',
                    'host': addr[0],
                    'port': int(message.get('port') or 0),
                }
        finally:
            sock.close()
        return sorted(found.values(), key=lambda d: d['name'])

    @staticmethod
    def _broadcast_targets() -> List[str]:
        """既要发受限广播也要发定向广播。

        部分路由器会拦截 255.255.255.255，但放行子网定向广播（如 192.168.1.255），
        两个都发能覆盖绝大多数家用网络。
        """
        targets = ['255.255.255.255']
        ip = local_ip()
        if ip and ip != '127.0.0.1':
            parts = ip.split('.')
            if len(parts) == 4:
                targets.append('.'.join(parts[:3] + ['255']))
        return targets
