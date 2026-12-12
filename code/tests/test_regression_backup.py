"""备份与恢复的回归测试：真实文件库、WAL 已提交数据与残留 WAL 清理。

对应 REQ-027「每日备份，发生存储故障时在 30 分钟内恢复最近备份，最多损失
备份后 24 小时数据」：备份必须是包含全部已提交数据的完整快照，恢复必须回到
备份时点的数据状态。

两个用例都用真实文件库（不用 :memory:）。临时目录按沙箱限制建在
lab04/.tmp 下：先用 tempfile.mkstemp 占一个唯一名字，删掉占位文件后
再用 os.makedirs 建目录，避开 mkdtemp 在 Windows 沙箱里按 0700 建目录
导致创建进程自己也无权写入的问题。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

import helpers as h
import pytest
from ledger.core.enums import Role, TransactionStatus

from ledger.infra.backup import backup_database, restore_database
from ledger.infra.db import Database
from ledger.infra.repositories import RepositorySet

# tests -> code -> repo -> lab04
_TMP_ROOT = Path(__file__).resolve().parents[3] / ".tmp"


def _new_temp_dir(tag: str) -> Path:
    """在 lab04/.tmp 下取唯一名字并建成目录。"""
    _TMP_ROOT.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f"regression-{tag}-", dir=str(_TMP_ROOT))
    os.close(descriptor)
    os.unlink(name)
    os.makedirs(name)
    return Path(name)


@pytest.fixture()
def temp_dir() -> Iterator[Callable[[str], Path]]:
    """按需创建临时目录，用例结束后尽力清理。"""
    created: list[Path] = []

    def make(tag: str) -> Path:
        root = _new_temp_dir(tag)
        created.append(root)
        return root

    yield make
    for root in created:
        shutil.rmtree(root, ignore_errors=True)


def _seed_ledger(repos: RepositorySet) -> tuple[object, object, object, object]:
    """建一套最小账本数据，返回（用户、账本、成员、类别）。"""
    user = h.add_user(repos, nickname="甲")
    ledger = h.add_ledger(repos, user, name="家庭账")
    member = h.add_member(repos, ledger, user, role=Role.OWNER)
    category = h.add_category(repos, ledger, name="餐饮")
    return user, ledger, member, category


def _add_expense(
    repos: RepositorySet,
    ledger: object,
    user: object,
    member: object,
    category: object,
    amount_cents: int,
) -> object:
    """在同一账本里记一笔只有甲承担的有效支出。"""
    return h.add_transaction(
        repos,
        ledger,
        user,
        member,
        amount_cents=amount_cents,
        category=category,
        status=TransactionStatus.EFFECTIVE,
        splits=[(member.member_id, amount_cents)],
    )


def _read_transactions(path: Path) -> tuple[list[str], list[tuple[str, int]]]:
    """用 sqlite3 直接读库，返回表名与交易行。"""
    connection = sqlite3.connect(str(path))
    try:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        if "transactions" not in tables:
            return tables, []
        rows = list(
            connection.execute("SELECT id, amount_cents FROM transactions ORDER BY amount_cents")
        )
        return tables, [(str(row[0]), int(row[1])) for row in rows]
    finally:
        connection.close()


def _integrity_ok(path: Path) -> bool:
    """打开数据库执行完整性检查，返回是否得到 ok。"""
    connection = sqlite3.connect(str(path))
    try:
        row = connection.execute("PRAGMA integrity_check").fetchone()
        return bool(row) and str(row[0]).lower() == "ok"
    finally:
        connection.close()


def test_backup_includes_committed_rows_still_in_wal(temp_dir) -> None:
    """文件库开着 WAL，写入 100 元后立刻备份，备份里应有交易表和这笔记录。"""
    root = temp_dir("backup-wal")
    db_path = root / "data" / "ledger.db"

    database = Database(str(db_path))
    database.migrate()
    try:
        repos = RepositorySet.build(database)
        user, ledger, member, category = _seed_ledger(repos)
        transaction = _add_expense(repos, ledger, user, member, category, 10000)

        journal_mode = database.fetchone("PRAGMA journal_mode")["journal_mode"]
        wal_path = Path(str(db_path) + "-wal")
        assert journal_mode.lower() == "wal", f"前置条件失败：journal_mode={journal_mode}"
        assert wal_path.exists() and wal_path.stat().st_size > 0, "前置条件失败：-wal 不存在或为空"
        wal_size = wal_path.stat().st_size

        backup = backup_database(db_path, root / "backups")
        tables, rows = _read_transactions(backup)
    finally:
        database.close()

    assert "transactions" in tables, (
        f"实际：备份文件 {backup.name} 只有 {backup.stat().st_size} 字节，"
        f"表={tables or '无'}；写入的 100 元已提交在 -wal（{wal_size} 字节）里，"
        "按 REQ-027 备份应是包含全部已提交数据的完整快照"
    )
    assert rows == [(transaction.transaction_id, 10000)], (
        f"实际：备份里的交易行={rows}，期望只有 100 元那条 "
        f"{transaction.transaction_id}；备份应包含 WAL 中的已提交数据"
    )
    assert _integrity_ok(backup), "备份文件未通过 PRAGMA integrity_check"


def test_restore_discards_wal_frames_written_after_backup(temp_dir) -> None:
    """恢复到一个残留 -wal/-shm 的崩溃目录后，只能看到备份时点的 100 元。"""
    root = temp_dir("restore-wal")
    db_path = root / "data" / "ledger.db"

    database = Database(str(db_path))
    database.migrate()
    repos = RepositorySet.build(database)
    user, ledger, member, category = _seed_ledger(repos)
    before = _add_expense(repos, ledger, user, member, category, 10000)

    # 先 checkpoint，让备份点的主库自包含，排除“备份本身不完整”的干扰
    database.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    backup = backup_database(db_path, root / "backups")
    _, backup_rows = _read_transactions(backup)
    assert backup_rows == [(before.transaction_id, 10000)], (
        f"前置条件失败：备份里应只有 100 元那条，实际 {backup_rows}"
    )

    # 备份点之后又写入 200 元，模拟备份之后的新记录
    after = _add_expense(repos, ledger, user, member, category, 20000)

    # 模拟崩溃现场：主库连同 -wal/-shm 一起留在目录里，且没有活动连接
    crash_dir = root / "crash"
    crash_dir.mkdir()
    for suffix in ("", "-wal", "-shm"):
        source = Path(str(db_path) + suffix)
        if source.exists():
            shutil.copy2(source, crash_dir / f"ledger.db{suffix}")
    database.close()

    restored = restore_database(backup, crash_dir / "ledger.db")
    assert restored == crash_dir / "ledger.db"

    leftovers = sorted(path.name for path in crash_dir.iterdir())
    tables, rows = _read_transactions(restored)
    assert rows == [(before.transaction_id, 10000)], (
        f"实际：恢复后查到 {len(rows)} 条交易 {rows}（表={tables[:3]}…），"
        f"备份点之后写入的 200 元记录 {after.transaction_id} 又被重放回来；"
        f"恢复目录内容={leftovers}；按 REQ-027，恢复应回到备份时点的数据状态，"
        "最多损失备份后的数据"
    )
    assert not any(name in {"ledger.db-wal", "ledger.db-shm"} for name in leftovers), (
        f"实际：恢复后目录里仍有 {leftovers}；残留 WAL 会在下次打开时被重放，"
        "把备份点之后的数据带回来"
    )
    assert any(path.name.endswith(".bak") for path in crash_dir.iterdir()), (
        f"实际：恢复后没有保留原库的 .bak，内容={leftovers}"
    )
    assert _integrity_ok(restored), "恢复后的数据库未通过 PRAGMA integrity_check"
