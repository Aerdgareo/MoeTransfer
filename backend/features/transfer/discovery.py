"""同网段设备发现。

用 UDP 广播做，不需要任何中心服务：

    A 向广播地址:8788 发一包 probe
    在线的实例收到后单播回一包 here，带上自己的名字、平台和 HTTP 端口
    同时每个实例每 3 秒向广播地址发一包 announce（内容同 here）

announce 这条旁路很重要：安卓在息屏/后台时，系统常把发往应用临时端口的
单播 UDP 丢掉，导致「广播发出去了但收不到应答」。让对端主动把 here 广播出来，
本端只收广播就能补齐设备列表，不再依赖一次完整的往返。旧版本忽略 announce
字段，协议向后兼容。

广播地址按真实网卡掩码算，而不是假定 /24：校园网/企业 WiFi 常见 /16、/17，
硬编码 x.x.x.255 会发到一个普通主机地址上，等于没发。
"""

from __future__ import annotations

import json
import os
import platform
import socket
import struct
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    import fcntl  # 仅 Linux/Android 有，Windows 打包时不能硬 import
except ImportError:  # pragma: no cover - 桌面端走这个分支
    fcntl = None  # type: ignore[assignment]

APP_TAG = 'moetransfer'
DISCOVERY_PORT = 8788

# 探活等待时长：广播三轮 + 局域网响应，2.4 秒足够覆盖到慢速设备
PROBE_WINDOW = 2.4
PROBE_ROUNDS = 3

# 主动通告周期（秒），以及通告的有效期
ANNOUNCE_INTERVAL = 3.0
PEER_TTL = 12.0

_SIOCGIFADDR = 0x8915
_SIOCGIFNETMASK = 0x891b
_SIOCGIFBRDADDR = 0x8919

# 虚拟网卡不参与局域网发现。安卓上常见 rmnet(移动数据)、tun(VPN)，
# 桌面端常见 docker/veth/virbr，选错接口会拿到 172.19.0.1 之类用不了的地址。
_IGNORED_IFACE_PREFIX = ('lo', 'tun', 'tap', 'rmnet', 'veth', 'docker', 'br-',
                         'virbr', 'cni', 'sit', 'wg', 'ppp', 'dummy',
                         # 安卓移动数据/点对点接口，发不了局域网广播
                         'ccmni', 'pdp', 'wwan', 'clat', 'p2p')

# 真正承载局域网的接口，排序时优先。手机开热点时是 wlan0，插网线是 eth0
_PREFERRED_IFACE_PREFIX = ('wlan', 'ap', 'eth', 'en', 'wl', 'wlp')


def _ipv4_int(value: str) -> int:
    return struct.unpack('!I', socket.inet_aton(value))[0]


def _int_ipv4(value: int) -> str:
    return socket.inet_ntoa(struct.pack('!I', value & 0xffffffff))


def _looks_like_lan(ip: str) -> bool:
    """私有地址且不是回环/链路本地，才算局域网候选"""
    parts = ip.split('.')
    if len(parts) != 4:
        return False
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return False
    if nums[0] == 10:
        return True
    if nums[0] == 172 and 16 <= nums[1] <= 31:
        return True
    if nums[0] == 192 and nums[1] == 168:
        return True
    return False


def _linux_interfaces() -> List[Tuple[str, str, str]]:
    """Linux/Android：用 ioctl 拿每个网卡的 IP、掩码、广播地址。

    返回 [(接口名, ip, broadcast)]；拿不到某项就跳过该接口。
    """
    results: List[Tuple[str, str, str]] = []
    if fcntl is None:
        return results
    try:
        names = [name for _, name in socket.if_nameindex()]
    except (OSError, AttributeError):
        return results
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for name in names:
            if name.startswith(_IGNORED_IFACE_PREFIX):
                continue
            packed = struct.pack('256s', name[:15].encode('utf-8'))
            try:
                ip = socket.inet_ntoa(fcntl.ioctl(sock.fileno(), _SIOCGIFADDR, packed)[20:24])
                mask = socket.inet_ntoa(fcntl.ioctl(sock.fileno(), _SIOCGIFNETMASK, packed)[20:24])
            except OSError:
                continue
            if not _looks_like_lan(ip):
                continue
            try:
                bcast = socket.inet_ntoa(
                    fcntl.ioctl(sock.fileno(), _SIOCGIFBRDADDR, packed)[20:24]
                )
            except OSError:
                bcast = ''
            # 有些 ROM 把 SIOCGIFBRDADDR 填成 0.0.0.0，用掩码自己算更可靠
            if not _looks_like_lan(bcast) or bcast == ip:
                bcast = _int_ipv4(_ipv4_int(ip) | (~_ipv4_int(mask) & 0xffffffff))
            results.append((name, ip, bcast))
    finally:
        sock.close()
    return results


