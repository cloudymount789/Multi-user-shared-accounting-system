"""pytest 公共夹具：每个用例独立的内存库与仓储集合。"""

from __future__ import annotations

import os

# PySide6 离屏渲染：Windows 下必须显式指向系统字体目录，否则文字渲染为方块；
# 其他平台沿用系统默认字体目录，避免 CI 上指向不存在的路径
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from collections.abc import Iterator

import pytest

from ledger.infra.db import Database
from ledger.infra.repositories import RepositorySet


@pytest.fixture()
def db() -> Iterator[Database]:
    """内存数据库，建库后交给用例，结束后关闭连接。"""
    database = Database(":memory:")
    database.migrate()
    try:
        yield database
    finally:
        database.close()


@pytest.fixture()
def repos(db: Database) -> RepositorySet:
    """基于 db 夹具的仓储集合。"""
    return RepositorySet.build(db)
