"""局域网互传应用的核心能力。

模块划分：
    store     笔记与文件记录的数据层，负责实体文件落盘
    discovery UDP 广播发现同网段的其他实例
    server    对外提供 HTTP 接口，同时把前端页面也一起伺服
"""

from backend.features.transfer.store import TransferStore
from backend.features.transfer.discovery import Discovery
from backend.features.transfer.server import TransferServer

__all__ = ['TransferStore', 'Discovery', 'TransferServer']
