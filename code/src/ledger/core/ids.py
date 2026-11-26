"""标识生成。"""

from __future__ import annotations

import uuid


def new_id() -> str:
    """生成 32 位十六进制标识，对应架构约定的 uuid4 hex。"""
    return uuid.uuid4().hex
