"""预算领域对象。

对应 UML 图 3 预算聚合（Budget、BudgetPeriod、BudgetAlert），业务规则见 REQ-016。
同周期同阈值只提醒一次，周期由预算的周期类型与业务日期推导。
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, datetime

from ..core.clock import now
from ..core.enums import BudgetScope, PeriodType
from ..core.errors import BusinessError, ErrorCode
from ..core.money import MAX_CENTS

THRESHOLDS: tuple[int, ...] = (80, 100)


def _ensure_used(used_cents: int) -> int:
    """已用额度必须是非负整数分。"""
    if isinstance(used_cents, bool) or not isinstance(used_cents, int) or used_cents < 0:
        raise BusinessError(ErrorCode.E_VALIDATION, "已用额度必须是非负整数分", "used_cents")
    return used_cents


@dataclass
class Budget:
    """预算聚合根（图 1、图 3；REQ-016）。

    额度为正且最多两位小数；活动预算起止有序，启用后额度与周期固定。
    """

    budget_id: str
    scope: BudgetScope
    period_type: PeriodType
    amount_cents: int
    start_date: date
    end_date: date
    owner_id: str | None = None
    ledger_id: str | None = None
    category_id: str | None = None
    enabled: bool = True
    version: int = 1
    created_at: datetime = field(default_factory=now)

    def __post_init__(self) -> None:
        if not isinstance(self.scope, BudgetScope):
            self.scope = BudgetScope(str(self.scope))
        if not isinstance(self.period_type, PeriodType):
            self.period_type = PeriodType(str(self.period_type))
        if isinstance(self.amount_cents, bool) or not isinstance(self.amount_cents, int):
            raise BusinessError(ErrorCode.E_VALIDATION, "额度必须使用整数分表示", "amount_cents")
        if self.amount_cents <= 0 or self.amount_cents > MAX_CENTS:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "预算额度需在 0.01 到 999999.99 元之间", "amount_cents"
            )
        if self.start_date > self.end_date:
            raise BusinessError(ErrorCode.E_VALIDATION, "预算开始日期不能晚于结束日期", "start_date")

    def period_for(self, on_date: date) -> tuple[date, date]:
        """按周期类型计算 on_date 所属周期，返回含首尾的日期区间。

        自然月按月初到月末，自定义区间直接返回预算区间；
        业务日期必须落在预算有效期内，否则抛 E_VALIDATION。
        """
        if not isinstance(on_date, date):
            raise BusinessError(ErrorCode.E_VALIDATION, "业务日期必须是 date", "on_date")
        if on_date < self.start_date or on_date > self.end_date:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "业务日期不在预算有效期内", "on_date"
            )
        if self.period_type is PeriodType.MONTH:
            first = on_date.replace(day=1)
            last = date(on_date.year, on_date.month, calendar.monthrange(on_date.year, on_date.month)[1])
            return max(first, self.start_date), min(last, self.end_date)
        return self.start_date, self.end_date

    def evaluate(self, used_cents: int) -> list[int]:
        """返回当前已用额度已经达到的阈值列表，供服务层做去重提醒。"""
        used = _ensure_used(used_cents)
        reached: list[int] = []
        if used * 100 >= self.amount_cents * 80:
            reached.append(80)
        if used >= self.amount_cents:
            reached.append(100)
        return reached

    def disable(self) -> None:
        """停用预算，停用后不再参与提醒。"""
        self.enabled = False
        self.version += 1

    def update_amount(self, amount_cents: int) -> None:
        """修改预算额度，已停用的预算不允许修改。"""
        if not self.enabled:
            raise BusinessError(ErrorCode.E_STATE, "预算已停用，不能修改额度", "enabled")
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
            raise BusinessError(ErrorCode.E_VALIDATION, "额度必须使用整数分表示", "amount_cents")
        if amount_cents <= 0 or amount_cents > MAX_CENTS:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "预算额度需在 0.01 到 999999.99 元之间", "amount_cents"
            )
        self.amount_cents = amount_cents
        self.version += 1


@dataclass
class BudgetPeriod:
    """预算周期（图 3；REQ-016）。

    同一预算的起止日期组合唯一，used_cents 记录周期内已用额度。
    """

    period_id: str
    budget_id: str
    start_date: date
    end_date: date
    used_cents: int = 0
    alert80_at: datetime | None = None
    alert100_at: datetime | None = None
    version: int = 1

    def __post_init__(self) -> None:
        _ensure_used(self.used_cents)
        if self.start_date > self.end_date:
            raise BusinessError(ErrorCode.E_VALIDATION, "周期开始日期不能晚于结束日期", "start_date")

    def mark_alert(self, threshold: int, at: datetime | None = None) -> None:
        """记录阈值触发时间，重复触发保留首次时间。"""
        moment = at or now()
        if threshold == 80:
            self.alert80_at = self.alert80_at or moment
        elif threshold == 100:
            self.alert100_at = self.alert100_at or moment
        else:
            raise BusinessError(ErrorCode.E_VALIDATION, "阈值只能是 80 或 100", "threshold")


@dataclass
class BudgetAlert:
    """预算提醒（图 3；REQ-016）。

    同周期同阈值唯一，用于提醒去重。
    """

    alert_id: str
    period_id: str
    threshold: int
    triggered_at: datetime = field(default_factory=now)
    consumed_cents: int = 0

    def __post_init__(self) -> None:
        if self.threshold not in THRESHOLDS:
            raise BusinessError(ErrorCode.E_VALIDATION, "阈值只能是 80 或 100", "threshold")
        _ensure_used(self.consumed_cents)
