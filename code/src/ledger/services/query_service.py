"""查询统计服务：组合条件查询、个人消费汇总与成员统计。

对应架构文档第 6 节 QueryService 与 REQ-012、REQ-013、REQ-014、REQ-015。
统计只认已生效记录；退款按实际到账月份冲减，不改原支出月份。
"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import replace
from datetime import date, datetime

from ledger.core.enums import Direction, MemberStatus, RefundStatus, TransactionStatus
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.policy import PermissionAction
from ledger.domain.identity import Ledger, LedgerMember
from ledger.domain.readmodel import ConsumptionSummary, MemberStatistics, QueryCondition
from ledger.domain.refund import Refund
from ledger.domain.services import SettlementCalculator
from ledger.domain.settlement import Repayment
from ledger.domain.transaction import Transaction
from ledger.infra.repositories import RepositorySet
from ledger.services.common import AccessGuard, Page
from ledger.services.views import MemberStatisticsRow, TransactionRow


def _validate_range(start: date, end: date) -> None:
    """统计区间必须有序。"""
    if not isinstance(start, date) or not isinstance(end, date):
        raise BusinessError(ErrorCode.E_VALIDATION, "统计区间必须是日期", "start_date")
    if start > end:
        raise BusinessError(ErrorCode.E_VALIDATION, "开始日期不能晚于结束日期", "start_date")


def _with_splits(repos: RepositorySet, transaction: Transaction) -> Transaction:
    """补齐收支的分摊明细，供成员与份额统计使用。"""
    transaction.splits = repos.transactions.splits(transaction.transaction_id)
    return transaction


def effective_transactions(
    repos: RepositorySet,
    ledger_id: str,
    start: date | None = None,
    end: date | None = None,
) -> list[Transaction]:
    """读取账本内已生效收支并补齐分摊。"""
    condition = QueryCondition(date_from=start, date_to=end)
    transactions = repos.transactions.list(ledger_id, condition, status=TransactionStatus.EFFECTIVE)
    return [_with_splits(repos, item) for item in transactions]


def effective_refunds(repos: RepositorySet, ledger_id: str) -> list[Refund]:
    """读取账本内全部已生效退款并补齐分配明细。"""
    refunds: list[Refund] = []
    for transaction in repos.transactions.list(ledger_id):
        for refund in repos.refunds.list_by_original(
            transaction.transaction_id, RefundStatus.EFFECTIVE
        ):
            refund.allocations = repos.refunds.allocations(refund.refund_id)
            refunds.append(refund)
    return refunds


def member_refund_amount(refund: Refund, member_id: str) -> int:
    """一笔退款中分给指定成员的金额。"""
    return sum(
        allocation.amount_cents
        for allocation in refund.allocations
        if allocation.member_id == member_id
    )


def _load_category_names(repos: RepositorySet, ledger_id: str) -> dict[str | None, str]:
    """读取指定账本的类别名称映射。"""
    mapping: dict[str | None, str] = {None: "未分类"}
    for category in repos.categories.list_by_ledger(ledger_id, include_archived=True):
        mapping[category.category_id] = category.name
    return mapping


def member_flow(
    repos: RepositorySet,
    ledger: Ledger,
    member: LedgerMember,
    start: date,
    end: date,
    category_id: str | None = None,
) -> tuple[int, int, int, dict[str, int]]:
    """计算成员在区间内的消费、退款、普通收入与分类净额。

    私人账取整笔金额，共享账取本人分摊份额；退款按 received_at 落月，
    分类归入原支出类别，与同口径明细保持一致。
    """
    _validate_range(start, end)
    names = _load_category_names(repos, ledger.ledger_id)
    gross = 0
    refund_total = 0
    income = 0
    by_category: dict[str, int] = {}

    for transaction in effective_transactions(repos, ledger.ledger_id, start, end):
        if category_id is not None and transaction.category_id != category_id:
            continue
        amount = transaction.amount_cents
        if not ledger.is_personal():
            amount = sum(
                split.share_cents
                for split in transaction.splits
                if split.member_id == member.member_id
            )
        if transaction.direction is Direction.INCOME:
            income += amount
            continue
        gross += amount
        name = names.get(transaction.category_id, transaction.category_id or "未分类")
        by_category[name] = by_category.get(name, 0) + amount

    for refund in effective_refunds(repos, ledger.ledger_id):
        if refund.received_at < start or refund.received_at > end:
            continue
        original = repos.transactions.by_id(refund.original_transaction_id)
        if category_id is not None and (original is None or original.category_id != category_id):
            continue
        amount = member_refund_amount(refund, member.member_id)
        if amount == 0:
            continue
        refund_total += amount
        category_key = original.category_id if original is not None else None
        name = names.get(category_key, category_key or "未分类")
        by_category[name] = by_category.get(name, 0) - amount

    by_category = {name: value for name, value in by_category.items() if value != 0}
    return gross, refund_total, income, by_category


def ledger_flow(
    repos: RepositorySet,
    ledger: Ledger,
    start: date,
    end: date,
    category_id: str | None = None,
) -> tuple[int, int]:
    """计算整本账在区间内的消费与退款总额，供共享与活动预算使用。"""
    _validate_range(start, end)
    gross = 0
    for transaction in effective_transactions(repos, ledger.ledger_id, start, end):
        if transaction.direction is not Direction.EXPENSE:
            continue
        if category_id is not None and transaction.category_id != category_id:
            continue
        gross += transaction.amount_cents
    refund_total = 0
    for refund in effective_refunds(repos, ledger.ledger_id):
        if refund.received_at < start or refund.received_at > end:
            continue
        original = repos.transactions.by_id(refund.original_transaction_id)
        if category_id is not None and (original is None or original.category_id != category_id):
            continue
        refund_total += refund.amount_cents
    return gross, refund_total


def _confirmed_repayments(
    repos: RepositorySet, ledger_id: str
) -> list[Repayment]:
    """读取账本内全部已确认还款。"""
    repayments: list[Repayment] = []
    for settlement in repos.settlements.list_by_ledger(ledger_id):
        repayments.extend(
            repos.settlements.list_repayments(settlement.settlement_id, "CONFIRMED")
        )
    return repayments


class QueryService:
    """查询统计应用服务（REQ-012 至 REQ-015）。"""

    def __init__(self, repos: RepositorySet, guard: AccessGuard | None = None) -> None:
        self.repos = repos
        self.guard = guard or AccessGuard(repos)

    def _visible(self, member: LedgerMember, transaction: Transaction) -> bool:
        """退出成员只能看到本人付款或本人参与的记录。"""
        if member.status not in (MemberStatus.EXITED, MemberStatus.REMOVED):
            return True
        if transaction.payer_member_id == member.member_id:
            return True
        return any(split.member_id == member.member_id for split in transaction.splits)

    def _to_row(self, transaction: Transaction) -> TransactionRow:
        """把收支聚合转换为界面行，补类别名与人员名。"""
        category = (
            self.repos.categories.by_id(transaction.category_id)
            if transaction.category_id
            else None
        )
        payer_name = self.guard.nickname(transaction.payer_member_id or "")
        recorder = self.repos.users.by_id(transaction.recorder_id)
        participant_names = [
            self.guard.nickname(split.member_id) for split in transaction.splits
        ]
        return TransactionRow(
            transaction=transaction,
            category_name=category.name if category else "未分类",
            payer_name=payer_name,
            recorder_name=recorder.nickname if recorder else "未知用户",
            participant_names=participant_names,
        )

    def query(
        self,
        actor_id: str,
        ledger_id: str,
        condition: QueryCondition | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[TransactionRow]:
        """按组合条件查询收支，成员条件同时匹配付款人与分摊成员。

        分页在可见范围过滤之后执行，避免越权记录占用页码。
        """
        condition = QueryCondition() if condition is None else condition
        if not isinstance(condition, QueryCondition):
            raise BusinessError(ErrorCode.E_VALIDATION, "查询条件类型不正确", "condition")
        member = self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        if limit is not None:
            Page(limit=limit, offset=offset).validate()
        elif offset < 0:
            raise BusinessError(ErrorCode.E_VALIDATION, "偏移量不能为负", "offset")

        db_condition = replace(condition, member_ids=[]) if condition.member_ids else condition
        rows: list[TransactionRow] = []
        for transaction in self.repos.transactions.list(ledger_id, db_condition):
            _with_splits(self.repos, transaction)
            if condition.member_ids:
                related = transaction.payer_member_id in condition.member_ids or any(
                    split.member_id in condition.member_ids for split in transaction.splits
                )
                if not related:
                    continue
            if not self._visible(member, transaction):
                continue
            rows.append(self._to_row(transaction))

        if limit is None:
            return rows[offset:]
        return rows[offset : offset + limit]

    def personal_summary(
        self, actor_id: str, ledger_id: str, year: int, month: int
    ) -> ConsumptionSummary:
        """个人某月消费汇总：私人全额加共享本人份额，退款按到账月冲减。"""
        ledger = self.guard.ledger(ledger_id)
        member = self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        if isinstance(year, bool) or not isinstance(year, int) or not 1900 <= year <= 2200:
            raise BusinessError(ErrorCode.E_VALIDATION, "年份不合法", "year")
        if isinstance(month, bool) or not isinstance(month, int) or not 1 <= month <= 12:
            raise BusinessError(ErrorCode.E_VALIDATION, "月份应在 1–12 之间", "month")
        start = date(year, month, 1)
        end = date(year, month, _days_in_month(year, month))
        gross, refund_total, income, by_category = member_flow(
            self.repos, ledger, member, start, end
        )
        summary = ConsumptionSummary(
            period_start=start,
            period_end=end,
            gross_consumption_cents=gross,
            refund_amount_cents=refund_total,
            income_cents=income,
            by_category=by_category,
        )
        summary.recalculate()
        return summary

    def category_summary(
        self, actor_id: str, ledger_id: str, start_date: date, end_date: date
    ) -> dict[str, int]:
        """个人在任意区间内按类别汇总的净消费。"""
        ledger = self.guard.ledger(ledger_id)
        member = self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        _validate_range(start_date, end_date)
        _, _, _, by_category = member_flow(
            self.repos, ledger, member, start_date, end_date
        )
        return by_category

    def member_statistics(
        self, actor_id: str, ledger_id: str, start_date: date, end_date: date
    ) -> list[MemberStatisticsRow]:
        """成员区间统计与当前应收应付，净额口径与结算服务一致。"""
        ledger = self.guard.ledger(ledger_id)
        viewer = self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        _validate_range(start_date, end_date)
        members = self.repos.members.list_by_ledger(ledger_id)
        if viewer.status in (MemberStatus.EXITED, MemberStatus.REMOVED):
            members = [item for item in members if item.member_id == viewer.member_id]

        stats = {item.member_id: MemberStatistics(member_id=item.member_id) for item in members}
        for transaction in effective_transactions(
            self.repos, ledger_id, start_date, end_date
        ):
            if transaction.direction is not Direction.EXPENSE:
                continue
            if transaction.payer_member_id in stats:
                stats[transaction.payer_member_id].paid_cents += transaction.amount_cents
            for split in transaction.splits:
                if split.member_id in stats:
                    stats[split.member_id].share_cents += split.share_cents

        for refund in effective_refunds(self.repos, ledger_id):
            if refund.received_at < start_date or refund.received_at > end_date:
                continue
            for allocation in refund.allocations:
                if allocation.member_id in stats:
                    stats[allocation.member_id].refunded_cents += allocation.amount_cents

        all_transactions = [
            _with_splits(self.repos, item)
            for item in self.repos.transactions.list(ledger_id)
        ]
        all_refunds = effective_refunds(self.repos, ledger_id)
        repayments = _confirmed_repayments(self.repos, ledger_id)
        for repayment in repayments:
            if repayment.status.value != "CONFIRMED":
                continue
            if repayment.payer_id in stats and _in_range(
                repayment.confirmed_at, start_date, end_date
            ):
                stats[repayment.payer_id].confirmed_repayment_cents += repayment.amount_cents

        balances = SettlementCalculator().net_balances(
            all_transactions, all_refunds, repayments
        )
        for balance in balances:
            if balance.member_id in stats:
                stats[balance.member_id].receivable_cents = balance.receivable_cents
                stats[balance.member_id].payable_cents = balance.payable_cents

        return [
            MemberStatisticsRow(
                statistics=stats[item.member_id],
                name=self.guard.nickname(item.member_id),
            )
            for item in members
        ]


def _days_in_month(year: int, month: int) -> int:
    """返回某年某月的天数。"""
    return monthrange(year, month)[1]


def _in_range(moment: datetime | None, start: date, end: date) -> bool:
    """判断时间点是否落在含首尾的日期区间内。"""
    if moment is None:
        return False
    return start <= moment.date() <= end
