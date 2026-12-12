"""预算服务：个人、共享、分类与活动预算的设置、改额与阈值提醒。

对应架构文档第 6 节 BudgetService 与 REQ-016、REQ-022。
同周期同阈值只写一条 BudgetAlert，改额度只补未触发阶段，停用保留历史。
"""

from __future__ import annotations

from datetime import date, datetime

from ledger.core.clock import today as clock_today
from ledger.core.enums import BudgetScope, MemberStatus, PeriodType, Role
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.events import DomainEvent
from ledger.core.ids import new_id
from ledger.core.policy import PermissionAction
from ledger.domain.budget import Budget, BudgetAlert, BudgetPeriod
from ledger.domain.identity import LedgerMember
from ledger.infra.repositories import RepositorySet
from ledger.services.common import AccessGuard, write_log
from ledger.services.query_service import ledger_flow, member_flow
from ledger.services.views import BudgetCard

_THRESHOLDS = (80, 100)


def _can_evaluate(member: LedgerMember, budget: Budget) -> bool:
    """评估会写入周期与提醒，只处理调用者有权管理的预算（REQ-016、REQ-024）。

    个人与分类预算只看本人；共享与活动预算只允许账主和管理员。
    """
    if budget.scope in (BudgetScope.PERSONAL, BudgetScope.CATEGORY):
        return budget.owner_id == member.user_id
    return member.role in (Role.OWNER, Role.ADMIN)


def _as_date(value: object, field_name: str) -> date:
    """参数必须是 date，不能是 datetime 或文本。"""
    if isinstance(value, datetime) or not isinstance(value, date):
        raise BusinessError(ErrorCode.E_VALIDATION, "日期必须是 date", field_name)
    return value


