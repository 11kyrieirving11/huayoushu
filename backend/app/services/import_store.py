"""上传文件的临时保管（只在内存里，不落磁盘）。

为什么放内存：
- 需求要求"默认不长期保存原始上传文件"，内存最省事——进程一停就没了；
- 单用户本地原型，一次只处理一两个文件，5 MB 上限下内存完全够用；
- 不给攻击者留下"往磁盘写文件"的路径。

同时限制文件个数与存活时间，避免连续上传把内存吃满。
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

TTL_SECONDS = 30 * 60  # 半小时没人用就丢掉
MAX_FILES = 4  # 同时最多留 4 个文件（够"重新传一份"的对比需求）


@dataclass
class StoredFile:
    file_id: str
    filename: str
    data: bytes
    sha256: str
    size_bytes: int
    created_at: float
    meta: dict[str, Any] = field(default_factory=dict)
    owner_id: int | None = None  # 上传者；None 只可能是 development 单人模式

    def expired(self, now: float | None = None) -> bool:
        return ((now or time.time()) - self.created_at) > TTL_SECONDS


_lock = threading.Lock()
_files: dict[str, StoredFile] = {}


def _purge_locked(now: float) -> None:
    for file_id in [key for key, item in _files.items() if item.expired(now)]:
        _files.pop(file_id, None)
    if len(_files) > MAX_FILES:
        # 按创建时间淘汰最旧的，保留最近上传的
        ordered = sorted(_files.values(), key=lambda item: item.created_at)
        for item in ordered[: len(_files) - MAX_FILES]:
            _files.pop(item.file_id, None)


def put(
    data: bytes,
    filename: str,
    sha256: str,
    meta: dict[str, Any] | None = None,
    owner_id: int | None = None,
) -> StoredFile:
    now = time.time()
    with _lock:
        _purge_locked(now)
        file_id = uuid.uuid4().hex[:16]
        stored = StoredFile(
            file_id=file_id,
            filename=filename,
            data=data,
            sha256=sha256,
            size_bytes=len(data),
            created_at=now,
            meta=meta or {},
            owner_id=owner_id,
        )
        _files[file_id] = stored
        return stored


def get(file_id: str, owner_id: int | None = None) -> StoredFile | None:
    """按上传者取文件：别人的 file_id 一律当作"不存在"，不泄露它到底有没有。"""
    with _lock:
        _purge_locked(time.time())
        item = _files.get((file_id or "").strip())
        if item is None or item.expired():
            if item is not None:
                _files.pop(item.file_id, None)
            return None
        if item.owner_id != owner_id:
            return None
        return item


def drop(file_id: str, owner_id: int | None = None) -> bool:
    with _lock:
        item = _files.get((file_id or "").strip())
        if item is None or item.owner_id != owner_id:
            return False
        _files.pop(item.file_id, None)
        return True


def clear_all() -> int:
    with _lock:
        count = len(_files)
        _files.clear()
        return count


def stats(owner_id: int | None = None) -> dict[str, Any]:
    with _lock:
        _purge_locked(time.time())
        mine = [item for item in _files.values() if item.owner_id == owner_id]
        return {
            "count": len(mine),
            "files": [
                {
                    "file_id": item.file_id,
                    "filename": item.filename,
                    "size_bytes": item.size_bytes,
                    "age_seconds": int(time.time() - item.created_at),
                }
                for item in _files.values()
            ],
            "ttl_seconds": TTL_SECONDS,
            "max_files": MAX_FILES,
        }
