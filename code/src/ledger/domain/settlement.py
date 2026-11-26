"""结算与往来领域对象。

对应 UML 图 1、图 3（结算与预算）与图 9、图 10（结算、还款状态图），
业务规则见 REQ-017、REQ-018、REQ-019、REQ-021。
结算聚合内维护转账建议、快照、还款登记与收款确认，剩余额度校验在聚合内完成。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime

from ..core.clock import now
from ..core.enums import AdjustmentStatus, AdjustmentType, RepaymentStatus, SettlementStatus
from ..core.errors import BusinessError, ErrorCode
from ..core.money import MAX_CENTS
from ..core.states import Action, require_transition

def _ensure_amount(amount_cents: int) -> int:
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise BusinessError(ErrorCode.E_VALIDATION, "金额必须使用整数分表示", "amount_cents")
    if amount_cents <= 0 or amount_cents > MAX_CENTS:
        raise BusinessError(ErrorCode.E_VALIDATION, "金额需在 0.01 到 999999.99 元之间", "amount_cents")
    return amount_cents


@dataclass
class Settlement:
    """结算方案聚合根（图 1、图 3、图 9；REQ-017、REQ-018、REQ-019）。

    同一账本最多一个未结清方案；锁定前必须生成快照，
    部分收款后不能取消，全部付清才能归档。
    """

    settlement_id: str
    ledger_id: str
    created_by: str = ""
    status: SettlementStatus = SettlementStatus.DRAFT
    created_at: datetime = field(default_factory=now)
    locked_at: datetime | None = None
    closed_at: datetime | None = None
    cancel_reason: str = ""
    version: int = 1
    items: list[SettlementItem] = field(default_factory=list)
    snapshot: SettlementSnapshot | None = None
    repayments: list[Repayment] = field(default_factory=list)
    confirmations: list[ReceiptConfirmation] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not isinstance(self.settlement_id, str) or not self.settlement_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "结算标识不能为空", "settlement_id")
        if not isinstance(self.ledger_id, str) or not self.ledger_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "账本标识不能为空", "ledger_id")
        if not isinstance(self.status, SettlementStatus):
            self.status = SettlementStatus(str(self.status))

    def generate(
        self, items: list[SettlementItem], snapshot: SettlementSnapshot
    ) -> "Settlement":
        """生成转账建议并保存快照，只在草稿状态可执行。"""
        if self.status is not SettlementStatus.DRAFT:
            raise BusinessError(ErrorCode.E_STATE, "只有草稿方案可以生成转账建议", "status")
        if snapshot is None:
            raise BusinessError(ErrorCode.E_VALIDATION, "生成方案需要结算快照", "snapshot")
        if snapshot.settlement_id and snapshot.settlement_id != self.settlement_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "快照归属与方案不一致", "snapshot")
        if not items:
            raise BusinessError(ErrorCode.E_VALIDATION, "转账建议不能为空", "items")

        seen: set[str] = set()
        for item in items:
            _ensure_amount(item.amount_cents)
            if not item.from_member_id or not item.to_member_id:
                raise BusinessError(ErrorCode.E_VALIDATION, "应付方与应收方不能为空", "items")
            if item.from_member_id == item.to_member_id:
                raise BusinessError(ErrorCode.E_VALIDATION, "应付方与应收方不能相同", "items")
            if item.item_id in seen:
                raise BusinessError(ErrorCode.E_VALIDATION, "转账建议重复", "items")
            if item.settlement_id and item.settlement_id != self.settlement_id:
                raise BusinessError(ErrorCode.E_VALIDATION, "建议归属与方案不一致", "items")
            seen.add(item.item_id)
            item.settlement_id = self.settlement_id

        self.items = list(items)
        self.snapshot = snapshot
        return self

    def lock(self) -> None:
        """确认锁定，保存的冻结快照之后不再变化。"""
        require_transition(self.status, Action.LOCK)
        if self.snapshot is None:
            raise BusinessError(ErrorCode.E_VALIDATION, "锁定前需要生成结算快照", "snapshot")
        self.status = SettlementStatus.LOCKED
        self.locked_at = now()
        self.version += 1

    def cancel(self, reason: str) -> None:
        """取消未结清方案，已有登记或确认时禁止取消。"""
        if not isinstance(reason, str) or not reason.strip():
            raise BusinessError(ErrorCode.E_VALIDATION, "取消原因不能为空", "reason")
        require_transition(self.status, Action.CANCEL)
        blockers = [
            repayment.repayment_id for repayment in self.repayments
            if repayment.status in (RepaymentStatus.PENDING, RepaymentStatus.CONFIRMED)
        ]
        if blockers:
            raise BusinessError(ErrorCode.E_STATE, "存在待确认或已确认的还款登记，不能取消结算方案", "repayments")
        self.status = SettlementStatus.CANCELLED
        self.cancel_reason = reason.strip()
        self.version += 1

    def register_repayment(
        self,
        repayment_id: str,
        item_id: str,
        payer_id: str,
        payee_id: str,
        amount_cents: int,
        idempotency_key: str | None = None,
    ) -> Repayment:
        """登记一笔线下还款，金额不得超过该建议的剩余应付额。

        待确认的登记不减少欠款，但会占用额度，防止重复登记超额。
        """
        if self.status not in (SettlementStatus.LOCKED, SettlementStatus.PARTIALLY_PAID):
            raise BusinessError(ErrorCode.E_STATE, "结算方案未锁定，不能登记还款", "status")
        item = self.item(item_id)
        if payer_id != item.from_member_id or payee_id != item.to_member_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "付款方或收款方与转账建议不一致", "item_id")
        _ensure_amount(amount_cents)

        remaining = self.item_remaining_cents(item_id)
        if amount_cents > remaining:
            raise BusinessError(ErrorCode.E_LIMIT, f"登记金额超过剩余应付额，剩余 {remaining} 分", "amount_cents")

        repayment = Repayment(
            repayment_id=repayment_id, settlement_id=self.settlement_id, item_id=item_id,
            payer_id=payer_id, payee_id=payee_id, amount_cents=amount_cents,
            idempotency_key=idempotency_key,
        )
        self.repayments.append(repayment)
        self.version += 1
        return repayment

    def confirm_repayment(
        self, repayment_id: str, confirmed_by: str, confirmed_at: datetime | None = None
    ) -> Repayment:
        """收款人确认还款，扣减剩余额度并在全部结清时归档。"""
        if self.status not in (SettlementStatus.LOCKED, SettlementStatus.PARTIALLY_PAID):
            raise BusinessError(ErrorCode.E_STATE, "结算方案当前状态不能确认收款", "status")
        if not isinstance(confirmed_by, str) or not confirmed_by:
            raise BusinessError(ErrorCode.E_VALIDATION, "确认人不能为空", "confirmed_by")

        repayment = self.repayment(repayment_id)
        require_transition(repayment.status, Action.CONFIRM)
        repayment.status = RepaymentStatus.CONFIRMED
        repayment.confirmed_at = confirmed_at or now()
        repayment.version += 1
        self.confirmations.append(
            ReceiptConfirmation(
                confirmation_id=f"rc-{repayment.repayment_id}", repayment_id=repayment.repayment_id,
                confirmed_by=confirmed_by, confirmed_at=repayment.confirmed_at,
            )
        )

        action = Action.PAY_ALL if self.is_fully_paid() else (
            Action.FIRST_PAYMENT if self.status is SettlementStatus.LOCKED else Action.PAY
        )
        target = require_transition(self.status, action)
        self.status = SettlementStatus(target)
        if self.status is SettlementStatus.CLOSED:
            self.closed_at = repayment.confirmed_at
        self.version += 1
        return repayment

    def item(self, item_id: str) -> SettlementItem:
        """按标识取转账建议，不存在抛 E_NOT_FOUND。"""
        for item in self.items:
            if item.item_id == item_id:
                return item
        raise BusinessError(ErrorCode.E_NOT_FOUND, "转账建议不存在", "item_id")

    def repayment(self, repayment_id: str) -> Repayment:
        """按标识取还款登记，不存在抛 E_NOT_FOUND。"""
        for repayment in self.repayments:
            if repayment.repayment_id == repayment_id:
                return repayment
        raise BusinessError(ErrorCode.E_NOT_FOUND, "还款登记不存在", "repayment_id")

    def confirmed_cents(self, item_id: str) -> int:
        """统计某条建议已确认的还款金额。"""
        return sum(
            repayment.amount_cents
            for repayment in self.repayments
            if repayment.item_id == item_id and repayment.status is RepaymentStatus.CONFIRMED
        )

    def pending_cents(self, item_id: str) -> int:
        """统计某条建议待确认的登记金额。"""
        return sum(
            repayment.amount_cents
            for repayment in self.repayments
            if repayment.item_id == item_id and repayment.status is RepaymentStatus.PENDING
        )

    def item_remaining_cents(self, item_id: str) -> int:
        """某条建议的剩余应付额，扣除已确认与待确认登记。"""
        item = self.item(item_id)
        return item.amount_cents - self.confirmed_cents(item_id) - self.pending_cents(item_id)

    def is_fully_paid(self) -> bool:
        """判断所有转账建议是否都已结清。"""
        return all(self.confirmed_cents(item.item_id) >= item.amount_cents for item in self.items)


@dataclass
class SettlementItem:
    """转账建议（图 3；REQ-017）。

    basis 保存计算依据的 JSON 原文，便于锁定后追溯。
    """

    item_id: str
    settlement_id: str
    from_member_id: str
    to_member_id: str
    amount_cents: int
    basis: str = "{}"

    def __post_init__(self) -> None:
        if self.from_member_id == self.to_member_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "应付方与应收方不能相同", "to_member_id")
        _ensure_amount(self.amount_cents)


@dataclass
class SettlementSnapshot:
    """结算快照（图 3；REQ-017、REQ-019）。

    member_balances 与 transaction_ids 以 JSON 原文保存，锁定后只读不改。
    """

    snapshot_id: str
    settlement_id: str
    ledger_version: int
    member_balances: str = "[]"
    transaction_ids: str = "[]"
    captured_at: datetime = field(default_factory=now)

    def balance_rows(self) -> list[dict[str, object]]:
        """解析成员净额 JSON。"""
        try:
            data = json.loads(self.member_balances or "[]")
        except json.JSONDecodeError as exc:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "快照成员净额不是合法 JSON", "member_balances"
            ) from exc
        return data if isinstance(data, list) else []

    def transaction_id_list(self) -> list[str]:
        """解析纳入快照的收支标识列表。"""
        try:
            data = json.loads(self.transaction_ids or "[]")
        except json.JSONDecodeError as exc:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "快照收支标识不是合法 JSON", "transaction_ids"
            ) from exc
        return [str(item) for item in data] if isinstance(data, list) else []


@dataclass
class Repayment:
    """还款登记（图 3、图 10；REQ-018、REQ-021）。

    登记与确认分离，只有收款人确认后才减少欠款；确认后不能撤回。
    """

    repayment_id: str
    settlement_id: str
    item_id: str
    payer_id: str
    payee_id: str
    amount_cents: int
    status: RepaymentStatus = RepaymentStatus.PENDING
    registered_at: datetime = field(default_factory=now)
    confirmed_at: datetime | None = None
    reject_reason: str = ""
    idempotency_key: str | None = None
    version: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.status, RepaymentStatus):
            self.status = RepaymentStatus(str(self.status))
        _ensure_amount(self.amount_cents)

    def withdraw(self) -> None:
        """付款人撤回待确认登记，余额不变。"""
        target = require_transition(self.status, Action.WITHDRAW)
        self.status = RepaymentStatus(target)
        self.version += 1

    def reject(self, reason: str) -> None:
        """收款人拒绝登记，原因必填。"""
        if not isinstance(reason, str) or not reason.strip():
            raise BusinessError(ErrorCode.E_VALIDATION, "拒绝原因不能为空", "reason")
        target = require_transition(self.status, Action.REJECT)
        self.status = RepaymentStatus(target)
        self.reject_reason = reason.strip()
        self.version += 1

    def confirm(self, at: datetime | None = None) -> None:
        """标记为已确认；重复确认抛 E_STATE。"""
        target = require_transition(self.status, Action.CONFIRM)
        self.status = RepaymentStatus(target)
        self.confirmed_at = at or now()
        self.version += 1


@dataclass
class ReceiptConfirmation:
    """收款确认（图 3；REQ-018）。"""

    confirmation_id: str
    repayment_id: str
    confirmed_by: str
    confirmed_at: datetime = field(default_factory=now)


@dataclass
class BalanceAdjustment:
    """往来差额（图 3；REQ-012、REQ-018、REQ-019）。

    结清后新增的退款、更正或误确认，生成差额进入下一轮，
    不修改已归档的结算方案。
    """

    adjustment_id: str
    ledger_id: str
    type: AdjustmentType
    from_member_id: str
    to_member_id: str
    amount_cents: int
    original_ref_type: str = ""
    original_ref_id: str = ""
    reason: str = ""
    status: AdjustmentStatus = AdjustmentStatus.PENDING
    requested_by: str = ""
    confirmed_by: str | None = None
    confirmed_at: datetime | None = None
    reject_reason: str = ""
    settlement_id: str | None = None
    created_at: datetime = field(default_factory=now)

    def __post_init__(self) -> None:
        if not isinstance(self.type, AdjustmentType):
            self.type = AdjustmentType(str(self.type))
        if not isinstance(self.status, AdjustmentStatus):
            self.status = AdjustmentStatus(str(self.status))
        _ensure_amount(self.amount_cents)

    def confirm(self, confirmed_by: str) -> None:
        """确认差额，等待纳入下一轮结算。"""
        if self.status is not AdjustmentStatus.PENDING:
            raise BusinessError(ErrorCode.E_STATE, "差额已处理", "status")
        self.status = AdjustmentStatus.CONFIRMED
        self.confirmed_by = confirmed_by
        self.confirmed_at = now()

    def reject(self, reason: str) -> None:
        """驳回差额，必须填写原因。"""
        if self.status is not AdjustmentStatus.PENDING:
            raise BusinessError(ErrorCode.E_STATE, "差额已处理", "status")
        if not reason.strip():
            raise BusinessError(ErrorCode.E_VALIDATION, "驳回原因不能为空", "reason")
        self.status = AdjustmentStatus.REJECTED
        self.reject_reason = reason.strip()

    def settle(self, settlement_id: str) -> None:
        """差额被某一轮结算纳入后置为已结算。"""
        if self.status is not AdjustmentStatus.CONFIRMED:
            raise BusinessError(ErrorCode.E_STATE, "差额尚未双方确认", "status")
        self.status = AdjustmentStatus.SETTLED
        self.settlement_id = settlement_id


@dataclass
class MemberBalance:
    """成员往来余额（图 3 读模型；REQ-012、REQ-015、REQ-018、REQ-019）。

    receivable_cents 为正表示应收，payable_cents 为正表示应付，两者不会同时非零。
    """

    member_id: str
    receivable_cents: int = 0
    payable_cents: int = 0
    confirmed_received_cents: int = 0
    confirmed_paid_cents: int = 0
    current_round_remaining_cents: int = 0
    next_round_diff_cents: int = 0

    @property
    def net_cents(self) -> int:
        """净额，正数为应收，负数为应付。"""
        return self.receivable_cents - self.payable_cents