def _ip_command_interfaces() -> List[Tuple[str, str, str]]:
    """退路：解析 `ip -4 -o addr show`。

    安卓上的 CPython 有时拿不到 ioctl（内核/权限差异），此时 network_interfaces()
    会退回「默认路由地址」，而手机开热点、走移动数据上网时默认路由是 rmnet0，
    拿到的 10.x 地址根本不在局域网里，广播全部落空。系统自带 /system/bin/ip，
    输出稳定且有 brd 字段，直接解析比猜掩码可靠。
    """
    exe = None
    for candidate in ('ip', '/system/bin/ip', '/system/xbin/ip'):
        if candidate.startswith('/'):
            if os.path.exists(candidate):
                exe = candidate
                break
        else:
            import shutil
            exe = shutil.which(candidate)
            if exe:
                break
    if not exe:
        return []

    try:
        import subprocess
        proc = subprocess.run([exe, '-4', '-o', 'addr', 'show'],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=3)
        text = proc.stdout.decode('utf-8', 'replace')
    except Exception:
        return []

    results: List[Tuple[str, str, str]] = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 4 or 'inet' not in fields:
            continue
        name = fields[1]
        if name.startswith(_IGNORED_IFACE_PREFIX):
            continue
        try:
            addr = fields[fields.index('inet') + 1]
            ip, _, prefix = addr.partition('/')
            if not _looks_like_lan(ip):
                continue
            bcast = ''
            if 'brd' in fields:
                candidate = fields[fields.index('brd') + 1]
                if _looks_like_lan(candidate):
                    bcast = candidate
            if not bcast and prefix.isdigit():
                bits = int(prefix)
                if 0 < bits <= 32:
                    mask = (0xffffffff << (32 - bits)) & 0xffffffff
                    bcast = _int_ipv4((_ipv4_int(ip) & mask) | (~mask & 0xffffffff))
        except (ValueError, IndexError):
            continue
        if bcast and bcast != ip:
            results.append((name, ip, bcast))
    return results


def _sort_interfaces(items: List[Tuple[str, str, str]]) -> List[Tuple[str, str, str]]:
    """承载局域网的网卡排前面，热点/有线优先于未知接口。"""
    return sorted(items, key=lambda item: (
        0 if item[0].startswith(_PREFERRED_IFACE_PREFIX) else 1, item[0]
    ))


def _fallback_ip() -> str:
    """UDP connect 触发路由选择，不会真的发包；拿不到就退回 127.0.0.1"""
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


def _masked_broadcast(ip: str, bits: int) -> str:
    mask = (0xffffffff << (32 - bits)) & 0xffffffff
    return _int_ipv4((_ipv4_int(ip) & mask) | (~mask & 0xffffffff))


def network_interfaces() -> List[Tuple[str, str, str]]:
    """跨平台返回 [(接口名, ip, broadcast)]。

    Linux/Android 走 ioctl 拿真实掩码；Windows 拿不到掩码时，按 /24、/16、/8
    各算一个候选广播，配合受限广播一起发，覆盖绝大多数家用与校园网络。
    """
    if os.name != 'nt':
        found = _linux_interfaces()
        if not found:
            # ioctl 不可用时（安卓常见）用系统 ip 命令补齐
            found = _ip_command_interfaces()
        if found:
            return _sort_interfaces(found)
    ip = _fallback_ip()
    if not _looks_like_lan(ip):
        return []
    # 掩码未知：常见的三种都试一遍，多发的那几包只有几十字节
    candidates = []
    for bits in (24, 16):
        bcast = _masked_broadcast(ip, bits)
        if bcast not in candidates:
            candidates.append(bcast)
    return [('default', ip, bcast) for bcast in candidates]


def local_ip() -> str:
    """本机在局域网里的地址（给界面和 /api/info 用）。

    优先选真实网卡上的私有地址，避免安卓上被虚拟接口带偏到 172.19.0.1。
    """
    for name, ip, _ in network_interfaces():
        if _looks_like_lan(ip):
            return ip
    return _fallback_ip()


def broadcast_targets() -> List[str]:
    """受限广播 + 所有网卡的真实/候选定向广播，去重。"""
    targets = ['255.255.255.255']
    for _, _, bcast in network_interfaces():
        if bcast and bcast not in targets:
            targets.append(bcast)
    return targets


def platform_label() -> str:
    system = platform.system()
    if system == 'Windows':
        return 'Windows'
    if system == 'Darwin':
        return 'macOS'
    if system == 'Linux':
        return 'Android' if 'ANDROID_ROOT' in os.environ else 'Linux'
    return system or 'unknown'


