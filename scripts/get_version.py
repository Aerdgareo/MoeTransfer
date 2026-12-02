"""打印当前版本号，供打包脚本与 CI 使用。

版本只在 backend/config.py 里定义一处，这里有需要就把它读出来，
不要在别的地方再写一遍正则或硬编码。
"""

import re
import sys
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / 'backend' / 'config.py'


def main() -> int:
    try:
        text = CONFIG.read_text(encoding='utf-8')
    except OSError as exc:
        print(f'读不到 {CONFIG}: {exc}', file=sys.stderr)
        return 1

    match = re.search(r'^APP_VERSION\s*=\s*["\']([^"\']+)["\']', text, re.M)
    if not match:
        print('config.py 里没有 APP_VERSION', file=sys.stderr)
        return 1

    print(match.group(1))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
