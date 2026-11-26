"""SQLite 连接、建库与事务管理。

架构文档第 5 节：单文件库、启动自动建库、写操作在事务内完成。
本模块只处理连接与通用执行，不包含任何业务 SQL。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Iterator, Sequence

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def to_iso(value: datetime | None) -> str | None:
    """把时间转换为 ISO 文本，保留微秒以保证排序稳定。"""
    if value is None:
        return None
    return value.isoformat(sep="T", timespec="microseconds")


def from_iso(text: str | None) -> datetime | None:
    """把 ISO 文本解析回 datetime，空值返回 None。"""
    if text is None or text == "":
        return None
    return datetime.fromisoformat(text)


def to_date_iso(value: date | None) -> str | None:
    """把业务日期转换为 ISO 文本。"""
    if value is None:
        return None
    return value.isoformat()


def from_date_iso(text: str | None) -> date | None:
    """把 ISO 文本解析回 date，空值返回 None。"""
    if text is None or text == "":
        return None
    return date.fromisoformat(text)


class Database:
    """SQLite 数据库封装，支持内存库与文件库。

    连接默认开启外键约束；文件库额外开启 WAL 与忙等超时。
    事务支持嵌套，内层使用 SAVEPOINT，避免服务层组合调用时重复提交。
    """

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        self._connection: sqlite3.Connection | None = None
        self._depth = 0

    @property
    def is_memory(self) -> bool:
        """判断是否为内存库，内存库跳过 WAL 设置。"""
        return self.path == ":memory:" or "mode=memory" in self.path

    def connect(self) -> sqlite3.Connection:
        """建立或复用连接，返回带 Row 工厂的连接对象。"""
        if self._connection is None:
            if not self.is_memory:
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.path, isolation_level=None)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            if not self.is_memory:
                connection.execute("PRAGMA journal_mode = WAL")
            self._connection = connection
        return self._connection

    def migrate(self) -> None:
        """执行建库脚本，脚本使用 IF NOT EXISTS 可重复执行。"""
        connection = self.connect()
        sql = _SCHEMA_PATH.read_text(encoding="utf-8")
        connection.executescript(sql)
        connection.execute("PRAGMA user_version = 1")

    @contextmanager
    def transaction(self) -> Iterator["Database"]:
        """事务上下文，异常回滚，内层嵌套用 SAVEPOINT 隔离。"""
        connection = self.connect()
        depth = self._depth
        savepoint = f"sp_{depth}"
        if depth == 0:
            connection.execute("BEGIN IMMEDIATE")
        else:
            connection.execute(f"SAVEPOINT {savepoint}")
        self._depth += 1
        try:
            yield self
        except BaseException:
            self._depth -= 1
            if depth == 0:
                connection.execute("ROLLBACK")
            else:
                connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                connection.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise
        else:
            self._depth -= 1
            if depth == 0:
                connection.execute("COMMIT")
            else:
                connection.execute(f"RELEASE SAVEPOINT {savepoint}")

    def execute(self, sql: str, params: Sequence[object] | dict[str, object] = ()) -> sqlite3.Cursor:
        """执行单条 SQL，返回游标。"""
        return self.connect().execute(sql, params)

    def executemany(
        self, sql: str, params_list: Sequence[Sequence[object] | dict[str, object]]
    ) -> sqlite3.Cursor:
        """批量执行 SQL。"""
        return self.connect().executemany(sql, params_list)

    def fetchone(
        self, sql: str, params: Sequence[object] | dict[str, object] = ()
    ) -> sqlite3.Row | None:
        """查询单行。"""
        return self.execute(sql, params).fetchone()

    def fetchall(
        self, sql: str, params: Sequence[object] | dict[str, object] = ()
    ) -> list[sqlite3.Row]:
        """查询多行。"""
        return list(self.execute(sql, params).fetchall())

    def table_names(self) -> list[str]:
        """列出用户表名，供自检与测试使用。"""
        rows = self.fetchall(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
        return [row["name"] for row in rows]

    def close(self) -> None:
        """关闭连接。"""
        if self._connection is not None:
            self._connection.close()
            self._connection = None
            self._depth = 0

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()
