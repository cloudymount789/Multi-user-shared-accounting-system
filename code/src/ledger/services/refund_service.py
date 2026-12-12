"""退款服务：可退额度、按剩余比例分配、登记与待审核退款修改。

业务规则见 REQ-011、REQ-007、REQ-020，接口契约见架构文档第 6 节 RefundService。
退款只退给原付款人，按各人剩余可退额比例自动分配，尾分按固定成员顺序。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ledger.core.allocate import allocate_by_ratio
from ledger.core.enums import (
    Direction,
    RefundStatus,
    ReviewAction,
    Role,
    TargetType,
)
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.events import DomainEvent, EventBus
from ledger.core.ids import new_id
from ledger.core.policy import PermissionAction
from ledger.core.states import Action, require_transition
from ledger.domain.refund import MemberRefundBalance, Refund, RefundAllocation
from ledger.domain.transaction import ReviewRecord, Transaction
from ledger.infra.repositories import RepositorySet
from ledger.services.common import (
    AccessGuard,
    check_version,
    ensure_idempotent,
    remember_idempotent,
    write_log,
)
from ledger.services.entry_service import (
    allocation_lines,
    ensure_amount,
    is_related_to_member,
    refundable_balances,
    replace_refund_allocations,
    request_digest,
    transaction_is_locked,
    user_display_name,
)
from ledger.services.views import RefundRow

_SCOPE_REGISTER = "refund.register"
_RESUBMIT_FIELDS = frozenset({"amount_cents", "received_at"})


@dataclass(frozen=True)
class RefundAllocationPreview:
    """退款分配预览行：成员、剩余可退额与本次分得金额。"""

    member_id: str
    display_name: str
    refundable_cents: int
    amount_cents: int


def _as_date(value: object, field_name: str = "received_at") -> date:
    """把入参或 ISO 文本还原为业务日期。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "到账日期格式应为 YYYY-MM-DD", field_name
            ) from exc
    raise BusinessError(ErrorCode.E_VALIDATION, "到账日期必须是 date", field_name)


