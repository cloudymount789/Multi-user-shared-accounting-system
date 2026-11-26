"""仓储基类与通用行映射工具。

各聚合同仓储只负责 SQL 与 dataclass 之间的转换，业务规则留在领域层。
唯一约束与外键冲突统一转换为 BusinessError，避免 sqlite3 异常泄漏到服务层。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator, Mapping

from ..core.errors import BusinessError, ErrorCode
from .db import Database

Rows = list[sqlite3.Row]


class Repository:
    """仓储基类，持有数据库连接并提供增删改的通用实现。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    @contextmanager
    def guard(
        self,
        message: str,
        field: str | None = None,
        code: str = ErrorCode.E_VALIDATION,
    ) -> Iterator[None]:
        """捕获完整性约束错误，转换为带错误码的业务异常。"""
        try:
            yield
        except sqlite3.IntegrityError as exc:
            text = str(exc)
            if "FOREIGN KEY" in text:
                raise BusinessError(
                    ErrorCode.E_VALIDATION, f"{message}：关联对象不存在", field
                ) from exc
            if "UNIQUE" in text or "PRIMARY KEY" in text:
                raise BusinessError(code, message, field) from exc
            raise BusinessError(ErrorCode.E_VALIDATION, message, field) from exc

    def insert(self, table: str, values: Mapping[str, object]) -> None:
        """按列名插入一行，列顺序由字典键顺序决定。"""
        columns = list(values)
        placeholders = ", ".join(f":{column}" for column in columns)
        sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})"
        self.db.execute(sql, dict(values))

    def update_plain(self, table: str, row_id: str, values: Mapping[str, object]) -> None:
        """更新无版本列的普通表，未命中抛 E_NOT_FOUND。"""
        assignments = ", ".join(f"{column} = :{column}" for column in values)
        sql = f"UPDATE {table} SET {assignments} WHERE id = :row_id"
        cursor = self.db.execute(sql, {**values, "row_id": row_id})
        if cursor.rowcount == 0:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "记录不存在", "id")

    def update_versioned(
        self,
        table: str,
        row_id: str,
        expected_version: int,
        values: Mapping[str, object],
        message: str = "数据已被其他操作修改，请刷新后重试",
    ) -> int:
        """带版本条件的更新，影响 0 行抛 E_CONFLICT，返回新版本号。"""
        if isinstance(expected_version, bool) or not isinstance(expected_version, int):
            raise BusinessError(ErrorCode.E_VALIDATION, "版本号必须是整数", "expected_version")
        assignments = ", ".join(f"{column} = :{column}" for column in values)
        next_version = expected_version + 1
        sql = (
            f"UPDATE {table} SET {assignments}, version = :next_version "
            "WHERE id = :row_id AND version = :expected_version"
        )
        cursor = self.db.execute(
            sql,
            {
                **values,
                "row_id": row_id,
                "next_version": next_version,
                "expected_version": expected_version,
            },
        )
        if cursor.rowcount == 0:
            raise BusinessError(ErrorCode.E_CONFLICT, message, "version")
        return next_version


def as_int(value: object, default: int = 0) -> int:
    """把数据库值转换为整数，空值取默认值。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    return int(value)


def as_bool(value: object) -> bool:
    """把 0/1 列转换为布尔值。"""
    return bool(as_int(value))


def as_text(value: object, default: str = "") -> str:
    """把数据库值转换为文本，保留空字符串语义。"""
    return default if value is None else str(value)
