"""支撑仓储：操作日志、幂等记录、附件。"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from ..core.clock import now
from ..core.errors import BusinessError, ErrorCode
from ..domain.readmodel import IdempotencyRecord, OperationLog
from ..domain.transaction import Attachment
from .db import from_iso, to_iso
from .repositories_base import Repository, as_int, as_text


def _log_from_row(row: object) -> OperationLog:
    return OperationLog(
        log_id=row["id"],
        actor_id=row["actor_id"],
        action=row["action"],
        target_type=as_text(row["target_type"]),
        target_id=as_text(row["target_id"]),
        result=as_text(row["result"], "SUCCESS"),
        ledger_id=row["ledger_id"],
        before=row["before"],
        after=row["after"],
        reason=as_text(row["reason"]),
        trace_id=as_text(row["trace_id"]),
        created_at=from_iso(row["created_at"]),
    )


def _idempotency_from_row(row: object) -> IdempotencyRecord:
    return IdempotencyRecord(
        scope=row["scope"],
        request_key=row["request_key"],
        request_hash=row["request_hash"],
        result_ref=row["result_ref"],
        created_at=from_iso(row["created_at"]),
        expires_at=from_iso(row["expires_at"]),
    )


def _attachment_from_row(row: object) -> Attachment:
    return Attachment(
        attachment_id=row["id"],
        owner_type=row["owner_type"],
        owner_id=row["owner_id"],
        object_key=row["object_key"],
        mime_type=as_text(row["mime_type"]),
        size=as_int(row["size"]),
        uploaded_by=row["uploaded_by"],
        created_at=from_iso(row["created_at"]),
    )


class OperationLogRepository(Repository):
    """操作日志仓储，支持按账本、时间、操作者、对象与结果筛选。"""

    def add(self, log: OperationLog) -> None:
        with self.guard("日志标识重复", "log_id"):
            self.insert(
                "operation_logs",
                {
                    "id": log.log_id,
                    "actor_id": log.actor_id,
                    "ledger_id": log.ledger_id,
                    "action": log.action,
                    "target_type": log.target_type,
                    "target_id": log.target_id,
                    "result": log.result,
                    "before": log.before,
                    "after": log.after,
                    "reason": log.reason,
                    "trace_id": log.trace_id,
                    "created_at": to_iso(log.created_at),
                },
            )

    def query(
        self,
        ledger_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        actor_id: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        result: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[OperationLog]:
        clauses: list[str] = []
        params: dict[str, object] = {}
        if ledger_id is not None:
            clauses.append("ledger_id = :ledger_id")
            params["ledger_id"] = ledger_id
        if date_from is not None:
            clauses.append("created_at >= :date_from")
            params["date_from"] = f"{date_from.isoformat()}T00:00:00"
        if date_to is not None:
            clauses.append("created_at < :date_to")
            params["date_to"] = f"{(date_to + timedelta(days=1)).isoformat()}T00:00:00"
        if actor_id is not None:
            clauses.append("actor_id = :actor_id")
            params["actor_id"] = actor_id
        if target_type is not None:
            clauses.append("target_type = :target_type")
            params["target_type"] = target_type
        if target_id is not None:
            clauses.append("target_id = :target_id")
            params["target_id"] = target_id
        if result is not None:
            clauses.append("result = :result")
            params["result"] = result

        sql = "SELECT * FROM operation_logs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC, id DESC"
        if limit is not None:
            if limit <= 0:
                raise BusinessError(ErrorCode.E_VALIDATION, "分页大小必须为正", "limit")
            sql += " LIMIT :limit OFFSET :offset"
            params["limit"] = limit
            params["offset"] = max(offset, 0)
        elif offset:
            sql += " LIMIT -1 OFFSET :offset"
            params["offset"] = offset
        return [_log_from_row(row) for row in self.db.fetchall(sql, params)]

    def purge_before(self, moment: datetime) -> None:
        """清理指定时间之前的日志，用于归档。"""
        self.db.execute("DELETE FROM operation_logs WHERE created_at < ?", (to_iso(moment),))


class IdempotencyRepository(Repository):
    """幂等记录仓储，(scope, request_key) 主键唯一。"""

    def get(self, scope: str, request_key: str) -> IdempotencyRecord | None:
        row = self.db.fetchone(
            "SELECT * FROM idempotency_records WHERE scope = ? AND request_key = ?",
            (scope, request_key),
        )
        return _idempotency_from_row(row) if row else None

    def put(self, record: IdempotencyRecord) -> None:
        with self.guard("重复的请求键", "request_key", code=ErrorCode.E_IDEMPOTENT):
            self.insert(
                "idempotency_records",
                {
                    "scope": record.scope,
                    "request_key": record.request_key,
                    "request_hash": record.request_hash,
                    "result_ref": record.result_ref,
                    "created_at": to_iso(record.created_at),
                    "expires_at": to_iso(record.expires_at),
                },
            )

    def delete(self, scope: str, request_key: str) -> None:
        """删除一条幂等记录，主要用于过期清理。"""
        self.db.execute(
            "DELETE FROM idempotency_records WHERE scope = ? AND request_key = ?",
            (scope, request_key),
        )

    def purge_expired(self, at: datetime | None = None) -> int:
        """清理过期记录，返回删除行数。"""
        cursor = self.db.execute(
            "DELETE FROM idempotency_records WHERE expires_at < ?",
            (to_iso(at or now()),),
        )
        return cursor.rowcount


class AttachmentRepository(Repository):
    """附件仓储，文件内容不在库内。"""

    def add(self, attachment: Attachment) -> None:
        with self.guard("附件标识重复", "attachment_id"):
            self.insert(
                "attachments",
                {
                    "id": attachment.attachment_id,
                    "owner_type": attachment.owner_type,
                    "owner_id": attachment.owner_id,
                    "object_key": attachment.object_key,
                    "mime_type": attachment.mime_type,
                    "size": attachment.size,
                    "uploaded_by": attachment.uploaded_by,
                    "created_at": to_iso(attachment.created_at),
                },
            )

    def by_id(self, attachment_id: str) -> Attachment | None:
        row = self.db.fetchone("SELECT * FROM attachments WHERE id = ?", (attachment_id,))
        return _attachment_from_row(row) if row else None

    def list_by_owner(self, owner_type: str, owner_id: str) -> list[Attachment]:
        rows = self.db.fetchall(
            "SELECT * FROM attachments WHERE owner_type = ? AND owner_id = ? "
            "ORDER BY created_at, id",
            (owner_type, owner_id),
        )
        return [_attachment_from_row(row) for row in rows]
