"""收件目录的位置与分类规则测试。

重点是三件事：分类别走错目录、同名文件不能被覆盖、三种位置（默认/隐私/自定义）
都能正确解析并真的写进去。
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'src' if (ROOT / 'src' / 'backend').is_dir() else ROOT
sys.path.insert(0, str(SRC))

from backend.features.transfer import storage  # noqa: E402
from backend.features.transfer.store import TransferStore  # noqa: E402


def main() -> None:
    # 1. 分类
    cases = {
        'photo.JPG': '图片',
        'clip.mp4': '视频',
        'voice.m4a': '音频',
        '报告.pdf': '文档',
        'archive.7z': '压缩包',
        'app.apk': '程序',
        'weird.xyz': '其他',
        'noext': '其他',
        '电影.rmvb': '视频',
        '录像.mpg': '视频',
    }
    for name, expected in cases.items():
        actual = storage.category_for(name)
        assert actual == expected, f'{name} 应归到 {expected}，实际 {actual}'
    print(f'PASS 分类规则：{len(cases)} 种扩展名归类正确')

    # 2. 同名不覆盖
    workdir = Path(tempfile.mkdtemp(prefix='save_root_'))
    first = storage.unique_target(workdir, '截图.png')
    first.write_bytes(b'1')
    second = storage.unique_target(workdir, '截图.png')
    assert second.name == '截图 (1).png', second.name
    second.write_bytes(b'2')
    third = storage.unique_target(workdir, '截图.png')
    assert third.name == '截图 (2).png', third.name
    print('PASS 同名文件自动追加序号，不覆盖已有文件')

    # 2.5 目录结构一次建好：先按收发方向分，每个方向下再按类型分
    layout_root = Path(tempfile.mkdtemp(prefix='layout_')) / 'MoeTransfer'
    storage.ensure_layout(layout_root)
    created = sorted(p.name for p in layout_root.iterdir() if p.is_dir())
    assert created == sorted(storage.DIRECTION_DIRS.values()), created
    assert '收到的文件' in created and '本机的文件' in created, created
    for label in storage.DIRECTION_DIRS.values():
        cats = sorted(p.name for p in (layout_root / label).iterdir() if p.is_dir())
        assert cats == sorted(storage.all_categories()), cats
        assert '视频' in cats and len(cats) == 7, cats
    print(f'PASS 启动即建好 {len(created)} 个方向目录，各自含 7 个分类子目录')

    # 3. 路径解析：三种取值
    data_root = Path(tempfile.mkdtemp(prefix='data_root_'))
    resolved_default = storage.resolve('', data_root)
    expected_default = Path.home() / 'Downloads' / 'MoeTransfer'
    assert resolved_default == storage.default_root(data_root)
    if (Path.home() / 'Downloads').is_dir():
        assert resolved_default == expected_default, resolved_default
    print(f'PASS 默认位置解析为 {resolved_default}')

    assert storage.resolve(storage.PRIVATE_MARK, data_root) == data_root / 'files'
    assert storage.kind_of(storage.PRIVATE_MARK) == 'private'
    assert storage.kind_of('') == 'default'
    assert storage.kind_of('D:/somewhere') == 'custom'
    print('PASS 隐私位置与自定义位置解析正确')

    # 3.5 文件名的保真度：原样保留，只处理非法字符与重名
    name_cases = [
        ('会议记录 2026-12-02 最终版.pdf', '会议记录 2026-12-02 最终版.pdf'),
        ('a<b>c:d?.txt', 'a_b_c_d_.txt'),          # Windows 不允许的字符
        ('../../etc/passwd', '.._.._etc_passwd'),   # 斜杠被替换，穿不出目录
        ('.env', '.env'),                            # 隐藏文件不能被改名
        ('.config.json', '.config.json'),
        ('no-ext', 'no-ext'),
        ('  前后空格.txt  ', '前后空格.txt'),   # 首尾空格去掉，中间的原样保留
    ]
    for given, expected in name_cases:
        got = storage.unique_target(workdir, given).name
        assert got == expected, f'{given!r} 期望 {expected!r}，实际 {got!r}'
    long_name = '超' * 200 + '.txt'
    assert len(storage.unique_target(workdir, long_name).name) <= 110
    print(f'PASS 文件名保真：中文/空格/非法字符/路径穿越/超长 {len(name_cases) + 1} 种输入处理正确')

    # 4. 真实写入：落进「根目录/类别/」
    store = TransferStore(data_root)
    custom = Path(tempfile.mkdtemp(prefix='custom_root_'))
    store.set_setting('save_root', str(custom))
    assert store.save_root() == custom

    record = store.save_stream(_bytes(b'pdf-bytes'), '合同.pdf', size=9)
    saved = Path(record['path'])
    assert saved.parent == custom / '收到的文件' / '文档', saved.parent
    assert record['direction'] == 'in', record['direction']
    assert saved.read_bytes() == b'pdf-bytes'
    assert store.file_path(record['id']) == saved
    print(f'PASS 收到的文件写入 收到的文件/{saved.parent.name}/：{saved.name}')

    # 4.5 方向分类：本机选的文件落到「本机的文件」，不与收到的混在一起
    outgoing = store.save_stream(_bytes(b'png-bytes'), '待发.png', size=9, direction='out')
    assert Path(outgoing['path']).parent == custom / '本机的文件' / '图片', outgoing['path']
    assert outgoing['direction'] == 'out'
    assert len(store.list_files(direction='in')) == 1
    assert len(store.list_files(direction='out')) == 1
    print('PASS 发送/接收分目录，direction 过滤可用')

    # 5. 同名文件同时存在时，记录指向各自的实体
    dup = store.save_stream(_bytes(b'second'), '合同.pdf', size=6)
    assert Path(dup['path']).name == '合同 (1).pdf', dup['path']
    assert store.file_path(record['id']) != store.file_path(dup['id'])
    assert store.file_path(record['id']).read_bytes() == b'pdf-bytes'
    print('PASS 同名文件各自独立，旧记录未被覆盖')

    # 6. 切到隐私位置后，新文件落到应用私有目录
    store.set_setting('save_root', storage.PRIVATE_MARK)
    private_record = store.save_stream(_bytes(b'secret'), '截图.png', size=6)
    assert Path(private_record['path']).parent == data_root / 'files' / '收到的文件' / '图片'
    print(f'PASS 隐私位置写入 {Path(private_record["path"]).parent}')

    # 7. 删除记录时连同实体一起删
    store.delete_file(record['id'])
    assert not saved.exists(), '数据库记录删了，实体文件还在'
    print('PASS 删除记录同时删除实体文件')

    store.close()
    print('\n全部用例通过')


def _bytes(data: bytes):
    import io
    return io.BytesIO(data)


if __name__ == '__main__':
    main()
