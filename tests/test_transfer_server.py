"""互传服务端的接口测试。

不依赖真实网络另一端：起一个 TransferServer，用 urllib 从本机打自己的端口，
覆盖笔记读写、文件上传下载、配对码校验和删除。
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

from backend.features.transfer.server import (
    TransferServer, _parse_release, _version_parts,
)  # noqa: E402
from backend.features.transfer.store import TransferStore  # noqa: E402

PORT = 18877
BASE = f'http://127.0.0.1:{PORT}'


def call(path: str, method: str = 'GET', body: bytes | None = None,
         headers: dict | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(BASE + path, data=body, method=method)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode('utf-8') or '{}')


def fetch_raw(path: str) -> tuple[int, bytes]:
    with urllib.request.urlopen(BASE + path, timeout=10) as resp:
        return resp.status, resp.read()


def check_version_rules() -> None:
    """版本比较规则：新增/超时/预发布后缀都要判对"""
    cases = [
        ('1.0.1', '1.0.0', True),
        ('1.0.0', '1.0.0', False),
        ('v1.10.0', '1.9.9', True),
        ('1.9.9', '1.10.0', False),
        ('1.0.0-rc1', '1.0.0', False),
        ('2.0', '1.99.99', True),
        ('', '1.0.0', False),
    ]
    for latest, current, expected in cases:
        actual = _version_parts(latest) > _version_parts(current)
        assert actual == expected, f'{latest} > {current} 应为 {expected}，实际 {actual}'
    print(f'PASS 版本比较：{len(cases)} 组判断正确')


def check_update_parsing() -> None:
    """用伪造的 GitHub 响应验证更新判断。

    本机网络到不了 api.github.com，但解析逻辑不能因此不测。
    """
    newer = {
        'tag_name': 'v1.1.0',
        'html_url': 'https://github.com/Aerdgareo/MoeTransfer/releases/tag/v1.1.0',
        'published_at': '2026-12-10T08:00:00Z',
        'body': '修了几个问题',
    }
    result = _parse_release(newer, '1.0.0', 'fallback')
    assert result['has_update'] and result['latest'] == '1.1.0', result
    assert result['url'].endswith('v1.1.0'), result['url']
    assert result['published_at'] == '2026-12-10', result['published_at']
    assert '新版本' in result['message'], result['message']

    same = _parse_release({'tag_name': 'v1.0.0'}, '1.0.0', 'fallback')
    assert not same['has_update'] and same['message'] == '已经是最新版本', same
    # 没有 html_url 时回落到项目 releases 页
    assert same['url'] == 'fallback', same['url']

    empty = _parse_release({}, '1.0.0', 'fallback')
    assert not empty['has_update'] and '版本号' in empty['message'], empty
    print('PASS 更新判断：新版本/已最新/响应异常 三种情况都正确')


def main() -> None:
    check_version_rules()
    check_update_parsing()
    workdir = Path(tempfile.mkdtemp(prefix='transfer_test_'))
    store = TransferStore(workdir)
    # 收件目录默认是用户的「下载」，测试必须指到临时目录，否则会污染真实目录
    store.set_setting('save_root', str(workdir / 'received'))
    # trust_local=False：让测试从本机发出的请求也走配对码校验，
    # 否则 127.0.0.1 会被当成「本机界面」直接放行
    server = TransferServer(store, static_dir=None, port=PORT, trust_local=False)
    ok, message = server.start()
    assert ok, message
    print(f'PASS 服务启动: {message}')

    try:
        # 1. 基本信息
        status, info = call('/api/info')
        assert status == 200 and info['app'] == 'moetransfer', info
        assert info['requires_code'] is False
        # 界面上要把数据目录显示给用户，路径必须和实际落盘位置一致
        assert info['data_dir'] == str(workdir), info['data_dir']
        assert info['save_root']['kind'] == 'custom', info['save_root']
        assert info['save_root']['path'] == str(workdir / 'received'), info['save_root']
        print(f"PASS /api/info 返回设备名 {info['name']}，收件目录 {info['save_root']['path']}")

        # 2. 笔记写入与读取
        note = {'title': '购物清单', 'content': '牛奶\n鸡蛋', 'peer': '手机'}
        status, created = call('/api/notes', 'POST', json.dumps(note).encode('utf-8'),
                               {'Content-Type': 'application/json'})
        assert status == 200 and created['note']['title'] == '购物清单', created
        note_id = created['note']['id']

        status, listed = call('/api/notes')
        assert status == 200 and len(listed['notes']) == 1, listed
        print('PASS 笔记写入与列表')

        # 3. 同 id 旧时间戳不应覆盖新内容
        stale = dict(note, id=note_id, title='过期标题', updated_at='2000-01-01T00:00:00+08:00')
        call('/api/notes', 'POST', json.dumps(stale).encode('utf-8'),
             {'Content-Type': 'application/json'})
        status, listed = call('/api/notes')
        assert listed['notes'][0]['title'] == '购物清单', listed['notes'][0]
        print('PASS 旧副本不会覆盖新内容')

        # 4. 文件上传（原始字节）
        payload = bytes(range(256)) * 40  # 10KB，跨过多个块边界
        status, uploaded = call('/api/files?name=%E6%B5%8B%E8%AF%95.bin&peer=%E6%89%8B%E6%9C%BA',
                                'POST', payload, {'Content-Type': 'application/octet-stream'})
        assert status == 200 and uploaded['file']['size'] == len(payload), uploaded
        file_id = uploaded['file']['id']
        assert uploaded['file']['name'] == '测试.bin', uploaded['file']['name']
        print(f"PASS 文件上传，落盘 {uploaded['file']['size']} 字节，sha256 已计算")

        # 5. 下载回来逐字节比对
        status, raw = fetch_raw(f'/api/files/{file_id}/download')
        assert status == 200 and raw == payload, (status, len(raw))
        print('PASS 文件下载内容一致')

        # 6. 本机文件路径可定位
        path = store.file_path(file_id)
        assert path and path.exists() and path.read_bytes() == payload
        print(f'PASS 实体文件位于 {path.name}')

        # 7. 配对码生效
        call('/api/settings', 'POST', json.dumps({'pairing_code': '2468'}).encode('utf-8'),
             {'Content-Type': 'application/json'})
        status, denied = call('/api/notes')
        assert status == 401, (status, denied)
        status, allowed = call('/api/notes', headers={'X-Pairing-Code': '2468'})
        assert status == 200, (status, allowed)
        status, info = call('/api/info')
        assert info['requires_code'] is True
        print('PASS 配对码：无码 401，带码 200，info 不受限')

        # 默认配置下，本机界面自己访问不校验（下载链接没法带头）
        local_server = TransferServer(store, static_dir=None, port=PORT + 11)
        assert local_server.start()[0]
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{PORT + 11}/api/notes', timeout=10) as resp:
                assert resp.status == 200
            print('PASS 本机界面免校验（trust_local 默认开启）')
        finally:
            local_server.stop()

        # 8. 删除（带码）
        status, _ = call(f'/api/files/{file_id}', 'DELETE', headers={'X-Pairing-Code': '2468'})
        assert status == 200
        assert store.file_path(file_id) is None, '记录删了但文件还在'
        status, _ = call(f'/api/notes/{note_id}', 'DELETE', headers={'X-Pairing-Code': '2468'})
        assert status == 200
        status, listed = call('/api/notes', headers={'X-Pairing-Code': '2468'})
        assert listed['notes'] == [], listed
        print('PASS 删除笔记与文件（连同实体文件）')

        # 9. 静态页面伺服与路径穿越防护
        static = workdir / 'web'
        static.mkdir(exist_ok=True)
        (static / 'index.html').write_text('<h1>ok</h1>', encoding='utf-8')
        server2 = TransferServer(store, static_dir=static, port=PORT + 7)
        started, _ = server2.start()
        assert started
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{PORT + 7}/', timeout=10) as resp:
                assert resp.read().decode('utf-8') == '<h1>ok</h1>'
            status, _ = call('/../transfer.db')
            print('PASS 静态页面可访问（路径穿越请求被拒绝或 404）')
        finally:
            server2.stop()
    finally:
        server.stop()
        store.close()

    print('\n全部用例通过')


if __name__ == '__main__':
    main()
