"""预算页：预算卡列表、新建预算、改额与停用，以及阈值提醒。"""

from __future__ import annotations

from datetime import date
from typing import Any

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ledger.core.clock import today as clock_today
from ledger.core.enums import BudgetScope, Direction, PeriodType, Role
from ledger.core.errors import BusinessError
from ledger.core.money import parse_money
from ledger.domain.budget import Budget
from ledger.domain.transaction import Category
from ledger.services.views import BudgetCard
from ledger.ui.pages.base import Page
from ledger.ui.theme import PALETTE, money_text
from ledger.ui.widgets import (
    BaseDialog,
    Card,
    DangerButton,
    EmptyState,
    Field,
    GhostButton,
    PrimaryButton,
    confirm,
    muted,
    show_error,
    show_toast,
)

_SCOPE_TEXT = {
    BudgetScope.PERSONAL: "个人预算",
    BudgetScope.SHARED: "共享预算",
    BudgetScope.CATEGORY: "分类预算",
    BudgetScope.ACTIVITY: "活动预算",
}
_PERIOD_TEXT = {
    PeriodType.MONTH: "自然月",
    PeriodType.DATE_RANGE: "日期区间",
}
_CREATE_SCOPES = (
    BudgetScope.PERSONAL,
    BudgetScope.SHARED,
    BudgetScope.CATEGORY,
    BudgetScope.ACTIVITY,
)


def _clear_layout(layout) -> None:
    """移除布局内的全部控件与子布局。"""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
            continue
        child = item.layout()
        if child is not None:
            _clear_layout(child)


def _badge(text: str, fg: str, bg: str) -> QLabel:
    """小号状态徽标。"""
    label = QLabel(text)
    label.setStyleSheet(
        f"color:{fg}; background:{bg}; border-radius:8px;"
        "padding:2px 8px; font-size:12px; font-weight:600;"
    )
    return label


def _as_qdate(value: date) -> QDate:
    return QDate(value.year, value.month, value.day)


