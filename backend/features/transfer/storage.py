"""收到文件的落盘位置与分类。

设计上有一条硬要求：收到的文件必须**直接落在用户能找到的地方**，而不是先塞进
应用私有目录再让用户「下载」一次。后者在安卓上等于占两份空间，而且高版本
Android 的应用私有目录用文件管理器根本进不去。

所以：

    根目录   = 用户设置的位置 / 平台默认位置 / 隐私位置（应用私有）
    一级子目录 = 按方向分（收到的文件 / 本机的文件），避免收发混在一起
    二级子目录 = 按文件类型分的类别，避免所有东西糊在一个文件夹里

设置里存的是字符串，三种取值：

    ''            用平台默认（Windows 是「下载/MoeTransfer」，安卓是存储根/MoeTransfer）
    ':private:'   隐私位置，落回应用私有目录，只在本应用内可见
    绝对路径      用户自己选的目录

存标记而不是存解析后的绝对路径，是因为隐私位置在打包前后、不同设备上都不是同一个
路径，存下来就会失效。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, List, Tuple

from backend.features.transfer.discovery import platform_label

# 设置值：隐私位置
PRIVATE_MARK = ':private:'

# 分类目录名。用中文是因为这些目录会给用户直接在文件管理器里看到，
# 中文化的可读性比英文重要；匹配用扩展名，和系统语言无关。
CATEGORY_RULES: List[Tuple[str, set]] = [
    ('图片', {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.heic', '.heif',
              '.svg', '.tif', '.tiff', '.raw', '.avif'}),
    ('视频', {'.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v', '.3gp', '.3gpp', '.flv',
              '.ts', '.wmv', '.rmvb', '.rm', '.mpg', '.mpeg', '.m2ts', '.mts', '.vob',
              '.asf', '.f4v', '.ogv'}),
    ('音频', {'.mp3', '.wav', '.flac', '.aac', '.ogg', '.m4a', '.amr', '.opus', '.wma'}),
    ('文档', {'.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx', '.txt', '.md',
              '.csv', '.epub', '.rtf', '.odt', '.ods', '.json', '.xml', '.log'}),
    ('压缩包', {'.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz', '.tgz'}),
    ('程序', {'.apk', '.exe', '.msi', '.dmg', '.deb', '.rpm', '.appimage', '.ipa'}),
]

OTHER_CATEGORY = '其他'

# 方向分类：本机选来要发送的文件和对端发来的文件不能糊在一个目录里。
# 目录名用中文，用户在文件管理器里一眼能看懂。
DIRECTION_DIRS = {'in': '收到的文件', 'out': '本机的文件'}

_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def direction_dir(save_root: Path, direction: str) -> Path:
    """该方向对应的目录（不创建）"""
    label = DIRECTION_DIRS.get(direction, DIRECTION_DIRS['in'])
    return Path(save_root) / label


def category_for(filename: str) -> str:
    """按扩展名归类，认不出来就丢进「其他」"""
    suffix = Path(filename or '').suffix.lower()
    if not suffix:
        return OTHER_CATEGORY
    for name, extensions in CATEGORY_RULES:
        if suffix in extensions:
            return name
    return OTHER_CATEGORY


def all_categories() -> List[str]:
    """全部类别名，含兜底的「其他」"""
    return [name for name, _ in CATEGORY_RULES] + [OTHER_CATEGORY]


def ensure_layout(save_root: Path) -> Path:
    """把「收到的文件 / 本机的文件」以及各自的类型子目录一次建好。

    子目录按需创建会导致用户打开目录时看不到「视频」之类的空文件夹，误以为
    分类没做。启动时就摆好结构，用户一眼能看明白文件会被放到哪。
    """
    root = Path(save_root)
    root.mkdir(parents=True, exist_ok=True)
    for label in DIRECTION_DIRS.values():
        direction = root / label
        direction.mkdir(parents=True, exist_ok=True)
        for name in all_categories():
            (direction / name).mkdir(parents=True, exist_ok=True)
    return root


def private_root(data_root: Path) -> Path:
    """隐私位置：应用私有目录，界面外访问不到"""
    return Path(data_root) / 'files'


def default_root(data_root: Path) -> Path:
    """各平台默认的收件根目录"""
    label = platform_label()

    if label == 'Android':
        # 优先写到存储根，这样文件管理器里能直接看到
        for base in ('/storage/emulated/0', '/sdcard'):
            candidate = Path(base)
            try:
                if candidate.is_dir() and os.access(str(candidate), os.W_OK):
                    return candidate / 'MoeTransfer'
            except OSError:
                continue
        return private_root(data_root)

    # 桌面端：win/mac/linux 都有「下载」目录
    downloads = Path.home() / 'Downloads'
    if downloads.is_dir():
        return downloads / 'MoeTransfer'
    return Path.home() / 'MoeTransfer'


def resolve(save_root_setting: str, data_root: Path) -> Path:
    """把设置值解析成实际目录"""
    value = (save_root_setting or '').strip()

    if value == PRIVATE_MARK:
        return private_root(data_root)
    if value:
        return Path(value)
    return default_root(data_root)


def kind_of(save_root_setting: str) -> str:
    """给界面用的三种状态：default / private / custom"""
    value = (save_root_setting or '').strip()
    if value == PRIVATE_MARK:
        return 'private'
    if value:
        return 'custom'
    return 'default'


def unique_target(directory: Path, filename: str) -> Path:
    """同名文件不覆盖，追加 (1)(2)…

    跨设备收文件时重名很常见（都叫「截图.png」），覆盖掉就是数据丢失。

    文件名的处理原则是**尽量保真**：只动真会出问题的地方——

        Windows 不允许的字符             换成下划线，否则建不出文件
        结尾的点和空格                  Windows 会静默截掉，不如自己先处理
        . 和 ..                        这两个不是文件名
        超长                           截断主名，保留扩展名

    前导点保留，否则 .env、.gitignore 这类隐藏文件会被改名。
    """
    safe = _INVALID.sub('_', (filename or '').strip())
    safe = ''.join(c for c in safe if c.isprintable()).strip()
    safe = safe.rstrip('. ')
    if safe in ('', '.', '..'):
        safe = 'unnamed'

    # 扩展名：最后一个点，且不能在开头（.env 是隐藏文件，不是扩展名）
    index = safe.rfind('.')
    if index > 0 and 0 < len(safe) - index - 1 <= 12:
        stem, ext = safe[:index], safe[index:]
    else:
        stem, ext = safe, ''
    stem = stem[:100] or 'unnamed'

    candidate = directory / (stem + ext)
    counter = 1
    while candidate.exists():
        candidate = directory / f'{stem} ({counter}){ext}'
        counter += 1
        if counter > 9999:
            break
    return candidate


def ensure_category_dir(save_root: Path, filename: str, direction: str = 'in') -> Path:
    """返回该文件应落的目录（方向目录 / 类型目录），按需创建"""
    directory = direction_dir(save_root, direction) / category_for(filename)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def describe(save_root_setting: str, data_root: Path) -> Dict[str, str]:
    """给接口返回的一份说明，避免前端自己拼路径"""
    root = resolve(save_root_setting, data_root)
    return {
        'path': str(root),
        'kind': kind_of(save_root_setting),
        'default': str(default_root(data_root)),
        'private': str(private_root(data_root)),
        'categories': all_categories(),
        'direction_dirs': {
            key: str(Path(root) / label) for key, label in DIRECTION_DIRS.items()
        },
    }
