"""结算与还款应用服务（M6）。

对应 UML 图 11 时序图与架构文档第 6 节的服务契约，业务规则见
REQ-012、REQ-017、REQ-018、REQ-019：

- 方案生成与锁定需要 SETTLE 权限（OWNER/ADMIN），普通成员只能登记与确认自己的还款；
- 净额用 ``SettlementCalculator`` 计算，正数为应收、负数为应付，全体和为 0；
- 生成方案前检查未决事项（待审核收支、待审核退款、待处理更正），有则列阻塞项拒绝；
- 锁定前保存快照（账目版本、成员净额、纳入交易），锁定后快照只读；
- 登记与确认分离，只有收款人确认后才减少欠款，全部结清自动归档并发布事件；
- 所有写操作在 ``Database.transaction()`` 内完成，每次状态变更写操作日志。
"""

from __future__ import annotations

import json

from ledger.core.enums import (
    AdjustmentStatus,
    AdjustmentType,
    Direction,
    RefundStatus,
    RepaymentStatus,
    SettlementStatus,
    TransactionStatus,
)
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.events import DomainEvent, EventBus
from ledger.core.ids import new_id
from ledger.core.policy import PermissionAction
from ledger.domain.refund import Refund
from ledger.domain.services import SettlementCalculator
from ledger.domain.settlement import (
    BalanceAdjustment,
    MemberBalance,
    Repayment,
    Settlement,
    SettlementItem,
    SettlementSnapshot,
)
from ledger.domain.transaction import Transaction
from ledger.infra.idempotency import stable_hash
from ledger.infra.repositories import RepositorySet

from .common import (
    AccessGuard,
    check_version,
    ensure_idempotent,
    remember_idempotent,
    write_log,
)
from .views import BalanceCard, RepaymentRow, SettlementLine, SettlementView

_REPAYMENT_SCOPE = "repayment"

_STATUS_TEXT: dict[str, str] = {
    "DRAFT": "草稿",
    "LOCKED": "已锁定",
    "PARTIALLY_PAID": "部分已还",
    "CLOSED": "已归档",
    "CANCELLED": "已取消",
}


def _status_text(status: SettlementStatus | str) -> str:
    """结算方案状态的中文文案，供提示与视图复用。"""
    return _STATUS_TEXT.get(str(status), str(status))


def _basis_with_sources(basis: str, transaction_ids: list[str]) -> str:
    """在计算依据里补上来源交易标识，便于锁定后追溯（REQ-017）。"""
    try:
        payload = json.loads(basis or "{}")
    except json.JSONDecodeError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    payload["source_transaction_ids"] = list(transaction_ids)
    return json.dumps(payload, ensure_ascii=False)


