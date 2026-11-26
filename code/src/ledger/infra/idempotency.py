"""幂等写入辅助。

架构文档第 2、10 节：写操作可带 idempotency_key，同键同内容视为重复提交，
同键不同内容同样拒绝并抛 E_IDEMPOTENT。记录由 IdempotencyRepository 落库，
唯一约束是最后一道防线。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Mapping

from ..core.clock import now
from ..core.errors import BusinessError, ErrorCode
from ..domain.ports import IdempotencyRepository
from ..domain.readmodel import IdempotencyRecord


def stable_hash(payload: object) -> str:
    """对请求内容做稳定摘要，字典按键排序后序列化。"""
    if isinstance(payload, bytes):
        return hashlib.sha256(payload).hexdigest()
    if isinstance(payload, str):
        text = payload
    elif isinstance(payload, Mapping):
        text = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    else:
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class IdempotencyGuard:
    """按范围管理请求键，供服务层在写操作前后调用。"""

    repository: IdempotencyRepository
    scope: str
    ttl_hours: int = 24

    def _key(self, request_key: str | None) -> str | None:
        if request_key is None:
            return None
        key = request_key.strip()
        if not key:
            raise BusinessError(ErrorCode.E_VALIDATION, "幂等键不能为空", "idempotency_key")
        return key

    def replay(self, request_key: str | None, payload: object) -> IdempotencyRecord | None:
        """命中同键同内容时返回旧记录；同键不同内容抛 E_IDEMPOTENT。"""
        key = self._key(request_key)
        if key is None:
            return None
        record = self.repository.get(self.scope, key)
        if record is None:
            return None
        if record.request_hash != stable_hash(payload):
            raise BusinessError(
                ErrorCode.E_IDEMPOTENT, "相同请求键对应不同请求内容", "idempotency_key"
            )
        return record

    def ensure_new(self, request_key: str | None, payload: object) -> None:
        """确认没有重复请求，已存在则抛 E_IDEMPOTENT。"""
        record = self.replay(request_key, payload)
        if record is not None:
            raise BusinessError(ErrorCode.E_IDEMPOTENT, "重复提交，请勿重复操作", "idempotency_key")

    def remember(
        self, request_key: str | None, payload: object, result_ref: str | None
    ) -> IdempotencyRecord | None:
        """记录请求键与首次结果，供后续重复提交识别。"""
        key = self._key(request_key)
        if key is None:
            return None
        record = IdempotencyRecord(
            scope=self.scope,
            request_key=key,
            request_hash=stable_hash(payload),
            result_ref=result_ref,
            expires_at=now() + timedelta(hours=self.ttl_hours),
        )
        self.repository.put(record)
        return record
