"""发送失败提示与分享导入辅助函数的回归测试（纯本地，不需要网络/安卓设备）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.features.transfer import sender
from backend.platforms.impl.mobile import android_share


def main() -> None:
    host, port = '192.168.1.9', 18887

    # 1. No route to host（Linux errno 113 / Windows 10065）给出排查方向
    for code in (113, 10065):
        msg = sender._friendly_net_error(OSError(code, 'No route to host'), host, port)
        assert 'No route to host' in msg and '同一个网络' in msg and '重新扫描' in msg, msg
    print('PASS No route to host 提示包含同网络 / 重新扫描建议')

    # 2. 拒绝连接、超时、无路由分别给出不同提示
    refused = sender._friendly_net_error(OSError(111, 'Connection refused'), host, port)
    assert '拒绝连接' in refused and '没有打开' in refused, refused
    timeout = sender._friendly_net_error(OSError(110, 'timed out'), host, port)
    assert '超时' in timeout and 'AP 隔离' in timeout, timeout
    unroutable = sender._friendly_net_error(OSError(101, 'Network is unreachable'), host, port)
    assert '没有到对方的路由' in unroutable, unroutable
    print('PASS 拒绝连接 / 超时 / 无路由提示区分明确')

    # 3. 分享文本的笔记标题：优先主题，其次正文首行
    assert android_share._note_title('', '第一行\n第二行') == '第一行'
    assert android_share._note_title(' 主题 ', '正文') == '主题'
    print('PASS 分享文本标题回退正确')

    # 4. 非安卓环境初始化分享模块不抛异常、返回 False
    assert android_share.start(None, None, None) is False
    print('PASS 桌面环境分享模块安全降级')

    # 5. intent_filters 配置存在且是合法 XML 片段
    import xml.etree.ElementTree as ET
    filters = (ROOT / 'scripts' / 'config' / 'intent_filters.xml').read_text(encoding='utf-8')
    ET.fromstring('<root xmlns:android="http://schemas.android.com/apk/res/android">' + filters + '</root>')
    assert 'android.intent.action.SEND' in filters and 'SEND_MULTIPLE' in filters
    spec = (ROOT / 'scripts' / 'config' / 'buildozer.spec').read_text(encoding='utf-8')
    assert 'android.manifest.intent_filters = scripts/config/intent_filters.xml' in spec
    assert 'android.manifest.launch_mode = singleTask' in spec
    print('PASS 清单 intent-filter 片段与 buildozer.spec 配置正确')

    print('\n全部用例通过')


if __name__ == '__main__':
    main()
