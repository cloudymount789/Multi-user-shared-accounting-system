"""领域层：纯 dataclass 对象与领域服务，不含 SQL 与界面代码。

模块划分与架构文档第 1 节一致：identity、transaction、refund、settlement、budget、
readmodel、services、ports。这里统一导出常用类型，便于服务层按聚合导入。
"""

from .budget import Budget, BudgetAlert, BudgetPeriod, THRESHOLDS
from .identity import (
    ExitCheckResult,
    Invitation,
    Ledger,
    LedgerMember,
    OwnershipTransfer,
    Session,
    User,
)
from .ports import AttachmentStoragePort, ExitCheckPort, MembershipReader
from .readmodel import (
    ConsumptionSummary,
    ExportTask,
    IdempotencyRecord,
    MemberStatistics,
    OperationLog,
    QueryCondition,
)
from .refund import CorrectionRequest, MemberRefundBalance, Refund, RefundAllocation
from .services import BudgetEvaluator, SettlementCalculator
from .settlement import (
    BalanceAdjustment,
    MemberBalance,
    ReceiptConfirmation,
    Repayment,
    Settlement,
    SettlementItem,
    SettlementSnapshot,
)
from .transaction import (
    Attachment,
    Category,
    ReviewRecord,
    Split,
    Transaction,
    TransactionVersion,
)

__all__ = [
    "Attachment",
    "AttachmentStoragePort",
    "BalanceAdjustment",
    "Budget",
    "BudgetAlert",
    "BudgetEvaluator",
    "BudgetPeriod",
    "Category",
    "ConsumptionSummary",
    "CorrectionRequest",
    "ExitCheckPort",
    "ExitCheckResult",
    "ExportTask",
    "IdempotencyRecord",
    "Invitation",
    "Ledger",
    "LedgerMember",
    "MemberBalance",
    "MemberRefundBalance",
    "MemberStatistics",
    "MembershipReader",
    "OperationLog",
    "OwnershipTransfer",
    "QueryCondition",
    "ReceiptConfirmation",
    "Refund",
    "RefundAllocation",
    "Repayment",
    "ReviewRecord",
    "Session",
    "Settlement",
    "SettlementCalculator",
    "SettlementItem",
    "SettlementSnapshot",
    "Split",
    "THRESHOLDS",
    "Transaction",
    "TransactionVersion",
    "User",
]
