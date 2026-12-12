"""状态机与转换表。"""

from __future__ import annotations

from enum import StrEnum

from .enums import (
    RefundStatus,
    RepaymentStatus,
    RequestStatus,
    SettlementStatus,
    TransactionStatus,
    TransferStatus,
)
from .errors import BusinessError, ErrorCode


class Action(StrEnum):
    """状态机可执行的全部动作，覆盖审核、结算、还款与转让。"""

    SUBMIT = "SUBMIT"
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    WITHDRAW = "WITHDRAW"
    RESUBMIT = "RESUBMIT"
    CORRECT = "CORRECT"
    VOID = "VOID"
    LOCK = "LOCK"
    CANCEL = "CANCEL"
    FIRST_PAYMENT = "FIRST_PAYMENT"
    PAY = "PAY"
    PAY_ALL = "PAY_ALL"
    CONFIRM = "CONFIRM"
    TRANSFER_ACCEPT = "TRANSFER_ACCEPT"
    TRANSFER_REJECT = "TRANSFER_REJECT"


StatusType = (
    TransactionStatus
    | RefundStatus
    | SettlementStatus
    | RepaymentStatus
    | RequestStatus
    | TransferStatus
)
TransitionTable = dict[tuple[str, str], str]

# 收支与退款共用一套审核流转，待审核不能直接作废，已生效不能撤回
TRANSACTION_TRANSITIONS: TransitionTable = {
    (TransactionStatus.PENDING_REVIEW, Action.APPROVE): TransactionStatus.EFFECTIVE,
    (TransactionStatus.PENDING_REVIEW, Action.REJECT): TransactionStatus.REJECTED,
    (TransactionStatus.PENDING_REVIEW, Action.WITHDRAW): TransactionStatus.WITHDRAWN,
    (TransactionStatus.REJECTED, Action.RESUBMIT): TransactionStatus.PENDING_REVIEW,
    (TransactionStatus.WITHDRAWN, Action.RESUBMIT): TransactionStatus.PENDING_REVIEW,
    (TransactionStatus.EFFECTIVE, Action.CORRECT): TransactionStatus.EFFECTIVE,
    (TransactionStatus.EFFECTIVE, Action.VOID): TransactionStatus.VOIDED,
}
REFUND_TRANSITIONS: TransitionTable = TRANSACTION_TRANSITIONS

SETTLEMENT_TRANSITIONS: TransitionTable = {
    (SettlementStatus.DRAFT, Action.LOCK): SettlementStatus.LOCKED,
    (SettlementStatus.DRAFT, Action.CANCEL): SettlementStatus.CANCELLED,
    (SettlementStatus.LOCKED, Action.CANCEL): SettlementStatus.CANCELLED,
    (SettlementStatus.LOCKED, Action.FIRST_PAYMENT): SettlementStatus.PARTIALLY_PAID,
    (SettlementStatus.LOCKED, Action.PAY_ALL): SettlementStatus.CLOSED,
    (SettlementStatus.PARTIALLY_PAID, Action.PAY): SettlementStatus.PARTIALLY_PAID,
    (SettlementStatus.PARTIALLY_PAID, Action.PAY_ALL): SettlementStatus.CLOSED,
}

REPAYMENT_TRANSITIONS: TransitionTable = {
    (RepaymentStatus.PENDING, Action.CONFIRM): RepaymentStatus.CONFIRMED,
    (RepaymentStatus.PENDING, Action.WITHDRAW): RepaymentStatus.WITHDRAWN,
    (RepaymentStatus.PENDING, Action.REJECT): RepaymentStatus.REJECTED,
}

REQUEST_TRANSITIONS: TransitionTable = {
    (RequestStatus.PENDING, Action.APPROVE): RequestStatus.APPROVED,
    (RequestStatus.PENDING, Action.REJECT): RequestStatus.REJECTED,
    (RequestStatus.PENDING, Action.WITHDRAW): RequestStatus.WITHDRAWN,
}

TRANSFER_TRANSITIONS: TransitionTable = {
    (TransferStatus.PENDING, Action.TRANSFER_ACCEPT): TransferStatus.ACCEPTED,
    (TransferStatus.PENDING, Action.TRANSFER_REJECT): TransferStatus.REJECTED,
    (TransferStatus.PENDING, Action.WITHDRAW): TransferStatus.CANCELLED,
}

