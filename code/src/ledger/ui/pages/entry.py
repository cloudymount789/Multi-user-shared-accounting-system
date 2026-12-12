"""记一笔页面：收支录入、均分与自定义分摊、实时预览与保存。"""

from __future__ import annotations

from datetime import datetime, time
from typing import Any

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ledger.core.enums import Direction
from ledger.core.errors import BusinessError
from ledger.core.money import parse_money
from ledger.ui.pages.base import Page
from ledger.ui.theme import PALETTE, money_text
from ledger.ui.widgets import (
    Card,
    DataTable,
    GhostButton,
    PrimaryButton,
    SectionTitle,
    show_toast,
)


def _segment(text: str) -> QPushButton:
    """分段控件里的按钮，选中态用主色浅底。"""
    button = QPushButton(text)
    button.setCheckable(True)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setMinimumHeight(34)
    button.setStyleSheet(
        "QPushButton {background:transparent; border:none; border-radius:8px;"
        f" padding:6px 18px; color:{PALETTE.text_secondary};}}"
        "QPushButton:hover {background:%s;}" % PALETTE.surface_alt
        + "QPushButton:checked {background:%s; color:%s; font-weight:600;}"
        % (PALETTE.primary_soft, PALETTE.primary)
    )
    return button


def _clear_layout(layout: QVBoxLayout | QHBoxLayout | QGridLayout) -> None:
    """清空布局里的控件，供局部重建使用。"""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        child = item.layout()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif child is not None:
            _clear_layout(child)  # type: ignore[arg-type]


def _error_label() -> QLabel:
    label = QLabel("")
    label.setWordWrap(True)
    label.setStyleSheet(f"color:{PALETTE.danger}; font-size:12px;")
    label.setVisible(False)
    return label


