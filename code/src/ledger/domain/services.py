"""领域服务：结算计算与预算判定。

对应 UML 图 5 领域服务（SettlementCalculator、BudgetEvaluator），
业务规则见 REQ-016、REQ-017、REQ-018、REQ-019。
两个服务都是无状态纯函数，输入为 dataclass 列表，不读写数据库。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Iterable

from ..core.enums import (
    AdjustmentStatus,
    AdjustmentType,
    Direction,
    RefundStatus,
    RepaymentStatus,
    TransactionStatus,
)
from ..core.errors import BusinessError, ErrorCode
from ..core.ids import new_id
from .refund import Refund
from .settlement import (
    BalanceAdjustment,
    MemberBalance,
    Repayment,
    SettlementItem,
)
from .transaction import Transaction


def _ledger_sum(values: Iterable[int]) -> int:
    """整数分求和，避免浮点误差。"""
    return sum(int(value) for value in values)


@dataclass(frozen=True)
class SettlementCalculator:
    """结算计算器（图 5；REQ-017、REQ-018、REQ-019）。

    净额公式与架构文档第 4 节一致：
    net_paid = 生效支出实付 - 收到的生效退款 + 已确认还款付出；
    net_share = 生效支出份额 - 收到的退款分配；
    balance = net_paid - net_share - 已确认还款收到。
    共同收入按负支出对称处理，收款人实收与各人所得都取负号，
    收款人净额为“本人份额 - 总额”，其他参与人为各自所得。
    """

    def net_balances(
        self,
        transactions: list[Transaction],
        refunds: list[Refund],
        repayments: list[Repayment],
    ) -> list[MemberBalance]:
        """计算每个成员的本轮净额，正数为应收，负数为应付。"""
        paid: dict[str, int] = {}
        share: dict[str, int] = {}
        confirmed_received: dict[str, int] = {}
        confirmed_paid: dict[str, int] = {}

        def _add(bucket: dict[str, int], member_id: str, amount: int) -> None:
            bucket[member_id] = bucket.get(member_id, 0) + amount

        for transaction in transactions:
            if transaction.status is not TransactionStatus.EFFECTIVE:
                continue
            payer = transaction.payer_member_id
            if not payer:
                continue
            # 共同收入与支出对称：收款人先记一笔负数实收，各人所得也记负数份额，
            # 收款人净额 = 本人份额 - 总额，其他参与人净额 = 各自份额。
            sign = -1 if transaction.direction is Direction.INCOME else 1
            _add(paid, payer, sign * transaction.amount_cents)
            if transaction.splits:
                for split in transaction.splits:
                    _add(share, split.member_id, sign * split.share_cents)
            else:
                _add(share, payer, sign * transaction.amount_cents)

        for refund in refunds:
            if refund.status is not RefundStatus.EFFECTIVE:
                continue
            if not refund.payer_member_id or not refund.allocations:
                continue
            allocated = _ledger_sum(item.amount_cents for item in refund.allocations)
            if allocated != refund.amount_cents:
                raise BusinessError(
                    ErrorCode.E_VALIDATION,
                    f"退款 {refund.refund_id} 分配合计与退款额不一致",
                    "allocations",
                )
            _add(paid, refund.payer_member_id, -refund.amount_cents)
            for allocation in refund.allocations:
                _add(share, allocation.member_id, -allocation.amount_cents)

        for repayment in repayments:
            if repayment.status is not RepaymentStatus.CONFIRMED:
                continue
            _add(confirmed_paid, repayment.payer_id, repayment.amount_cents)
            _add(confirmed_received, repayment.payee_id, repayment.amount_cents)
            _add(paid, repayment.payer_id, repayment.amount_cents)

        member_ids = set(paid) | set(share) | set(confirmed_received) | set(confirmed_paid)
        balances: list[MemberBalance] = []
        for member_id in sorted(member_ids):
            net_paid = paid.get(member_id, 0)
            net_share = share.get(member_id, 0)
            received = confirmed_received.get(member_id, 0)
            balance = net_paid - net_share - received
            balances.append(
                MemberBalance(
                    member_id=member_id,
                    receivable_cents=max(balance, 0),
                    payable_cents=max(-balance, 0),
                    confirmed_received_cents=received,
                    confirmed_paid_cents=confirmed_paid.get(member_id, 0),
                    current_round_remaining_cents=abs(balance),
                    next_round_diff_cents=0,
                )
            )
        return balances

    def suggest_transfers(self, balances: list[MemberBalance]) -> list[SettlementItem]:
        """按贪心匹配生成转账建议，应付方与应收方均按金额降序抵消。"""
        total = _ledger_sum(balance.net_cents for balance in balances)
        if total != 0:
            raise BusinessError(
                ErrorCode.E_VALIDATION,
                f"成员净额合计应为 0，当前为 {total} 分",
                "balances",
            )

        debtors = sorted(
            ((balance.member_id, balance.payable_cents) for balance in balances if balance.payable_cents > 0),
            key=lambda row: (-row[1], row[0]),
        )
        creditors = sorted(
            (
                (balance.member_id, balance.receivable_cents)
                for balance in balances
                if balance.receivable_cents > 0
            ),
            key=lambda row: (-row[1], row[0]),
        )

        items: list[SettlementItem] = []
        debtor_index = 0
        creditor_index = 0
        debtors = [list(row) for row in debtors]
        creditors = [list(row) for row in creditors]
        while debtor_index < len(debtors) and creditor_index < len(creditors):
            debtor = debtors[debtor_index]
            creditor = creditors[creditor_index]
            amount = min(debtor[1], creditor[1])
            if amount > 0:
                items.append(
                    SettlementItem(
                        item_id=new_id(),
                        settlement_id="",
                        from_member_id=debtor[0],
                        to_member_id=creditor[0],
                        amount_cents=amount,
                        basis=json.dumps(
                            {
                                "payable_cents": debtor[1],
                                "receivable_cents": creditor[1],
                                "matched_cents": amount,
                            },
                            ensure_ascii=False,
                        ),
                    )
                )
                debtor[1] -= amount
                creditor[1] -= amount
            if debtor[1] == 0:
                debtor_index += 1
            if creditor[1] == 0:
                creditor_index += 1
        return items

    def difference(
        self,
        balances: list[MemberBalance],
        items: list[SettlementItem],
        ledger_id: str = "",
        adjustment_type: AdjustmentType = AdjustmentType.CORRECTION,
    ) -> list[BalanceAdjustment]:
        """比较原方案与最新净额，生成进入下一轮的往来差额。

        原方案中已安排的转账视为已抵消，剩余净额继续用贪心匹配拆成差额。
        """
        settled: dict[str, int] = {}
        for item in items:
            settled[item.from_member_id] = settled.get(item.from_member_id, 0) + item.amount_cents
            settled[item.to_member_id] = settled.get(item.to_member_id, 0) - item.amount_cents

        residual: list[MemberBalance] = []
        for balance in balances:
            remaining = balance.net_cents + settled.get(balance.member_id, 0)
            residual.append(
                MemberBalance(
                    member_id=balance.member_id,
                    receivable_cents=max(remaining, 0),
                    payable_cents=max(-remaining, 0),
                )
            )

        adjustments: list[BalanceAdjustment] = []
        for suggestion in self.suggest_transfers(residual):
            adjustments.append(
                BalanceAdjustment(
                    adjustment_id=new_id(),
                    ledger_id=ledger_id,
                    type=adjustment_type,
                    from_member_id=suggestion.from_member_id,
                    to_member_id=suggestion.to_member_id,
                    amount_cents=suggestion.amount_cents,
                    reason="结算差额",
                    status=AdjustmentStatus.PENDING,
                )
            )
        return adjustments


@dataclass(frozen=True)
class BudgetEvaluator:
    """预算判定（图 5；REQ-016）。

    只负责判断本次已用额度是否跨越 80% 或 100% 阈值；
    同周期去重由 budget_alerts 唯一约束保证。
    """

    thresholds: tuple[int, ...] = (80, 100)

    def thresholds_crossed(
        self, amount_cents: int, previous_used_cents: int, used_cents: int
    ) -> list[int]:
        """返回本次新跨越的阈值列表，额度下降时不触发提醒。"""
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents <= 0:
            raise BusinessError(ErrorCode.E_VALIDATION, "预算额度必须是正整数分", "amount_cents")
        for field_name, value in (
            ("previous_used_cents", previous_used_cents),
            ("used_cents", used_cents),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise BusinessError(ErrorCode.E_VALIDATION, "已用额度必须是非负整数分", field_name)
        if used_cents <= previous_used_cents:
            return []

        crossed: list[int] = []
        for threshold in self.thresholds:
            before = previous_used_cents * 100 < amount_cents * threshold
            after = used_cents * 100 >= amount_cents * threshold
            if before and after:
                crossed.append(threshold)
        return crossed
