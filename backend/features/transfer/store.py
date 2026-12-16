"""互传应用的数据层。

一份数据目录里放两样东西：

    transfer.db     SQLite，存笔记、文件记录和本机设置
    files/          实体文件，命名规则 <id>__<原名>，避免同名覆盖

笔记和文件都是「本机收到的东西」，不区分来源方向，用 direction 字段记一下是
自己发出去的还是收到的，界面上分开展示用。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional

from backend.features.transfer import storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT '',
    content     TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    peer        TEXT NOT NULL DEFAULT '',
    images      TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS files (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    size        INTEGER NOT NULL DEFAULT 0,
    sha256      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    direction   TEXT NOT NULL DEFAULT 'in',
    peer        TEXT NOT NULL DEFAULT '',
    stored_name TEXT NOT NULL,
    path        TEXT NOT NULL DEFAULT '',
    role        TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notes_updated ON notes(updated_at);
CREATE INDEX IF NOT EXISTS idx_files_created ON files(created_at);
"""

# 上传时单次读取的块大小，1MB 是吞吐和内存的折中
CHUNK_SIZE = 1024 * 1024

# 文件名保留字符限制：Windows 上 <>:"/\|?* 都不能用，控制字符同理
_ILLEGAL_CHARS = '<>:"/\\|?*'


