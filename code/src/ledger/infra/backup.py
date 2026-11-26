"""数据库备份与恢复：单文件复制、备份清单与恢复前校验（REQ-027）。"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

SQLITE_HEADER = b"SQLite format 3\x00"


@dataclass(frozen=True)
class BackupInfo:
    """一份备份文件的时间、大小与路径。"""

    path: Path
    created_at: datetime
    size: int

    @property
    def age_hours(self) -> float:
        """备份距现在的小时数，用于判断是否超过 24 小时。"""
        return (datetime.now() - self.created_at).total_seconds() / 3600


def backup_database(source: str | Path = "data/ledger.db", target_dir: str | Path = "backups") -> Path:
    """复制数据库到备份目录，文件名带时间戳。"""
    source_path = Path(source)
    if not source_path.exists():
        raise FileNotFoundError(f"数据库不存在：{source_path}")
    folder = Path(target_dir)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = folder / f"ledger-{stamp}.db"
    shutil.copy2(source_path, target)
    return target


def list_backups(target_dir: str | Path = "backups") -> list[BackupInfo]:
    """按时间倒序列出备份文件。"""
    folder = Path(target_dir)
    if not folder.exists():
        return []
    items: list[BackupInfo] = []
    for path in folder.glob("ledger-*.db"):
        stat = path.stat()
        items.append(
            BackupInfo(
                path=path,
                created_at=datetime.fromtimestamp(stat.st_mtime),
                size=stat.st_size,
            )
        )
    items.sort(key=lambda item: item.created_at, reverse=True)
    return items


def restore_database(backup: str | Path, target: str | Path = "data/ledger.db") -> Path:
    """把备份复制回数据库位置，先校验 SQLite 文件头，原库另存为 .bak。"""
    backup_path = Path(backup)
    if not backup_path.exists():
        raise FileNotFoundError(f"备份不存在：{backup_path}")
    with backup_path.open("rb") as handle:
        header = handle.read(len(SQLITE_HEADER))
    if header != SQLITE_HEADER:
        raise ValueError("备份文件不是有效的 SQLite 数据库")
    target_path = Path(target)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(target_path, target_path.with_suffix(f".{stamp}.bak"))
    shutil.copy2(backup_path, target_path)
    return target_path
