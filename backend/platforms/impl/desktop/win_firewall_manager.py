# impl/desktop/win_firewall_manager.py
"""Windows 防火墙放行管理。

为什么需要这一套：手机要能连进来（TCP）和发现电脑（UDP 广播），Windows 防火墙
必须放行对应端口。而 Windows 在用户点过「取消/阻止」之后，会为**该 exe 文件**
自动生成一条 Inbound Block 规则（TCP/Any + UDP/Any），Block 优先级高于 Allow，
表现为「程序里一切正常，但手机就是找不到电脑、也连不上」。升级换名后的 exe
会再生成一条新的 Block，所以这个问题会反复出现。

因此启动时的处理顺序是：
1. 读取当前规则，判断是否已有针对本程序的 Block，以及 TCP/UDP 放行是否就位。
2. 只有确实需要时才请求一次 UAC，一次性完成：删 Block、删过期的旧放行规则、
   按当前端口重建 TCP 与 UDP 放行。
3. 复查确认放行生效。

放行规则刻意按**端口**而不是按程序名绑定：按程序绑的话，用户升级到新版本 exe
后规则就失效了，又会弹一次 UAC。
"""
import base64
import json
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

from backend.utils.logger import LogManager

DEFAULT_UDP_PORTS = (8788,)
ALLOW_RULE_NAME = 'MoeTransfer'
ALLOW_RULE_NAME_UDP = 'MoeTransfer Discovery'


def is_admin() -> bool:
    """当前进程是否有管理员权限。"""
    try:
        import ctypes
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def _run_powershell(script: str, timeout: int = 25) -> str:
    """执行 PowerShell；用 -EncodedCommand 避免任何引号/编码问题。

    统一用 UTF-16LE + base64 传脚本，脚本里可以放心使用中文路径和单双引号。
    """
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    proc = subprocess.run(
        ['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
         '-EncodedCommand', encoded],
        capture_output=True, timeout=timeout,
    )
    return proc.stdout.decode('utf-8', 'replace')


