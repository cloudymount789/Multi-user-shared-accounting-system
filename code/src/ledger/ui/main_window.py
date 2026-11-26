"""主窗口：登录页、侧栏导航、顶部栏与页面栈。

登录前只显示 ``LoginPage``；登录成功后 ``enter_shell`` 装配 220px 侧栏、
64px 顶部栏与内容栈。业务页面按名字惰性导入，某个页面还没实现时用
“建设中”占位，页面代理补齐模块即可自动生效。
"""

from __future__ import annotations

import importlib
from datetime import datetime
from typing import Any

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ledger.app import AppContext
from ledger.core.enums import MemberStatus, Role
from ledger.core.errors import BusinessError
from ledger.domain.identity import Session, User
from ledger.services.views import LedgerCard
from ledger.ui.pages.base import Page
from ledger.ui.pages.login import LoginPage
from ledger.ui.theme import APP_QSS, PALETTE
from ledger.ui.widgets import ensure_app, muted, show_error

WINDOW_WIDTH = 1440
WINDOW_HEIGHT = 900
WINDOW_MIN_WIDTH = 1200
WINDOW_MIN_HEIGHT = 760
SIDEBAR_WIDTH = 220
TOPBAR_HEIGHT = 64

NAV_ITEMS: tuple[tuple[str, str], ...] = (
    ("home", "首页"),
    ("entry", "记一笔"),
    ("review", "审核中心"),
    ("refund", "退款"),
    ("stats", "统计"),
    ("budget", "预算"),
    ("settlement", "结算"),
    ("members", "成员"),
    ("logs", "日志"),
    ("settings", "设置"),
)

EXITED_NAV: frozenset[str] = frozenset(
    {"home", "stats", "settlement", "logs", "settings"}
)
# 退出成员仍可打开首页里的记录详情，也能进结算页确认本人旧账收款；
# 记账、审核等写入口只按角色禁用，不在导航层统一拦截
EXITED_ALLOWED: frozenset[str] = EXITED_NAV | {"detail"}

PAGE_SPECS: dict[str, tuple[str, str]] = {
    "home": ("ledger.ui.pages.home", "HomePage"),
    "entry": ("ledger.ui.pages.entry", "EntryPage"),
    "review": ("ledger.ui.pages.review", "ReviewPage"),
    "refund": ("ledger.ui.pages.refund", "RefundPage"),
    "stats": ("ledger.ui.pages.stats", "StatsPage"),
    "budget": ("ledger.ui.pages.budget", "BudgetPage"),
    "settlement": ("ledger.ui.pages.settlement", "SettlementPage"),
    "members": ("ledger.ui.pages.members", "MembersPage"),
    "logs": ("ledger.ui.pages.logs", "LogsPage"),
    "settings": ("ledger.ui.pages.settings", "SettingsPage"),
    "detail": ("ledger.ui.pages.detail", "DetailPage"),
}

PAGE_LABELS: dict[str, str] = {name: label for name, label in NAV_ITEMS}
PAGE_LABELS["detail"] = "记录详情"

ROLE_TEXT: dict[Role, str] = {
    Role.OWNER: "账主",
    Role.ADMIN: "管理员",
    Role.MEMBER: "成员",
}

MEMBER_STATUS_TEXT: dict[MemberStatus, str] = {
    MemberStatus.ACTIVE: "正常",
    MemberStatus.INVITED: "待接受",
    MemberStatus.EXITED: "已退出",
    MemberStatus.REMOVED: "已移除",
}

# 主题之外的补充样式：侧栏用户卡与禁用态按钮
EXTRA_QSS = f"""
QFrame#UserCard {{
    background: {PALETTE.surface_alt};
    border: 1px solid {PALETTE.border};
    border-radius: 12px;
}}
QPushButton:disabled {{
    color: {PALETTE.text_muted};
    background: {PALETTE.neutral_soft};
    border-color: {PALETTE.border};
}}
QPushButton#Danger:disabled {{
    color: {PALETTE.text_muted};
    background: {PALETTE.neutral_soft};
    border-color: {PALETTE.border};
}}
QPushButton#Link:disabled {{
    color: {PALETTE.text_muted};
    background: transparent;
    border: none;
}}
"""


