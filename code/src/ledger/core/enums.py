"""领域枚举，取值与架构文档第 3 节一致。

所有枚举都继承 ``str`` 与 ``enum.StrEnum``，方便直接写入 SQLite 文本列。
"""

from __future__ import annotations

from enum import StrEnum


class UserStatus(StrEnum):
    """用户状态：正常或锁定。"""

    ACTIVE = "ACTIVE"
    LOCKED = "LOCKED"


class LedgerType(StrEnum):
    """账本类型：个人账或共享账。"""

    PERSONAL = "PERSONAL"
    SHARED = "SHARED"


class LedgerStatus(StrEnum):
    """账本状态：使用中或已归档。"""

    ACTIVE = "ACTIVE"
    ARCHIVED = "ARCHIVED"


class Role(StrEnum):
    """账本内角色：所有者、管理员、普通成员。"""

    OWNER = "OWNER"
    ADMIN = "ADMIN"
    MEMBER = "MEMBER"


class MemberStatus(StrEnum):
    """成员状态：已邀请、正常、已退出、已移除。"""

    INVITED = "INVITED"
    ACTIVE = "ACTIVE"
    EXITED = "EXITED"
    REMOVED = "REMOVED"


class InvitationStatus(StrEnum):
    """邀请状态：待接受、已接受、已过期、已取消。"""

    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


class TransferStatus(StrEnum):
    """所有权转让状态：待处理、已接受、已拒绝、已取消。"""

    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


class Direction(StrEnum):
    """收支方向：支出或收入。"""

    EXPENSE = "EXPENSE"
    INCOME = "INCOME"


class TransactionStatus(StrEnum):
    """收支记录状态，待审核进入审核流转。"""

    PENDING_REVIEW = "PENDING_REVIEW"
    EFFECTIVE = "EFFECTIVE"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"
    VOIDED = "VOIDED"


class RefundStatus(StrEnum):
    """退款记录状态，与收支记录共用同一套审核流转。"""

    PENDING_REVIEW = "PENDING_REVIEW"
    EFFECTIVE = "EFFECTIVE"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"
    VOIDED = "VOIDED"


class TargetType(StrEnum):
    """更正或审核的目标类型：收支或退款。"""

    TRANSACTION = "TRANSACTION"
    REFUND = "REFUND"


class CorrectionType(StrEnum):
    """更正类型：修改已生效记录或作废已生效记录。"""

    CORRECT = "CORRECT"
    VOID = "VOID"


class RequestStatus(StrEnum):
    """更正申请状态：待处理、已通过、已驳回、已撤回。"""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"


class ReviewAction(StrEnum):
    """审核动作，收支、退款、更正申请与结算共用。"""

    SUBMIT = "SUBMIT"
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    WITHDRAW = "WITHDRAW"
    RESUBMIT = "RESUBMIT"
    CORRECT = "CORRECT"
    VOID = "VOID"


class SettlementStatus(StrEnum):
    """结算方案状态：草稿、已锁定、部分还款、已归档、已取消。"""

    DRAFT = "DRAFT"
    LOCKED = "LOCKED"
    PARTIALLY_PAID = "PARTIALLY_PAID"
    CLOSED = "CLOSED"
    CANCELLED = "CANCELLED"


class RepaymentStatus(StrEnum):
    """还款登记状态：待确认、已确认、已撤回、已驳回。"""

    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    WITHDRAWN = "WITHDRAWN"
    REJECTED = "REJECTED"


class BudgetScope(StrEnum):
    """预算范围：个人、共享、分类、活动。"""

    PERSONAL = "PERSONAL"
    SHARED = "SHARED"
    CATEGORY = "CATEGORY"
    ACTIVITY = "ACTIVITY"


class PeriodType(StrEnum):
    """预算周期类型：自然月或自定义日期区间。"""

    MONTH = "MONTH"
    DATE_RANGE = "DATE_RANGE"


class AdjustmentType(StrEnum):
    """余额调整来源：退款、更正、还款修正。"""

    REFUND = "REFUND"
    CORRECTION = "CORRECTION"
    REPAYMENT_FIX = "REPAYMENT_FIX"


class AdjustmentStatus(StrEnum):
    """余额调整状态：待双方确认、已确认、已拒绝、已纳入结算。"""

    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"
    SETTLED = "SETTLED"


class ExportStatus(StrEnum):
    """导出任务状态：待处理、已完成、已失败。"""

    PENDING = "PENDING"
    DONE = "DONE"
    FAILED = "FAILED"
