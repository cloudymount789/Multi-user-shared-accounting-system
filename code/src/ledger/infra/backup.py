"""数据库备份与恢复：在线备份接口、残留 WAL 清理与完整性校验（REQ-027）。"""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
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


def _integrity_ok(path: Path, *, immutable: bool = False) -> bool:
    """打开数据库执行完整性检查，返回是否得到 ok。

    immutable 用于检查刚生成、不会被写入的备份文件；以只读且忽略日志的
    方式打开，避免校验动作在备份目录里留下 -wal/-shm。
    """
    uri = path.resolve().as_uri()
    if immutable:
        uri += "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as connection:
        row = connection.execute("PRAGMA integrity_check").fetchone()
    return bool(row) and str(row[0]).lower() == "ok"


def _remove_sidecars(path: Path) -> None:
    """删除数据库旁的 -wal/-shm/-journal，避免残留帧在下次打开时被重放。"""
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            Path(str(path) + suffix).unlink()
        except FileNotFoundError:
            pass


def backup_database(source: str | Path = "data/ledger.db", target_dir: str | Path = "backups") -> Path:
    """用 SQLite 在线备份接口生成包含全部已提交数据的快照。

    在线备份会读取 WAL 中的已提交内容，目标文件是完整一致的单文件快照。
    备份完成后校验目标文件能打开且 integrity_check 为 ok；校验失败时
    删除半成品并抛错，不把坏备份当成成功结果交给调用方。
    """
    source_path = Path(source)
    if not source_path.exists():
        raise FileNotFoundError(f"数据库不存在：{source_path}")
    folder = Path(target_dir)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = folder / f"ledger-{stamp}.db"
    serial = 2
    while target.exists():
        target = folder / f"ledger-{stamp}-{serial}.db"
        serial += 1

    try:
        with closing(sqlite3.connect(str(source_path), timeout=5.0)) as source_connection:
            with closing(sqlite3.connect(str(target))) as target_connection:
                source_connection.backup(target_connection)
        if not _integrity_ok(target, immutable=True):
            raise RuntimeError(f"备份完整性校验未通过：{target}")
    except BaseException:
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        raise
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


def _checkpoint_and_release(path: Path) -> None:
    """覆盖前把目标库切到可安全复制的状态，并确认没有其他连接占用。

    先做 wal_checkpoint(TRUNCATE)，把日志里的已提交内容并回主库；返回值
    里的 busy 非零说明还有连接持有日志，此时取消恢复。目标库已经损坏到
    连 PRAGMA 都执行不了时继续覆盖，因为它本来就不能再用，原文件仍会
    另存为 .bak。
    """
    try:
        connection = sqlite3.connect(str(path), timeout=5.0)
    except sqlite3.Error:
        return
    try:
        row = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if row and int(row[0]) != 0:
            raise RuntimeError(f"数据库仍被其他连接占用，已取消恢复：{path}")
    except sqlite3.OperationalError as exc:
        raise RuntimeError(f"无法独占数据库，已取消恢复：{path}") from exc
    except sqlite3.DatabaseError:
        pass
    finally:
        connection.close()


def restore_database(backup: str | Path, target: str | Path = "data/ledger.db") -> Path:
    """把备份恢复到数据库位置，先校验备份，清理残留 WAL，再校验恢复结果。

    覆盖前把主库 checkpoint 到可复制状态并把原库另存为 .bak；覆盖后显式
    删除同目录的 -wal/-shm，最后打开目标库做 integrity_check，防止残留
    日志把备份点之后的数据重放回来。
    """
    backup_path = Path(backup)
    if not backup_path.exists():
        raise FileNotFoundError(f"备份不存在：{backup_path}")
    with backup_path.open("rb") as handle:
        header = handle.read(len(SQLITE_HEADER))
    if header != SQLITE_HEADER:
        raise ValueError("备份文件不是有效的 SQLite 数据库")
    if not _integrity_ok(backup_path, immutable=True):
        raise ValueError("备份文件未通过完整性校验，不能用于恢复")

    target_path = Path(target)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists():
        _checkpoint_and_release(target_path)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(target_path, target_path.with_suffix(f".{stamp}.bak"))
    _remove_sidecars(target_path)
    shutil.copy2(backup_path, target_path)
    try:
        if not _integrity_ok(target_path):
            raise RuntimeError(f"恢复后的数据库未通过完整性校验：{target_path}")
    finally:
        _remove_sidecars(target_path)
    return target_path