def role_text(role: Role | None) -> str:
    """角色中文名，未知角色显示占位符。"""
    return ROLE_TEXT.get(role, "—") if role else "—"


def member_status_text(status: MemberStatus | None) -> str:
    """成员状态中文名。"""
    return MEMBER_STATUS_TEXT.get(status, "—") if status else "—"


def time_text(moment: datetime | None) -> str:
    """时间统一显示为 YYYY-MM-DD HH:MM。"""
    return moment.strftime("%Y-%m-%d %H:%M") if moment else "—"


class _NavButton(QPushButton):
    """侧栏导航按钮，选中时在左侧画一条 3px 蓝色竖条。"""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("Nav")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(40)

    def paintEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        super().paintEvent(event)
        if not self.isChecked():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(PALETTE.primary))
        painter.drawRoundedRect(QRectF(1, 9, 3, self.height() - 18), 1.5, 1.5)
        painter.end()


def _placeholder_class() -> type[Page]:
    """生成“建设中”占位页，供尚未实现的页面模块使用。"""

    class PlaceholderPage(Page):
        """页面模块缺失时的占位页面。"""

        def __init__(self, context: AppContext, window: MainWindow) -> None:
            super().__init__(context, window)
            self.hint = muted("建设中")
            self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.outer.addWidget(self.hint, 1)

        def refresh(self, **kwargs: Any) -> None:
            self.hint.setText("建设中")

    return PlaceholderPage


