"""基础设施层：SQLite 建库、仓储实现、幂等、附件存储与演示数据。

对应 M12 持久化模块；上层通过 RepositorySet 与端口使用这里的实现。
"""

from .attachments import LocalAttachmentStorage
from .db import Database, from_date_iso, from_iso, to_date_iso, to_iso
from .idempotency import IdempotencyGuard, stable_hash
from .repositories import RepositorySet
from .seed import DEMO_PASSWORD, SeedResult, seed_demo

__all__ = [
    "DEMO_PASSWORD",
    "Database",
    "IdempotencyGuard",
    "LocalAttachmentStorage",
    "RepositorySet",
    "SeedResult",
    "from_date_iso",
    "from_iso",
    "seed_demo",
    "stable_hash",
    "to_date_iso",
    "to_iso",
]