class SettlementService:
    """结算与还款用例编排。

    服务入口统一先做权限判定，再校验状态与版本，最后在一个事务里落库；
    事件在事务提交后发布，处理失败只记录日志，不影响已经写入的结果。
    """

    def __init__(
        self,
        repos: RepositorySet,
        guard: AccessGuard | None = None,
        events: EventBus | None = None,
    ) -> None:
        self.repos = repos
        self.guard = guard or AccessGuard(repos)
        self.events = events or EventBus()
        self.calculator = SettlementCalculator()
        self.db = repos.settlements.db

    # ------------------------------------------------------------------ 读模型

    def balances(self, actor_id: str, ledger_id: str) -> list[BalanceCard]:
        """返回每个成员的往来净额（REQ-012、REQ-018）。

        净额包含已确认的还款，正数为应收、负数为应付，全体和为 0；
        未消耗的往来差额写在 ``next_round_diff_cents``，正数表示下一轮应收。
        """
        self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        balances, _ = self._current_balances(ledger_id)
        pending_diff: dict[str, int] = {}
        for adjustment in self.repos.settlements.adjustments(
            ledger_id, status=AdjustmentStatus.PENDING
        ):
            pending_diff[adjustment.from_member_id] = (
                pending_diff.get(adjustment.from_member_id, 0) - adjustment.amount_cents
            )
            pending_diff[adjustment.to_member_id] = (
                pending_diff.get(adjustment.to_member_id, 0) + adjustment.amount_cents
            )
        for balance in balances:
            balance.next_round_diff_cents = pending_diff.get(balance.member_id, 0)
        return [
            BalanceCard(balance=balance, name=self.guard.nickname(balance.member_id))
            for balance in balances
        ]

    def current(self, actor_id: str, ledger_id: str) -> SettlementView | None:
        """返回该账本当前未结清方案，没有则返回 None。"""
        self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        opened = self.repos.settlements.open_for_ledger(ledger_id)
        if opened is None:
            return None
        return self._view(self._load(opened.settlement_id))

    def history(self, actor_id: str, ledger_id: str) -> list[SettlementView]:
        """返回该账本全部结算方案，按创建时间倒序。"""
        self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        return [
            self._view(self._load(summary.settlement_id))
            for summary in self.repos.settlements.list_by_ledger(ledger_id)
        ]

    def adjustments(self, actor_id: str, ledger_id: str) -> list[BalanceAdjustment]:
        """返回该账本的往来差额，供下一轮结算参考（REQ-019）。"""
        self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        return self.repos.settlements.adjustments(ledger_id)

    def decide_adjustment(
        self,
        actor_id: str,
        adjustment_id: str,
        approve: bool,
        reason: str | None = None,
    ) -> BalanceAdjustment:
        """往来差额由另一方确认后生效（REQ-018）。

        发起人默认已同意，另一方确认才把状态置为 CONFIRMED；驳回必须写原因。
        单方同意不改变余额，只有 CONFIRMED 的差额会进入下一轮结算。
        """
        adjustment = self.repos.settlements.adjustment(adjustment_id)
        if adjustment is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "差额不存在", "adjustment_id")
        self.guard.active_member(actor_id, adjustment.ledger_id)
        if adjustment.status is not AdjustmentStatus.PENDING:
            raise BusinessError(ErrorCode.E_STATE, "差额已处理", "status")
        from_member = self.repos.members.by_id(adjustment.from_member_id)
        to_member = self.repos.members.by_id(adjustment.to_member_id)
        parties = {m.user_id for m in (from_member, to_member) if m is not None}
        if actor_id not in parties:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "只有往来双方可以确认差额", "actor_id")
        if actor_id == adjustment.requested_by:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "需要对方确认后才能生效", "actor_id")
        with self.db.transaction():
            if approve:
                adjustment.confirm(actor_id)
                action = "ADJUSTMENT_CONFIRM"
            else:
                text = (reason or "").strip()
                if not text:
                    raise BusinessError(ErrorCode.E_VALIDATION, "驳回原因不能为空", "reason")
                adjustment.reject(text)
                action = "ADJUSTMENT_REJECT"
            self.repos.settlements.update_adjustment(adjustment)
            write_log(
                self.repos,
                actor_id,
                adjustment.ledger_id,
                action,
                "ADJUSTMENT",
                adjustment.adjustment_id,
                reason=reason or "",
            )
        return adjustment

    # ------------------------------------------------------------------ 方案

    def create(self, actor_id: str, ledger_id: str) -> Settlement:
        """生成草稿方案与转账建议，保存计算依据（REQ-017）。

        未决事项、已有未结清方案、净额全为 0 三种情况都会拒绝生成。
        """
        self.guard.require(actor_id, ledger_id, PermissionAction.SETTLE)
        opened = self.repos.settlements.open_for_ledger(ledger_id)
        if opened is not None:
            raise BusinessError(
                ErrorCode.E_STATE,
                f"该账本已有未结清方案（{_status_text(opened.status)}），请先结清或取消",
                "ledger_id",
            )

        blockers = self._blockers(ledger_id)
        if blockers:
            error = BusinessError(
                ErrorCode.E_STATE,
                "存在未决事项，不能生成结算方案：" + "；".join(blockers),
                "blockers",
            )
            error.blockers = blockers
            raise error

        balances, transaction_ids = self._current_balances(ledger_id)
        if not balances or all(balance.net_cents == 0 for balance in balances):
            raise BusinessError(ErrorCode.E_STATE, "所有成员净额均为 0，无需生成结算方案", "balances")

        items = self.calculator.suggest_transfers(balances)
        for item in items:
            item.basis = _basis_with_sources(item.basis, transaction_ids)

        settlement = Settlement(
            settlement_id=new_id(), ledger_id=ledger_id, created_by=actor_id
        )
        settlement.generate(
            items,
            self._snapshot(
                settlement.settlement_id,
                self.guard.ledger(ledger_id).version,
                balances,
                transaction_ids,
            ),
        )
        with self.db.transaction():
            self.repos.settlements.add(settlement)
            for item in settlement.items:
                self.repos.settlements.add_item(item)
            write_log(
                self.repos,
                actor_id,
                ledger_id,
                "CREATE",
                "SETTLEMENT",
                settlement.settlement_id,
                after={
                    "status": str(settlement.status),
                    "items": len(settlement.items),
                    "total_cents": sum(item.amount_cents for item in settlement.items),
                },
            )
        return settlement

    def lock(self, actor_id: str, settlement_id: str, expected_version: int) -> Settlement:
        """确认锁定并保存冻结快照（REQ-017、REQ-019）。

        锁定前按最新账目重算净额，与方案里已存的转账建议逐成员比对；
        账目已变化时拒绝锁定并要求重新生成，快照只记录建议覆盖的收支。
        """
        settlement = self._load(settlement_id)
        self.guard.require(actor_id, settlement.ledger_id, PermissionAction.SETTLE)
        check_version(expected_version, settlement.version)
        if settlement.status is not SettlementStatus.DRAFT:
            raise BusinessError(
                ErrorCode.E_STATE,
                f"{_status_text(settlement.status)}方案不能再锁定",
                "status",
            )

        base_version = settlement.version
        balances, transaction_ids = self._current_balances(settlement.ledger_id)
        self._ensure_items_current(settlement, balances, transaction_ids)
        with self.db.transaction():
            snapshot = settlement.snapshot
            if snapshot is None:
                snapshot = self._snapshot(
                    settlement.settlement_id,
                    self.guard.ledger(settlement.ledger_id).version,
                    balances,
                    transaction_ids,
                )
                self.repos.settlements.add_snapshot(snapshot)
            settlement.snapshot = snapshot
            settlement.lock()
            self.repos.settlements.update(settlement, base_version)
            for adjustment in self.repos.settlements.adjustments(
                settlement.ledger_id, status=AdjustmentStatus.CONFIRMED
            ):
                adjustment.settle(settlement.settlement_id)
                self.repos.settlements.update_adjustment(adjustment)
            write_log(
                self.repos,
                actor_id,
                settlement.ledger_id,
                "LOCK",
                "SETTLEMENT",
                settlement.settlement_id,
                before={"status": str(SettlementStatus.DRAFT)},
                after={
                    "status": str(settlement.status),
                    "transaction_ids": snapshot.transaction_id_list(),
                    "member_balances": len(snapshot.balance_rows()),
                },
            )
        self.events.publish(
            DomainEvent(
                type="SettlementLocked",
                payload={
                    "settlement_id": settlement.settlement_id,
                    "ledger_id": settlement.ledger_id,
                    "actor_id": actor_id,
                    "status": str(settlement.status),
                },
            )
        )
        return settlement

    def cancel(
        self,
        actor_id: str,
        settlement_id: str,
        reason: str,
        expected_version: int,
    ) -> Settlement:
        """取消草稿或已锁定方案（REQ-019）。

        已有确认的还款时拒绝；所有待确认登记置为 WITHDRAWN 并写入取消原因，
        取消后这些旧登记不能再被确认。
        """
        settlement = self._load(settlement_id)
        self.guard.require(actor_id, settlement.ledger_id, PermissionAction.SETTLE)
        check_version(expected_version, settlement.version)
        if not isinstance(reason, str) or not reason.strip():
            raise BusinessError(ErrorCode.E_VALIDATION, "取消原因不能为空", "reason")
        if settlement.status not in (SettlementStatus.DRAFT, SettlementStatus.LOCKED):
            raise BusinessError(
                ErrorCode.E_STATE,
                f"{_status_text(settlement.status)}方案不能取消",
                "status",
            )
        if any(
            repayment.status is RepaymentStatus.CONFIRMED
            for repayment in settlement.repayments
        ):
            raise BusinessError(
                ErrorCode.E_STATE, "已有确认的还款，不能取消结算方案", "repayments"
            )

        before_status = str(settlement.status)
        base_version = settlement.version
        pending = [
            repayment
            for repayment in settlement.repayments
            if repayment.status is RepaymentStatus.PENDING
        ]
        with self.db.transaction():
            for repayment in pending:
                base = repayment.version
                repayment.withdraw()
                repayment.reject_reason = f"结算方案已取消：{reason.strip()}"
                self.repos.settlements.update_repayment(repayment, base)
            settlement.cancel(reason)
            self.repos.settlements.update(settlement, base_version)
            write_log(
                self.repos,
                actor_id,
                settlement.ledger_id,
                "CANCEL",
                "SETTLEMENT",
                settlement.settlement_id,
                before={"status": before_status},
                after={
                    "status": str(settlement.status),
                    "withdrawn_repayments": len(pending),
                },
                reason=reason.strip(),
            )
        return settlement

    # ------------------------------------------------------------------ 还款

    def register_repayment(
        self,
        actor_id: str,
        item_id: str,
        amount_cents: int,
        idempotency_key: str | None = None,
    ) -> Repayment:
        """登记一笔线下还款（REQ-018、REQ-021）。

        只有该转账项的应付方本人可以登记，金额为正且不超过剩余应付额；
        相同幂等键直接返回原登记，不重复创建。
        """
        replayed = ensure_idempotent(self.repos, _REPAYMENT_SCOPE, idempotency_key, "")
        request_hash = stable_hash(
            {
                "actor_id": actor_id,
                "item_id": item_id,
                "amount_cents": amount_cents,
            }
        )
        if replayed:
            record = self.repos.idempotency.get(_REPAYMENT_SCOPE, idempotency_key or "")
            if record is not None and record.request_hash != request_hash:
                raise BusinessError(
                    ErrorCode.E_IDEMPOTENT, "相同请求键对应不同请求内容", "idempotency_key"
                )
            stored = self.repos.settlements.repayment(replayed)
            if stored is not None:
                return stored

        settlement = self._settlement_for_item(actor_id, item_id)
        member = self.guard.member(actor_id, settlement.ledger_id)
        item = settlement.item(item_id)
        if member.member_id != item.from_member_id:
            raise BusinessError(
                ErrorCode.E_FORBIDDEN, "只有应付方本人可以登记还款", "actor_id"
            )

        base_version = settlement.version
        with self.db.transaction():
            repayment = settlement.register_repayment(
                new_id(),
                item.item_id,
                item.from_member_id,
                item.to_member_id,
                amount_cents,
                idempotency_key,
            )
            self.repos.settlements.add_repayment(repayment)
            self.repos.settlements.update(settlement, base_version)
            remember_idempotent(
                self.repos,
                _REPAYMENT_SCOPE,
                idempotency_key,
                repayment.repayment_id,
                request_hash,
            )
            write_log(
                self.repos,
                actor_id,
                settlement.ledger_id,
                "REGISTER",
                "REPAYMENT",
                repayment.repayment_id,
                after={
                    "settlement_id": settlement.settlement_id,
                    "item_id": item.item_id,
                    "amount_cents": repayment.amount_cents,
                    "status": str(repayment.status),
                },
            )
        return repayment

    def confirm_repayment(
        self, actor_id: str, repayment_id: str, expected_version: int
    ) -> Repayment:
        """收款人确认还款，扣减剩余额度并更新方案状态（REQ-018）。

        只有应收方本人可以确认；累计确认额不得超过该转账项的应付额；
        全部付清时方案转为 CLOSED 并记录归档时间。
        """
        repayment = self._repayment(repayment_id)
        settlement = self._load(repayment.settlement_id)
        member = self.guard.member(actor_id, settlement.ledger_id)
        if member.member_id != repayment.payee_id:
            raise BusinessError(
                ErrorCode.E_FORBIDDEN, "只有应收方本人可以确认收款", "actor_id"
            )
        check_version(expected_version, repayment.version)

        current = settlement.repayment(repayment_id)
        if settlement.status not in (
            SettlementStatus.LOCKED,
            SettlementStatus.PARTIALLY_PAID,
        ):
            raise BusinessError(
                ErrorCode.E_STATE,
                f"{_status_text(settlement.status)}方案不能确认收款",
                "status",
            )
        if current.status is not RepaymentStatus.PENDING:
            raise BusinessError(
                ErrorCode.E_STATE, "只有待确认的还款登记可以确认", "status"
            )
        item = settlement.item(current.item_id)
        paid = settlement.confirmed_cents(item.item_id)
        if paid + current.amount_cents > item.amount_cents:
            raise BusinessError(
                ErrorCode.E_LIMIT,
                f"确认金额超过该笔应付额，剩余 {item.amount_cents - paid} 分",
                "amount_cents",
            )

        base_repayment = current.version
        base_settlement = settlement.version
        with self.db.transaction():
            confirmed = settlement.confirm_repayment(repayment_id, actor_id)
            self.repos.settlements.update_repayment(confirmed, base_repayment)
            self.repos.settlements.add_confirmation(settlement.confirmations[-1])
            self.repos.settlements.update(settlement, base_settlement)
            write_log(
                self.repos,
                actor_id,
                settlement.ledger_id,
                "CONFIRM",
                "REPAYMENT",
                confirmed.repayment_id,
                after={
                    "settlement_id": settlement.settlement_id,
                    "settlement_status": str(settlement.status),
                    "amount_cents": confirmed.amount_cents,
                },
            )
        if settlement.status is SettlementStatus.CLOSED:
            self.events.publish(
                DomainEvent(
                    type="SettlementClosed",
                    payload={
                        "settlement_id": settlement.settlement_id,
                        "ledger_id": settlement.ledger_id,
                        "actor_id": actor_id,
                        "status": str(settlement.status),
                    },
                )
            )
        return confirmed

    def withdraw_repayment(
        self, actor_id: str, repayment_id: str, expected_version: int
    ) -> Repayment:
        """付款人撤回待确认的还款登记，余额不变（REQ-021）。"""
        repayment = self._repayment(repayment_id)
        settlement = self._load(repayment.settlement_id)
        member = self.guard.member(actor_id, settlement.ledger_id)
        if member.member_id != repayment.payer_id:
            raise BusinessError(
                ErrorCode.E_FORBIDDEN, "只有付款人本人可以撤回还款登记", "actor_id"
            )
        check_version(expected_version, repayment.version)

        current = settlement.repayment(repayment_id)
        base_version = current.version
        with self.db.transaction():
            current.withdraw()
            self.repos.settlements.update_repayment(current, base_version)
            write_log(
                self.repos,
                actor_id,
                settlement.ledger_id,
                "WITHDRAW",
                "REPAYMENT",
                current.repayment_id,
                after={
                    "settlement_id": settlement.settlement_id,
                    "status": str(current.status),
                },
            )
        return current

    def reject_repayment(
        self,
        actor_id: str,
        repayment_id: str,
        reason: str,
        expected_version: int,
    ) -> Repayment:
        """收款人拒绝待确认的还款登记，原因必填（REQ-021）。"""
        repayment = self._repayment(repayment_id)
        settlement = self._load(repayment.settlement_id)
        member = self.guard.member(actor_id, settlement.ledger_id)
        if member.member_id != repayment.payee_id:
            raise BusinessError(
                ErrorCode.E_FORBIDDEN, "只有应收方本人可以拒绝还款登记", "actor_id"
            )
        check_version(expected_version, repayment.version)

        current = settlement.repayment(repayment_id)
        base_version = current.version
        with self.db.transaction():
            current.reject(reason)
            self.repos.settlements.update_repayment(current, base_version)
            write_log(
                self.repos,
                actor_id,
                settlement.ledger_id,
                "REJECT",
                "REPAYMENT",
                current.repayment_id,
                after={
                    "settlement_id": settlement.settlement_id,
                    "status": str(current.status),
                },
                reason=current.reject_reason,
            )
        return current

    # ------------------------------------------------------------------ 差额

    def record_adjustment(
        self,
        actor_id: str,
        ledger_id: str,
        adjustment_type: AdjustmentType = AdjustmentType.REFUND,
        reason: str = "结清后差额",
    ) -> list[BalanceAdjustment]:
        """结清后把新增退款等造成的往来差额登记为下一轮待处理项（REQ-019）。

        差额方向按当前真实净额生成：净额为负的成员应付给净额为正的成员，
        记录只作下一轮结算的依据，不改动已归档的结算方案。
        存在未结清方案时拒绝登记，避免把本轮尚未收回的欠款重复算成下一轮差额。
        """
        self.guard.require(actor_id, ledger_id, PermissionAction.SETTLE)
        opened = self.repos.settlements.open_for_ledger(ledger_id)
        if opened is not None:
            raise BusinessError(
                ErrorCode.E_STATE,
                f"该账本还有未结清方案（{_status_text(opened.status)}），请先结清后再登记差额",
                "ledger_id",
            )
        closed = self.repos.settlements.list_by_ledger(ledger_id, SettlementStatus.CLOSED)
        if not closed:
            raise BusinessError(
                ErrorCode.E_STATE, "该账本还没有已归档的结算方案，不能登记差额", "ledger_id"
            )
        if self.repos.settlements.adjustments(ledger_id, status=AdjustmentStatus.PENDING):
            raise BusinessError(
                ErrorCode.E_STATE, "该账本已有待处理差额，请先处理后再登记", "ledger_id"
            )
        balances, _ = self._current_balances(ledger_id)
        if not balances or all(balance.net_cents == 0 for balance in balances):
            raise BusinessError(ErrorCode.E_STATE, "当前没有往来差额", "balances")

        adjustments = [
            BalanceAdjustment(
                adjustment_id=new_id(),
                ledger_id=ledger_id,
                type=adjustment_type,
                from_member_id=suggestion.from_member_id,
                to_member_id=suggestion.to_member_id,
                amount_cents=suggestion.amount_cents,
                original_ref_type="SETTLEMENT",
                original_ref_id=closed[0].settlement_id,
                reason=reason,
                status=AdjustmentStatus.PENDING,
                requested_by=actor_id,
                settlement_id=closed[0].settlement_id,
            )
            for suggestion in self.calculator.suggest_transfers(balances)
        ]
        with self.db.transaction():
            for adjustment in adjustments:
                self.repos.settlements.add_adjustment(adjustment)
            write_log(
                self.repos,
                actor_id,
                ledger_id,
                "ADJUST",
                "BALANCE_ADJUSTMENT",
                closed[0].settlement_id,
                after={"count": len(adjustments), "reason": reason},
            )
        return adjustments

    # ------------------------------------------------------------------ 内部

    def _load(self, settlement_id: str) -> Settlement:
        """按标识加载方案及其子对象，不存在抛 E_NOT_FOUND。"""
        settlement = self.repos.settlements.by_id(settlement_id, with_children=True)
        if settlement is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "结算方案不存在", "settlement_id")
        return settlement

    def _repayment(self, repayment_id: str) -> Repayment:
        """按标识取还款登记，不存在抛 E_NOT_FOUND。"""
        repayment = self.repos.settlements.repayment(repayment_id)
        if repayment is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "还款登记不存在", "repayment_id")
        return repayment

    def _settlement_for_item(self, actor_id: str, item_id: str) -> Settlement:
        """沿着当前用户参与的账本找到转账建议所属方案。

        仓储没有按建议反查方案的接口，这里只在用户自己的账本内遍历，
        不写原生 SQL，也不越权读取其他账本。
        """
        for ledger in self.repos.ledgers.list_for_user(actor_id):
            for summary in self.repos.settlements.list_by_ledger(ledger.ledger_id):
                for item in self.repos.settlements.items(summary.settlement_id):
                    if item.item_id == item_id:
                        return self._load(summary.settlement_id)
        raise BusinessError(ErrorCode.E_NOT_FOUND, "转账建议不存在", "item_id")

    def _transactions(self, ledger_id: str) -> list[Transaction]:
        """加载账本全部收支并补齐分摊，供结算计算使用。"""
        transactions = self.repos.transactions.list(ledger_id)
        for transaction in transactions:
            transaction.splits = self.repos.transactions.splits(transaction.transaction_id)
        return transactions

    def _refunds(self, ledger_id: str) -> list[Refund]:
        """加载账本全部退款并补齐分配明细。"""
        refunds: list[Refund] = []
        for transaction in self.repos.transactions.list(ledger_id):
            for refund in self.repos.refunds.list_by_original(transaction.transaction_id):
                refund.allocations = self.repos.refunds.allocations(refund.refund_id)
                refunds.append(refund)
        return refunds

    def _confirmed_repayments(self, ledger_id: str) -> list[Repayment]:
        """汇总该账本历次方案里已确认的还款，参与净额计算。"""
        repayments: list[Repayment] = []
        for summary in self.repos.settlements.list_by_ledger(ledger_id):
            repayments.extend(
                repayment
                for repayment in self.repos.settlements.list_repayments(
                    summary.settlement_id, RepaymentStatus.CONFIRMED
                )
                if repayment.status is RepaymentStatus.CONFIRMED
            )
        return repayments

    def _current_balances(
        self, ledger_id: str
    ) -> tuple[list[MemberBalance], list[str]]:
        """计算当前成员净额，并返回纳入结算的已生效收支标识。

        净额一律由生效收支、退款和已确认还款算出；差额记录只作历史凭据，
        退款等变化已经体现在净额里，不能再把已确认差额叠加一次（REQ-019）。
        """
        transactions = self._transactions(ledger_id)
        balances = self.calculator.net_balances(
            transactions, self._refunds(ledger_id), self._confirmed_repayments(ledger_id)
        )
        transaction_ids = [
            transaction.transaction_id
            for transaction in transactions
            if transaction.status is TransactionStatus.EFFECTIVE
            and transaction.direction in (Direction.EXPENSE, Direction.INCOME)
        ]
        return balances, transaction_ids

    def _item_nets(self, items: list[SettlementItem]) -> dict[str, int]:
        """把转账建议折算成每个成员的净额，正数为应收、负数为应付。"""
        net: dict[str, int] = {}
        for item in items:
            net[item.from_member_id] = (
                net.get(item.from_member_id, 0) - item.amount_cents
            )
            net[item.to_member_id] = net.get(item.to_member_id, 0) + item.amount_cents
        return net

    def _source_transaction_ids(self, items: list[SettlementItem]) -> set[str]:
        """从建议的计算依据里取出生成方案时的来源收支标识。"""
        transaction_ids: set[str] = set()
        for item in items:
            try:
                payload = json.loads(item.basis or "{}")
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict):
                continue
            for value in payload.get("source_transaction_ids", []):
                transaction_ids.add(str(value))
        return transaction_ids

    def _ensure_items_current(
        self,
        settlement: Settlement,
        balances: list[MemberBalance],
        transaction_ids: list[str],
    ) -> None:
        """锁定前比对最新净额与已存建议，账目变了就要求重新生成（REQ-017、REQ-021）。"""
        current = {balance.member_id: balance.net_cents for balance in balances}
        stored = self._item_nets(settlement.items)
        for member_id in set(current) | set(stored):
            if current.get(member_id, 0) != stored.get(member_id, 0):
                raise BusinessError(
                    ErrorCode.E_CONFLICT, "账目已变化，请重新生成方案", "items"
                )
        if self._source_transaction_ids(settlement.items) != set(transaction_ids):
            raise BusinessError(
                ErrorCode.E_CONFLICT, "账目已变化，请重新生成方案", "items"
            )

    def _blockers(self, ledger_id: str) -> list[str]:
        """列出阻止生成方案的未决事项（时序图分支 A）。"""
        pending_transactions = self.repos.transactions.list(
            ledger_id, status=TransactionStatus.PENDING_REVIEW
        )
        pending_refunds = [
            refund
            for refund in self._refunds(ledger_id)
            if refund.status is RefundStatus.PENDING_REVIEW
        ]
        pending_corrections = self.repos.corrections.list_pending(ledger_id)
        blockers: list[str] = []
        if pending_transactions:
            blockers.append(f"待审核收支 {len(pending_transactions)} 笔")
        if pending_refunds:
            blockers.append(f"待审核退款 {len(pending_refunds)} 笔")
        if pending_corrections:
            blockers.append(f"待处理更正 {len(pending_corrections)} 件")
        return blockers

    def _snapshot(
        self,
        settlement_id: str,
        ledger_version: int,
        balances: list[MemberBalance],
        transaction_ids: list[str],
    ) -> SettlementSnapshot:
        """构造结算快照，成员净额与交易标识以 JSON 原文保存。"""
        rows = [
            {
                "member_id": balance.member_id,
                "display_name": self.guard.nickname(balance.member_id),
                "net_cents": balance.net_cents,
                "receivable_cents": balance.receivable_cents,
                "payable_cents": balance.payable_cents,
            }
            for balance in balances
        ]
        return SettlementSnapshot(
            snapshot_id=new_id(),
            settlement_id=settlement_id,
            ledger_version=ledger_version,
            member_balances=json.dumps(rows, ensure_ascii=False),
            transaction_ids=json.dumps(list(transaction_ids), ensure_ascii=False),
        )

    def _view(self, settlement: Settlement) -> SettlementView:
        """把方案聚合装配成界面视图，转账行带已付与剩余。"""
        lines: list[SettlementLine] = []
        for item in settlement.items:
            paid = settlement.confirmed_cents(item.item_id)
            lines.append(
                SettlementLine(
                    item=item,
                    from_name=self.guard.nickname(item.from_member_id),
                    to_name=self.guard.nickname(item.to_member_id),
                    paid_cents=paid,
                    remaining_cents=max(item.amount_cents - paid, 0),
                )
            )
        rows = [
            RepaymentRow(
                repayment=repayment,
                payer_name=self.guard.nickname(repayment.payer_id),
                payee_name=self.guard.nickname(repayment.payee_id),
                confirmed=repayment.status is RepaymentStatus.CONFIRMED,
            )
            for repayment in settlement.repayments
        ]
        has_confirmed = any(
            repayment.status is RepaymentStatus.CONFIRMED
            for repayment in settlement.repayments
        )
        return SettlementView(
            settlement=settlement,
            lines=lines,
            repayments=rows,
            status_text=_status_text(settlement.status),
            can_lock=settlement.status is SettlementStatus.DRAFT,
            can_cancel=settlement.status in (SettlementStatus.DRAFT, SettlementStatus.LOCKED)
            and not has_confirmed,
            snapshot_at=(
                settlement.snapshot.captured_at if settlement.snapshot is not None else None
            ),
        )


__all__ = ["SettlementService"]
