"""BudgetService 服务测试：阈值提醒、改额补发、停用保留与权限。"""

from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, timedelta

from ledger.core.clock import today
from ledger.core.enums import BudgetScope, PeriodType, Role, TransactionStatus
from ledger.core.errors import ErrorCode
import helpers as h
from ledger.services.budget_service import BudgetService


def _setup(ledger_name="预算账"):
    repos = h.make_repos(h.make_db())
    owner = h.add_user(repos, nickname="甲")
    ledger = h.add_ledger(repos, owner, name=ledger_name)
    owner_member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    return repos, owner, ledger, owner_member


def _month_bounds():
    current = today()
    return (
        current,
        date(current.year, current.month, 1),
        date(current.year, current.month, monthrange(current.year, current.month)[1]),
    )


def _spend(repos, ledger, user, member, amount_cents, day, note=""):
    return h.add_transaction(
        repos,
        ledger,
        user,
        member,
        amount_cents=amount_cents,
        occurred_at=datetime(day.year, day.month, day.day, 12, 0),
        participant_ids=[member.member_id],
        status=TransactionStatus.EFFECTIVE,
        note=note,
    )


def test_budget_alerts_once_at_80_and_100_and_allows_overspend():
    repos, owner, ledger, member = _setup()
    current, start, end = _month_bounds()
    service = BudgetService(repos)
    budget = service.create(
        owner.user_id, ledger.ledger_id, BudgetScope.PERSONAL,
        amount_cents=10000, period_type=PeriodType.MONTH,
        start_date=start, end_date=end,
    )

    _spend(repos, ledger, owner, member, 7900, current)
    assert service.evaluate(owner.user_id, ledger.ledger_id, current) == []

    _spend(repos, ledger, owner, member, 100, current)
    first = service.evaluate(owner.user_id, ledger.ledger_id, current)
    assert [alert.threshold for alert in first] == [80]

    _spend(repos, ledger, owner, member, 1900, current)
    assert service.evaluate(owner.user_id, ledger.ledger_id, current) == []

    _spend(repos, ledger, owner, member, 100, current)
    second = service.evaluate(owner.user_id, ledger.ledger_id, current)
    assert [alert.threshold for alert in second] == [100]

    _spend(repos, ledger, owner, member, 500, current, note="超预算仍可记账")
    assert service.evaluate(owner.user_id, ledger.ledger_id, current) == []
    card = service.list(owner.user_id, ledger.ledger_id)[0]
    assert card.budget.budget_id == budget.budget_id
    assert card.used_cents == 10500
    assert {alert.threshold for alert in card.alerts} == {80, 100}


def test_update_amount_backfills_only_untriggered_stage():
    repos, owner, ledger, member = _setup()
    current, start, end = _month_bounds()
    service = BudgetService(repos)
    budget = service.create(
        owner.user_id, ledger.ledger_id, BudgetScope.PERSONAL,
        amount_cents=10000, period_type=PeriodType.MONTH,
        start_date=start, end_date=end,
    )
    _spend(repos, ledger, owner, member, 9000, current)
    assert [alert.threshold for alert in service.evaluate(
        owner.user_id, ledger.ledger_id, current
    )] == [80]

    updated = service.update_amount(owner.user_id, budget.budget_id, 8000, budget.version)
    assert updated.amount_cents == 8000
    card = service.list(owner.user_id, ledger.ledger_id)[0]
    assert card.used_cents == 9000
    assert [alert.threshold for alert in card.alerts] == [80, 100]
    assert [alert.threshold for alert in service.evaluate(
        owner.user_id, ledger.ledger_id, current
    )] == []

    service.update_amount(owner.user_id, budget.budget_id, 7000, updated.version)
    card = service.list(owner.user_id, ledger.ledger_id)[0]
    assert [alert.threshold for alert in card.alerts] == [80, 100]


def test_disable_stops_alerts_and_keeps_history():
    repos, owner, ledger, member = _setup()
    current, start, end = _month_bounds()
    service = BudgetService(repos)
    budget = service.create(
        owner.user_id, ledger.ledger_id, BudgetScope.PERSONAL,
        amount_cents=10000, period_type=PeriodType.MONTH,
        start_date=start, end_date=end,
    )
    _spend(repos, ledger, owner, member, 9000, current)
    service.evaluate(owner.user_id, ledger.ledger_id, current)
    disabled = service.disable(owner.user_id, budget.budget_id, budget.version)
    assert disabled.enabled is False
    assert service.evaluate(owner.user_id, ledger.ledger_id, current) == []
    card = service.list(owner.user_id, ledger.ledger_id)[0]
    assert card.budget.enabled is False
    assert card.alerts and card.alerts[0].threshold == 80


def test_shared_budget_requires_owner_or_admin():
    repos, owner, ledger, owner_member = _setup()
    member_user = h.add_user(repos, nickname="乙")
    member = h.add_member(repos, ledger, member_user)
    current, start, end = _month_bounds()
    service = BudgetService(repos)
    budget = service.create(
        owner.user_id, ledger.ledger_id, BudgetScope.SHARED,
        amount_cents=20000, period_type=PeriodType.MONTH,
        start_date=start, end_date=end,
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        service.update_amount,
        member_user.user_id, budget.budget_id, 30000, budget.version,
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        service.create,
        member_user.user_id, ledger.ledger_id, BudgetScope.SHARED,
        30000, PeriodType.MONTH, start, end,
    )


def test_activity_budget_dates_and_inclusive_period():
    repos, owner, ledger, member = _setup()
    current = today()
    end = current + timedelta(days=5)
    service = BudgetService(repos)
    activity = service.create(
        owner.user_id, ledger.ledger_id, BudgetScope.ACTIVITY,
        amount_cents=10000, period_type=PeriodType.DATE_RANGE,
        start_date=current, end_date=end,
    )
    _spend(repos, ledger, owner, member, 1000, current)
    _spend(repos, ledger, owner, member, 1000, end)
    card = service.list(owner.user_id, ledger.ledger_id)[0]
    assert card.used_cents == 2000

    h.expect_error(
        ErrorCode.E_STATE,
        service.update_dates,
        owner.user_id, activity.budget_id, current, end + timedelta(days=1),
        activity.version,
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        service.create,
        owner.user_id, ledger.ledger_id, BudgetScope.ACTIVITY,
        1000, PeriodType.DATE_RANGE, end, current,
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        service.create,
        owner.user_id, ledger.ledger_id, BudgetScope.ACTIVITY,
        1000, PeriodType.MONTH, current, end,
    )
