"""查询统计、导出与支撑读模型。

对应 UML 图 1、图 2、图 3 的读模型部分与图 5 支撑对象，
业务规则见 REQ-013、REQ-014、REQ-015、REQ-020、REQ-022、REQ-023。
这些对象只用于读取与展示，不持有聚合引用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from ..core.clock import now
from ..core.enums import Direction, ExportStatus
from ..core.errors import BusinessError, ErrorCode


@dataclass
class QueryCondition:
    """查询条件（图 1 读模型；REQ-013、REQ-023）。

    keyword 用于备注模糊匹配，金额区间以整数分表示；条件之间是“且”的关系。
    """

    category_ids: list[str] = field(default_factory=list)
    member_ids: list[str] = field(default_factory=list)
    date_from: date | None = None
    date_to: date | None = None
    amount_min_cents: int | None = None
    amount_max_cents: int | None = None
    direction: Direction | None = None
    keyword: str = ""

    def __post_init__(self) -> None:
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise BusinessError(ErrorCode.E_VALIDATION, "开始日期不能晚于结束日期", "date_from")
        for field_name in ("amount_min_cents", "amount_max_cents"):
            value = getattr(self, field_name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise BusinessError(
                    ErrorCode.E_VALIDATION, "金额条件必须是非负整数分", field_name
                )
        if (
            self.amount_min_cents is not None
            and self.amount_max_cents is not None
            and self.amount_min_cents > self.amount_max_cents
        ):
            raise BusinessError(ErrorCode.E_VALIDATION, "金额下限不能大于上限", "amount_min_cents")
        if self.direction is not None and not isinstance(self.direction, Direction):
            self.direction = Direction(str(self.direction))
        self.keyword = (self.keyword or "").strip()


@dataclass
class ConsumptionSummary:
    """消费汇总（图 1 读模型；REQ-014）。

    gross 为原始消费，refund 为已生效退款，net = gross - refund；
    income_cents 是普通收入，单独展示，不冲减消费。
    """

    period_start: date
    period_end: date
    gross_consumption_cents: int = 0
    refund_amount_cents: int = 0
    net_consumption_cents: int = 0
    income_cents: int = 0
    by_category: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.period_start > self.period_end:
            raise BusinessError(ErrorCode.E_VALIDATION, "统计开始日期不能晚于结束日期", "period_start")

    def recalculate(self) -> None:
        """按原始消费与退款重算净消费。"""
        self.net_consumption_cents = self.gross_consumption_cents - self.refund_amount_cents


@dataclass
class MemberStatistics:
    """成员统计（图 1 读模型；REQ-015）。

    confirmed_repayment_cents 是已确认的还款金额；
    receivable_cents 为正表示成员应收，payable_cents 为正表示成员应付。
    """

    member_id: str
    paid_cents: int = 0
    share_cents: int = 0
    refunded_cents: int = 0
    confirmed_repayment_cents: int = 0
    receivable_cents: int = 0
    payable_cents: int = 0


@dataclass
class ExportTask:
    """导出任务（图 1 读模型；REQ-023）。

    condition 记录导出时的查询条件，file_key 指向生成的文件。
    """

    export_id: str
    requester_id: str
    ledger_id: str
    condition: QueryCondition = field(default_factory=QueryCondition)
    format: str = "csv"
    status: ExportStatus = ExportStatus.PENDING
    file_key: str = ""
    created_at: datetime = field(default_factory=now)

    def __post_init__(self) -> None:
        if not isinstance(self.status, ExportStatus):
            self.status = ExportStatus(str(self.status))
        if not isinstance(self.condition, QueryCondition):
            raise BusinessError(ErrorCode.E_VALIDATION, "导出条件类型不正确", "condition")


@dataclass
class OperationLog:
    """操作日志（图 1 读模型；REQ-022）。

    before 与 after 保存 JSON 原文或可读文本；按账本与时间建立索引。
    """

    log_id: str
    actor_id: str
    action: str
    target_type: str = ""
    target_id: str = ""
    result: str = "SUCCESS"
    ledger_id: str | None = None
    before: str | None = None
    after: str | None = None
    reason: str = ""
    trace_id: str = ""
    created_at: datetime = field(default_factory=now)

    def __post_init__(self) -> None:
        if not isinstance(self.action, str) or not self.action.strip():
            raise BusinessError(ErrorCode.E_VALIDATION, "操作名称不能为空", "action")


@dataclass
class IdempotencyRecord:
    """幂等记录（图 1 读模型；REQ-020）。

    (scope, request_key) 唯一，request_hash 用于识别同键不同请求的重复提交。
    """

    scope: str
    request_key: str
    request_hash: str
    result_ref: str | None = None
    created_at: datetime = field(default_factory=now)
    expires_at: datetime = field(default_factory=lambda: now() + timedelta(hours=24))

    def __post_init__(self) -> None:
        for field_name, label in (
            ("scope", "幂等范围"),
            ("request_key", "请求键"),
            ("request_hash", "请求摘要"),
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise BusinessError(ErrorCode.E_VALIDATION, f"{label}不能为空", field_name)

    def is_expired(self, at: datetime | None = None) -> bool:
        """判断记录是否已过期。"""
        return (at or now()) >= self.expires_at
