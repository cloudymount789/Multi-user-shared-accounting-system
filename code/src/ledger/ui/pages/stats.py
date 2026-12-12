"""查询统计页：月份筛选、个人汇总、分类与成员统计、明细与 CSV 导出。"""

from __future__ import annotations

import calendar
from datetime import date
from pathlib import Path
from typing import Any

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ledger.core.enums import Direction
from ledger.core.errors import BusinessError
from ledger.core.money import parse_money
from ledger.domain.readmodel import QueryCondition
from ledger.services.views import MemberStatisticsRow, MemberCard, TransactionRow
from ledger.ui.pages.base import Page
from ledger.ui.theme import PALETTE, money_text, status_meta
from ledger.ui.widgets import (
    Card,
    DataTable,
    Field,
    GhostButton,
    PrimaryButton,
    SectionTitle,
    StatCard,
    muted,
    show_toast,
)

_DIRECTION_TEXT = {Direction.EXPENSE: "支出", Direction.INCOME: "收入"}
_SUMMARY_SPECS = (
    ("gross", "本人消费", "本月本人分摊的支出"),
    ("refund", "退款", "本月已生效退款"),
    ("net", "净消费", "消费减退款"),
    ("paid", "垫付", "本月本人付款金额"),
    ("due", "待收待付", "应收减退应付"),
    ("income", "收入", "本月普通收入"),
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


class StatsPage(Page):
    """查询统计（REQ-013、REQ-014、REQ-015、REQ-023）。"""

    title = "查询统计"
    subtitle = "按月查看本人消费、分类占比与往来明细"

    def __init__(self, context, window) -> None:
        super().__init__(context, window)
        self._member_cards: list[MemberCard] = []
        self._self_member_id: str | None = None
        self._category_actions: dict[str, QAction] = {}
        self._loaded_ledger_id: str | None = None
        self._member_rows: list[MemberStatisticsRow] = []
        self._toast_anchor = QWidget(self)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(
            f"QScrollArea{{background:{PALETTE.background}; border:none;}}"
            f"QScrollArea > QWidget > QWidget{{background:{PALETTE.background};}}"
        )
        body = QWidget()
        self.body_layout = QVBoxLayout(body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(16)
        scroll.setWidget(body)
        self.outer.addWidget(scroll, 1)

        self._build_filters()
        self._build_summary()
        self._build_category_card()
        self._build_member_card()
        self._build_detail_card()

    # ------------------------------------------------------------------ 构建
    def _build_filters(self) -> None:
        """筛选卡：月份、类别多选、成员、方向、金额区间、关键字与操作。"""
        card = Card()
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(12)

        self.month_edit = QDateEdit(QDate.currentDate())
        self.month_edit.setDisplayFormat("yyyy 年 M 月")
        self.month_edit.setCalendarPopup(True)
        self.month_edit.setMinimumHeight(38)

        self.category_button = QPushButton("全部类别")
        self.category_button.setMinimumHeight(38)
        self.category_menu = QMenu(self.category_button)
        self.category_button.setMenu(self.category_menu)

        self.member_combo = QComboBox()
        self.member_combo.setMinimumHeight(38)
        self.member_combo.addItem("全部成员", None)

        self.direction_combo = QComboBox()
        self.direction_combo.setMinimumHeight(38)
        self.direction_combo.addItem("全部方向", None)
        for direction in (Direction.EXPENSE, Direction.INCOME):
            self.direction_combo.addItem(_DIRECTION_TEXT[direction], direction.value)

        self.amount_min_edit = QLineEdit()
        self.amount_min_edit.setPlaceholderText("最低金额")
        self.amount_min_edit.setMinimumHeight(38)
        self.amount_max_edit = QLineEdit()
        self.amount_max_edit.setPlaceholderText("最高金额")
        self.amount_max_edit.setMinimumHeight(38)
        self.keyword_edit = QLineEdit()
        self.keyword_edit.setPlaceholderText("备注关键字")
        self.keyword_edit.setMinimumHeight(38)
        self.keyword_edit.returnPressed.connect(self.refresh)

        self.query_button = PrimaryButton("查询")
        self.query_button.clicked.connect(self.refresh)
        self.reset_button = GhostButton("重置")
        self.reset_button.clicked.connect(self._reset_filters)
        self.export_button = GhostButton("导出 CSV")
        self.export_button.clicked.connect(self._export)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.query_button)
        buttons.addWidget(self.reset_button)
        buttons.addWidget(self.export_button)

        grid.addWidget(Field("月份", self.month_edit), 0, 0)
        grid.addWidget(Field("类别", self.category_button), 0, 1)
        grid.addWidget(Field("成员", self.member_combo), 0, 2)
        grid.addWidget(Field("方向", self.direction_combo), 0, 3)
        grid.addWidget(Field("金额下限", self.amount_min_edit), 1, 0)
        grid.addWidget(Field("金额上限", self.amount_max_edit), 1, 1)
        grid.addWidget(Field("关键字", self.keyword_edit), 1, 2)
        action_box = QWidget()
        action_layout = QHBoxLayout(action_box)
        action_layout.setContentsMargins(0, 22, 0, 0)
        action_layout.setSpacing(8)
        action_layout.addLayout(buttons)
        action_layout.addStretch(1)
        grid.addWidget(action_box, 1, 3)

        for column in range(4):
            grid.setColumnStretch(column, 1)
        card.body.addLayout(grid)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet(f"color:{PALETTE.danger}; font-size:13px;")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        card.body.addWidget(self.error_label)

        self.summary_hint = muted("汇总卡与分类统计按所选月份计算，明细按全部筛选条件过滤")
        card.body.addWidget(self.summary_hint)
        self.body_layout.addWidget(card)

    def _build_summary(self) -> None:
        """六张汇总卡。"""
        grid = QGridLayout()
        grid.setSpacing(16)
        self.summary_cards: dict[str, StatCard] = {}
        for column, (key, title, hint) in enumerate(_SUMMARY_SPECS):
            card = StatCard(title, money_text(0), hint)
            self.summary_cards[key] = card
            grid.addWidget(card, 0, column)
            grid.setColumnStretch(column, 1)
        self.body_layout.addLayout(grid)

    def _build_category_card(self) -> None:
        """分类统计：横向进度条与净额。"""
        self.category_card = Card()
        header = QHBoxLayout()
        header.addWidget(SectionTitle("分类统计"))
        header.addStretch(1)
        header.addWidget(muted("净消费，退款已冲减"))
        self.category_card.body.addLayout(header)
        self.category_rows = QVBoxLayout()
        self.category_rows.setSpacing(8)
        self.category_card.body.addLayout(self.category_rows)
        self.body_layout.addWidget(self.category_card)

    def _build_member_card(self) -> None:
        """成员统计表。"""
        card = Card()
        card.body.addWidget(SectionTitle("成员统计"))
        self.member_table = DataTable(
            ["成员", "垫付", "分摊", "退款", "应收", "应付", "已确认还款"]
        )
        self.member_table.setMinimumHeight(220)
        card.body.addWidget(self.member_table)
        self.body_layout.addWidget(card)

    def _build_detail_card(self) -> None:
        """明细表与导出结果提示。"""
        card = Card()
        header = QHBoxLayout()
        header.addWidget(SectionTitle("明细"))
        header.addStretch(1)
        self.result_hint = muted("")
        header.addWidget(self.result_hint)
        card.body.addLayout(header)
        self.detail_table = DataTable(
            ["时间", "类别", "说明", "付款人", "金额", "方向", "状态"]
        )
        self.detail_table.setMinimumHeight(320)
        card.body.addWidget(self.detail_table)
        self.export_hint = muted("")
        self.export_hint.setWordWrap(True)
        card.body.addWidget(self.export_hint)
        self.body_layout.addWidget(card)

    # ------------------------------------------------------------------ 数据
    def refresh(self, **kwargs: Any) -> None:
        """按当前筛选条件取数并刷新各区块。"""
        self._ensure_choices()
        selected = self.month_edit.date()
        year, month = selected.year(), selected.month()
        start = date(year, month, 1)
        end = date(year, month, calendar.monthrange(year, month)[1])

        self._refresh_member_statistics(start, end)
        self._refresh_summary(year, month)
        self._refresh_categories(start, end)
        self._refresh_details(start, end)

    def _ensure_choices(self) -> None:
        """账本变化时重新加载成员与类别。"""
        if self._loaded_ledger_id == self.ledger_id:
            return
        self._loaded_ledger_id = self.ledger_id
        self._member_cards = []
        try:
            self._member_cards = self.context.ledger.members(
                self.user_id, self.ledger_id
            )
        except BusinessError as exc:
            self._set_error(exc.message)
        self._self_member_id = next(
            (card.member.member_id for card in self._member_cards if card.is_self),
            None,
        )
        self.member_combo.blockSignals(True)
        self.member_combo.clear()
        self.member_combo.addItem("全部成员", None)
        for card in self._member_cards:
            self.member_combo.addItem(card.nickname, card.member.member_id)
        self.member_combo.blockSignals(False)

        categories: list[tuple[str, str]] = []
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
                categories.append((category.category_id, category.name))
        self._rebuild_category_menu(categories)

    def _rebuild_category_menu(self, categories: list[tuple[str, str]]) -> None:
        """重建类别多选菜单，保留已有勾选状态。"""
        checked = {
            category_id
            for category_id, action in self._category_actions.items()
            if action.isChecked()
        }
        self.category_menu.clear()
        self._category_actions = {}
        for category_id, name in categories:
            action = self.category_menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(category_id in checked)
            action.toggled.connect(self._update_category_text)
            self._category_actions[category_id] = action
        if not categories:
            empty = self.category_menu.addAction("暂无类别")
            empty.setEnabled(False)
        self._update_category_text()

    def _update_category_text(self) -> None:
        """更新类别按钮文案。"""
        chosen = [
            action.text()
            for action in self._category_actions.values()
            if action.isChecked()
        ]
        if not chosen:
            self.category_button.setText("全部类别")
        elif len(chosen) == 1:
            self.category_button.setText(chosen[0])
        else:
            self.category_button.setText(f"已选 {len(chosen)} 个类别")

    def _refresh_summary(self, year: int, month: int) -> None:
        try:
            summary = self.context.query.personal_summary(
                self.user_id, self.ledger_id, year, month
            )
        except BusinessError as exc:
            self._set_error(exc.message)
            return
        self._clear_error()
        self.summary_cards["gross"].update_value(
            money_text(summary.gross_consumption_cents), "本月本人分摊的支出"
        )
        self.summary_cards["refund"].update_value(
            money_text(summary.refund_amount_cents), "本月已生效退款"
        )
        self.summary_cards["net"].update_value(
            money_text(summary.net_consumption_cents), "消费减退款"
        )
        net_label = self.summary_cards["net"].value_label
        net_label.setStyleSheet(
            f"color:{PALETTE.danger};" if summary.net_consumption_cents < 0 else ""
        )
        self.summary_cards["income"].update_value(
            money_text(summary.income_cents), "本月普通收入"
        )

        self_row = next(
            (
                row
                for row in self._member_rows
                if row.statistics.member_id == self._self_member_id
            ),
            None,
        )
        paid = self_row.statistics.paid_cents if self_row else 0
        receivable = self_row.statistics.receivable_cents if self_row else 0
        payable = self_row.statistics.payable_cents if self_row else 0
        self.summary_cards["paid"].update_value(
            money_text(paid), "本月本人付款金额"
        )
        due = receivable - payable
        self.summary_cards["due"].update_value(
            money_text(due, sign=True),
            f"应收 {money_text(receivable)} · 应付 {money_text(payable)}",
        )
        due_label = self.summary_cards["due"].value_label
        if due > 0:
            due_label.setStyleSheet(f"color:{PALETTE.success};")
        elif due < 0:
            due_label.setStyleSheet(f"color:{PALETTE.danger};")
        else:
            due_label.setStyleSheet("")

    def _refresh_categories(self, start: date, end: date) -> None:
        try:
            by_category = self.context.query.category_summary(
                self.user_id, self.ledger_id, start, end
            )
        except BusinessError as exc:
            self._set_error(exc.message)
            by_category = {}
        _clear_layout(self.category_rows)
        if not by_category:
            self.category_rows.addWidget(muted("所选月份还没有分类支出"))
            return
        ordered = sorted(by_category.items(), key=lambda item: item[1], reverse=True)
        largest = max((value for _, value in ordered if value > 0), default=0)
        for name, cents in ordered[:10]:
            self.category_rows.addLayout(
                self._category_row(name, cents, largest)
            )

    def _category_row(self, name: str, cents: int, largest: int) -> QHBoxLayout:
        """单行分类条：名称、进度条与净额。"""
        row = QHBoxLayout()
        row.setSpacing(12)
        name_label = QLabel(name)
        name_label.setObjectName("Secondary")
        name_label.setMinimumWidth(84)
        progress = QProgressBar()
        progress.setRange(0, 100)
        progress.setValue(max(0, min(100, cents * 100 // largest)) if largest else 0)
        progress.setTextVisible(False)
        progress.setFixedHeight(10)
        color = PALETTE.danger if cents < 0 else PALETTE.primary
        progress.setStyleSheet(
            f"QProgressBar{{background:{PALETTE.neutral_soft}; border:none;"
            "border-radius:5px;}"
            f"QProgressBar::chunk{{background:{color}; border-radius:5px;}}"
        )
        amount = QLabel(money_text(cents))
        amount.setObjectName("Secondary")
        amount.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        amount.setMinimumWidth(110)
        if cents < 0:
            amount.setStyleSheet(f"color:{PALETTE.danger};")
        row.addWidget(name_label)
        row.addWidget(progress, 1)
        row.addWidget(amount)
        return row

    def _refresh_member_statistics(self, start: date, end: date) -> None:
        try:
            rows = self.context.query.member_statistics(
                self.user_id, self.ledger_id, start, end
            )
        except BusinessError as exc:
            self._set_error(exc.message)
            self._member_rows = []
            self.member_table.setRowCount(0)
            return
        self._member_rows = rows
        self.member_table.set_rows(
            [
                [
                    row.name,
                    money_text(row.statistics.paid_cents),
                    money_text(row.statistics.share_cents),
                    money_text(row.statistics.refunded_cents),
                    money_text(row.statistics.receivable_cents),
                    money_text(row.statistics.payable_cents),
                    money_text(row.statistics.confirmed_repayment_cents),
                ]
                for row in rows
            ]
        )

    def _refresh_details(self, start: date, end: date) -> None:
        condition, message = self._build_condition(start, end)
        if condition is None:
            self._set_error(message)
            self.detail_table.setRowCount(0)
            self.result_hint.setText("条件不合法，未查询")
            return
        try:
            rows = self.context.query.query(
                self.user_id, self.ledger_id, condition
            )
        except BusinessError as exc:
            self._set_error(exc.message)
            self.detail_table.setRowCount(0)
            self.result_hint.setText("查询失败")
            return
        self._clear_error()
        self.detail_table.set_rows(
            [self._detail_row(row) for row in rows]
        )
        self.result_hint.setText(f"共 {len(rows)} 条")

    def _detail_row(self, row: TransactionRow) -> list[str]:
        """把收支行转换成表格文本。"""
        transaction = row.transaction
        status_text = status_meta(str(transaction.status))[0]
        return [
            transaction.occurred_at.strftime("%Y-%m-%d %H:%M"),
            row.category_name,
            transaction.note or "—",
            row.payer_name,
            money_text(transaction.amount_cents),
            _DIRECTION_TEXT.get(transaction.direction, str(transaction.direction)),
            status_text,
        ]

    def _build_condition(
        self, start: date, end: date
    ) -> tuple[QueryCondition | None, str]:
        """解析筛选条件，返回条件与错误文案（无错误时为空串）。"""
        try:
            amount_min = (
                parse_money(self.amount_min_edit.text(), "金额下限").cents
                if self.amount_min_edit.text().strip()
                else None
            )
            amount_max = (
                parse_money(self.amount_max_edit.text(), "金额上限").cents
                if self.amount_max_edit.text().strip()
                else None
            )
        except BusinessError as exc:
            return None, exc.message
        if (
            amount_min is not None
            and amount_max is not None
            and amount_min > amount_max
        ):
            return None, "金额下限不能大于上限"

        direction_value = self.direction_combo.currentData()
        direction = Direction(direction_value) if direction_value else None
        member_id = self.member_combo.currentData()
        category_ids = [
            category_id
            for category_id, action in self._category_actions.items()
            if action.isChecked()
        ]
        try:
            condition = QueryCondition(
                category_ids=category_ids,
                member_ids=[member_id] if member_id else [],
                date_from=start,
                date_to=end,
                amount_min_cents=amount_min,
                amount_max_cents=amount_max,
                direction=direction,
                keyword=self.keyword_edit.text(),
            )
        except BusinessError as exc:
            return None, exc.message
        return condition, ""

    # ------------------------------------------------------------------ 操作
    def _export(self) -> None:
        """导出当前条件下的明细到 exports 目录。"""
        selected = self.month_edit.date()
        year, month = selected.year(), selected.month()
        start = date(year, month, 1)
        end = date(year, month, calendar.monthrange(year, month)[1])
        condition, message = self._build_condition(start, end)
        if condition is None:
            self._set_error(message)
            return
        ledger = getattr(self.window, "ledger_card", None)
        ledger_name = ledger.ledger.name if ledger is not None else "账本"
        safe_name = "".join(
            char for char in ledger_name if char not in '\\/:*?"<>|'
        ) or "账本"
        target = Path("exports") / f"{safe_name}-{year}{month:02d}-明细.csv"
        try:
            result = self.context.export.export_csv(
                self.user_id, self.ledger_id, condition, str(target)
            )
        except BusinessError as exc:
            self._set_error(exc.message)
            return
        self._clear_error()
        self.export_hint.setText(f"已导出 {result.rows} 行到 {result.path}")
        self._toast(f"已导出 {result.rows} 行到 {result.path}")

    def _reset_filters(self) -> None:
        """恢复默认筛选条件并重新查询。"""
        self.month_edit.setDate(QDate.currentDate())
        self.amount_min_edit.clear()
        self.amount_max_edit.clear()
        self.keyword_edit.clear()
        self.member_combo.setCurrentIndex(0)
        self.direction_combo.setCurrentIndex(0)
        for action in self._category_actions.values():
            action.setChecked(False)
        self.export_hint.clear()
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
