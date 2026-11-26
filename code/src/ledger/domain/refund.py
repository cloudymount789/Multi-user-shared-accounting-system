"""退款与更正领域的领域对象。

对应 UML 图 1、图 2（退款与更正部分），业务规则见 REQ-008、REQ-010、REQ-011、REQ-014、REQ-022。
退款只退回原付款人，分配合计等于退款额，且每人不超过剩余可退。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime

from ..core.clock import now
from ..core.enums import (
    CorrectionType,
    RefundStatus,
    RequestStatus,
    TargetType,
)
from ..core.errors import BusinessError, ErrorCode
from ..core.money import MAX_CENTS
from ..core.states import Action, require_transition

_REFUND_CORRECTABLE_FIELDS = ("amount_cents", "received_at")


def _ensure_amount(amount_cents: int) -> int:
    """退款金额必须是正数整数分，且不超过系统上限。"""
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise BusinessError(ErrorCode.E_VALIDATION, "金额必须使用整数分表示", "amount_cents")
    if amount_cents <= 0 or amount_cents > MAX_CENTS:
        raise BusinessError(
            ErrorCode.E_VALIDATION,
            f"金额需在 0.01 到 999999.99 元之间，当前为 {amount_cents} 分",
            "amount_cents",
        )
    return amount_cents


def _ensure_reason(reason: str | None, field_name: str = "reason") -> str:
    """必填原因校验。"""
    if not isinstance(reason, str) or not reason.strip():
        raise BusinessError(ErrorCode.E_VALIDATION, "必须填写原因", field_name)
    return reason.strip()


@dataclass
class Refund:
    """退款聚合根（图 1、图 2；REQ-008、REQ-011、REQ-014）。

    refund_no 是同一原支出下的退款序号，从 1 递增；
    状态流转与收支共用一套审核状态机。
    """

    refund_id: str
    ledger_id: str
    original_transaction_id: str
    payer_id: str
    recorder_id: str
    amount_cents: int
    received_at: date
    payer_member_id: str | None = None
    refund_no: int = 1
    status: RefundStatus = RefundStatus.PENDING_REVIEW
    idempotency_key: str | None = None
    version: int = 1
    created_at: datetime = field(default_factory=now)
    allocations: list[RefundAllocation] = field(default_factory=list)

    def __post_init__(self) -> None:
        for field_name, label in (
            ("refund_id", "退款标识"),
            ("ledger_id", "账本标识"),
            ("original_transaction_id", "原支出标识"),
            ("payer_id", "收款人标识"),
            ("recorder_id", "登记人标识"),
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value:
                raise BusinessError(ErrorCode.E_VALIDATION, f"{label}不能为空", field_name)
        if not isinstance(self.status, RefundStatus):
            self.status = RefundStatus(str(self.status))
        if isinstance(self.received_at, datetime):
            self.received_at = self.received_at.date()
        if self.refund_no < 1:
            raise BusinessError(ErrorCode.E_VALIDATION, "退款序号从 1 开始", "refund_no")
        _ensure_amount(self.amount_cents)

    def _bump(self) -> None:
        """版本号加一。"""
        self.version += 1

    def approve(self, reviewer_id: str, reason: str | None = None) -> None:
        """审核通过，退款转为已生效。"""
        if not isinstance(reviewer_id, str) or not reviewer_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "审核人不能为空", "reviewer_id")
        target = require_transition(self.status, Action.APPROVE)
        self.status = RefundStatus(target)
        self._bump()

    def reject(self, reviewer_id: str, reason: str) -> None:
        """驳回退款登记，原因必填。"""
        if not isinstance(reviewer_id, str) or not reviewer_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "审核人不能为空", "reviewer_id")
        _ensure_reason(reason)
        target = require_transition(self.status, Action.REJECT)
        self.status = RefundStatus(target)
        self._bump()

    def withdraw(self, actor_id: str) -> None:
        """登记人撤回待审核退款。"""
        if actor_id != self.recorder_id:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "只有登记人可以撤回该退款", "actor_id")
        target = require_transition(self.status, Action.WITHDRAW)
        self.status = RefundStatus(target)
        self._bump()

    def resubmit(self) -> None:
        """已驳回或已撤回的退款重新提交审核。"""
        target = require_transition(self.status, Action.RESUBMIT)
        self.status = RefundStatus(target)
        self._bump()

    def apply_correction(
        self, payload: dict[str, object], changed_by: str, reason: str
    ) -> dict[str, object]:
        """对已生效退款应用更正，返回变更前快照。"""
        if not isinstance(payload, dict) or not payload:
            raise BusinessError(ErrorCode.E_VALIDATION, "更正内容不能为空", "payload")
        if not isinstance(changed_by, str) or not changed_by:
            raise BusinessError(ErrorCode.E_VALIDATION, "更正人不能为空", "changed_by")
        _ensure_reason(reason)
        require_transition(self.status, Action.CORRECT)

        unknown = set(payload) - set(_REFUND_CORRECTABLE_FIELDS)
        if unknown:
            raise BusinessError(
                ErrorCode.E_VALIDATION,
                f"不支持更正的字段：{'、'.join(sorted(unknown))}",
                "payload",
            )

        before = {
            "refund_id": self.refund_id,
            "amount_cents": self.amount_cents,
            "received_at": self.received_at.isoformat(),
            "status": str(self.status),
            "version": self.version,
        }
        for key, value in payload.items():
            if key == "amount_cents":
                _ensure_amount(value)  # type: ignore[arg-type]
            elif key == "received_at":
                if isinstance(value, datetime):
                    value = value.date()
                if not isinstance(value, date):
                    raise BusinessError(
                        ErrorCode.E_VALIDATION, "到账日期必须是 date", "received_at"
                    )
            setattr(self, key, value)
        self._bump()
        return before

    def void(self, reason: str) -> None:
        """作废已生效退款。"""
        _ensure_reason(reason)
        target = require_transition(self.status, Action.VOID)
        self.status = RefundStatus(target)
        self._bump()

    def to_snapshot(self) -> str:
        """导出退款快照 JSON 文本。"""
        return json.dumps(
            {
                "refund_id": self.refund_id,
                "amount_cents": self.amount_cents,
                "received_at": self.received_at.isoformat(),
                "refund_no": self.refund_no,
            },
            ensure_ascii=False,
        )


@dataclass
class RefundAllocation:
    """退款分配（图 2；REQ-011、REQ-007）。

    每人分配额不超过登记时点的剩余可退额，合计等于退款总额。
    """

    allocation_id: str
    refund_id: str
    member_id: str
    amount_cents: int
    refundable_before: int

    def __post_init__(self) -> None:
        for field_name, value in (
            ("amount_cents", self.amount_cents),
            ("refundable_before", self.refundable_before),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise BusinessError(ErrorCode.E_VALIDATION, "金额必须是非负整数分", field_name)
        if self.amount_cents > self.refundable_before:
            raise BusinessError(ErrorCode.E_VALIDATION, "分配额不能超过剩余可退额", "amount_cents")


@dataclass
class CorrectionRequest:
    """更正与作废申请聚合根（图 1、图 2；REQ-010、REQ-011、REQ-022）。

    只有已生效记录可以申请更正；批准前原记录保持不变。
    """

    request_id: str
    ledger_id: str
    target_type: TargetType
    target_id: str
    applicant_id: str
    type: CorrectionType
    reason: str
    before_snapshot: str = "{}"
    after_draft: str = "{}"
    status: RequestStatus = RequestStatus.PENDING
    reviewer_id: str | None = None
    reviewed_at: datetime | None = None
    created_at: datetime = field(default_factory=now)

    def __post_init__(self) -> None:
        if not isinstance(self.target_type, TargetType):
            self.target_type = TargetType(str(self.target_type))
        if not isinstance(self.type, CorrectionType):
            self.type = CorrectionType(str(self.type))
        if not isinstance(self.status, RequestStatus):
            self.status = RequestStatus(str(self.status))
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise BusinessError(ErrorCode.E_VALIDATION, "申请原因不能为空", "reason")

    def approve(self, reviewer_id: str, reason: str | None = None) -> None:
        """批准更正申请。"""
        target = require_transition(self.status, Action.APPROVE)
        self.status = RequestStatus(target)
        self.reviewer_id = reviewer_id
        self.reviewed_at = now()

    def reject(self, reviewer_id: str, reason: str) -> None:
        """驳回更正申请，原因必填。"""
        _ensure_reason(reason)
        target = require_transition(self.status, Action.REJECT)
        self.status = RequestStatus(target)
        self.reviewer_id = reviewer_id
        self.reviewed_at = now()

    def withdraw(self, actor_id: str) -> None:
        """申请人撤回待处理申请。"""
        if actor_id != self.applicant_id:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "只有申请人可以撤回", "actor_id")
        target = require_transition(self.status, Action.WITHDRAW)
        self.status = RequestStatus(target)


@dataclass
class MemberRefundBalance:
    """成员退款余额（图 2 读模型；REQ-010、REQ-011）。

    查询时由当前有效份额与累计生效退款计算，不单独落库。
    """

    member_id: str
    current_share_cents: int
    refunded_total_cents: int
    refundable_cents: int

    def __post_init__(self) -> None:
        if self.refundable_cents < 0:
            raise BusinessError(ErrorCode.E_VALIDATION, "剩余可退额不能为负", "refundable_cents")
