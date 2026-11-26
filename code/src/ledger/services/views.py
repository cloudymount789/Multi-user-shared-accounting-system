"""界面与服务之间的只读视图对象。

服务层返回这些结构，界面不直接拼装多个仓储的数据。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from ledger.core.enums import (
    Direction,
    MemberStatus,
    Role,
    SettlementStatus,
    TransactionStatus,
)
from ledger.domain.budget import Budget, BudgetAlert, BudgetPeriod
from ledger.domain.identity import Invitation, Ledger, LedgerMember
from ledger.domain.readmodel import ConsumptionSummary, MemberStatistics
from ledger.domain.refund import MemberRefundBalance, Refund
from ledger.domain.settlement import MemberBalance, Repayment, Settlement, SettlementItem
from ledger.domain.transaction import ReviewRecord, Split, Transaction, TransactionVersion


@dataclass
class LedgerCard:
    ledger: Ledger
    role: Role
    member_count: int
    pending_count: int = 0


@dataclass
class MemberCard:
    member: LedgerMember
    nickname: str
    phone_masked: str
    is_self: bool = False


@dataclass
class CategoryOption:
    category_id: str
    name: str
    direction: Direction
    icon: str = ""


@dataclass
class SplitLine:
    member_id: str
    display_name: str
    share_cents: int


@dataclass
class TransactionRow:
    transaction: Transaction
    category_name: str
    payer_name: str
    recorder_name: str
    participant_names: list[str] = field(default_factory=list)


@dataclass
class RefundRow:
    refund: Refund
    recorder_name: str
    allocations: list[SplitLine] = field(default_factory=list)


@dataclass
class TransactionDetail:
    row: TransactionRow
    splits: list[SplitLine]
    versions: list[TransactionVersion]
    reviews: list[ReviewRecord]
    refunds: list[RefundRow]
    refundable: list[MemberRefundBalance]
    is_locked: bool = False


@dataclass
class ReviewRow:
    target_type: str
    target_id: str
    title: str
    amount_cents: int
    submitter_name: str
    occurred_at: datetime
    status: str
    version: int
    reason: str = ""


@dataclass
class RefundPreview:
    amount_cents: int
    lines: list[SplitLine]
    total_refundable_cents: int


@dataclass
class SettlementLine:
    item: SettlementItem
    from_name: str
    to_name: str
    paid_cents: int = 0
    remaining_cents: int = 0


@dataclass
class RepaymentRow:
    repayment: Repayment
    payer_name: str
    payee_name: str
    confirmed: bool = False


@dataclass
class SettlementView:
    settlement: Settlement
    lines: list[SettlementLine]
    repayments: list[RepaymentRow]
    status_text: str = ""
    can_lock: bool = False
    can_cancel: bool = False
    snapshot_at: datetime | None = None


@dataclass
class BudgetCard:
    budget: Budget
    period: BudgetPeriod | None
    used_cents: int
    percent: int
    alerts: list[BudgetAlert] = field(default_factory=list)


@dataclass
class SummaryCard:
    summary: ConsumptionSummary


@dataclass
class BalanceCard:
    balance: MemberBalance
    name: str


@dataclass
class ExportResult:
    path: str
    rows: int
    ledger_name: str


@dataclass
class MemberStatisticsRow:
    statistics: MemberStatistics
    name: str


@dataclass
class LedgerOverview:
    ledger: Ledger
    month_expense_cents: int = 0
    month_income_cents: int = 0
    budget_left_cents: int | None = None
    pending_count: int = 0
    member_count: int = 0


@dataclass
class InvitationRow:
    invitation: Invitation
    inviter_name: str
    invitee_name: str = ""


__all__ = [
    "BalanceCard",
    "BudgetCard",
    "CategoryOption",
    "ExportResult",
    "InvitationRow",
    "LedgerCard",
    "LedgerOverview",
    "MemberCard",
    "MemberStatisticsRow",
    "RefundPreview",
    "RefundRow",
    "RepaymentRow",
    "ReviewRow",
    "SettlementLine",
    "SettlementView",
    "SplitLine",
    "SummaryCard",
    "TransactionDetail",
    "TransactionRow",
]
