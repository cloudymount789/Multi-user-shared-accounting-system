"""结算仓储：结算方案、转账建议、快照、还款、确认与往来差额。"""

from __future__ import annotations

from ..core.enums import (
    AdjustmentStatus,
    AdjustmentType,
    RepaymentStatus,
    SettlementStatus,
)
from ..domain.settlement import (
    BalanceAdjustment,
    ReceiptConfirmation,
    Repayment,
    Settlement,
    SettlementItem,
    SettlementSnapshot,
)
from .db import from_iso, to_iso
from .repositories_base import Repository, as_int, as_text


def _settlement_from_row(row: object) -> Settlement:
    return Settlement(
        settlement_id=row["id"],
        ledger_id=row["ledger_id"],
        created_by=row["created_by"],
        status=SettlementStatus(row["status"]),
        created_at=from_iso(row["created_at"]),
        locked_at=from_iso(row["locked_at"]),
        closed_at=from_iso(row["closed_at"]),
        cancel_reason=as_text(row["cancel_reason"]),
        version=as_int(row["version"], 1),
    )


def _item_from_row(row: object) -> SettlementItem:
    return SettlementItem(
        item_id=row["id"],
        settlement_id=row["settlement_id"],
        from_member_id=row["from_member_id"],
        to_member_id=row["to_member_id"],
        amount_cents=as_int(row["amount_cents"]),
        basis=as_text(row["basis"], "{}"),
    )


def _snapshot_from_row(row: object) -> SettlementSnapshot:
    return SettlementSnapshot(
        snapshot_id=row["id"],
        settlement_id=row["settlement_id"],
        ledger_version=as_int(row["ledger_version"]),
        member_balances=as_text(row["member_balances"], "[]"),
        transaction_ids=as_text(row["transaction_ids"], "[]"),
        captured_at=from_iso(row["captured_at"]),
    )


def _repayment_from_row(row: object) -> Repayment:
    return Repayment(
        repayment_id=row["id"],
        settlement_id=row["settlement_id"],
        item_id=row["item_id"],
        payer_id=row["payer_id"],
        payee_id=row["payee_id"],
        amount_cents=as_int(row["amount_cents"]),
        status=RepaymentStatus(row["status"]),
        registered_at=from_iso(row["registered_at"]),
        confirmed_at=from_iso(row["confirmed_at"]),
        reject_reason=as_text(row["reject_reason"]),
        idempotency_key=row["idempotency_key"],
        version=as_int(row["version"], 1),
    )


def _confirmation_from_row(row: object) -> ReceiptConfirmation:
    return ReceiptConfirmation(
        confirmation_id=row["id"],
        repayment_id=row["repayment_id"],
        confirmed_by=row["confirmed_by"],
        confirmed_at=from_iso(row["confirmed_at"]),
    )


def _adjustment_from_row(row: object) -> BalanceAdjustment:
    return BalanceAdjustment(
        adjustment_id=row["id"],
        ledger_id=row["ledger_id"],
        type=AdjustmentType(row["type"]),
        from_member_id=row["from_member_id"],
        to_member_id=row["to_member_id"],
        amount_cents=as_int(row["amount_cents"]),
        original_ref_type=as_text(row["original_ref_type"]),
        original_ref_id=as_text(row["original_ref_id"]),
        reason=as_text(row["reason"]),
        status=AdjustmentStatus(row["status"]),
        requested_by=as_text(row["requested_by"]),
        confirmed_by=row["confirmed_by"],
        confirmed_at=from_iso(row["confirmed_at"]),
        reject_reason=as_text(row["reject_reason"]),
        settlement_id=row["settlement_id"],
        created_at=from_iso(row["created_at"]),
    )


