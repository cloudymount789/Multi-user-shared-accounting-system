"""退款仓储：退款记录与按成员分配明细。"""

from __future__ import annotations

from ..core.enums import RefundStatus
from ..core.errors import BusinessError, ErrorCode
from ..domain.refund import Refund, RefundAllocation
from .db import from_date_iso, from_iso, to_date_iso, to_iso
from .repositories_base import Repository, as_int


def _refund_from_row(row: object) -> Refund:
    return Refund(
        refund_id=row["id"],
        ledger_id=row["ledger_id"],
        original_transaction_id=row["original_transaction_id"],
        payer_id=row["payer_id"],
        payer_member_id=row["payer_member_id"],
        recorder_id=row["recorder_id"],
        refund_no=as_int(row["refund_no"], 1),
        amount_cents=as_int(row["amount_cents"]),
        received_at=from_date_iso(row["received_at"]),
        status=RefundStatus(row["status"]),
        idempotency_key=row["idempotency_key"],
        version=as_int(row["version"], 1),
        created_at=from_iso(row["created_at"]),
    )


def _allocation_from_row(row: object) -> RefundAllocation:
    return RefundAllocation(
        allocation_id=row["id"],
        refund_id=row["refund_id"],
        member_id=row["member_id"],
        amount_cents=as_int(row["amount_cents"]),
        refundable_before=as_int(row["refundable_before"]),
    )


class RefundRepository(Repository):
    """退款仓储，idempotency_key 唯一，(original_transaction_id, refund_no) 唯一。"""

    def add(self, refund: Refund) -> None:
        with self.guard("退款幂等键或退款序号重复", "idempotency_key"):
            self.insert(
                "refunds",
                {
                    "id": refund.refund_id,
                    "ledger_id": refund.ledger_id,
                    "original_transaction_id": refund.original_transaction_id,
                    "payer_id": refund.payer_id,
                    "payer_member_id": refund.payer_member_id,
                    "recorder_id": refund.recorder_id,
                    "refund_no": refund.refund_no,
                    "amount_cents": refund.amount_cents,
                    "received_at": to_date_iso(refund.received_at),
                    "status": str(refund.status),
                    "idempotency_key": refund.idempotency_key,
                    "version": refund.version,
                    "created_at": to_iso(refund.created_at),
                },
            )

    def by_id(self, refund_id: str, with_allocations: bool = False) -> Refund | None:
        row = self.db.fetchone("SELECT * FROM refunds WHERE id = ?", (refund_id,))
        if not row:
            return None
        refund = _refund_from_row(row)
        if with_allocations:
            refund.allocations = self.allocations(refund_id)
        return refund

    def update(self, refund: Refund, expected_version: int) -> None:
        new_version = self.update_versioned(
            "refunds",
            refund.refund_id,
            expected_version,
            {
                "amount_cents": refund.amount_cents,
                "received_at": to_date_iso(refund.received_at),
                "status": str(refund.status),
            },
        )
        refund.version = new_version

    def list_by_original(
        self, transaction_id: str, status: RefundStatus | str | None = None
    ) -> list[Refund]:
        sql = "SELECT * FROM refunds WHERE original_transaction_id = ?"
        params: list[object] = [transaction_id]
        if status is not None:
            sql += " AND status = ?"
            params.append(str(status))
        sql += " ORDER BY refund_no, created_at"
        return [_refund_from_row(row) for row in self.db.fetchall(sql, params)]

    def allocations(self, refund_id: str) -> list[RefundAllocation]:
        rows = self.db.fetchall(
            "SELECT a.* FROM refund_allocations a JOIN ledger_members m ON m.id = a.member_id "
            "WHERE a.refund_id = ? ORDER BY m.join_seq, a.id",
            (refund_id,),
        )
        return [_allocation_from_row(row) for row in rows]

    def add_allocations(
        self, refund_id: str, allocations: list[RefundAllocation]
    ) -> None:
        if not allocations:
            return
        total = 0
        rows = []
        for allocation in allocations:
            if allocation.refund_id != refund_id:
                raise BusinessError(
                    ErrorCode.E_VALIDATION, "分配归属与退款不一致", "refund_id"
                )
            total += allocation.amount_cents
            rows.append(
                {
                    "id": allocation.allocation_id,
                    "refund_id": refund_id,
                    "member_id": allocation.member_id,
                    "amount_cents": allocation.amount_cents,
                    "refundable_before": allocation.refundable_before,
                }
            )
        refund = self.by_id(refund_id)
        if refund is not None and total != refund.amount_cents:
            raise BusinessError(
                ErrorCode.E_VALIDATION,
                f"分配合计 {total} 分与退款额 {refund.amount_cents} 分不一致",
                "allocations",
            )
        with self.guard("同一成员不能重复分配", "member_id"):
            self.db.executemany(
                "INSERT INTO refund_allocations "
                "(id, refund_id, member_id, amount_cents, refundable_before) "
                "VALUES (:id, :refund_id, :member_id, :amount_cents, :refundable_before)",
                rows,
            )

    def replace_allocations(self, refund_id: str, allocations: list[RefundAllocation]) -> None:
        """整体替换一笔退款的分配行，供更正与重提使用。"""
        with self.db.transaction():
            self.db.execute(
                "DELETE FROM refund_allocations WHERE refund_id = ?", (refund_id,)
            )
            self.add_allocations(refund_id, allocations)

    def effective_allocations(self, transaction_id: str) -> list[RefundAllocation]:
        rows = self.db.fetchall(
            "SELECT a.* FROM refund_allocations a "
            "JOIN refunds r ON r.id = a.refund_id "
            "JOIN ledger_members m ON m.id = a.member_id "
            "WHERE r.original_transaction_id = ? AND r.status = 'EFFECTIVE' "
            "ORDER BY r.refund_no, m.join_seq, a.id",
            (transaction_id,),
        )
        return [_allocation_from_row(row) for row in rows]

    def next_refund_no(self, transaction_id: str) -> int:
        """返回该原支出现有退款序号的最大值加一。"""
        row = self.db.fetchone(
            "SELECT COALESCE(MAX(refund_no), 0) AS max_no FROM refunds "
            "WHERE original_transaction_id = ?",
            (transaction_id,),
        )
        return as_int(row["max_no"], 0) + 1