class BudgetService:
    """预算应用服务（REQ-016）。"""

    def __init__(
        self,
        repos: RepositorySet,
        guard: AccessGuard | None = None,
        events: object | None = None,
    ) -> None:
        self.repos = repos
        self.guard = guard or AccessGuard(repos)
        self.events = events

    # ------------------------------------------------------------------ 查询
    def list(self, actor_id: str, ledger_id: str) -> list[BudgetCard]:
        """列出当前用户可见的预算，附带当前周期、已用与提醒记录。"""
        self.guard.ledger(ledger_id)
        member = self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        if member.status in (MemberStatus.EXITED, MemberStatus.REMOVED):
            return []
        cards: list[BudgetCard] = []
        for budget in self.repos.budgets.list_by_ledger(ledger_id):
            if budget.scope in (BudgetScope.PERSONAL, BudgetScope.CATEGORY):
                if budget.owner_id != member.user_id:
                    continue
            period = self._display_period(budget)
            used = period.used_cents if period else 0
            alerts = self.repos.budgets.alerts(period.period_id) if period else []
            percent = used * 100 // budget.amount_cents if budget.amount_cents else 0
            cards.append(
                BudgetCard(
                    budget=budget,
                    period=period,
                    used_cents=used,
                    percent=percent,
                    alerts=alerts,
                )
            )
        return cards

    def _display_period(self, budget: Budget) -> BudgetPeriod | None:
        """取今天的周期并刷新已用额度；已结束的预算展示最近周期历史。"""
        current = clock_today()
        if budget.start_date <= current <= budget.end_date:
            start, end = budget.period_for(current)
            period = self.repos.budgets.period_for(budget.budget_id, current)
            if period is None:
                period = BudgetPeriod(
                    period_id=new_id(),
                    budget_id=budget.budget_id,
                    start_date=start,
                    end_date=end,
                )
            period.used_cents = self._used_cents(
                budget, budget.ledger_id or "", start, end
            )
            return period
        periods = self.repos.budgets.periods(budget.budget_id)
        if periods and budget.end_date < current:
            return periods[-1]
        return None

    # ------------------------------------------------------------------ 新建
    def create(
        self,
        actor_id: str,
        ledger_id: str,
        scope: BudgetScope | str,
        amount_cents: int,
        period_type: PeriodType | str,
        start_date: date,
        end_date: date,
        category_id: str | None = None,
    ) -> Budget:
        """新建预算；共享与活动预算仅账主或管理员可建。"""
        self.guard.ledger(ledger_id)
        try:
            budget_scope = BudgetScope(str(scope))
        except ValueError as exc:
            raise BusinessError(ErrorCode.E_VALIDATION, "预算范围不合法", "scope") from exc
        try:
            period = PeriodType(str(period_type))
        except ValueError as exc:
            raise BusinessError(ErrorCode.E_VALIDATION, "预算周期不合法", "period_type") from exc
        start = _as_date(start_date, "start_date")
        end = _as_date(end_date, "end_date")
        if start > end:
            raise BusinessError(ErrorCode.E_VALIDATION, "预算开始日期不能晚于结束日期", "start_date")

        if budget_scope in (BudgetScope.SHARED, BudgetScope.ACTIVITY):
            member = self.guard.require(
                actor_id, ledger_id, PermissionAction.MANAGE_SHARED_BUDGET
            )
        else:
            member = self.guard.active_member(actor_id, ledger_id)

        if budget_scope is BudgetScope.ACTIVITY and period is not PeriodType.DATE_RANGE:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "活动预算必须使用日期区间周期", "period_type"
            )
        if budget_scope is BudgetScope.CATEGORY:
            if not category_id:
                raise BusinessError(ErrorCode.E_VALIDATION, "分类预算必须选择类别", "category_id")
            category = self.repos.categories.by_id(category_id)
            if category is None or category.ledger_id != ledger_id:
                raise BusinessError(ErrorCode.E_NOT_FOUND, "类别不存在或不属于该账本", "category_id")
        elif category_id is not None:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "只有分类预算可以指定类别", "category_id"
            )

        budget = Budget(
            budget_id=new_id(),
            scope=budget_scope,
            period_type=period,
            amount_cents=amount_cents,
            start_date=start,
            end_date=end,
            owner_id=member.user_id,
            ledger_id=ledger_id,
            category_id=category_id if budget_scope is BudgetScope.CATEGORY else None,
        )
        with self.repos.budgets.db.transaction():
            self.repos.budgets.add(budget)
            write_log(
                self.repos,
                actor_id,
                ledger_id,
                "BUDGET_CREATE",
                "BUDGET",
                budget.budget_id,
                after=self._snapshot(budget),
            )
        return budget

    # ------------------------------------------------------------------ 改额
    def update_amount(
        self,
        actor_id: str,
        budget_id: str,
        amount_cents: int,
        expected_version: int,
    ) -> Budget:
        """修改额度，保留已触发提醒并补齐新额度下尚未触发的阶段。"""
        budget = self._manageable(actor_id, budget_id)
        before = {"amount_cents": budget.amount_cents, "version": budget.version}
        with self.repos.budgets.db.transaction():
            budget.update_amount(amount_cents)
            self.repos.budgets.update(budget, expected_version)
            self._backfill_current_period(budget)
            write_log(
                self.repos,
                actor_id,
                budget.ledger_id or "",
                "BUDGET_UPDATE",
                "BUDGET",
                budget.budget_id,
                before=before,
                after={"amount_cents": budget.amount_cents, "version": budget.version},
            )
        return budget

    def _backfill_current_period(self, budget: Budget) -> list[BudgetAlert]:
        """额度变化后按当前周期已用额度补发未触发的阈值。

        预算已结束时退回最近一个周期，避免旧周期的已用额度失去补发机会。
        """
        period = self.repos.budgets.period_for(budget.budget_id, clock_today())
        if period is None:
            periods = self.repos.budgets.periods(budget.budget_id)
            period = periods[-1] if periods else None
        if period is None:
            return []
        return self._sync_period(budget, period, period.used_cents, create=False)

    # ------------------------------------------------------------------ 停用
    def disable(
        self, actor_id: str, budget_id: str, expected_version: int
    ) -> Budget:
        """停用预算，停止后续提醒并保留已有周期与提醒历史。"""
        budget = self._manageable(actor_id, budget_id)
        before = {"enabled": budget.enabled, "version": budget.version}
        with self.repos.budgets.db.transaction():
            budget.disable()
            self.repos.budgets.update(budget, expected_version)
            write_log(
                self.repos,
                actor_id,
                budget.ledger_id or "",
                "BUDGET_DISABLE",
                "BUDGET",
                budget.budget_id,
                before=before,
                after={"enabled": budget.enabled, "version": budget.version},
            )
        return budget

    def update_dates(
        self,
        actor_id: str,
        budget_id: str,
        start_date: date,
        end_date: date,
        expected_version: int,
    ) -> Budget:
        """修改预算起止日期；已启用的活动预算不允许改日期，需另设周期。"""
        budget = self._manageable(actor_id, budget_id)
        start = _as_date(start_date, "start_date")
        end = _as_date(end_date, "end_date")
        if start > end:
            raise BusinessError(ErrorCode.E_VALIDATION, "预算开始日期不能晚于结束日期", "start_date")
        if budget.enabled and budget.period_type is PeriodType.DATE_RANGE:
            raise BusinessError(
                ErrorCode.E_STATE, "活动预算启用后不能修改起止日期，请另设周期", "start_date"
            )
        before = {
            "start_date": budget.start_date.isoformat(),
            "end_date": budget.end_date.isoformat(),
        }
        with self.repos.budgets.db.transaction():
            budget.start_date = start
            budget.end_date = end
            self.repos.budgets.update(budget, expected_version)
            write_log(
                self.repos,
                actor_id,
                budget.ledger_id or "",
                "BUDGET_UPDATE_DATES",
                "BUDGET",
                budget.budget_id,
                before=before,
                after={"start_date": start.isoformat(), "end_date": end.isoformat()},
            )
        return budget

    # ------------------------------------------------------------------ 提醒
    def evaluate_system(self, ledger_id: str, on_date: date) -> list[BudgetAlert]:
        """领域事件触发的预算重算，不依赖某个登录用户（M8 订阅 M4/M5 事件）。"""
        ledger = self.repos.ledgers.by_id(ledger_id)
        if ledger is None:
            return []
        owner = self.repos.members.by_ledger_user(ledger_id, ledger.owner_id)
        if owner is None:
            return []
        try:
            return self.evaluate(owner.user_id, ledger_id, on_date)
        except BusinessError:
            return []

    def evaluate(
        self, actor_id: str, ledger_id: str, on_date: date
    ) -> list[BudgetAlert]:
        """按业务日期评估全部启用预算，返回本次新触发的提醒。"""
        ledger = self.guard.ledger(ledger_id)
        member = self.guard.active_member(actor_id, ledger_id)
        on_date = _as_date(on_date, "on_date")
        ledger_id = ledger.ledger_id
        triggered: list[BudgetAlert] = []
        with self.repos.budgets.db.transaction():
            for budget in self.repos.budgets.list_by_ledger(ledger_id, enabled_only=True):
                if not _can_evaluate(member, budget):
                    continue
                if on_date < budget.start_date or on_date > budget.end_date:
                    continue
                start, end = budget.period_for(on_date)
                used = self._used_cents(budget, ledger_id, start, end)
                period = self.repos.budgets.period_for(budget.budget_id, on_date)
                if period is None:
                    period = BudgetPeriod(
                        period_id=new_id(),
                        budget_id=budget.budget_id,
                        start_date=start,
                        end_date=end,
                        used_cents=used,
                    )
                    triggered.extend(self._sync_period(budget, period, used, create=True))
                else:
                    triggered.extend(self._sync_period(budget, period, used, create=False))
        for alert in triggered:
            self._publish_alert(alert, ledger_id)
        return triggered

    def _used_cents(
        self, budget: Budget, ledger_id: str, start: date, end: date
    ) -> int:
        """预算已用净消费；共享与活动看整本账，个人与分类看本人份额。"""
        ledger = self.repos.ledgers.by_id(ledger_id)
        if ledger is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "账本不存在", "ledger_id")
        if budget.scope in (BudgetScope.PERSONAL, BudgetScope.CATEGORY):
            if not budget.owner_id:
                return 0
            owner = self.repos.members.by_ledger_user(ledger_id, budget.owner_id)
            if owner is None:
                return 0
            category_id = budget.category_id if budget.scope is BudgetScope.CATEGORY else None
            gross, refund, _, _ = member_flow(
                self.repos, ledger, owner, start, end, category_id
            )
        else:
            gross, refund = ledger_flow(self.repos, ledger, start, end)
        return max(gross - refund, 0)

    def _sync_period(
        self, budget: Budget, period: BudgetPeriod, used_cents: int, create: bool
    ) -> list[BudgetAlert]:
        """把已用额度写入周期并按阈值去重补写提醒。"""
        existing = (
            set()
            if create
            else {alert.threshold for alert in self.repos.budgets.alerts(period.period_id)}
        )
        reached = budget.evaluate(used_cents)
        pending = [value for value in _THRESHOLDS if value in reached and value not in existing]
        changed = period.used_cents != used_cents or bool(pending)
        period.used_cents = used_cents
        for threshold in pending:
            period.mark_alert(threshold)
        if create:
            self.repos.budgets.add_period(period)
        elif changed:
            self.repos.budgets.update_period(period, period.version)
        alerts: list[BudgetAlert] = []
        for threshold in pending:
            alert = BudgetAlert(
                alert_id=new_id(),
                period_id=period.period_id,
                threshold=threshold,
                consumed_cents=used_cents,
            )
            self.repos.budgets.add_alert(alert)
            alerts.append(alert)
        return alerts

    def _manageable(self, actor_id: str, budget_id: str) -> Budget:
        """加载预算并校验管理权限。"""
        budget = self.repos.budgets.by_id(budget_id)
        if budget is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "预算不存在", "budget_id")
        ledger_id = budget.ledger_id or ""
        self.guard.ledger(ledger_id)
        if budget.scope in (BudgetScope.PERSONAL, BudgetScope.CATEGORY):
            member = self.guard.active_member(actor_id, ledger_id)
            if member.user_id != budget.owner_id:
                raise BusinessError(ErrorCode.E_FORBIDDEN, "只能管理本人的预算", "owner_id")
        else:
            self.guard.require(actor_id, ledger_id, PermissionAction.MANAGE_SHARED_BUDGET)
        return budget

    def _snapshot(self, budget: Budget) -> dict[str, object]:
        """日志用的预算字段快照。"""
        return {
            "scope": str(budget.scope),
            "period_type": str(budget.period_type),
            "amount_cents": budget.amount_cents,
            "start_date": budget.start_date.isoformat(),
            "end_date": budget.end_date.isoformat(),
            "category_id": budget.category_id,
        }

    def _publish_alert(self, alert: BudgetAlert, ledger_id: str) -> None:
        """有事件总线时发布预算提醒事件，失败不影响已写入的提醒。"""
        publish = getattr(self.events, "publish", None)
        if publish is None:
            return
        try:
            publish(
                DomainEvent(
                    type="BudgetAlertTriggered",
                    payload={
                        "alert_id": alert.alert_id,
                        "period_id": alert.period_id,
                        "threshold": alert.threshold,
                        "consumed_cents": alert.consumed_cents,
                        "ledger_id": ledger_id,
                    },
                )
            )
        except BusinessError:
            return
