"""收到文件的落盘位置与分类。

设计上有一条硬要求：收到的文件必须**直接落在用户能找到的地方**，而不是先塞进
应用私有目录再让用户「下载」一次。后者在安卓上等于占两份空间，而且高版本
Android 的应用私有目录用文件管理器根本进不去。

所以：

    根目录 = 用户设置的位置 / 平台默认位置 / 隐私位置（应用私有）
    子目录 = 按文件类型分的类别，避免所有东西糊在一个文件夹里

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
    ('视频', {'.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v', '.3gp', '.flv', '.ts', '.wmv'}),
    ('音频', {'.mp3', '.wav', '.flac', '.aac', '.ogg', '.m4a', '.amr', '.opus', '.wma'}),
    ('文档', {'.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx', '.txt', '.md',
              '.csv', '.epub', '.rtf', '.odt', '.ods', '.json', '.xml', '.log'}),
    ('压缩包', {'.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz', '.tgz'}),
    ('程序', {'.apk', '.exe', '.msi', '.dmg', '.deb', '.rpm', '.appimage', '.ipa'}),
]

OTHER_CATEGORY = '其他'

_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def category_for(filename: str) -> str:
    """按扩展名归类，认不出来就丢进「其他」"""
    suffix = Path(filename or '').suffix.lower()
    if not suffix:
        return OTHER_CATEGORY
    for name, extensions in CATEGORY_RULES:
        if suffix in extensions:
            return name
    return OTHER_CATEGORY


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
    """
    safe = _INVALID.sub('_', (filename or '').strip()) or 'unnamed'
    safe = safe.replace('\x00', '').strip(' .')
    if not safe:
        safe = 'unnamed'
    # 保留扩展名，整体不超过 120 字符
    stem, dot, ext = safe.rpartition('.')
    if not dot or len(ext) > 12:
        stem, ext = safe, ''
    else:
        ext = '.' + ext
    stem = stem[:100] or 'unnamed'

    candidate = directory / (stem + ext)
    index = 1
    while candidate.exists():
        candidate = directory / f'{stem} ({index}){ext}'
        index += 1
        if index > 9999:
            break
    return candidate


def ensure_category_dir(save_root: Path, filename: str) -> Path:
    """返回该文件应落的目录，按需创建"""
    directory = Path(save_root) / category_for(filename)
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
        'categories': [name for name, _ in CATEGORY_RULES] + [OTHER_CATEGORY],
    }