class FirewallManager(LogManager):
    """检查并放行 MoeTransfer 需要的入站端口。"""

    def __init__(self, rule_name: str = ALLOW_RULE_NAME, port: int = 5353,
                 udp_ports: Optional[Tuple[int, ...]] = None) -> None:
        super().__init__()
        self.rule_name = rule_name
        self.port = port
        self.udp_ports = tuple(udp_ports) if udp_ports else DEFAULT_UDP_PORTS

    # ---------------- 读取现状 ----------------

    def _snapshot(self) -> Dict[str, List[Dict[str, Any]]]:
        """只查两类规则，且在 PowerShell 侧过滤，避免逐条 RPC 卡住。

        - 入站 Block：通常只有几条（Windows 为用户点过「阻止」的程序生成）
        - 本应用的 Allow：按显示名前缀过滤，最多两条
        """
        script = (
            "$ErrorActionPreference='SilentlyContinue';"
            # 只看名字带 moetransfer 的阻止规则：Windows 为用户「阻止」过的程序
            # 生成的规则名就是 exe 文件名，命中名字即可，避免逐条取程序路径（很慢）
            "$b=@(Get-NetFirewallRule -Direction Inbound -Action Block |"
            "  Where-Object { $_.DisplayName -match 'moetransfer' } | ForEach-Object {"
            "  [pscustomobject]@{ name=[string]$_.DisplayName;"
            "    enabled=[string]$_.Enabled }"
            "});"
            f"$a=@(Get-NetFirewallRule -Direction Inbound -Action Allow"
            f" -DisplayName '{self.rule_name}*' | ForEach-Object {{"
            "  $pf=$_|Get-NetFirewallPortFilter;"
            "  [pscustomobject]@{"
            "    name=[string]$_.DisplayName;"
            "    enabled=[string]$_.Enabled;"
            "    protocol=[string]$pf.Protocol;"
            "    ports=(@($pf.LocalPort) -join ',')"
            "  }"
            "});"
            "@{block=$b;allow=$a}|ConvertTo-Json -Compress -Depth 4"
        )
        try:
            raw = _run_powershell(script).strip()
        except Exception as exc:
            self.get_logger.warning(f'[防火墙] 读取规则失败: {exc}')
            return {'block': [], 'allow': []}
        if not raw:
            return {'block': [], 'allow': []}
        try:
            data = json.loads(raw)
        except ValueError:
            self.get_logger.warning('[防火墙] 规则输出无法解析，跳过自动放行')
            return {'block': [], 'allow': []}
        if not isinstance(data, dict):
            return {'block': [], 'allow': []}

        def _as_list(value: Any) -> List[Dict[str, Any]]:
            if isinstance(value, dict):
                return [value]
            return [item for item in (value or []) if isinstance(item, dict)]

        return {'block': _as_list(data.get('block')),
                'allow': _as_list(data.get('allow'))}

    @staticmethod
    def _ports_of(rule: Dict[str, Any]) -> List[str]:
        value = str(rule.get('ports') or '')
        return [p.strip() for p in value.split(',') if p.strip()]

    def _blocking_rules(self, state: Dict[str, List[Dict[str, Any]]]) -> List[str]:
        """针对本程序的入站阻止规则（Windows 自动生成的那些）。

        查询侧已按「名字含 moetransfer」筛过，这里再剔除被禁用的规则。
        """
        blocking = []
        for rule in state.get('block', []):
            if str(rule.get('enabled')).lower() not in ('true', '1'):
                continue
            blocking.append(str(rule.get('name') or ''))
        return sorted(set(name for name in blocking if name))

    def _allowed(self, state: Dict[str, List[Dict[str, Any]]]) -> Tuple[bool, bool]:
        """返回 (TCP 端口已放行, UDP 端口已放行)。"""
        tcp_ok = False
        udp_ports = {str(p) for p in self.udp_ports}
        udp_hit = set()
        for rule in state.get('allow', []):
            if str(rule.get('enabled')).lower() not in ('true', '1'):
                continue
            ports = set(self._ports_of(rule))
            protocol = str(rule.get('protocol') or '').lower()
            if str(self.port) in ports and protocol in ('tcp', '6', 'any', '256'):
                tcp_ok = True
            if protocol in ('udp', '17', 'any', '256'):
                udp_hit |= ports & udp_ports
        return tcp_ok, udp_ports.issubset(udp_hit)

    def _needs_fix(self) -> Tuple[bool, str]:
        state = self._snapshot()
        if not state['block'] and not state['allow']:
            # 一条都读不到，说明查询本身失败；交给 UAC 那一遍处理，避免误判为已放行
            return True, '无法读取防火墙规则'
        blocking = self._blocking_rules(state)
        if blocking:
            return True, '存在阻止规则: ' + ', '.join(blocking[:3])
        tcp_ok, udp_ok = self._allowed(state)
        if not tcp_ok:
            return True, f'TCP {self.port} 未放行'
        if not udp_ok:
            return True, 'UDP 发现端口未放行: ' + ', '.join(str(p) for p in self.udp_ports)
        return False, '已放行'

    # ---------------- 修复 ----------------

    def _fix_script(self) -> str:
        """删除阻止规则与过期放行规则，按当前端口重建放行。"""
        udp_list = ','.join(str(p) for p in self.udp_ports)
        script = (
            "$ErrorActionPreference='SilentlyContinue';"
            f"$tcp={int(self.port)};"
            f"$udp='{udp_list}';"
            "$prog=" + json.dumps(os.path.abspath(sys.executable)) + ";"
            # 1. 清掉针对本程序的入站阻止规则（Block 优先于 Allow，必须先删）
            "Get-NetFirewallRule -Direction Inbound | Where-Object {"
            "  [string]$_.Action -eq 'Block' -and ("
            "    $_.DisplayName -match 'moetransfer' -or"
            "    (($_|Get-NetFirewallApplicationFilter).Program -eq $prog)"
            "  )"
            "} | Remove-NetFirewallRule;"
            # 2. 删掉旧的放行规则（端口可能已变，如 8787 -> 18887）
            "Get-NetFirewallRule -Direction Inbound | Where-Object {"
            "  $_.DisplayName -eq '" + self.rule_name + "' -or"
            "  $_.DisplayName -eq '" + ALLOW_RULE_NAME_UDP + "'"
            "} | Remove-NetFirewallRule;"
            # 3. 按端口重建，program 不绑定，升级换 exe 也不会失效
            "New-NetFirewallRule -DisplayName '" + self.rule_name + "'"
            " -Direction Inbound -Action Allow -Protocol TCP"
            " -LocalPort $tcp -Profile Any | Out-Null;"
            "New-NetFirewallRule -DisplayName '" + ALLOW_RULE_NAME_UDP + "'"
            " -Direction Inbound -Action Allow -Protocol UDP"
            " -LocalPort $udp -Profile Any | Out-Null;"
        )
        return script

    def _run_elevated(self, script: str) -> Tuple[bool, str]:
        """以管理员身份执行脚本（会弹一次 UAC）。"""
        import ctypes
        from ctypes import wintypes

        encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
        params = (f'-NoProfile -NonInteractive -ExecutionPolicy Bypass '
                  f'-EncodedCommand {encoded}')
        shell_execute = ctypes.windll.shell32.ShellExecuteW
        shell_execute.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                  wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.INT]
        shell_execute.restype = wintypes.HINSTANCE
        self.get_logger.info('[防火墙] 需要管理员权限，正在弹出 UAC 提示…')
        result = shell_execute(None, 'runas', 'powershell.exe', params, None, 0)
        if result <= 32:
            return False, f'未能获取管理员权限（代码 {result}）'
        return True, '已提交管理员操作'

    def ensure_rules(self) -> Tuple[bool, str]:
        """确保 TCP/UDP 均已放行；必要时请求一次 UAC。"""
        needed, reason = self._needs_fix()
        if not needed:
            self.get_logger.info(f'[防火墙] 已放行 TCP {self.port} / UDP '
                                 f'{",".join(str(p) for p in self.udp_ports)}')
            return True, '防火墙已放行'

        self.get_logger.info(f'[防火墙] 需要修复：{reason}')
        if is_admin():
            _run_powershell(self._fix_script(), timeout=40)
        else:
            ok, message = self._run_elevated(self._fix_script())
            if not ok:
                self.get_logger.warning(f'[防火墙] {message}')
                return False, message

        # 等用户在 UAC 上点「是」并让规则落地：轮询而不是固定 sleep，
        # 用户点得慢也不会误判成失败
        import time
        still_needed, after = True, ''
        for _ in range(10):
            time.sleep(3)
            still_needed, after = self._needs_fix()
            if not still_needed:
                break
        if still_needed:
            self.get_logger.warning(f'[防火墙] 修复后仍不满足：{after}')
            return False, f'防火墙未生效（{after}）'
        self.get_logger.info('[防火墙] [OK] 已放行 TCP/UDP')
        return True, '防火墙已放行'

    # ---------------- 兼容旧接口 ----------------

    def is_rule_exists(self) -> bool:
        return not self._needs_fix()[0]

    def add_rule(self) -> Tuple[bool, str]:
        return self.ensure_rules()

    def remove_rule(self) -> Tuple[bool, str]:
        """删除本应用的放行规则（卸载/排障用）。"""
        script = (
            "$ErrorActionPreference='SilentlyContinue';"
            "Get-NetFirewallRule -Direction Inbound | Where-Object {"
            "  $_.DisplayName -eq '" + self.rule_name + "' -or"
            "  $_.DisplayName -eq '" + ALLOW_RULE_NAME_UDP + "'"
            "} | Remove-NetFirewallRule;"
        )
        if not is_admin():
            ok, message = self._run_elevated(script)
            if not ok:
                return False, message
            import time
            time.sleep(3)
        else:
            _run_powershell(script)
        return True, '防火墙规则已删除'

    def get_rule_info(self) -> Dict[str, Any]:
        needed, reason = self._needs_fix()
        return {
            'rule_name': self.rule_name,
            'port': self.port,
            'udp_ports': list(self.udp_ports),
            'is_windows': True,
            'exists': not needed,
            'can_manage': is_admin(),
            'message': '已放行' if not needed else reason,
        }
