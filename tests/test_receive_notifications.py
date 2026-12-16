"""笔记图片隔离与接收通知的联调测试。

验证：
1. 笔记引用的图片（role=note）无论是本机添加还是跨设备随笔记发送，都不进入文件列表；
2. 接收端收到普通文件 / 笔记时会产生通知事件并可通过 /api/notifications 轮询到，
   笔记图片本身不会额外触发通知。
"""

from __future__ import annotations

import json
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'src' if (ROOT / 'src' / 'backend').is_dir() else ROOT
sys.path.insert(0, str(SRC))

from backend.features.transfer.server import TransferServer  # noqa: E402
from backend.features.transfer.store import TransferStore  # noqa: E402

PORT_A = 18921
PORT_B = 18922


def post(port: int, path: str, payload: dict) -> tuple[int, dict]:
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=body, method='POST')
    req.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode('utf-8') or '{}')


def get(port: int, path: str) -> dict:
    with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}', timeout=20) as resp:
        return json.loads(resp.read().decode('utf-8'))


def upload(port: int, name: str, data: bytes, query: str = '') -> dict:
    url = f'http://127.0.0.1:{port}/api/files?name={urllib.parse.quote(name)}{query}'
    req = urllib.request.Request(url, data=data, method='POST')
    req.add_header('Content-Type', 'application/octet-stream')
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode('utf-8'))['file']


def main() -> None:
    dir_a = Path(tempfile.mkdtemp(prefix='notify_a_'))
    dir_b = Path(tempfile.mkdtemp(prefix='notify_b_'))
    store_a = TransferStore(dir_a)
    store_b = TransferStore(dir_b)
    store_a.set_device_name('发送端A')
    store_b.set_device_name('接收端B')
    store_a.set_setting('save_root', str(dir_a / 'received'))
    store_b.set_setting('save_root', str(dir_b / 'received'))

    server_a = TransferServer(store_a, static_dir=None, port=PORT_A)
    server_b = TransferServer(store_b, static_dir=None, port=PORT_B, trust_local=False)
    assert server_a.start()[0]
    assert server_b.start()[0]

    try:
        png = bytes.fromhex(
            '89504e470d0a1a0a0000000d494844520000000100000001080600000'
            '01f15c4890000000a49444154789c6300010000050001'
            '0d0a2db40000000049454e44ae426082')

        # 1) 本机笔记图片（role=note）不进文件列表；普通文件正常出现
        note_image = upload(PORT_A, '笔记图.png', png, '&direction=out&role=note')
        normal = upload(PORT_A, '普通.txt', b'hello', '&direction=out')
        files_a = get(PORT_A, '/api/files')['files']
        ids_a = [item['id'] for item in files_a]
        assert normal['id'] in ids_a, '普通文件应该出现在文件列表'
        assert note_image['id'] not in ids_a, '笔记图片不应出现在文件列表'
        assert all(item['name'] != '笔记图.png' for item in files_a)
        print('PASS 本机笔记图片不进入文件列表，普通文件正常显示')

        # 2) 带图笔记从 A 发到 B：B 的笔记里带图，但文件列表里看不到这张图
        status, created = post(PORT_A, '/api/notes', {
            'title': '带图笔记', 'content': '正文', 'images': [note_image['id']],
        })
        assert status == 200, created
        status, result = post(PORT_A, '/api/send', {
            'target': f'127.0.0.1:{PORT_B}',
            'note_id': created['note']['id'],
        })
        assert status == 200 and result.get('images') == 1, result

        received = store_b.list_notes()
        assert len(received) == 1, received
        remote_id = received[0]['images'][0]
        remote_path = store_b.file_path(remote_id)
        assert remote_path and remote_path.read_bytes() == png, '图片内容不一致'
        assert store_b.list_files() == [], f'笔记图片混进了接收端文件列表: {store_b.list_files()}'
        print('PASS 跨设备发送笔记：图片只挂在笔记里，不进入接收端文件列表')

        # 3) 接收端通知：只有一条「收到笔记」，图片本身不单独通知
        data = get(PORT_B, '/api/notifications?since=0')
        kinds = [event['kind'] for event in data['events']]
        assert kinds == ['note'], data
        assert '带图笔记' in data['events'][0]['body'], data
        print('PASS 接收端收到笔记产生通知，笔记图片不单独通知')

        # 首次不带 since 只返回游标，不回放历史事件
        first_b = get(PORT_B, '/api/notifications')
        assert first_b['events'] == [] and first_b['latest'] == data['latest'], first_b

        # 4) 发送普通文件：接收端文件列表出现该文件，并新增「收到文件」通知
        status, result = post(PORT_A, '/api/send', {
            'target': f'127.0.0.1:{PORT_B}', 'file_id': normal['id'],
        })
        assert status == 200, result
        files_b = store_b.list_files()
        assert len(files_b) == 1 and files_b[0]['name'] == '普通.txt', files_b
        newer = get(PORT_B, f"/api/notifications?since={data['latest']}")
        kinds = [event['kind'] for event in newer['events']]
        assert kinds == ['file'], newer
        assert '普通.txt' in newer['events'][0]['body'], newer
        assert '发送端A' in newer['events'][0]['body'], newer
        print('PASS 接收文件出现在接收端文件列表，并产生带来源的收到文件通知')
    finally:
        server_a.stop()
        server_b.stop()
        store_a.close()
        store_b.close()

    print('\n全部用例通过')


if __name__ == '__main__':
    main()