class RefundService:
    """退款用例编排（REQ-011）。"""

    def __init__(
        self,
        repos: RepositorySet,
        guard: AccessGuard | None = None,
        events: EventBus | None = None,
    ) -> None:
        self.repos = repos
        self.guard = guard or AccessGuard(repos)
        self.events = events
        self._db = repos.transactions.db

    # ------------------------------------------------------------------ 内部工具
    def _publish(self, event_type: str, **payload: object) -> None:
        """发布领域事件，未装配事件总线时跳过。"""
        if self.events is not None:
            self.events.publish(DomainEvent(type=event_type, payload=dict(payload)))

    def _load_transaction(self, transaction_id: str) -> Transaction:
        """加载原支出并带出分摊。"""
        transaction = self.repos.transactions.by_id(transaction_id, with_splits=True)
        if transaction is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "原支出不存在", "transaction_id")
        return transaction

    def _load_refund(self, refund_id: str) -> Refund:
        """加载退款并带出分配。"""
        refund = self.repos.refunds.by_id(refund_id, with_allocations=True)
        if refund is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "退款记录不存在", "refund_id")
        return refund

    def _require_refundable_transaction(self, transaction: Transaction) -> None:
        """原支出必须是已生效的支出（REQ-011）。"""
        if transaction.direction is not Direction.EXPENSE:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "只有支出记录可以登记退款", "direction"
            )
        if transaction.status.value != "EFFECTIVE":
            raise BusinessError(ErrorCode.E_STATE, "原支出未生效，不能登记退款", "status")

    def _allocation_rows(
        self, transaction: Transaction, amount_cents: int
    ) -> list[tuple[str, int, int]]:
        """按剩余可退额比例分配本次退款，尾分按固定成员顺序补足。"""
        balances = refundable_balances(self.repos, transaction)
        total = sum(balance.refundable_cents for balance in balances)
        if amount_cents > total:
            raise BusinessError(
                ErrorCode.E_LIMIT,
                f"退款金额 {amount_cents} 分超过剩余可退总额 {total} 分",
                "amount_cents",
            )
        weights = [
            (balance.member_id, balance.refundable_cents)
            for balance in balances
            if balance.refundable_cents > 0
        ]
        if not weights:
            raise BusinessError(ErrorCode.E_LIMIT, "已无可退余额", "amount_cents")
        available = dict(weights)
        return [
            (member_id, share_cents, available.get(member_id, 0))
            for member_id, share_cents in allocate_by_ratio(amount_cents, weights)
        ]

    def _refund_row(self, refund: Refund) -> RefundRow:
        """拼装退款列表行。"""
        allocations = self.repos.refunds.allocations(refund.refund_id)
        return RefundRow(
            refund=refund,
            recorder_name=user_display_name(self.repos, refund.recorder_id),
            allocations=allocation_lines(self.repos, allocations),
        )

    # ------------------------------------------------------------------ 查询
    def remaining(
        self, actor_id: str, transaction_id: str
    ) -> list[MemberRefundBalance]:
        """返回逐人当前份额、累计已退与剩余可退额。"""
        transaction = self._load_transaction(transaction_id)
        member = self.guard.require(
            actor_id, transaction.ledger_id, PermissionAction.VIEW
        )
        if member.status.value in ("EXITED", "REMOVED"):
            if transaction.recorder_id != actor_id and not is_related_to_member(
                transaction, member.member_id
            ):
                raise BusinessError(
                    ErrorCode.E_FORBIDDEN, "只能查看与本人相关的记录", "transaction_id"
                )
        return refundable_balances(self.repos, transaction)

    def preview(
        self, actor_id: str, transaction_id: str, amount_cents: int
    ) -> list[RefundAllocationPreview]:
        """提交前展示本次退款分配（REQ-011）。"""
        ensure_amount(amount_cents)
        transaction = self._load_transaction(transaction_id)
        self.guard.require(
            actor_id, transaction.ledger_id, PermissionAction.RECORD
        )
        self._require_refundable_transaction(transaction)
        balances = {
            balance.member_id: balance
            for balance in refundable_balances(self.repos, transaction)
        }
        return [
            RefundAllocationPreview(
                member_id=member_id,
                display_name=self.guard.nickname(member_id),
                refundable_cents=balances[member_id].refundable_cents,
                amount_cents=share_cents,
            )
            for member_id, share_cents, _ in self._allocation_rows(
                transaction, amount_cents
            )
        ]

    def list_for_transaction(
        self, actor_id: str, transaction_id: str
    ) -> list[RefundRow]:
        """列出原支出下的历次退款，退出成员仅限本人相关记录。"""
        transaction = self._load_transaction(transaction_id)
        member = self.guard.require(
            actor_id, transaction.ledger_id, PermissionAction.VIEW
        )
        if member.status.value in ("EXITED", "REMOVED"):
            if transaction.recorder_id != actor_id and not is_related_to_member(
                transaction, member.member_id
            ):
                raise BusinessError(
                    ErrorCode.E_FORBIDDEN, "只能查看与本人相关的记录", "transaction_id"
                )
        return [
            self._refund_row(refund)
            for refund in self.repos.refunds.list_by_original(transaction_id)
        ]

    # ------------------------------------------------------------------ 登记
    def register(
        self,
        actor_id: str,
        transaction_id: str,
        amount_cents: int,
        received_at: date,
        idempotency_key: str | None = None,
    ) -> Refund:
        """登记退款，共享账待审核、个人账直接生效（REQ-011）。"""
        ensure_amount(amount_cents)
        received = _as_date(received_at)
        digest = request_digest(
            transaction_id=transaction_id,
            amount_cents=amount_cents,
            received_at=received,
            actor_id=actor_id,
        )

        with self._db.transaction():
            if idempotency_key:
                existing_ref = ensure_idempotent(
                    self.repos, _SCOPE_REGISTER, idempotency_key, "", digest
                )
                if existing_ref:
                    existing = self.repos.refunds.by_id(existing_ref, with_allocations=True)
                    if existing is not None:
                        return existing

            transaction = self._load_transaction(transaction_id)
            member = self.guard.require(
                actor_id, transaction.ledger_id, PermissionAction.RECORD
            )
            self._require_refundable_transaction(transaction)
            if transaction_is_locked(self.repos, transaction):
                raise BusinessError(
                    ErrorCode.E_STATE,
                    "原支出已被结算锁定，退款请走关联调整",
                    "transaction_id",
                )
            ledger = self.guard.ledger(transaction.ledger_id)
            if (
                not ledger.is_personal()
                and member.role not in (Role.OWNER, Role.ADMIN)
                and transaction.recorder_id != actor_id
            ):
                raise BusinessError(
                    ErrorCode.E_FORBIDDEN,
                    "只有原记录提交者、账主或管理员可以登记共享退款",
                    "actor_id",
                )
            rows = self._allocation_rows(transaction, amount_cents)

            status = (
                RefundStatus.EFFECTIVE
                if ledger.is_personal()
                else RefundStatus.PENDING_REVIEW
            )
            refund = Refund(
                refund_id=new_id(),
                ledger_id=transaction.ledger_id,
                original_transaction_id=transaction.transaction_id,
                payer_id=transaction.payer_id,
                payer_member_id=transaction.payer_member_id,
                recorder_id=actor_id,
                refund_no=self.repos.refunds.next_refund_no(transaction.transaction_id),
                amount_cents=amount_cents,
                received_at=received,
                status=status,
                idempotency_key=idempotency_key,
            )
            self.repos.refunds.add(refund)
            self.repos.refunds.add_allocations(
                refund.refund_id,
                [
                    RefundAllocation(
                        allocation_id=new_id(),
                        refund_id=refund.refund_id,
                        member_id=member_id,
                        amount_cents=share_cents,
                        refundable_before=refundable_before,
                    )
                    for member_id, share_cents, refundable_before in rows
                ],
            )
            refund.allocations = self.repos.refunds.allocations(refund.refund_id)
            self.repos.reviews.add(
                ReviewRecord(
                    review_id=new_id(),
                    target_type=TargetType.REFUND,
                    target_id=refund.refund_id,
                    reviewer_id=actor_id,
                    action=ReviewAction.SUBMIT,
                    from_status="",
                    to_status=str(status),
                )
            )
            write_log(
                self.repos,
                actor_id,
                refund.ledger_id,
                "REFUND_REGISTER",
                "REFUND",
                refund.refund_id,
                after={
                    "refund_id": refund.refund_id,
                    "transaction_id": transaction.transaction_id,
                    "amount_cents": amount_cents,
                    "received_at": received.isoformat(),
                    "refund_no": refund.refund_no,
                },
            )
            remember_idempotent(
                self.repos,
                _SCOPE_REGISTER,
                idempotency_key,
                refund.refund_id,
                digest,
            )
            if status is RefundStatus.EFFECTIVE:
                self._publish(
                    "RefundEffective",
                    refund_id=refund.refund_id,
                    transaction_id=transaction.transaction_id,
                    ledger_id=refund.ledger_id,
                    amount_cents=amount_cents,
                    actor_id=actor_id,
                )
            return refund

    # ------------------------------------------------------------------ 撤回与重提
    def withdraw(
        self, actor_id: str, refund_id: str, expected_version: int
    ) -> Refund:
        """登记人撤回待审核退款（REQ-009、REQ-011）。"""
        refund = self._load_refund(refund_id)
        self.guard.member(actor_id, refund.ledger_id)
        check_version(expected_version, refund.version)
        with self._db.transaction():
            from_status = str(refund.status)
            refund.withdraw(actor_id)
            self.repos.refunds.update(refund, expected_version)
            self.repos.reviews.add(
                ReviewRecord(
                    review_id=new_id(),
                    target_type=TargetType.REFUND,
                    target_id=refund_id,
                    reviewer_id=actor_id,
                    action=ReviewAction.WITHDRAW,
                    from_status=from_status,
                    to_status=str(refund.status),
                )
            )
            write_log(
                self.repos,
                actor_id,
                refund.ledger_id,
                "REFUND_WITHDRAW",
                "REFUND",
                refund_id,
                reason="登记人撤回",
            )
        return refund

    def resubmit(
        self,
        actor_id: str,
        refund_id: str,
        payload: dict[str, object],
        expected_version: int,
    ) -> Refund:
        """已驳回或已撤回的退款修改后重新提交（REQ-009、REQ-011）。"""
        refund = self._load_refund(refund_id)
        self.guard.member(actor_id, refund.ledger_id)
        if actor_id != refund.recorder_id:
            raise BusinessError(
                ErrorCode.E_FORBIDDEN, "只有登记人可以修改并重提", "actor_id"
            )
        check_version(expected_version, refund.version)
        if not isinstance(payload, dict):
            raise BusinessError(ErrorCode.E_VALIDATION, "修改内容必须是字典", "payload")
        unknown = set(payload) - _RESUBMIT_FIELDS
        if unknown:
            raise BusinessError(
                ErrorCode.E_VALIDATION,
                f"不支持修改的字段：{'、'.join(sorted(unknown))}",
                "payload",
            )
        require_transition(refund.status, Action.RESUBMIT)

        transaction = self._load_transaction(refund.original_transaction_id)
        self._require_refundable_transaction(transaction)
        amount_cents = payload.get("amount_cents", refund.amount_cents)
        ensure_amount(amount_cents)
        received = _as_date(payload.get("received_at", refund.received_at))
        rows = self._allocation_rows(transaction, amount_cents)

        with self._db.transaction():
            from_status = str(refund.status)
            refund.amount_cents = amount_cents
            refund.received_at = received
            refund.resubmit()
            self.repos.refunds.update(refund, expected_version)
            replace_refund_allocations(self.repos, refund_id, rows)
            refund.allocations = self.repos.refunds.allocations(refund_id)
            self.repos.reviews.add(
                ReviewRecord(
                    review_id=new_id(),
                    target_type=TargetType.REFUND,
                    target_id=refund_id,
                    reviewer_id=actor_id,
                    action=ReviewAction.RESUBMIT,
                    from_status=from_status,
                    to_status=str(refund.status),
                    reason="修改后重新提交",
                )
            )
            write_log(
                self.repos,
                actor_id,
                refund.ledger_id,
                "REFUND_RESUBMIT",
                "REFUND",
                refund_id,
                after={
                    "refund_id": refund_id,
                    "amount_cents": amount_cents,
                    "received_at": received.isoformat(),
                },
            )
        return refund


__all__ = ["RefundAllocationPreview", "RefundService"]
