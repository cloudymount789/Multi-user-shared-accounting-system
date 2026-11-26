"""首页与结算页的界面断链补齐：新建账本、接受邀请、接受转让与登记差额。

用内存库加演示数据，登录甲；FakeWindow 只实现页面依赖的主窗口契约，
不启动真正的 QMainWindow。
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest

from ledger.app import AppContext, create_context
from ledger.core.enums import LedgerType, Role, TargetType
from ledger.services.views import LedgerCard
from ledger.ui.main_window import EXITED_NAV, MainWindow
from ledger.ui.pages.home import HomePage
from ledger.ui.pages.settlement import SettlementPage
from ledger.ui.theme import APP_QSS
from ledger.ui.widgets import ensure_app

OWNER_PHONE = "13800000001"
DEMO_PASSWORD = "Passw0rd!"
EVIDENCE = Path(__file__).resolve().parents[2] / "evidence"


class FakeWindow:
    """主窗口契约的最小实现，页面只通过属性和方法访问它。"""

    def __init__(
        self, context: AppContext, user, token: str, ledger_id: str
    ) -> None:
        self.context = context
        self.user = user
        self.token = token
        self.ledger_id = ledger_id
        self.ledger_cards: list[LedgerCard] = context.ledger.list_for_user(
            user.user_id
        )
        self.ledger_card = context.ledger.get(user.user_id, ledger_id)
        self.role: Role = self.ledger_card.role
        self.member_status = None
        self.navigations: list[tuple[str, dict[str, object]]] = []
        self.reloads = 0
        self.nav_refreshes = 0

    @property
    def is_exited(self) -> bool:
        return False

    @property
    def can_review(self) -> bool:
        return self.role in (Role.OWNER, Role.ADMIN) and not self.is_exited

    def navigate(self, name: str, **kwargs: object) -> None:
        self.navigations.append((name, dict(kwargs)))

    def set_ledger(self, ledger_id: str) -> None:
        if not ledger_id:
            return
        self.ledger_id = ledger_id
        self.ledger_card = self.context.ledger.get(self.user.user_id, ledger_id)
        self.role = self.ledger_card.role

    def reload_ledgers(self) -> None:
        """对应主窗口的新方法：重新拉列表并同步下拉与角色。"""
        self.reloads += 1
        self.ledger_cards = self.context.ledger.list_for_user(self.user.user_id)
        self.refresh_nav()

    def refresh_nav(self) -> None:
        self.nav_refreshes += 1
        for card in self.ledger_cards:
            if card.ledger.ledger_id == self.ledger_id:
                self.ledger_card = card
                self.role = card.role
                return


@pytest.fixture()
def stage() -> Iterator[tuple[AppContext, FakeWindow]]:
    """内存库加 seed，登录甲，并制造一条等待甲接受的账主转让。"""
    ensure_app().setStyleSheet(APP_QSS)
    context = create_context(":memory:")
    try:
        seed = context.seed()
        session, user = context.identity.login(OWNER_PHONE, DEMO_PASSWORD)
        other_owner = seed.users[1]
        other = context.ledger.create(
            other_owner.user_id, "乙的共享账", LedgerType.SHARED
        )
        invitation = context.ledger.invite(
            other_owner.user_id, other.ledger_id, OWNER_PHONE
        )
        context.ledger.accept_invitation(user.user_id, invitation.token)
        member = context.repos.members.by_ledger_user(
            other.ledger_id, user.user_id
        )
        assert member is not None
        context.ledger.request_transfer(
            other_owner.user_id, other.ledger_id, member.member_id
        )
        window = FakeWindow(context, user, session.token, seed.ledger.ledger_id)
        yield context, window
    finally:
        context.close()


def test_home_quick_entries_and_transfer_prompt(stage):
    """首页有新建账本、接受邀请与待接受转让的入口，并生成截图。"""
    context, window = stage
    app = ensure_app()
    page = HomePage(context, window)
    page.resize(1220, 900)
    page.show()
    page.refresh()
    app.processEvents()

    assert page.create_ledger_button.text() == "新建账本"
    assert page.accept_invitation_button.text() == "接受邀请"
    assert page.transfer_card.isVisible()
    assert page.transfer_label.text() == "有 1 个账主转让待接受"
    assert [button.text() for button in page.accept_transfer_buttons] == ["接受"]

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    assert page.grab().save("..\\evidence\\ui-home.png")
    target = EVIDENCE / "ui-home.png"
    assert target.exists()
    assert target.stat().st_size > 1000

    page.deleteLater()
    app.processEvents()


def test_settlement_has_adjustment_entry(stage):
    """结算页的后续差额卡对账主显示登记差额按钮。"""
    context, window = stage
    app = ensure_app()
    ledger_id = window.ledger_id
    for row in context.review.pending(window.user.user_id, ledger_id):
        if row.target_type == "TRANSACTION":
            context.review.approve(
                window.user.user_id,
                TargetType.TRANSACTION,
                row.target_id,
                row.version,
            )
    settlement = context.settlement.create(window.user.user_id, ledger_id)
    context.settlement.lock(
        window.user.user_id, settlement.settlement_id, settlement.version
    )

    page = SettlementPage(context, window)
    page.resize(1220, 900)
    page.show()
    page.refresh()
    app.processEvents()

    assert page.adjustment_button.text() == "登记差额"
    assert page.adjustment_button.isVisible()
    assert page.adjustment_table.rowCount() == 0

    page.deleteLater()
    app.processEvents()


def test_exited_members_can_open_settlement():
    """退出成员的导航白名单包含结算页，主窗口提供 reload_ledgers。"""
    assert "settlement" in EXITED_NAV
    assert callable(getattr(MainWindow, "reload_ledgers", None))