class Discovery:
    """负责应答别人的 probe、周期性通告自己，也能主动发起 probe。"""

    def __init__(self, http_port: int, device_name: str, device_id: str,
                 port: int = DISCOVERY_PORT) -> None:
        self.http_port = http_port
        self.device_name = device_name
        self.device_id = device_id
        self.port = port
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._announce_thread: Optional[threading.Thread] = None
        self._running = False
        self._lock = threading.Lock()
        # 从 announce 广播里学到的设备：id -> (记录, 最后见到时间)
        self._announced: Dict[str, Tuple[Dict[str, Any], float]] = {}
        self._targets = broadcast_targets()
        self._targets_at = time.monotonic()

    def _refresh_targets(self, ttl: float = 8.0) -> List[str]:
        """广播地址随网络变化重算。

        以前只在构造时算一次，用户切换 WiFi、插拔网线、手机开关热点后，
        程序会一直往旧网段广播，表现为「明明同一 WiFi 却找不到设备」。
        ttl 控制重算频率：探活时传很小值，后台通告用默认值，避免频繁起子进程。
        """
        now = time.monotonic()
        with self._lock:
            if now - self._targets_at >= ttl:
                fresh = broadcast_targets()
                if fresh:
                    self._targets = fresh
                self._targets_at = now
            return list(self._targets)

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
        self._announce_thread = threading.Thread(
            target=self._announce_loop, daemon=True, name='discovery-announce'
        )
        self._announce_thread.start()
        return True

    def stop(self) -> None:
        self._running = False
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def _here_payload(self, announce: bool = False) -> bytes:
        message = {
            'app': APP_TAG,
            'type': 'here',
            'id': self.device_id,
            'name': self.device_name,
            'platform': platform_label(),
            'port': self.http_port,
        }
        if announce:
            message['announce'] = True
        return json.dumps(message).encode('utf-8')

    def _broadcast_announce(self) -> None:
        sock = self._sock
        if not sock:
            return
        payload = self._here_payload(announce=True)
        for target in self._refresh_targets():
            try:
                sock.sendto(payload, (target, self.port))
            except OSError:
                continue

    def _announce_loop(self) -> None:
        # 起来就先播一包，别让对端等一个周期
        while self._running:
            self._broadcast_announce()
            deadline = time.monotonic() + ANNOUNCE_INTERVAL
            while self._running and time.monotonic() < deadline:
                time.sleep(0.2)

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
            if message.get('app') != APP_TAG:
                continue
            kind = message.get('type')

            if kind == 'probe':
                # 同时补一包广播通告：单播应答在安卓上可能被丢，广播这条更稳
                try:
                    self._sock.sendto(self._here_payload(), addr)
                except OSError:
                    pass
                self._broadcast_announce()
                continue

            if kind == 'here' and message.get('announce'):
                device_id = str(message.get('id') or '')
                if not device_id or device_id == self.device_id:
                    continue
                record = {
                    'id': device_id,
                    'name': message.get('name') or addr[0],
                    'platform': message.get('platform') or 'unknown',
                    'host': addr[0],
                    'port': int(message.get('port') or 0),
                }
                with self._lock:
                    self._announced[device_id] = (record, time.monotonic())

    # ---------------- 主动探活 ----------------

    def _live_announced(self) -> List[Dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            stale = [key for key, (_, seen) in self._announced.items()
                     if now - seen > PEER_TTL]
            for key in stale:
                self._announced.pop(key, None)
            return [dict(rec) for rec, _ in self._announced.values()]

    def probe(self, window: float = PROBE_WINDOW) -> List[Dict[str, Any]]:
        """广播若干轮，返回应答/通告过的设备（不含自己）。"""
        found: Dict[str, Dict[str, Any]] = {}
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.settimeout(0.25)
            probe = json.dumps({'app': APP_TAG, 'type': 'probe', 'id': self.device_id})
            payload = probe.encode('utf-8')

            # 已知设备单播兜底：广播被 AP 隔离时，至少保住之前连过的对端
            unicast = sorted({rec['host'] for rec in self._live_announced() if rec.get('host')})
            # 用户可能刚切了 WiFi，探活前务必重算广播地址
            targets = self._refresh_targets(ttl=0.0)

            deadline = time.monotonic() + window
            round_interval = window / (PROBE_ROUNDS + 1)
            next_round = time.monotonic()
            rounds = 0
            while time.monotonic() < deadline:
                now = time.monotonic()
                if rounds < PROBE_ROUNDS and now >= next_round:
                    for target in targets:
                        try:
                            sock.sendto(payload, (target, self.port))
                        except OSError:
                            continue
                    for host in unicast:
                        try:
                            sock.sendto(payload, (host, self.port))
                        except OSError:
                            continue
                    rounds += 1
                    next_round = now + round_interval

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

        # 把后台线程从 announce 里学到的设备也合并进来
        for record in self._live_announced():
            found.setdefault(record['id'], record)
        return sorted(found.values(), key=lambda d: d['name'])
