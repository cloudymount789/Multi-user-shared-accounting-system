"""四个查询类页面的界面测试：刷新无异常并离屏截图。

页面只依赖主窗口契约（context、user、token、ledger_id、role、ledger_card
与导航方法），这里用 FakeWindow 提供同一组属性，不启动真正的主窗口。
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Iterator

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from ledger.app import AppContext, create_context
from ledger.core.enums import (
    BudgetScope,
    LedgerType,
    PeriodType,
    Role,
    TargetType,
)
from ledger.services.views import LedgerCard
from ledger.ui.pages.budget import BudgetPage
from ledger.ui.pages.logs import LogsPage
from ledger.ui.pages.settlement import SettlementPage
from ledger.ui.pages.stats import StatsPage
from ledger.ui.theme import APP_QSS
from ledger.ui.widgets import ensure_app

EVIDENCE = Path(__file__).resolve().parents[2] / "evidence"
OWNER_PHONE = "13800000001"
MEMBER_PHONE = "13800000002"
DEMO_PASSWORD = "Passw0rd!"


class FakeWindow:
    """主窗口契约的最小实现，页面只通过属性和方法访问它。"""

    def __init__(self, context: AppContext, user, token: str, ledger_id: str) -> None:
        self.context = context
        self.user = user
        self.token = token
        self.ledger_card = context.ledger.get(user.user_id, ledger_id)
        self.ledger_id = ledger_id
        self.role: Role = self.ledger_card.role
        self.navigations: list[tuple[str, dict[str, object]]] = []
        self.refresh_count = 0
        self.nav_refreshes = 0
        self.logged_out = False

    def navigate(self, name: str, **kwargs: object) -> None:
        self.navigations.append((name, dict(kwargs)))

    def set_ledger(self, ledger_id: str) -> None:
        self.ledger_card = self.context.ledger.get(self.user.user_id, ledger_id)
        self.ledger_id = ledger_id
        self.role = self.ledger_card.role

    def refresh_current(self) -> None:
        self.refresh_count += 1

    def refresh_nav(self) -> None:
        self.nav_refreshes += 1

    def logout(self) -> None:
        self.logged_out = True


def _prepare_owner(
    context: AppContext,
) -> tuple[FakeWindow, LedgerCard]:
    """登录甲并造出预算、已锁定结算方案，便于页面显示真实数据。"""
    seed = context.seed()
    session, user = context.identity.login(OWNER_PHONE, DEMO_PASSWORD)
    ledger = seed.ledger

    for row in context.review.pending(user.user_id, ledger.ledger_id):
        if row.target_type == "TRANSACTION":
            context.review.approve(
                user.user_id, TargetType.TRANSACTION, row.target_id, row.version
            )

    settlement = context.settlement.create(user.user_id, ledger.ledger_id)
    context.settlement.lock(
        user.user_id, settlement.settlement_id, settlement.version
    )

    today = date.today()
    context.budget.create(
        user.user_id,
        ledger.ledger_id,
        BudgetScope.SHARED,
        100_000,
        PeriodType.MONTH,
        date(today.year, 1, 1),
        date(today.year, 12, 31),
    )
    context.budget.create(
        user.user_id,
        ledger.ledger_id,
        BudgetScope.PERSONAL,
        120_000,
        PeriodType.MONTH,
        date(today.year, 1, 1),
        date(today.year, 12, 31),
    )
    context.budget.create(
        user.user_id,
        ledger.ledger_id,
        BudgetScope.ACTIVITY,
        200_000,
        PeriodType.DATE_RANGE,
        today - timedelta(days=7),
        today + timedelta(days=7),
    )

    window = FakeWindow(context, user, session.token, ledger.ledger_id)
    return window, context.ledger.get(user.user_id, ledger.ledger_id)


@pytest.fixture()
def owner_stage() -> Iterator[tuple[AppContext, FakeWindow]]:
    """内存库加演示数据，返回上下文与登录甲后的 FakeWindow。"""
    ensure_app().setStyleSheet(APP_QSS)
    context = create_context(":memory:")
    window, _card = _prepare_owner(context)
    try:
        yield context, window
    finally:
        context.close()


def _screenshot(page, filename: str) -> Path:
    """保存页面截图为 PNG，并断言文件非空。"""
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    target = EVIDENCE / filename
    pixmap = page.grab()
    assert not pixmap.isNull()
    assert pixmap.width() > 0 and pixmap.height() > 0
    assert pixmap.save(str(target))
    assert target.exists()
    assert target.stat().st_size > 1000
    return target


def test_query_pages_refresh_and_screenshot(owner_stage):
    """四个页面都能取数、刷新并生成截图。"""
    context, window = owner_stage
    app = ensure_app()

    stats = StatsPage(context, window)
    stats.resize(1220, 900)
    stats.show()
    stats.refresh()
    app.processEvents()
    assert stats.detail_table.rowCount() > 0
    assert stats.member_table.rowCount() > 0
    _screenshot(stats, "ui-stats.png")
    stats.deleteLater()
    app.processEvents()

    budget = BudgetPage(context, window)
    budget.resize(1220, 900)
    budget.show()
    budget.refresh()
    app.processEvents()
    assert budget.cards_layout.count() > 0
    _screenshot(budget, "ui-budget.png")
    # 预算页进入时会弹 2.6 秒的 Toast，等它自行销毁，避免退出时留下悬挂定时器
    QTest.qWait(2800)
    app.processEvents()
    budget.deleteLater()
    app.processEvents()

    settlement = SettlementPage(context, window)
    settlement.resize(1220, 900)
    settlement.show()
    settlement.refresh()
    app.processEvents()
    assert settlement.transfer_table.rowCount() > 0
    _screenshot(settlement, "ui-settlement.png")
    settlement.deleteLater()
    app.processEvents()

    logs = LogsPage(context, window)
    logs.resize(1220, 900)
    logs.show()
    logs.refresh()
    app.processEvents()
    assert logs.log_table.rowCount() > 0
    _screenshot(logs, "ui-logs.png")
    logs.deleteLater()
    app.processEvents()


def test_budget_and_settlement_empty_states():
    """没有预算与结算方案时给空态，不抛异常。"""
    ensure_app().setStyleSheet(APP_QSS)
    context = create_context(":memory:")
    try:
        seed = context.seed()
        session, user = context.identity.login(OWNER_PHONE, DEMO_PASSWORD)
        window = FakeWindow(context, user, session.token, seed.ledger.ledger_id)

        budget = BudgetPage(context, window)
        budget.resize(1100, 800)
        budget.show()
        budget.refresh()
        labels = [label.text() for label in budget.findChildren(QLabel)]
        assert "还没有预算，设一个上限" in labels
        budget.deleteLater()

        settlement = SettlementPage(context, window)
        settlement.resize(1100, 800)
        settlement.show()
        settlement.refresh()
        labels = [label.text() for label in settlement.findChildren(QLabel)]
        assert "还没有结算方案" in labels
        assert settlement.transfer_card.isHidden()
        settlement.deleteLater()
        ensure_app().processEvents()
    finally:
        context.close()


def test_logs_member_scope_and_ledger_switch():
    """普通成员只看本人日志，切换账本后按新账本刷新。"""
    ensure_app().setStyleSheet(APP_QSS)
    context = create_context(":memory:")
    try:
        seed = context.seed()
        session, user = context.identity.login(MEMBER_PHONE, DEMO_PASSWORD)
        window = FakeWindow(context, user, session.token, seed.ledger.ledger_id)
        context.audit.log(
            user.user_id,
            seed.ledger.ledger_id,
            "CREATE",
            "TRANSACTION",
            "tx-member-1",
        )

        page = LogsPage(context, window)
        page.resize(1100, 800)
        page.show()
        page.refresh()
        ensure_app().processEvents()
        assert page.log_table.rowCount() == 1
        assert page.log_table.item(0, 1).text() == "乙"
        assert not page.actor_combo.isEnabled()

        personal = context.ledger.create(
            user.user_id, "乙的个人账", LedgerType.PERSONAL
        )
        window.set_ledger(personal.ledger_id)
        page.refresh()
        ensure_app().processEvents()
        assert page.log_table.rowCount() == 1
        assert page.log_table.item(0, 1).text() == "乙"
        assert page.actor_combo.isEnabled()
        page.deleteLater()
        ensure_app().processEvents()
    finally:
        context.close()