class EntryPage(Page):
    """记账页：左表单、右分摊预览，保存后回到首页。"""

    title = "记一笔"
    subtitle = "共同花的钱，按份额记下来"

    def __init__(self, context, window) -> None:
        super().__init__(context, window)
        self.errors: dict[str, QLabel] = {}
        self.member_names: dict[str, str] = {}
        self.self_member_ids: set[str] = set()
        self.participant_ids: list[str] = []
        self.participant_checks: dict[str, QCheckBox] = {}
        self.custom_edits: dict[str, QLineEdit] = {}
        self.mode = "even"

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        columns = QHBoxLayout(host)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(16)
        columns.addWidget(self._build_form(), 3)
        columns.addWidget(self._build_preview(), 2)
        scroll.setWidget(host)
        self.outer.addWidget(scroll, 1)
        self.refresh()

    # ------------------------------------------------------------------ 构件
    def _field(self, title: str, widget: QWidget, key: str) -> QWidget:
        """标题、控件与字段级红字组成的一行。"""
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        label = QLabel(title)
        label.setObjectName("Secondary")
        layout.addWidget(label)
        layout.addWidget(widget)
        error = _error_label()
        self.errors[key] = error
        layout.addWidget(error)
        return box

    def _build_form(self) -> Card:
        card = Card()
        card.body.setSpacing(12)
        card.body.addWidget(SectionTitle("收支信息"))

        self.direction_group = QButtonGroup(self)
        self.direction_group.setExclusive(True)
        direction_row = QHBoxLayout()
        direction_row.setSpacing(4)
        self.expense_button = _segment("支出")
        self.income_button = _segment("收入")
        self.expense_button.setChecked(True)
        self.direction_group.addButton(self.expense_button)
        self.direction_group.addButton(self.income_button)
        direction_row.addWidget(self.expense_button)
        direction_row.addWidget(self.income_button)
        direction_row.addStretch(1)
        card.body.addLayout(direction_row)

        amount_row = QWidget()
        amount_layout = QHBoxLayout(amount_row)
        amount_layout.setContentsMargins(0, 0, 0, 0)
        amount_layout.setSpacing(8)
        currency = QLabel("¥")
        currency.setStyleSheet(f"color:{PALETTE.text_secondary}; font-size:20px;")
        self.amount_input = QLineEdit()
        self.amount_input.setPlaceholderText("0.00")
        self.amount_input.setMinimumHeight(44)
        amount_font = QFont(self.amount_input.font())
        amount_font.setPointSize(17)
        amount_font.setBold(True)
        self.amount_input.setFont(amount_font)
        amount_layout.addWidget(currency)
        amount_layout.addWidget(self.amount_input, 1)
        card.body.addWidget(self._field("金额（元）", amount_row, "amount"))

        self.category_combo = QComboBox()
        self.category_combo.setMinimumHeight(38)
        card.body.addWidget(self._field("类别", self.category_combo, "category"))

        self.payer_combo = QComboBox()
        self.payer_combo.setMinimumHeight(38)
        card.body.addWidget(self._field("付款人", self.payer_combo, "payer"))

        participants = QWidget()
        participants_layout = QVBoxLayout(participants)
        participants_layout.setContentsMargins(0, 0, 0, 0)
        participants_layout.setSpacing(6)
        self.participants_host = QWidget()
        self.participants_layout = QGridLayout(self.participants_host)
        self.participants_layout.setContentsMargins(0, 0, 0, 0)
        self.participants_layout.setHorizontalSpacing(14)
        self.participants_layout.setVerticalSpacing(6)
        for column in range(3):
            self.participants_layout.setColumnStretch(column, 1)
        participants_layout.addWidget(self.participants_host)
        card.body.addWidget(self._field("参与者", participants, "participants"))

        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        self.date_edit.setDate(QDate.currentDate())
        self.date_edit.setMinimumHeight(38)
        card.body.addWidget(self._field("日期", self.date_edit, "date"))

        self.note_input = QLineEdit()
        self.note_input.setPlaceholderText("例如：古城晚饭")
        self.note_input.setMinimumHeight(38)
        card.body.addWidget(self._field("备注", self.note_input, "note"))

        split_row = QHBoxLayout()
        split_row.setSpacing(4)
        self.split_group = QButtonGroup(self)
        self.split_group.setExclusive(True)
        self.even_button = _segment("均分")
        self.custom_button = _segment("自定义")
        self.even_button.setChecked(True)
        self.split_group.addButton(self.even_button)
        self.split_group.addButton(self.custom_button)
        split_row.addWidget(self.even_button)
        split_row.addWidget(self.custom_button)
        split_row.addStretch(1)
        card.body.addLayout(split_row)

        self.custom_host = QWidget()
        self.custom_layout = QVBoxLayout(self.custom_host)
        self.custom_layout.setContentsMargins(0, 0, 0, 0)
        self.custom_layout.setSpacing(8)
        self.custom_host.setVisible(False)
        card.body.addWidget(self.custom_host)
        self.share_error = _error_label()
        self.errors["shares"] = self.share_error
        card.body.addWidget(self.share_error)
        card.body.addStretch(1)

        self.expense_button.toggled.connect(self._on_direction_changed)
        self.even_button.toggled.connect(self._on_mode_changed)
        self.custom_button.toggled.connect(self._on_mode_changed)
        self.amount_input.textChanged.connect(self._update_preview)
        return card

    def _build_preview(self) -> Card:
        card = Card()
        card.setMinimumWidth(330)
        card.body.addWidget(SectionTitle("分摊预览"))
        self.direction_hint = QLabel("")
        self.direction_hint.setObjectName("Muted")
        card.body.addWidget(self.direction_hint)

        self.preview_table = DataTable(["成员", "份额"])
        self.preview_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.preview_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.preview_table.setMinimumHeight(230)
        card.body.addWidget(self.preview_table)

        total_row = QHBoxLayout()
        total_title = QLabel("合计")
        total_title.setObjectName("Secondary")
        self.total_label = QLabel(money_text(0))
        self.total_label.setObjectName("MoneySmall")
        total_row.addWidget(total_title)
        total_row.addStretch(1)
        total_row.addWidget(self.total_label)
        card.body.addLayout(total_row)

        self.preview_hint = QLabel("输入金额后预览每人份额")
        self.preview_hint.setObjectName("Muted")
        self.preview_hint.setWordWrap(True)
        card.body.addWidget(self.preview_hint)

        self.form_error = QLabel("")
        self.form_error.setWordWrap(True)
        self.form_error.setStyleSheet(f"color:{PALETTE.danger};")
        self.form_error.setVisible(False)
        card.body.addWidget(self.form_error)

        card.body.addStretch(1)
        self.save_button = PrimaryButton("保存记录")
        self.save_button.clicked.connect(self._on_save)
        cancel = GhostButton("取消")
        cancel.clicked.connect(lambda: self.window.navigate("home"))
        card.body.addWidget(self.save_button)
        card.body.addWidget(cancel)
        return card

    # ------------------------------------------------------------------ 取数
    def refresh(self, **kwargs: Any) -> None:
        """进入页面时重载成员与类别，并重置表单。"""
        self._clear_errors()
        self.amount_input.clear()
        self.note_input.clear()
        self.date_edit.setDate(QDate.currentDate())
        self.even_button.setChecked(True)
        self.mode = "even"
        self.custom_host.setVisible(False)
        self._load_members()
        self._load_categories()
        self._rebuild_custom()
        self._update_preview()

    def _load_members(self) -> None:
        """从账本服务读取成员，填充付款人与参与者。"""
        try:
            cards = self.context.ledger.members(self.user_id, self.ledger_id)
        except BusinessError as exc:
            self._set_error("payer", exc.message)
            return
        self.member_names = {
            card.member.member_id: card.nickname
            for card in cards
            if card.member.is_active()
        }
        self.self_member_ids = {
            card.member.member_id for card in cards if card.is_self
        }
        current = self.payer_combo.currentData()
        self.payer_combo.clear()
        _clear_layout(self.participants_layout)
        self.participant_checks = {}
        self.participant_ids = list(self.member_names)
        for index, (member_id, nickname) in enumerate(self.member_names.items()):
            suffix = "（我）" if member_id in self.self_member_ids else ""
            self.payer_combo.addItem(f"{nickname}{suffix}", member_id)
            check = QCheckBox(nickname)
            check.setChecked(True)
            check.toggled.connect(self._on_participant_toggled)
            self.participants_layout.addWidget(check, index // 3, index % 3)
            self.participant_checks[member_id] = check
        if current:
            index = self.payer_combo.findData(current)
            if index >= 0:
                self.payer_combo.setCurrentIndex(index)
        elif self.self_member_ids:
            index = self.payer_combo.findData(next(iter(self.self_member_ids)))
            if index >= 0:
                self.payer_combo.setCurrentIndex(index)

    def _load_categories(self) -> None:
        """按当前方向刷新类别下拉。"""
        try:
            categories = self.context.entry.suggest_categories(
                self.user_id, self.ledger_id, self._direction()
            )
        except BusinessError as exc:
            self._set_error("category", exc.message)
            return
        self.category_combo.clear()
        for category in categories:
            self.category_combo.addItem(category.name, category.category_id)

    # ------------------------------------------------------------------ 交互
    def _direction(self) -> Direction:
        return Direction.EXPENSE if self.expense_button.isChecked() else Direction.INCOME

    def _on_direction_changed(self, checked: bool) -> None:
        if not checked:
            return
        self._clear_error("category")
        self._load_categories()
        self.direction_hint.setText(
            "支出由付款人先垫付，再按份额分摊"
            if self._direction() is Direction.EXPENSE
            else "收入计入参与成员的应收"
        )

    def _on_mode_changed(self, checked: bool) -> None:
        if not checked:
            return
        self.mode = "custom" if self.custom_button.isChecked() else "even"
        self.custom_host.setVisible(self.mode == "custom")
        self._clear_error("shares")
        self._update_preview()

    def _selected_participants(self) -> list[str]:
        return [
            member_id
            for member_id in self.participant_ids
            if self.participant_checks.get(member_id)
            and self.participant_checks[member_id].isChecked()
        ]

    def _on_participant_toggled(self, checked: bool) -> None:
        values = {
            member_id: edit.text()
            for member_id, edit in self.custom_edits.items()
        }
        self._rebuild_custom(values)
        self._clear_error("participants")
        self._update_preview()

    def _rebuild_custom(self, values: dict[str, str] | None = None) -> None:
        """按当前选中的参与者重建自定义份额输入行。"""
        old = values if values is not None else {
            member_id: edit.text() for member_id, edit in self.custom_edits.items()
        }
        _clear_layout(self.custom_layout)
        self.custom_edits = {}
        selected = self._selected_participants()
        if not selected:
            hint = QLabel("请先选择参与者")
            hint.setObjectName("Muted")
            self.custom_layout.addWidget(hint)
            return
        for member_id in selected:
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(10)
            name = QLabel(self.member_names.get(member_id, member_id))
            name.setObjectName("Secondary")
            name.setMinimumWidth(90)
            edit = QLineEdit()
            edit.setPlaceholderText("0.00")
            edit.setMinimumHeight(34)
            edit.setText(old.get(member_id, ""))
            edit.textChanged.connect(self._update_preview)
            layout.addWidget(name)
            layout.addWidget(edit, 1)
            unit = QLabel("元")
            unit.setObjectName("Muted")
            layout.addWidget(unit)
            self.custom_layout.addWidget(row)
            self.custom_edits[member_id] = edit

    # ------------------------------------------------------------------ 预览
    def _preview_shares(self):
        """调用服务计算份额，返回 (份额列表, 错误文本)。"""
        if not self.amount_input.text().strip():
            return None, "输入金额后预览每人份额"
        try:
            amount = parse_money(self.amount_input.text())
        except BusinessError as exc:
            return None, exc.message
        if self.mode == "even":
            participants = self._selected_participants()
            if not participants:
                return None, "至少选择一名参与者"
            try:
                return (
                    self.context.entry.preview_even(
                        self.user_id, self.ledger_id, amount.cents, participants
                    ),
                    "",
                )
            except BusinessError as exc:
                return None, exc.message
        shares: list[tuple[str, int]] = []
        for member_id, edit in self.custom_edits.items():
            try:
                share = parse_money(edit.text())
            except BusinessError as exc:
                return None, f"{self.member_names.get(member_id, member_id)}：{exc.message}"
            shares.append((member_id, share.cents))
        if not shares:
            return None, "至少选择一名参与者"
        try:
            return (
                self.context.entry.preview_custom(
                    self.user_id, self.ledger_id, amount.cents, shares
                ),
                "",
            )
        except BusinessError as exc:
            return None, exc.message

    def _update_preview(self, *_args: Any) -> None:
        lines, message = self._preview_shares()
        if lines is None:
            self.preview_table.setRowCount(0)
            self.total_label.setText(money_text(0))
            self.preview_hint.setText(message or "输入金额后预览每人份额")
            return
        self.preview_table.set_rows(
            [[line.display_name, money_text(line.share_cents)] for line in lines]
        )
        self.total_label.setText(money_text(sum(line.share_cents for line in lines)))
        self.preview_hint.setText(
            f"共 {len(lines)} 人，均分尾分按加入顺序分配"
            if self.mode == "even"
            else f"共 {len(lines)} 人，自定义份额合计与金额一致"
        )

    # ------------------------------------------------------------------ 保存
    def _clear_errors(self) -> None:
        for label in self.errors.values():
            label.setText("")
            label.setVisible(False)
        self.form_error.setVisible(False)

    def _clear_error(self, key: str) -> None:
        label = self.errors.get(key)
        if label is not None:
            label.setText("")
            label.setVisible(False)

    def _set_error(self, key: str, message: str) -> None:
        label = self.errors.get(key)
        if label is None:
            return
        label.setText(message)
        label.setVisible(True)

    def _fail(self, error: BusinessError) -> None:
        mapping = {
            "amount_cents": "amount",
            "category_id": "category",
            "payer_member_id": "payer",
            "participant_member_ids": "participants",
            "shares": "shares",
            "splits": "shares",
        }
        key = mapping.get(error.field or "")
        if key:
            self._set_error(key, error.message)
        else:
            self.form_error.setText(error.message)
            self.form_error.setVisible(True)

    def _on_save(self) -> None:
        self._clear_errors()
        try:
            amount = parse_money(self.amount_input.text())
        except BusinessError as exc:
            self._set_error("amount", exc.message)
            return
        payer_member_id = self.payer_combo.currentData()
        if not payer_member_id:
            self._set_error("payer", "请选择付款人")
            return
        participants = self._selected_participants()
        if not participants:
            self._set_error("participants", "至少选择一名参与者")
            return
        shares = None
        if self.mode == "custom":
            shares = []
            for member_id, edit in self.custom_edits.items():
                try:
                    share = parse_money(edit.text())
                except BusinessError as exc:
                    self._set_error(
                        "shares", f"{self.member_names.get(member_id, member_id)}：{exc.message}"
                    )
                    return
                shares.append((member_id, share.cents))
            try:
                self.context.entry.preview_custom(
                    self.user_id, self.ledger_id, amount.cents, shares
                )
            except BusinessError as exc:
                self._set_error("shares", exc.message)
                return
        selected_date = self.date_edit.date().toPython()
        occurred_at = datetime.combine(selected_date, time(12, 0))
        self.save_button.setEnabled(False)
        self.save_button.setText("提交中…")
        try:
            self.context.entry.create(
                self.user_id,
                self.ledger_id,
                self._direction(),
                amount.cents,
                self.category_combo.currentData(),
                payer_member_id,
                participant_member_ids=None if shares is not None else participants,
                shares=shares,
                occurred_at=occurred_at,
                note=self.note_input.text().strip(),
            )
        except BusinessError as exc:
            self._fail(exc)
            return
        finally:
            self.save_button.setEnabled(True)
            self.save_button.setText("保存记录")
        shared = self._is_shared()
        show_toast(self.window, "已提交审核" if shared else "已保存")
        self.window.refresh_current()
        self.window.navigate("home")

    def _is_shared(self) -> bool:
        card = getattr(self.window, "ledger_card", None)
        ledger = getattr(card, "ledger", None)
        return ledger is not None and not ledger.is_personal()


__all__ = ["EntryPage"]
