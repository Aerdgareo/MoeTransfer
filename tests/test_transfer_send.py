"""两台设备之间互发的联调测试。

在同一个进程里起两套 store + server，模拟「A 发给 B」，用真实 HTTP 请求跑通，
验的是发送端、接收端和落盘三处对得上。
"""

from __future__ import annotations

import json
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'src' if (ROOT / 'src' / 'backend').is_dir() else ROOT
sys.path.insert(0, str(SRC))

from backend.features.transfer.server import TransferServer  # noqa: E402
from backend.features.transfer.store import TransferStore  # noqa: E402

PORT_A = 18881
PORT_B = 18887


def post(port: int, path: str, payload: dict, headers: dict | None = None) -> tuple[int, dict]:
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=body, method='POST')
    req.add_header('Content-Type', 'application/json')
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode('utf-8') or '{}')


def upload(port: int, name: str, data: bytes) -> dict:
    req = urllib.request.Request(
        f'http://127.0.0.1:{port}/api/files?name={urllib.request.quote(name)}',
        data=data, method='POST',
    )
    req.add_header('Content-Type', 'application/octet-stream')
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode('utf-8'))['file']


def main() -> None:
    dir_a = Path(tempfile.mkdtemp(prefix='xfer_a_'))
    dir_b = Path(tempfile.mkdtemp(prefix='xfer_b_'))

    store_a = TransferStore(dir_a)
    store_b = TransferStore(dir_b)
    store_a.set_setting('device_name', '电脑A')
    store_b.set_setting('device_name', '手机B')
    # 收件目录指到临时目录，避免测试往真实的「下载」里写文件
    store_a.set_setting('save_root', str(dir_a / 'received'))
    store_b.set_setting('save_root', str(dir_b / 'received'))

    server_a = TransferServer(store_a, static_dir=None, port=PORT_A)
    # 两台都在 127.0.0.1 上，「本机界面免校验」会把发送方当成自己也放行，
    # 那样就测不出配对码的作用。这里显式关掉，模拟真实的两台机器。
    server_b = TransferServer(store_b, static_dir=None, port=PORT_B, trust_local=False)
    assert server_a.start()[0]
    assert server_b.start()[0]

    try:
        # 1. 笔记互发
        status, created = post(PORT_A, '/api/notes', {'title': '待办', 'content': '买牛奶'})
        assert status == 200, created
        note_id = created['note']['id']

        status, result = post(PORT_A, '/api/send', {
            'target': f'127.0.0.1:{PORT_B}',
            'note_id': note_id,
        })
        assert status == 200, result
        received = store_b.list_notes()
        assert len(received) == 1 and received[0]['content'] == '买牛奶', received
        print(f"PASS 笔记 A→B，B 侧收到「{received[0]['title']}」，来源标记 {received[0]['peer']}")

        # 2. 文件互发，逐字节核对
        payload = bytes(range(256)) * 800  # 200KB
        record = upload(PORT_A, '照片.jpg', payload)
        status, result = post(PORT_A, '/api/send', {
            'target': f'http://127.0.0.1:{PORT_B}',
            'file_id': record['id'],
        })
        assert status == 200, result

        files_b = store_b.list_files()
        assert len(files_b) == 1, files_b
        path_b = store_b.file_path(files_b[0]['id'])
        assert path_b and path_b.read_bytes() == payload, '内容不一致'
        assert files_b[0]['sha256'] == record['sha256'], 'sha256 不一致'
        assert files_b[0]['name'] == '照片.jpg'
        print(f'PASS 文件 A→B，{files_b[0]["size"]} 字节 sha256 两边一致')

        # 3. 带图片的笔记：图片要先过去，且对端笔记里的图片 id 必须是它自己的
        png = bytes.fromhex(
            '89504e470d0a1a0a0000000d494844520000000100000001080600000'
            '01f15c4890000000a49444154789c6300010000050001' '0d0a2db40000000049454e44ae426082')
        image = upload(PORT_A, '截图.png', png)
        status, created = post(PORT_A, '/api/notes', {
            'title': '带图笔记', 'content': '看图', 'images': [image['id']],
        })
        assert status == 200, created
        assert created['note']['images'] == [image['id']], created

        status, result = post(PORT_A, '/api/send', {
            'target': f'127.0.0.1:{PORT_B}', 'note_id': created['note']['id'],
        })
        assert status == 200 and result.get('images') == 1, result

        received_note = [n for n in store_b.list_notes() if n['title'] == '带图笔记'][0]
        assert received_note['images'], '对端笔记没有图片引用'
        remote_id = received_note['images'][0]
        assert remote_id != image['id'], '图片 id 应该是对端重新分配的'
        remote_path = store_b.file_path(remote_id)
        assert remote_path and remote_path.read_bytes() == png, '对端图片内容不一致'
        print(f'PASS 带图笔记 A→B，图片已重新分配 id（{image["id"][:6]}→{remote_id[:6]}）')

        # 4. 对方设了配对码时，不带码应被拒
        store_b.set_setting('pairing_code', '1357')
        status, result = post(PORT_A, '/api/send', {
            'target': f'127.0.0.1:{PORT_B}', 'title': '测试', 'content': '带码',
        })
        assert status == 502 and '配对码' in result['error'], result
        status, result = post(PORT_A, '/api/send', {
            'target': f'127.0.0.1:{PORT_B}', 'title': '测试', 'content': '带码', 'code': '1357',
        })
        assert status == 200, result
        print('PASS 配对码：无码被拒且提示明确，带码成功')

        # 5. 目标不存在时的错误可读
        status, result = post(PORT_A, '/api/send', {
            'target': '127.0.0.1:19999', 'title': 'x', 'content': 'y', 'code': '1357',
        })
        assert status == 502 and '连不上' in result['error'], result
        print(f"PASS 目标不可达时报错可读：{result['error'][:40]}...")
    finally:
        server_a.stop()
        server_b.stop()
        store_a.close()
        store_b.close()

    print('\n全部用例通过')


if __name__ == '__main__':
    main()