class MainWindow(QMainWindow):
    """桌面外壳，负责页面切换、账本切换与登录态管理。"""

    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self.context = context
        self.session: Session | None = None
        self.user: User | None = None
        self.token: str = ""
        self.ledger_id: str = ""
        self.ledger_card: LedgerCard | None = None
        self.ledger_cards: list[LedgerCard] = []
        self.role: Role | None = None
        self.member_status: MemberStatus | None = None
        self.current_page: str = ""
        self.pages: dict[str, Page] = {}
        self.nav_buttons: dict[str, QPushButton] = {}

        self.shell: QWidget | None = None
        self.content: QStackedWidget | None = None
        self.ledger_combo: QComboBox | None = None
        self.title_label: QLabel | None = None
        self.pending_label: QLabel | None = None
        self.user_label: QLabel | None = None
        self.user_role_label: QLabel | None = None
        self.avatar_label: QLabel | None = None
        self._top_user: QLabel | None = None

        self.setWindowTitle("共享账本")
        self.resize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.setMinimumSize(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)
        self.setStyleSheet(EXTRA_QSS)

        self.stack = QStackedWidget()
        self.stack.setObjectName("Stack")
        self.setCentralWidget(self.stack)
        self.login_page = LoginPage(context, self)
        self.stack.addWidget(self.login_page)

    # ------------------------------------------------------------------ 登录态

    @property
    def is_exited(self) -> bool:
        """当前成员是否已退出或被移出账本。"""
        return self.member_status in (MemberStatus.EXITED, MemberStatus.REMOVED)

    @property
    def is_owner(self) -> bool:
        return self.role is Role.OWNER

    @property
    def can_review(self) -> bool:
        """账主与管理员的审核权限。"""
        return self.role in (Role.OWNER, Role.ADMIN) and not self.is_exited

    @property
    def ledger_name(self) -> str:
        return self.ledger_card.ledger.name if self.ledger_card else ""

    def enter_shell(self, session: Session, user: User) -> None:
        """登录成功后装配侧栏、顶部栏与内容区。"""
        self.session = session
        self.token = session.token if session else ""
        self.user = user
        self.ledger_id = ""
        self.ledger_card = None
        self.ledger_cards = []
        self.role = None
        self.member_status = None
        self.current_page = ""
        self._build_shell()
        self.stack.setCurrentWidget(self.shell)
        self.refresh_nav()
        self.navigate("home")

    def logout(self) -> None:
        """吊销会话并回到登录页，同时清空所有页面状态。"""
        token = self.token
        self.token = ""
        if token:
            try:
                self.context.identity.logout(token)
            except BusinessError:
                pass
        self._clear_shell()
        self.session = None
        self.user = None
        self.ledger_id = ""
        self.ledger_card = None
        self.ledger_cards = []
        self.role = None
        self.member_status = None
        self.current_page = ""
        self.stack.setCurrentWidget(self.login_page)
        self.login_page.refresh()

    # ------------------------------------------------------------------ 外壳装配

    def _build_shell(self) -> None:
        self._clear_shell()
        root = QFrame()
        root.setObjectName("Root")
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_sidebar())
        layout.addWidget(self._build_right_side(), 1)
        self.shell = root
        self.stack.addWidget(root)

    def _clear_shell(self) -> None:
        self.pages.clear()
        self.nav_buttons.clear()
        self.content = None
        self.ledger_combo = None
        self.title_label = None
        self.pending_label = None
        self.user_label = None
        self.user_role_label = None
        self.avatar_label = None
        self._top_user = None
        if self.shell is not None:
            self.stack.removeWidget(self.shell)
            self.shell.deleteLater()
            self.shell = None

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(SIDEBAR_WIDTH)
        body = QVBoxLayout(sidebar)
        body.setContentsMargins(16, 20, 16, 18)
        body.setSpacing(4)

        brand_box = QVBoxLayout()
        brand_box.setSpacing(2)
        brand = QLabel("共享账本")
        brand.setObjectName("Brand")
        caption = muted("把一起花的钱算清楚")
        brand_box.addWidget(brand)
        brand_box.addWidget(caption)
        body.addLayout(brand_box)
        body.addSpacing(14)

        for name, label in NAV_ITEMS:
            button = _NavButton(label)
            button.clicked.connect(
                lambda _checked=False, target=name: self.navigate(target)
            )
            self.nav_buttons[name] = button
            body.addWidget(button)

        body.addStretch(1)
        body.addWidget(self._build_user_card())
        return sidebar

    def _build_user_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("UserCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.avatar_label = QLabel("")
        self.avatar_label.setFixedSize(34, 34)
        self.avatar_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar_label.setStyleSheet(
            f"background:{PALETTE.primary_soft}; color:{PALETTE.primary};"
            "border-radius:17px; font-size:14px; font-weight:700;"
        )
        names = QVBoxLayout()
        names.setSpacing(0)
        self.user_label = QLabel("")
        self.user_label.setObjectName("H3")
        self.user_role_label = muted("")
        names.addWidget(self.user_label)
        names.addWidget(self.user_role_label)
        row.addWidget(self.avatar_label)
        row.addLayout(names, 1)
        layout.addLayout(row)

        logout_button = QPushButton("退出登录")
        logout_button.setObjectName("Link")
        logout_button.setCursor(Qt.CursorShape.PointingHandCursor)
        logout_button.clicked.connect(self.logout)
        layout.addWidget(logout_button)
        return card

    def _build_right_side(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        top = QFrame()
        top.setObjectName("TopBar")
        top.setFixedHeight(TOPBAR_HEIGHT)
        row = QHBoxLayout(top)
        row.setContentsMargins(24, 0, 24, 0)
        row.setSpacing(12)

        self.title_label = QLabel("首页")
        self.title_label.setObjectName("H2")
        row.addWidget(self.title_label)
        row.addStretch(1)

        ledger_caption = muted("账本")
        self.ledger_combo = QComboBox()
        self.ledger_combo.setMinimumWidth(190)
        self.ledger_combo.setMaximumWidth(280)
        self.ledger_combo.setMinimumHeight(36)
        self.ledger_combo.currentIndexChanged.connect(self._on_ledger_changed)
        row.addWidget(ledger_caption)
        row.addWidget(self.ledger_combo)

        self.pending_label = QLabel("待办 0")
        self.pending_label.setFixedHeight(24)
        self.pending_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pending_label.setStyleSheet(self._badge_style(False))
        row.addWidget(self.pending_label, 0, Qt.AlignmentFlag.AlignVCenter)

        top_user = QLabel("")
        top_user.setObjectName("H3")
        self._top_user = top_user
        row.addWidget(top_user, 0, Qt.AlignmentFlag.AlignVCenter)

        layout.addWidget(top)
        self.content = QStackedWidget()
        self.content.setObjectName("Content")
        layout.addWidget(self.content, 1)
        return panel

    # ------------------------------------------------------------------ 导航与刷新

    def navigate(self, name: str, **kwargs: Any) -> None:
        """切换页面；页面首次访问时惰性创建。"""
        if name not in PAGE_SPECS or self.user is None or self.content is None:
            return
        if self.is_exited and name not in EXITED_ALLOWED:
            name = "home"
        page = self.pages.get(name)
        if page is None:
            page = self._create_page(name)
            self.pages[name] = page
            self.content.addWidget(page)
        self.current_page = name
        self.content.setCurrentWidget(page)
        if self.title_label is not None:
            self.title_label.setText(PAGE_LABELS.get(name, ""))
        self._sync_nav_selection(name)
        self.refresh_nav()
        self._refresh_page(page, **kwargs)

    def set_ledger(self, ledger_id: str) -> None:
        """切换账本并刷新所有已创建的页面。"""
        if not ledger_id or ledger_id == self.ledger_id:
            return
        known = {card.ledger.ledger_id for card in self.ledger_cards}
        if known and ledger_id not in known:
            return
        self.ledger_id = ledger_id
        self.refresh_nav()
        self._refresh_all_pages()

    def reload_ledgers(self) -> None:
        """重新拉取账本列表并同步下拉与角色，供页面新建或入伙后调用。"""
        self.refresh_nav()

    def refresh_current(self, **kwargs: Any) -> None:
        """刷新顶部栏与当前页面。"""
        self.refresh_nav()
        page = self.pages.get(self.current_page)
        if page is not None:
            self._refresh_page(page, **kwargs)

    def refresh_nav(self) -> None:
        """刷新账本下拉、角色、待办角标与入口可见性。"""
        if self.user is None or self.shell is None:
            return
        self.ledger_cards = self._fetch_ledgers()
        self._sync_combo()
        self._refresh_ledger_card()
        self._refresh_role()
        self._refresh_user_card()
        self._refresh_pending()
        self._apply_visibility()

    # ------------------------------------------------------------------ 内部实现

    def _fetch_ledgers(self) -> list[LedgerCard]:
        if self.user is None:
            return []
        try:
            return self.context.ledger.list_for_user(self.user.user_id)
        except BusinessError:
            return []

    def _sync_combo(self) -> None:
        combo = self.ledger_combo
        if combo is None:
            return
        cards = list(self.ledger_cards)
        if self.ledger_id and self.user is not None:
            known = {card.ledger.ledger_id for card in cards}
            if self.ledger_id not in known:
                try:
                    fallback = self.context.ledger.get(
                        self.user.user_id, self.ledger_id
                    )
                except BusinessError:
                    fallback = None
                if fallback is not None:
                    cards.append(fallback)
        self.ledger_cards = cards
        combo.blockSignals(True)
        try:
            combo.clear()
            if not cards:
                combo.addItem("暂无账本", "")
                combo.setEnabled(False)
                self.ledger_id = ""
                return
            combo.setEnabled(True)
            for card in cards:
                combo.addItem(card.ledger.name, card.ledger.ledger_id)
            ids = [card.ledger.ledger_id for card in cards]
            if self.ledger_id not in ids:
                self.ledger_id = ids[0]
            combo.setCurrentIndex(ids.index(self.ledger_id))
        finally:
            combo.blockSignals(False)

    def _refresh_ledger_card(self) -> None:
        self.ledger_card = None
        if not self.ledger_id or self.user is None:
            return
        try:
            self.ledger_card = self.context.ledger.get(self.user.user_id, self.ledger_id)
        except BusinessError:
            self.ledger_card = None

    def _refresh_role(self) -> None:
        self.role = self.ledger_card.role if self.ledger_card else None
        self.member_status = None
        if not self.ledger_id or self.user is None:
            return
        try:
            cards = self.context.ledger.members(self.user.user_id, self.ledger_id)
        except BusinessError:
            return
        for card in cards:
            if card.is_self:
                self.member_status = card.member.status
                self.role = card.member.role
                break

    def _refresh_user_card(self) -> None:
        nickname = self.user.nickname if self.user else ""
        if self.user_label is not None:
            self.user_label.setText(nickname)
        if self.user_role_label is not None:
            self.user_role_label.setText(role_text(self.role))
        if self.avatar_label is not None:
            self.avatar_label.setText(nickname[:1] or "·")
        if getattr(self, "_top_user", None) is not None:
            self._top_user.setText(nickname)

    def _refresh_pending(self) -> None:
        if self.pending_label is None:
            return
        pending = self.ledger_card.pending_count if self.ledger_card else 0
        self.pending_label.setText(f"待办 {pending}")
        self.pending_label.setStyleSheet(self._badge_style(pending > 0))

    def _apply_visibility(self) -> None:
        exited = self.is_exited
        for name, button in self.nav_buttons.items():
            button.setVisible(not exited or name in EXITED_NAV)
        if exited and self.current_page not in EXITED_ALLOWED:
            self.navigate("home")

    def _sync_nav_selection(self, name: str) -> None:
        for key, button in self.nav_buttons.items():
            button.setChecked(key == name)

    def _create_page(self, name: str) -> Page:
        module_name, class_name = PAGE_SPECS[name]
        try:
            module = importlib.import_module(module_name)
            page_class = getattr(module, class_name)
        except (ImportError, AttributeError):
            page_class = _placeholder_class()
        return page_class(self.context, self)

    def _refresh_page(self, page: Page, **kwargs: Any) -> None:
        try:
            page.refresh(**kwargs)
        except BusinessError as exc:
            show_error(self, exc.message)

    def _refresh_all_pages(self) -> None:
        """切换账本后刷新所有已创建的页面，隐藏页面的错误不打断切换。"""
        for page in list(self.pages.values()):
            try:
                page.refresh()
            except BusinessError:
                continue

    def _on_ledger_changed(self, index: int) -> None:
        if self.ledger_combo is None or index < 0:
            return
        ledger_id = self.ledger_combo.itemData(index)
        if ledger_id:
            self.set_ledger(str(ledger_id))

    @staticmethod
    def _badge_style(active: bool) -> str:
        foreground = PALETTE.warning if active else PALETTE.text_muted
        background = PALETTE.warning_soft if active else PALETTE.neutral_soft
        return (
            f"color:{foreground}; background:{background}; border-radius:12px;"
            "padding:0px 10px; font-size:12px; font-weight:600;"
        )


def run_app(context: AppContext) -> int:
    """启动桌面应用，返回 Qt 事件循环退出码。"""
    app = ensure_app()
    app.setStyleSheet(APP_QSS)
    window = MainWindow(context)
    window.show()
    return app.exec()


__all__ = [
    "EXITED_ALLOWED",
    "EXITED_NAV",
    "MainWindow",
    "NAV_ITEMS",
    "PAGE_LABELS",
    "PAGE_SPECS",
    "ROLE_TEXT",
    "member_status_text",
    "role_text",
    "run_app",
    "time_text",
]