def now_iso() -> str:
    """统一的时间戳格式，带时区，便于跨设备比较先后"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')


def new_id() -> str:
    return uuid.uuid4().hex


def safe_filename(name: str, fallback: str = 'unnamed') -> str:
    """把外部传进来的文件名收敛成可以写盘的样子"""
    name = (name or '').strip().replace('\x00', '')
    # 只取最后一段，防止 ../ 之类的路径穿越
    name = name.replace('\\', '/').split('/')[-1]
    for ch in _ILLEGAL_CHARS:
        name = name.replace(ch, '_')
    name = ''.join(c for c in name if c.isprintable()).strip(' .')
    if not name:
        name = fallback
    # 留出空间给 <id>__ 前缀，整体不超 120 字符
    return name[:100]


def _load_images(raw: Any) -> List[str]:
    """images 列存的是 JSON 数组，解析失败当作没有图，不让一条脏数据毁掉整条笔记"""
    if isinstance(raw, list):
        return [str(x) for x in raw]
    try:
        data = json.loads(raw or '[]')
    except Exception:
        return []
    return [str(x) for x in data] if isinstance(data, list) else []


class TransferStore:
    """笔记与文件的读写入口。

    sqlite3 的连接不是线程安全的，服务端是多线程处理请求，所以统一用一把锁
    串行化。局域网互传的并发量很低，这个代价可以接受。
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.files_dir = self.root / 'files'
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / 'transfer.db'
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._migrate_locked()
            self._conn.commit()

    def _migrate_locked(self) -> None:
        """把旧库补到当前结构：新增列走 ALTER，不重建表，历史数据原样保留。"""
        note_columns = {row['name'] for row in self._conn.execute('PRAGMA table_info(notes)')}
        if 'images' not in note_columns:
            self._conn.execute("ALTER TABLE notes ADD COLUMN images TEXT NOT NULL DEFAULT '[]'")

        file_columns = {row['name'] for row in self._conn.execute('PRAGMA table_info(files)')}
        if 'path' not in file_columns:
            self._conn.execute("ALTER TABLE files ADD COLUMN path TEXT NOT NULL DEFAULT ''")
            # 老版本把文件放在 <数据根>/files 下，补上绝对路径指向原位置
            self._conn.execute(
                'UPDATE files SET path = ? || stored_name WHERE path = \'\'',
                (str(self.files_dir) + os.sep,),
            )
        if 'role' not in file_columns:
            self._conn.execute("ALTER TABLE files ADD COLUMN role TEXT NOT NULL DEFAULT ''")
        # 历史数据里已经被笔记引用的图片，标成 note 角色，不再出现在文件列表里
        note_rows = self._conn.execute('SELECT images FROM notes').fetchall()
        for note_row in note_rows:
            for image_id in _load_images(note_row['images']):
                self._conn.execute(
                    "UPDATE files SET role = 'note' WHERE id = ? AND role = ''",
                    (image_id,),
                )

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    # ---------------- 设置 ----------------

    def get_setting(self, key: str, default: str = '') -> str:
        with self._lock:
            row = self._conn.execute('SELECT value FROM settings WHERE key = ?', (key,)).fetchone()
        return row['value'] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                'INSERT INTO settings(key, value) VALUES(?, ?) '
                'ON CONFLICT(key) DO UPDATE SET value = excluded.value',
                (key, value),
            )
            self._conn.commit()

    def device_id(self) -> str:
        value = self.get_setting('device_id')
        if not value:
            value = new_id()[:12]
            self.set_setting('device_id', value)
        return value

    def device_name(self) -> str:
        """设备名。

        用户没手动改过时，每次按当前主机名重新算；主机名变了名字跟着变。
        一旦在设置里手动改过，就固定用用户填的，不再被覆盖。
        """
        if self.get_setting('device_name_custom') == '1':
            return self.get_setting('device_name') or default_device_name()
        name = default_device_name()
        if self.get_setting('device_name') != name:
            self.set_setting('device_name', name)
        return name

    def set_device_name(self, name: str) -> None:
        """用户手动改名，之后不再跟随主机名"""
        name = (name or '').strip()[:40]
        if not name:
            return
        self.set_setting('device_name', name)
        self.set_setting('device_name_custom', '1')

    def pairing_code(self) -> str:
        """配对码，留空表示不校验。界面上可以随时改。"""
        return self.get_setting('pairing_code', '')

    # ---------------- 笔记 ----------------

    @staticmethod
    def _note_row(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            'id': row['id'],
            'title': row['title'],
            'content': row['content'],
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
            'peer': row['peer'],
            'images': _load_images(row['images']),
        }

    def list_notes(self, since: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
        sql = 'SELECT * FROM notes'
        params: List[Any] = []
        if since:
            sql += ' WHERE updated_at > ?'
            params.append(since)
        sql += ' ORDER BY updated_at DESC LIMIT ?'
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._note_row(r) for r in rows]

    def get_note(self, note_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute('SELECT * FROM notes WHERE id = ?', (note_id,)).fetchone()
        return self._note_row(row) if row else None

    def upsert_note(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """写入一条笔记。

        同 id 时按 updated_at 做后写覆盖：对端带过来的时间戳更新才落库，
        避免较早的副本把新内容冲掉。
        """
        note_id = str(data.get('id') or new_id())
        title = str(data.get('title') or '')
        content = str(data.get('content') or '')
        peer = str(data.get('peer') or '')
        images = _load_images(data.get('images'))
        updated_at = str(data.get('updated_at') or now_iso())

        existing = self.get_note(note_id)
        if existing and existing['updated_at'] > updated_at:
            return existing

        created_at = existing['created_at'] if existing else str(data.get('created_at') or now_iso())
        with self._lock:
            self._conn.execute(
                'INSERT INTO notes(id, title, content, created_at, updated_at, peer, images) '
                'VALUES(?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(id) DO UPDATE SET title = excluded.title, content = excluded.content, '
                'updated_at = excluded.updated_at, peer = excluded.peer, images = excluded.images',
                (note_id, title, content, created_at, updated_at, peer,
                 json.dumps(images, ensure_ascii=False)),
            )
            self._conn.commit()
        return self.get_note(note_id) or {}

    def delete_note(self, note_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute('DELETE FROM notes WHERE id = ?', (note_id,))
            self._conn.commit()
        return cur.rowcount > 0

    # ---------------- 文件 ----------------

    @staticmethod
    def _file_row(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            'id': row['id'],
            'name': row['name'],
            'size': row['size'],
            'sha256': row['sha256'],
            'created_at': row['created_at'],
            'direction': row['direction'],
            'peer': row['peer'],
        }

    def list_files(self, limit: int = 500,
                   direction: Optional[str] = None) -> List[Dict[str, Any]]:
        # role='note' 的是笔记引用图片，只在笔记里展示，不混进「文件」列表
        sql = "SELECT * FROM files WHERE role = ''"
        params: List[Any] = []
        if direction in ('in', 'out'):
            sql += ' AND direction = ?'
            params.append(direction)
        sql += ' ORDER BY created_at DESC LIMIT ?'
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._file_row(r) for r in rows]

    def save_root(self) -> Path:
        """收到文件的根目录（设置优先，其次是平台默认）"""
        return storage.resolve(self.get_setting('save_root'), self.root)

    def get_file(self, file_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute('SELECT * FROM files WHERE id = ?', (file_id,)).fetchone()
        return self._file_row(row) if row else None

    def file_path(self, file_id: str) -> Optional[Path]:
        """记录对应的实体文件。路径可以是收件目录里的任意位置。"""
        with self._lock:
            row = self._conn.execute(
                'SELECT stored_name, path FROM files WHERE id = ?', (file_id,)
            ).fetchone()
        if not row:
            return None
        if row['path']:
            path = Path(row['path'])
            if path.exists():
                return path
        # 迁移前的记录没有 path 字段，回退到旧的集中目录
        legacy = self.files_dir / row['stored_name']
        return legacy if legacy.exists() else None

    def save_stream(
        self,
        stream: BinaryIO,
        filename: str,
        size: int = 0,
        direction: str = 'in',
        peer: str = '',
        role: str = '',
    ) -> Dict[str, Any]:
        """把上传流写成文件并登记。

        边写边算 sha256，避免传完再读一遍磁盘。写入过程中断电或断连留下的
        半截文件会被删掉，不会进数据库。
        """
        file_id = new_id()
        directory = storage.ensure_category_dir(self.save_root(), filename, direction)
        target = storage.unique_target(directory, filename)

        digest = hashlib.sha256()
        written = 0
        try:
            with open(target, 'wb') as fh:
                while True:
                    chunk = stream.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    fh.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)
        except Exception:
            target.unlink(missing_ok=True)
            raise

        record = {
            'id': file_id,
            'name': target.name,
            'size': written or size,
            'sha256': digest.hexdigest(),
            'created_at': now_iso(),
            'direction': direction,
            'peer': peer,
            'path': str(target),
        }
        role = 'note' if role == 'note' else ''
        with self._lock:
            self._conn.execute(
                'INSERT INTO files(id, name, size, sha256, created_at, direction, peer, '
                'stored_name, path, role) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (file_id, record['name'], record['size'], record['sha256'],
                 record['created_at'], direction, peer, target.name, str(target), role),
            )
            self._conn.commit()
        return record

    def import_path(self, source: Path, direction: str = 'out', peer: str = '') -> Dict[str, Any]:
        """把本机已存在的文件纳入管理（用于「发出去了也留一份记录」）"""
        with open(source, 'rb') as fh:
            return self.save_stream(fh, source.name, direction=direction, peer=peer)

    def delete_file(self, file_id: str) -> bool:
        path = self.file_path(file_id)
        with self._lock:
            cur = self._conn.execute('DELETE FROM files WHERE id = ?', (file_id,))
            self._conn.commit()
        if path:
            path.unlink(missing_ok=True)
        return cur.rowcount > 0

    def stats(self) -> Dict[str, int]:
        with self._lock:
            notes = self._conn.execute('SELECT COUNT(*) AS c FROM notes').fetchone()['c']
            files = self._conn.execute(
                "SELECT COUNT(*) AS c FROM files WHERE role = ''").fetchone()['c']
            total = self._conn.execute(
                "SELECT COALESCE(SUM(size), 0) AS s FROM files WHERE role = ''").fetchone()['s']
        return {'notes': notes, 'files': files, 'bytes': total}


def default_device_name() -> str:
    """没设置过就用主机名，两台机器重名时界面上能看出来"""
    import platform
    import socket

    try:
        host = socket.gethostname() or 'device'
    except Exception:
        host = 'device'
    kind = '手机' if platform.system() == 'Linux' and 'ANDROID_ROOT' in __import__('os').environ else '电脑'
    return f'{host}-{kind}'
