"""交易域领域对象：收支、版本、分摊、审核、类别与附件。

对应 UML 图 1、图 2（交易域类图）与图 8（收支状态图），
业务规则见 REQ-005 至 REQ-010、REQ-020 至 REQ-022。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ..core.clock import now
from ..core.enums import (
    Direction,
    ReviewAction,
    TargetType,
    TransactionStatus,
)
from ..core.errors import BusinessError, ErrorCode
from ..core.money import MAX_CENTS
from ..core.states import Action, require_transition

_CORRECTABLE_FIELDS = (
    "amount_cents",
    "note",
    "occurred_at",
    "category_id",
    "direction",
    "payer_id",
    "payer_member_id",
)


def _ensure_amount(amount_cents: int) -> int:
    """金额必须是 0.01 到 999999.99 元之间的整数分。"""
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
class Transaction:
    """收支记录聚合根（图 1、图 2；REQ-005、REQ-006、REQ-008、REQ-009、REQ-010）。

    聚合内包含版本、分摊与审核记录；状态转换走 core.states 状态机，
    非法转换统一抛 E_STATE。共享记录初始为待审核，个人记录直接生效。
    """

    transaction_id: str
    ledger_id: str
    recorder_id: str
    payer_id: str
    direction: Direction
    amount_cents: int
    occurred_at: datetime
    payer_member_id: str | None = None
    category_id: str | None = None
    note: str = ""
    status: TransactionStatus = TransactionStatus.PENDING_REVIEW
    current_version_no: int = 1
    idempotency_key: str | None = None
    version: int = 1
    created_at: datetime = field(default_factory=now)
    updated_at: datetime = field(default_factory=now)
    splits: list[Split] = field(default_factory=list)

    def __post_init__(self) -> None:
        for field_name, label in (
            ("transaction_id", "收支标识"),
            ("ledger_id", "账本标识"),
            ("recorder_id", "录入者标识"),
            ("payer_id", "付款人标识"),
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value:
                raise BusinessError(ErrorCode.E_VALIDATION, f"{label}不能为空", field_name)
        if not isinstance(self.direction, Direction):
            self.direction = Direction(str(self.direction))
        if not isinstance(self.status, TransactionStatus):
            self.status = TransactionStatus(str(self.status))
        _ensure_amount(self.amount_cents)

    def _bump(self) -> None:
        """版本号加一并刷新更新时间。"""
        self.version += 1
        self.updated_at = now()

    def approve(self, reviewer_id: str, reason: str | None = None) -> None:
        """审核通过，待审核转为已生效；管理员自审也允许。"""
        if not isinstance(reviewer_id, str) or not reviewer_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "审核人不能为空", "reviewer_id")
        target = require_transition(self.status, Action.APPROVE)
        self.status = TransactionStatus(target)
        self._bump()

    def reject(self, reviewer_id: str, reason: str) -> None:
        """驳回待审核记录，原因必填。"""
        if not isinstance(reviewer_id, str) or not reviewer_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "审核人不能为空", "reviewer_id")
        _ensure_reason(reason)
        target = require_transition(self.status, Action.REJECT)
        self.status = TransactionStatus(target)
        self._bump()

    def withdraw(self, actor_id: str) -> None:
        """提交者撤回待审核记录，只有录入者本人可以撤回。"""
        if actor_id != self.recorder_id:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "只有提交者可以撤回该记录", "actor_id")
        target = require_transition(self.status, Action.WITHDRAW)
        self.status = TransactionStatus(target)
        self._bump()

    def resubmit(self) -> None:
        """已驳回或已撤回的记录修改后重新提交，版本号递增。"""
        target = require_transition(self.status, Action.RESUBMIT)
        self.status = TransactionStatus(target)
        self.current_version_no += 1
        self._bump()

    def apply_correction(
        self, payload: dict[str, object], changed_by: str, reason: str
    ) -> dict[str, object]:
        """对已生效记录应用更正，返回变更前快照供版本表留痕。

        只接受白名单字段，未知字段抛 E_VALIDATION；金额与方向会再次校验。
        """
        if not isinstance(payload, dict) or not payload:
            raise BusinessError(ErrorCode.E_VALIDATION, "更正内容不能为空", "payload")
        if not isinstance(changed_by, str) or not changed_by:
            raise BusinessError(ErrorCode.E_VALIDATION, "更正人不能为空", "changed_by")
        _ensure_reason(reason)
        require_transition(self.status, Action.CORRECT)

        unknown = set(payload) - set(_CORRECTABLE_FIELDS)
        if unknown:
            raise BusinessError(
                ErrorCode.E_VALIDATION,
                f"不支持更正的字段：{'、'.join(sorted(unknown))}",
                "payload",
            )

        before = self.snapshot()
        for key, value in payload.items():
            if key == "amount_cents":
                _ensure_amount(value)  # type: ignore[arg-type]
            elif key == "direction":
                try:
                    value = Direction(str(value))
                except ValueError as exc:
                    raise BusinessError(ErrorCode.E_VALIDATION, "收支方向不合法", "direction") from exc
            elif key == "occurred_at" and not isinstance(value, datetime):
                raise BusinessError(
                    ErrorCode.E_VALIDATION, "发生时间必须是 datetime", "occurred_at"
                )
            setattr(self, key, value)

        self.current_version_no += 1
        self._bump()
        return before

    def void(self, reason: str) -> None:
        """作废已生效记录，原因必填；已生效不能直接撤回。"""
        _ensure_reason(reason)
        target = require_transition(self.status, Action.VOID)
        self.status = TransactionStatus(target)
        self._bump()

    def snapshot(self) -> dict[str, object]:
        """导出可 JSON 序列化的当前内容快照。"""
        return {
            "transaction_id": self.transaction_id,
            "ledger_id": self.ledger_id,
            "recorder_id": self.recorder_id,
            "payer_id": self.payer_id,
            "payer_member_id": self.payer_member_id,
            "category_id": self.category_id,
            "direction": str(self.direction),
            "amount_cents": self.amount_cents,
            "occurred_at": self.occurred_at.isoformat(timespec="seconds"),
            "note": self.note,
            "status": str(self.status),
            "current_version_no": self.current_version_no,
            "version": self.version,
        }


@dataclass
class TransactionVersion:
    """收支历史版本（图 1、图 2；REQ-009、REQ-010、REQ-022）。

    snapshot 保存 JSON 原文，对应事务的 current_version_no，只读不改。
    """

    version_id: str
    transaction_id: str
    version_no: int
    snapshot: str
    changed_by: str
    reason: str = ""
    created_at: datetime = field(default_factory=now)


@dataclass
class Split:
    """分摊明细（图 1、图 2；REQ-007、REQ-010、REQ-011）。

    同一记录同一成员唯一，share_cents 合计必须等于总额；ratio 以十进制文本保存。
    """

    split_id: str
    transaction_id: str
    member_id: str
    share_cents: int
    ratio: str = "1"

    def __post_init__(self) -> None:
        if isinstance(self.share_cents, bool) or not isinstance(self.share_cents, int):
            raise BusinessError(ErrorCode.E_VALIDATION, "份额必须是整数分", "share_cents")
        if self.share_cents < 0:
            raise BusinessError(ErrorCode.E_VALIDATION, "份额不能为负", "share_cents")


@dataclass
class ReviewRecord:
    """审核记录（图 1、图 2；REQ-008、REQ-009、REQ-022）。

    收支与退款共用一张表，target_type 区分；提交与审核分别留痕。
    """

    review_id: str
    target_type: TargetType
    target_id: str
    reviewer_id: str
    action: ReviewAction
    from_status: str
    to_status: str
    reason: str = ""
    version_no: int = 1
    created_at: datetime = field(default_factory=now)

    def __post_init__(self) -> None:
        if not isinstance(self.target_type, TargetType):
            self.target_type = TargetType(str(self.target_type))
        if not isinstance(self.action, ReviewAction):
            self.action = ReviewAction(str(self.action))


@dataclass
class Category:
    """收支类别（图 1、图 2；REQ-005、REQ-013、REQ-016）。

    ledger_id 为空表示系统预置类别；同一账本内名称与方向组合唯一。
    """

    category_id: str
    name: str
    direction: Direction
    ledger_id: str | None = None
    icon: str = ""
    sort_order: int = 0
    archived: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.direction, Direction):
            self.direction = Direction(str(self.direction))
        if not isinstance(self.name, str) or not self.name.strip():
            raise BusinessError(ErrorCode.E_VALIDATION, "类别名称不能为空", "name")

    def archive(self) -> None:
        """归档类别，历史记录仍可引用。"""
        self.archived = True


@dataclass
class Attachment:
    """附件（图 2；REQ-005）。

    数据库只保存对象键，文件内容由 AttachmentStoragePort 落盘。
    """

    attachment_id: str
    owner_type: str
    owner_id: str
    object_key: str
    mime_type: str = "application/octet-stream"
    size: int = 0
    uploaded_by: str = ""
    created_at: datetime = field(default_factory=now)

    def __post_init__(self) -> None:
        if not self.owner_type or not self.owner_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "附件归属不能为空", "owner_id")
        if isinstance(self.size, bool) or not isinstance(self.size, int) or self.size < 0:
            raise BusinessError(ErrorCode.E_VALIDATION, "附件大小必须是非负整数", "size")