class SettlementRepository(Repository):
    """结算聚合仓储，支持按需加载子对象与还款版本冲突检测。"""

    def add(self, settlement: Settlement) -> None:
        with self.guard("同一账本已存在未结清方案", "ledger_id"):
            self.insert(
                "settlements",
                {
                    "id": settlement.settlement_id,
                    "ledger_id": settlement.ledger_id,
                    "status": str(settlement.status),
                    "created_by": settlement.created_by,
                    "created_at": to_iso(settlement.created_at),
                    "locked_at": to_iso(settlement.locked_at),
                    "closed_at": to_iso(settlement.closed_at),
                    "cancel_reason": settlement.cancel_reason,
                    "version": settlement.version,
                },
            )

    def by_id(self, settlement_id: str, with_children: bool = False) -> Settlement | None:
        row = self.db.fetchone("SELECT * FROM settlements WHERE id = ?", (settlement_id,))
        if not row:
            return None
        settlement = _settlement_from_row(row)
        if with_children:
            settlement.items = self.items(settlement_id)
            settlement.snapshot = self.snapshot(settlement_id)
            settlement.repayments = self.list_repayments(settlement_id)
            settlement.confirmations = self.confirmations(settlement_id)
        return settlement

    def update(self, settlement: Settlement, expected_version: int) -> None:
        new_version = self.update_versioned(
            "settlements",
            settlement.settlement_id,
            expected_version,
            {
                "status": str(settlement.status),
                "locked_at": to_iso(settlement.locked_at),
                "closed_at": to_iso(settlement.closed_at),
                "cancel_reason": settlement.cancel_reason,
            },
        )
        settlement.version = new_version

    def open_for_ledger(self, ledger_id: str) -> Settlement | None:
        row = self.db.fetchone(
            "SELECT * FROM settlements WHERE ledger_id = ? "
            "AND status IN ('DRAFT', 'LOCKED', 'PARTIALLY_PAID') "
            "ORDER BY created_at DESC, id LIMIT 1",
            (ledger_id,),
        )
        return _settlement_from_row(row) if row else None

    def list_by_ledger(
        self, ledger_id: str, status: SettlementStatus | str | None = None
    ) -> list[Settlement]:
        sql = "SELECT * FROM settlements WHERE ledger_id = ?"
        params: list[object] = [ledger_id]
        if status is not None:
            sql += " AND status = ?"
            params.append(str(status))
        sql += " ORDER BY created_at DESC, id"
        return [_settlement_from_row(row) for row in self.db.fetchall(sql, params)]

    def add_item(self, item: SettlementItem) -> None:
        with self.guard("转账建议标识重复", "item_id"):
            self.insert(
                "settlement_items",
                {
                    "id": item.item_id,
                    "settlement_id": item.settlement_id,
                    "from_member_id": item.from_member_id,
                    "to_member_id": item.to_member_id,
                    "amount_cents": item.amount_cents,
                    "basis": item.basis,
                },
            )

    def items(self, settlement_id: str) -> list[SettlementItem]:
        rows = self.db.fetchall(
            "SELECT * FROM settlement_items WHERE settlement_id = ? ORDER BY id",
            (settlement_id,),
        )
        return [_item_from_row(row) for row in rows]

    def add_snapshot(self, snapshot: SettlementSnapshot) -> None:
        with self.guard("该结算方案已有快照", "settlement_id"):
            self.insert(
                "settlement_snapshots",
                {
                    "id": snapshot.snapshot_id,
                    "settlement_id": snapshot.settlement_id,
                    "ledger_version": snapshot.ledger_version,
                    "member_balances": snapshot.member_balances,
                    "transaction_ids": snapshot.transaction_ids,
                    "captured_at": to_iso(snapshot.captured_at),
                },
            )

    def snapshot(self, settlement_id: str) -> SettlementSnapshot | None:
        row = self.db.fetchone(
            "SELECT * FROM settlement_snapshots WHERE settlement_id = ?", (settlement_id,)
        )
        return _snapshot_from_row(row) if row else None

    def add_repayment(self, repayment: Repayment) -> None:
        with self.guard("还款幂等键重复", "idempotency_key"):
            self.insert(
                "repayments",
                {
                    "id": repayment.repayment_id,
                    "settlement_id": repayment.settlement_id,
                    "item_id": repayment.item_id,
                    "payer_id": repayment.payer_id,
                    "payee_id": repayment.payee_id,
                    "amount_cents": repayment.amount_cents,
                    "status": str(repayment.status),
                    "registered_at": to_iso(repayment.registered_at),
                    "confirmed_at": to_iso(repayment.confirmed_at),
                    "reject_reason": repayment.reject_reason,
                    "idempotency_key": repayment.idempotency_key,
                    "version": repayment.version,
                },
            )

    def repayment(self, repayment_id: str) -> Repayment | None:
        row = self.db.fetchone("SELECT * FROM repayments WHERE id = ?", (repayment_id,))
        return _repayment_from_row(row) if row else None

    def update_repayment(self, repayment: Repayment, expected_version: int) -> None:
        new_version = self.update_versioned(
            "repayments",
            repayment.repayment_id,
            expected_version,
            {
                "amount_cents": repayment.amount_cents,
                "status": str(repayment.status),
                "confirmed_at": to_iso(repayment.confirmed_at),
                "reject_reason": repayment.reject_reason,
            },
        )
        repayment.version = new_version

    def list_repayments(
        self, settlement_id: str, status: RepaymentStatus | str | None = None
    ) -> list[Repayment]:
        sql = "SELECT * FROM repayments WHERE settlement_id = ?"
        params: list[object] = [settlement_id]
        if status is not None:
            sql += " AND status = ?"
            params.append(str(status))
        sql += " ORDER BY registered_at, id"
        return [_repayment_from_row(row) for row in self.db.fetchall(sql, params)]

    def confirmations(self, settlement_id: str) -> list[ReceiptConfirmation]:
        rows = self.db.fetchall(
            "SELECT c.* FROM receipt_confirmations c "
            "JOIN repayments r ON r.id = c.repayment_id "
            "WHERE r.settlement_id = ? ORDER BY c.confirmed_at, c.id",
            (settlement_id,),
        )
        return [_confirmation_from_row(row) for row in rows]

    def add_confirmation(self, confirmation: ReceiptConfirmation) -> None:
        with self.guard("该还款登记已确认", "repayment_id"):
            self.insert(
                "receipt_confirmations",
                {
                    "id": confirmation.confirmation_id,
                    "repayment_id": confirmation.repayment_id,
                    "confirmed_by": confirmation.confirmed_by,
                    "confirmed_at": to_iso(confirmation.confirmed_at),
                },
            )

    def confirmation(self, repayment_id: str) -> ReceiptConfirmation | None:
        row = self.db.fetchone(
            "SELECT * FROM receipt_confirmations WHERE repayment_id = ?", (repayment_id,)
        )
        return _confirmation_from_row(row) if row else None

    def add_adjustment(self, adjustment: BalanceAdjustment) -> None:
        with self.guard("往来差额标识重复", "adjustment_id"):
            self.insert(
                "balance_adjustments",
                {
                    "id": adjustment.adjustment_id,
                    "ledger_id": adjustment.ledger_id,
                    "type": str(adjustment.type),
                    "original_ref_type": adjustment.original_ref_type,
                    "original_ref_id": adjustment.original_ref_id,
                    "from_member_id": adjustment.from_member_id,
                    "to_member_id": adjustment.to_member_id,
                    "amount_cents": adjustment.amount_cents,
                    "reason": adjustment.reason,
                    "status": str(adjustment.status),
                    "requested_by": adjustment.requested_by or None,
                    "confirmed_by": adjustment.confirmed_by,
                    "confirmed_at": to_iso(adjustment.confirmed_at),
                    "reject_reason": adjustment.reject_reason,
                    "settlement_id": adjustment.settlement_id,
                    "created_at": to_iso(adjustment.created_at),
                },
            )

    def adjustment(self, adjustment_id: str) -> BalanceAdjustment | None:
        row = self.db.fetchone("SELECT * FROM balance_adjustments WHERE id = ?", (adjustment_id,))
        return _adjustment_from_row(row) if row else None

    def update_adjustment(self, adjustment: BalanceAdjustment) -> None:
        self.update_plain(
            "balance_adjustments",
            adjustment.adjustment_id,
            {
                "status": str(adjustment.status),
                "confirmed_by": adjustment.confirmed_by,
                "confirmed_at": adjustment.confirmed_at.isoformat(timespec="seconds")
                if adjustment.confirmed_at
                else None,
                "reject_reason": adjustment.reject_reason,
                "settlement_id": adjustment.settlement_id,
            },
        )

    def adjustments(
        self,
        ledger_id: str,
        settlement_id: str | None = None,
        status: AdjustmentStatus | str | None = None,
    ) -> list[BalanceAdjustment]:
        sql = "SELECT * FROM balance_adjustments WHERE ledger_id = ?"
        params: list[object] = [ledger_id]
        if settlement_id is not None:
            sql += " AND settlement_id = ?"
            params.append(settlement_id)
        if status is not None:
            sql += " AND status = ?"
            params.append(str(status))
        sql += " ORDER BY created_at, id"
        return [_adjustment_from_row(row) for row in self.db.fetchall(sql, params)]