_TABLES_BY_TYPE: dict[type[StrEnum], TransitionTable] = {
    TransactionStatus: TRANSACTION_TRANSITIONS,
    RefundStatus: TRANSACTION_TRANSITIONS,
    SettlementStatus: SETTLEMENT_TRANSITIONS,
    RepaymentStatus: REPAYMENT_TRANSITIONS,
    RequestStatus: REQUEST_TRANSITIONS,
    TransferStatus: TRANSFER_TRANSITIONS,
}
_ALL_TABLES: tuple[TransitionTable, ...] = (
    TRANSACTION_TRANSITIONS,
    SETTLEMENT_TRANSITIONS,
    REPAYMENT_TRANSITIONS,
    REQUEST_TRANSITIONS,
    TRANSFER_TRANSITIONS,
)

_STATUS_LABELS: dict[str, str] = {
    "PENDING_REVIEW": "待审核",
    "EFFECTIVE": "已生效",
    "REJECTED": "已驳回",
    "WITHDRAWN": "已撤回",
    "VOIDED": "已作废",
    "DRAFT": "草稿",
    "LOCKED": "已锁定",
    "PARTIALLY_PAID": "部分已还",
    "CLOSED": "已归档",
    "CANCELLED": "已取消",
    "PENDING": "待处理",
    "CONFIRMED": "已确认",
    "APPROVED": "已通过",
}
_ACTION_LABELS: dict[str, str] = {
    "SUBMIT": "提交",
    "APPROVE": "审核通过",
    "REJECT": "驳回",
    "WITHDRAW": "撤回",
    "RESUBMIT": "重新提交",
    "CORRECT": "更正",
    "VOID": "作废",
    "LOCK": "锁定",
    "CANCEL": "取消",
    "FIRST_PAYMENT": "首笔还款",
    "PAY": "还款",
    "PAY_ALL": "结清",
    "CONFIRM": "确认收款",
    "TRANSFER_ACCEPT": "接受转让",
    "TRANSFER_REJECT": "拒绝转让",
}


def _value(item: StrEnum | str) -> str:
    return item.value if isinstance(item, StrEnum) else item


def _string_targets(status: str, action_value: str) -> set[str]:
    """字符串状态可能同时属于多个业务对象，返回所有命中的目标状态。

    例如 ``PENDING`` 同时是还款登记、更正申请和账主转让的初始状态，
    ``WITHDRAW`` 在三张表里分别对应已撤回与已取消，仅凭字符串无法判定。
    """
    return {
        table[(status, action_value)]
        for table in _ALL_TABLES
        if (status, action_value) in table
    }


def can_transition(status: StatusType | str, action: Action | str) -> bool:
    """判断当前状态是否允许执行指定动作。"""
    action_value = _value(action)
    if isinstance(status, StrEnum):
        table = _TABLES_BY_TYPE.get(type(status))
        if table is None:
            raise BusinessError(ErrorCode.E_VALIDATION, f"未知状态：{status}", "status")
        return (_value(status), action_value) in table
    if isinstance(status, str):
        targets = _string_targets(status, action_value)
        if len(targets) > 1:
            raise BusinessError(
                ErrorCode.E_VALIDATION,
                f"状态 {status} 在不同业务对象上含义不同，请传入对应的状态枚举",
                "status",
            )
        return bool(targets)
    raise BusinessError(ErrorCode.E_VALIDATION, f"未知状态：{status}", "status")


def _target_status(status: StatusType | str, action: Action | str) -> str:
    key = (_value(status), _value(action))
    if isinstance(status, StrEnum):
        table = _TABLES_BY_TYPE.get(type(status))
        if table is None:
            raise BusinessError(ErrorCode.E_VALIDATION, f"未知状态：{status}", "status")
        return table[key]
    targets = _string_targets(key[0], key[1])
    if len(targets) > 1:
        raise BusinessError(
            ErrorCode.E_VALIDATION,
            f"状态 {key[0]} 在不同业务对象上含义不同，请传入对应的状态枚举",
            "status",
        )
    if not targets:
        raise BusinessError(ErrorCode.E_VALIDATION, f"未知状态：{status}", "status")
    return targets.pop()


def require_transition(
    status: StatusType | str,
    action: Action | str,
    message: str | None = None,
) -> str:
    """校验转换是否合法，合法时返回目标状态值，非法时抛 E_STATE。"""
    if not can_transition(status, action):
        status_text = _STATUS_LABELS.get(_value(status), _value(status))
        action_text = _ACTION_LABELS.get(_value(action), _value(action))
        detail = message or f"{status_text}状态不能执行“{action_text}”操作"
        raise BusinessError(ErrorCode.E_STATE, detail, "status")
    return _target_status(status, action)