class BudgetPage(Page):
    """预算设置与提醒（REQ-016、REQ-022）。"""

    title = "预算"
    subtitle = "给共享账与自己的花费设一个上限"

    def __init__(self, context, window) -> None:
        super().__init__(context, window)
        self._categories: list[Category] = []
        self._loaded_ledger_id: str | None = None
        self._cards: list[BudgetCard] = []
        self._toast_anchor = QWidget(self)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)
        self.create_button = PrimaryButton("新建预算")
        self.create_button.clicked.connect(self._open_create)
        self.error_label = QLabel("")
        self.error_label.setStyleSheet(f"color:{PALETTE.danger}; font-size:13px;")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        toolbar.addWidget(self.create_button)
        toolbar.addWidget(self.error_label, 1)
        toolbar.addStretch(1)
        self.outer.addLayout(toolbar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(
            f"QScrollArea{{background:{PALETTE.background}; border:none;}}"
            f"QScrollArea > QWidget > QWidget{{background:{PALETTE.background};}}"
        )
        body = QWidget()
        self.cards_layout = QVBoxLayout(body)
        self.cards_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_layout.setSpacing(16)
        scroll.setWidget(body)
        self.outer.addWidget(scroll, 1)

    # ------------------------------------------------------------------ 数据
    def refresh(self, **kwargs: Any) -> None:
        """评估提醒后重新读取预算卡。"""
        self._load_categories()
        self._evaluate()
        try:
            self._cards = self.context.budget.list(self.user_id, self.ledger_id)
        except BusinessError as exc:
            self._cards = []
            self._set_error(exc.message)
        else:
            self._clear_error()
        self._render()

    def _load_categories(self) -> None:
        """类别预算只在同账本内选择，账本变化时重新加载。"""
        if self._loaded_ledger_id == self.ledger_id:
            return
        self._loaded_ledger_id = self.ledger_id
        categories: list[Category] = []
        seen: set[str] = set()
        for direction in (Direction.EXPENSE, Direction.INCOME):
            try:
                items = self.context.entry.suggest_categories(
                    self.user_id, self.ledger_id, direction
                )
            except BusinessError as exc:
                self._set_error(exc.message)
                continue
            for category in items:
                if category.category_id in seen:
                    continue
                seen.add(category.category_id)
                categories.append(category)
        self._categories = categories

    def _evaluate(self) -> None:
        """进入页面时评估阈值，并提示本次新触发的提醒。"""
        try:
            triggered = self.context.budget.evaluate(
                self.user_id, self.ledger_id, clock_today()
            )
        except BusinessError as exc:
            self._set_error(exc.message)
            return
        if not triggered:
            return
        names = "、".join(
            f"{alert.threshold}%" for alert in triggered
        )
        self._toast(f"本次新触发预算提醒：{names}", kind="info")

    def _render(self) -> None:
        """重建预算卡列表或空态。"""
        _clear_layout(self.cards_layout)
        if not self._cards:
            self.cards_layout.addWidget(
                EmptyState(
                    "还没有预算，设一个上限",
                    "新建预算",
                    self._open_create,
                )
            )
            self.cards_layout.addStretch(1)
            return
        for card in self._cards:
            self.cards_layout.addWidget(self._build_card(card))
        self.cards_layout.addStretch(1)

    def _build_card(self, card: BudgetCard) -> Card:
        """单张预算卡：范围、额度、已用、进度、徽标与操作。"""
        budget = card.budget
        frame = Card()
        title_row = QHBoxLayout()
        title = QLabel(self._budget_title(budget))
        title.setObjectName("H3")
        title_row.addWidget(title)
        title_row.addWidget(
            _badge("启用中", PALETTE.success, PALETTE.success_soft)
            if budget.enabled
            else _badge("已停用", PALETTE.text_muted, PALETTE.neutral_soft)
        )
        title_row.addStretch(1)

        manageable = self._can_manage(budget)
        edit_button = GhostButton("改额")
        disable_button = DangerButton("停用")
        edit_button.clicked.connect(
            lambda _=False, item=budget: self._edit_amount(item)
        )
        disable_button.clicked.connect(
            lambda _=False, item=budget: self._disable(item)
        )
        if not budget.enabled:
            edit_button.setEnabled(False)
            disable_button.setEnabled(False)
            edit_button.setToolTip("预算已停用，不能修改额度")
        elif not manageable:
            edit_button.setEnabled(False)
            disable_button.setEnabled(False)
            tip = "共享与活动预算仅账主或管理员可操作"
            edit_button.setToolTip(tip)
            disable_button.setToolTip(tip)
        title_row.addWidget(edit_button)
        title_row.addWidget(disable_button)
        frame.body.addLayout(title_row)

        scope_text = _SCOPE_TEXT.get(budget.scope, str(budget.scope))
        period_text = _PERIOD_TEXT.get(budget.period_type, str(budget.period_type))
        meta = f"{scope_text} · {period_text} · {budget.start_date} 至 {budget.end_date}"
        if budget.category_id:
            meta = f"{meta} · {self._category_name(budget.category_id)}"
        if card.period is not None:
            meta = (
                f"{meta} · 当前周期 {card.period.start_date} 至 {card.period.end_date}"
            )
        frame.body.addWidget(muted(meta))

        amount_row = QHBoxLayout()
        amount_row.setSpacing(24)
        amount_layout, _amount_label = self._metric(
            "额度", money_text(budget.amount_cents)
        )
        amount_row.addLayout(amount_layout)
        used_layout, _used_label = self._metric("已用", money_text(card.used_cents))
        amount_row.addLayout(used_layout)
        remaining = budget.amount_cents - card.used_cents
        remaining_value = (
            f"超支 {money_text(-remaining)}"
            if remaining < 0
            else money_text(remaining)
        )
        remaining_layout, remaining_label = self._metric("剩余", remaining_value)
        if remaining < 0:
            remaining_label.setStyleSheet(f"color:{PALETTE.danger};")
        amount_row.addLayout(remaining_layout)
        amount_row.addStretch(1)
        frame.body.addLayout(amount_row)

        progress_row = QHBoxLayout()
        progress_row.setSpacing(12)
        progress = QProgressBar()
        progress.setRange(0, 100)
        progress.setValue(max(0, min(card.percent, 100)))
        progress.setTextVisible(False)
        progress.setFixedHeight(10)
        color = PALETTE.primary
        if card.percent >= 100:
            color = PALETTE.danger
        elif card.percent >= 80:
            color = PALETTE.warning
        progress.setStyleSheet(
            f"QProgressBar{{background:{PALETTE.neutral_soft}; border:none;"
            "border-radius:5px;}"
            f"QProgressBar::chunk{{background:{color}; border-radius:5px;}}"
        )
        progress_row.addWidget(progress, 1)
        percent_label = QLabel(f"已用 {card.percent}%")
        percent_label.setObjectName("Secondary")
        progress_row.addWidget(percent_label)
        frame.body.addLayout(progress_row)

        badge_row = QHBoxLayout()
        badge_row.setSpacing(8)
        for threshold in sorted({alert.threshold for alert in card.alerts}):
            if threshold >= 100:
                badge_row.addWidget(
                    _badge("已达 100%", PALETTE.danger, PALETTE.danger_soft)
                )
            else:
                badge_row.addWidget(
                    _badge("已达 80%", PALETTE.warning, PALETTE.warning_soft)
                )
        if not manageable and budget.scope in (
            BudgetScope.SHARED,
            BudgetScope.ACTIVITY,
        ):
            badge_row.addWidget(muted("仅账主或管理员可改共享与活动预算"))
        badge_row.addStretch(1)
        frame.body.addLayout(badge_row)
        return frame

    def _metric(self, title: str, value: str) -> tuple[QVBoxLayout, QLabel]:
        """卡内小指标：标题加数值。"""
        layout = QVBoxLayout()
        layout.setSpacing(2)
        name = QLabel(title)
        name.setObjectName("Muted")
        number = QLabel(value)
        number.setObjectName("MoneySmall")
        layout.addWidget(name)
        layout.addWidget(number)
        return layout, number

    def _budget_title(self, budget: Budget) -> str:
        """预算标题，分类预算带类别名。"""
        if budget.scope is BudgetScope.CATEGORY and budget.category_id:
            return f"分类预算 · {self._category_name(budget.category_id)}"
        if budget.scope is BudgetScope.ACTIVITY:
            return "活动预算"
        if budget.scope is BudgetScope.SHARED:
            return "共享预算"
        return "个人预算"

    def _category_name(self, category_id: str) -> str:
        for category in self._categories:
            if category.category_id == category_id:
                return category.name
        return category_id

    # ------------------------------------------------------------------ 权限
    def _role(self) -> Role | None:
        try:
            return Role(str(self.window.role))
        except ValueError:
            return None

    def _is_manager(self) -> bool:
        return self._role() in (Role.OWNER, Role.ADMIN)

    def _can_manage(self, budget: Budget) -> bool:
        """共享与活动预算只允许账主或管理员操作。"""
        if budget.scope in (BudgetScope.SHARED, BudgetScope.ACTIVITY):
            return self._is_manager()
        return True

    # ------------------------------------------------------------------ 操作
    def _open_create(self) -> None:
        """打开新建预算弹窗。"""
        scopes = (
            _CREATE_SCOPES
            if self._is_manager()
            else (BudgetScope.PERSONAL, BudgetScope.CATEGORY)
        )
        dialog = _CreateBudgetDialog(self, self._categories, scopes)
        if dialog.exec() != _CreateBudgetDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        try:
            self.context.budget.create(
                self.user_id,
                self.ledger_id,
                values["scope"],
                values["amount_cents"],
                values["period_type"],
                values["start_date"],
                values["end_date"],
                values["category_id"],
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._toast("预算已创建")
        self.refresh()

    def _edit_amount(self, budget: Budget) -> None:
        """修改预算额度。"""
        dialog = _AmountDialog(
            "修改预算额度",
            f"当前额度 {money_text(budget.amount_cents)}",
            self,
        )
        if dialog.exec() != _AmountDialog.DialogCode.Accepted:
            return
        try:
            self.context.budget.update_amount(
                self.user_id, budget.budget_id, dialog.cents(), budget.version
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._toast("额度已更新")
        self.refresh()

    def _disable(self, budget: Budget) -> None:
        """停用预算，停用前二次确认。"""
        if not confirm(self, "停用预算", "停用后不再提醒，已有周期与提醒记录会保留。"):
            return
        try:
            self.context.budget.disable(
                self.user_id, budget.budget_id, budget.version
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._toast("预算已停用")
        self.refresh()

    def _set_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))

    def _toast(self, message: str, kind: str = "success") -> None:
        """底部提示；页面自身的 window 属性指向主窗口对象，改用锚点控件取窗口。"""
        show_toast(self._toast_anchor, message, kind)

    def _clear_error(self) -> None:
        if self.error_label.isVisible() or self.error_label.text():
            self.error_label.clear()
            self.error_label.hide()


class _AmountDialog(BaseDialog):
    """金额输入弹窗，校验失败时在弹窗内用红字提示。"""

    def __init__(self, title: str, hint: str, parent: QWidget | None = None) -> None:
        super().__init__(title, parent, width=400)
        self._cents = 0
        self.input = QLineEdit()
        self.input.setPlaceholderText("0.00")
        self.input.setMinimumHeight(38)
        self.content.addWidget(QLabel(hint))
        self.content.addWidget(self.input)
        self.error = QLabel("")
        self.error.setStyleSheet(f"color:{PALETTE.danger}; font-size:13px;")
        self.error.setWordWrap(True)
        self.error.hide()
        self.content.addWidget(self.error)
        cancel = self.add_button("取消")
        ok = self.add_button("确定", primary=True)
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self._submit)

    def _submit(self) -> None:
        try:
            self._cents = parse_money(self.input.text(), "金额").cents
        except BusinessError as exc:
            self.error.setText(exc.message)
            self.error.show()
            return
        self.accept()

    def cents(self) -> int:
        return self._cents


class _CreateBudgetDialog(BaseDialog):
    """新建预算弹窗：范围、额度、周期、起止日期与类别。"""

    def __init__(
        self,
        parent: QWidget | None,
        categories: list[Category],
        scopes: tuple[BudgetScope, ...],
    ) -> None:
        super().__init__("新建预算", parent, width=480)
        self._categories = categories
        self._values: dict[str, Any] = {}

        self.scope_combo = QComboBox()
        for scope in scopes:
            self.scope_combo.addItem(_SCOPE_TEXT[scope], scope.value)
        self.amount_edit = QLineEdit()
        self.amount_edit.setPlaceholderText("0.00")
        self.period_combo = QComboBox()
        self.period_combo.addItem("自然月", PeriodType.MONTH.value)
        self.period_combo.addItem("日期区间", PeriodType.DATE_RANGE.value)

        today = date.today()
        self.start_edit = QDateEdit(_as_qdate(today))
        self.start_edit.setCalendarPopup(True)
        self.start_edit.setDisplayFormat("yyyy-MM-dd")
        self.end_edit = QDateEdit(_as_qdate(date(today.year, 12, 31)))
        self.end_edit.setCalendarPopup(True)
        self.end_edit.setDisplayFormat("yyyy-MM-dd")

        self.category_combo = QComboBox()
        self.category_combo.addItem("不指定类别", None)
        for category in categories:
            self.category_combo.addItem(category.name, category.category_id)

        self.content.addWidget(Field("范围", self.scope_combo))
        self.content.addWidget(Field("额度", self.amount_edit))
        self.content.addWidget(Field("周期", self.period_combo))
        self.content.addWidget(Field("开始日期", self.start_edit))
        self.content.addWidget(Field("结束日期", self.end_edit))
        self.content.addWidget(Field("类别（仅分类预算）", self.category_combo))

        self.error = QLabel("")
        self.error.setStyleSheet(f"color:{PALETTE.danger}; font-size:13px;")
        self.error.setWordWrap(True)
        self.error.hide()
        self.content.addWidget(self.error)

        cancel = self.add_button("取消")
        ok = self.add_button("创建", primary=True)
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self._submit)
        self.scope_combo.currentIndexChanged.connect(self._sync_scope)
        self._sync_scope()

    def _sync_scope(self) -> None:
        """活动预算固定为日期区间，类别只在分类预算时可选。"""
        scope = self.scope_combo.currentData()
        self.category_combo.setEnabled(scope == BudgetScope.CATEGORY.value)
        if scope == BudgetScope.ACTIVITY.value:
            index = self.period_combo.findData(PeriodType.DATE_RANGE.value)
            if index >= 0:
                self.period_combo.setCurrentIndex(index)
            self.period_combo.setEnabled(False)
        else:
            self.period_combo.setEnabled(True)

    def _submit(self) -> None:
        try:
            amount_cents = parse_money(self.amount_edit.text(), "额度").cents
        except BusinessError as exc:
            self._fail(exc.message)
            return
        start = self.start_edit.date().toPython()
        end = self.end_edit.date().toPython()
        if start > end:
            self._fail("开始日期不能晚于结束日期")
            return
        scope = BudgetScope(str(self.scope_combo.currentData()))
        category_id = self.category_combo.currentData()
        if scope is BudgetScope.CATEGORY and not category_id:
            self._fail("分类预算必须选择类别")
            return
        self._values = {
            "scope": scope,
            "amount_cents": amount_cents,
            "period_type": PeriodType(str(self.period_combo.currentData())),
            "start_date": start,
            "end_date": end,
            "category_id": category_id if scope is BudgetScope.CATEGORY else None,
        }
        self.accept()

    def _fail(self, message: str) -> None:
        self.error.setText(message)
        self.error.show()

    def values(self) -> dict[str, Any]:
        return dict(self._values)
