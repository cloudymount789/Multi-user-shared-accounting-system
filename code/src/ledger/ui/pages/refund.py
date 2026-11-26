"""退款登记页：原支出概况、剩余可退、实时分配预览与提交。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QDateEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ledger.core.enums import Direction, TransactionStatus
from ledger.core.errors import BusinessError
from ledger.core.money import parse_money
from ledger.ui.pages.base import Page
from ledger.ui.theme import PALETTE, money_text
from ledger.ui.widgets import (
    Card,
    DataTable,
    GhostButton,
    LinkButton,
    Pill,
    PrimaryButton,
    SectionTitle,
    show_error,
    show_toast,
)


class RefundPage(Page):
    """按剩余可退额比例分配的一次退款登记。"""

    title = "退款登记"
    subtitle = "退款只退原付款人，尾分按成员顺序补齐"

    def __init__(self, context, window) -> None:
        super().__init__(context, window)
        self.transaction_id: str | None = None
        self.detail = None
        self.remaining: list = []
        self.eligible = False
        self.amount_ok = False
        self._loaded_ledger_id: str | None = None

        toolbar = QHBoxLayout()
        back = LinkButton("← 返回详情")
        back.clicked.connect(self._back)
        refresh_button = GhostButton("刷新")
        refresh_button.clicked.connect(lambda: self.refresh())
        toolbar.addWidget(back)
        toolbar.addStretch(1)
        toolbar.addWidget(refresh_button)
        self.outer.addLayout(toolbar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        self.body = QVBoxLayout(host)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(16)
        self.body.addWidget(self._build_header())
        columns = QHBoxLayout()
        columns.setSpacing(16)
        columns.addWidget(self._build_form(), 3)
        columns.addWidget(self._build_preview(), 2)
        self.body.addLayout(columns)
        self.body.addStretch(1)
        scroll.setWidget(host)
        self.outer.addWidget(scroll, 1)
        self._render_empty("从记录详情进入退款登记")

    # ------------------------------------------------------------------ 构件
    def _value(self, text: str = "—") -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        return label

    def _build_header(self) -> Card:
        card = Card()
        top = QHBoxLayout()
        self.original_title = QLabel("原支出")
        self.original_title.setObjectName("H2")
        top.addWidget(self.original_title)
        top.addStretch(1)
        self.status_pill = Pill()
        self.status_pill.setVisible(False)
        top.addWidget(self.status_pill)
        card.body.addLayout(top)
        self.amount_label = QLabel(money_text(0))
        self.amount_label.setObjectName("Money")
        card.body.addWidget(self.amount_label)

        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 4, 0, 0)
        grid.setHorizontalSpacing(28)
        grid.setVerticalSpacing(8)
        self.payer_value = self._value()
        self.refunded_value = self._value(money_text(0))
        self.remaining_value = self._value(money_text(0))
        for column, (title, widget) in enumerate(
            (
                ("付款人", self.payer_value),
                ("已退合计", self.refunded_value),
                ("剩余可退合计", self.remaining_value),
            )
        ):
            box = QWidget()
            layout = QVBoxLayout(box)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(2)
            head = QLabel(title)
            head.setObjectName("Muted")
            layout.addWidget(head)
            layout.addWidget(widget)
            grid.addWidget(box, 0, column)
        card.body.addWidget(grid_host)
        self.hint = QLabel("")
        self.hint.setWordWrap(True)
        self.hint.setVisible(False)
        card.body.addWidget(self.hint)
        return card

    def _build_form(self) -> Card:
        card = Card()
        card.body.addWidget(SectionTitle("退款信息"))
        amount_title = QLabel("退款金额（元）")
        amount_title.setObjectName("Secondary")
        card.body.addWidget(amount_title)
        amount_row = QWidget()
        amount_layout = QHBoxLayout(amount_row)
        amount_layout.setContentsMargins(0, 0, 0, 0)
        amount_layout.setSpacing(8)
        prefix = QLabel("¥")
        prefix.setStyleSheet(f"color:{PALETTE.text_secondary}; font-size:18px;")
        self.amount_input = QLineEdit()
        self.amount_input.setPlaceholderText("0.00")
        self.amount_input.setMinimumHeight(42)
        amount_layout.addWidget(prefix)
        amount_layout.addWidget(self.amount_input, 1)
        card.body.addWidget(amount_row)
        self.amount_error = QLabel("")
        self.amount_error.setWordWrap(True)
        self.amount_error.setStyleSheet(f"color:{PALETTE.danger}; font-size:12px;")
        self.amount_error.setVisible(False)
        card.body.addWidget(self.amount_error)

        date_title = QLabel("到账日期")
        date_title.setObjectName("Secondary")
        card.body.addWidget(date_title)
        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        self.date_edit.setDate(QDate.currentDate())
        self.date_edit.setMinimumHeight(38)
        card.body.addWidget(self.date_edit)

        note = QLabel("分配按各成员剩余可退额的比例计算，金额合计等于退款额")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        card.body.addWidget(note)
        card.body.addStretch(1)
        self.submit_button = PrimaryButton("提交退款")
        self.submit_button.clicked.connect(self._submit)
        card.body.addWidget(self.submit_button)
        self.amount_input.textChanged.connect(self._on_amount_changed)
        return card

    def _build_preview(self) -> Card:
        card = Card()
        card.setMinimumWidth(320)
        card.body.addWidget(SectionTitle("分配预览"))
        self.preview_table = DataTable(["成员", "剩余可退", "本次分配"])
        self.preview_table.setMinimumHeight(230)
        card.body.addWidget(self.preview_table)
        total_row = QHBoxLayout()
        total_title = QLabel("本次合计")
        total_title.setObjectName("Secondary")
        self.preview_total = QLabel(money_text(0))
        self.preview_total.setObjectName("MoneySmall")
        total_row.addWidget(total_title)
        total_row.addStretch(1)
        total_row.addWidget(self.preview_total)
        card.body.addLayout(total_row)
        self.preview_hint = QLabel("输入金额后预览分配")
        self.preview_hint.setObjectName("Muted")
        self.preview_hint.setWordWrap(True)
        card.body.addWidget(self.preview_hint)
        return card

    # ------------------------------------------------------------------ 取数
    def refresh(self, transaction_id: str | None = None, **kwargs: Any) -> None:
        if self._loaded_ledger_id != self.ledger_id:
            self._loaded_ledger_id = self.ledger_id
            self.transaction_id = None
        if transaction_id:
            self.transaction_id = str(transaction_id)
        if not self.transaction_id:
            self._render_empty("从记录详情进入退款登记")
            return
        try:
            detail = self.context.entry.detail(self.user_id, self.transaction_id)
            remaining = self.context.refund.remaining(
                self.user_id, self.transaction_id
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            self._render_empty("无法加载原支出")
            return
        self.detail = detail
        self.remaining = remaining
        self.amount_input.blockSignals(True)
        self.amount_input.clear()
        self.amount_input.blockSignals(False)
        self.amount_error.setVisible(False)
        self.date_edit.setDate(QDate.currentDate())
        self._fill(detail, remaining)

    def _render_empty(self, message: str) -> None:
        self.original_title.setText(message)
        self.original_title.setObjectName("Muted")
        self.amount_label.setText(money_text(0))
        self.status_pill.setVisible(False)
        self.payer_value.setText("—")
        self.refunded_value.setText(money_text(0))
        self.remaining_value.setText(money_text(0))
        self._set_eligible(False, message)
        self.preview_table.setRowCount(0)
        self.preview_total.setText(money_text(0))
        self.preview_hint.setText(message)

    def _fill(self, detail, remaining) -> None:
        transaction = detail.row.transaction
        total_refunded = sum(item.refunded_total_cents for item in remaining)
        total_refundable = sum(item.refundable_cents for item in remaining)
        self.original_title.setText(
            f"原支出 · {detail.row.category_name or '未分类'}"
            + (f" · {transaction.note}" if transaction.note else "")
        )
        self.original_title.setObjectName("H2")
        self.amount_label.setText(money_text(transaction.amount_cents))
        self.status_pill.set_status(str(transaction.status))
        self.status_pill.setVisible(True)
        self.payer_value.setText(detail.row.payer_name)
        self.refunded_value.setText(money_text(total_refunded))
        self.remaining_value.setText(money_text(total_refundable))

        reason = ""
        if transaction.direction is not Direction.EXPENSE:
            reason = "只有支出记录可以登记退款"
        elif transaction.status is not TransactionStatus.EFFECTIVE:
            reason = "原支出还未生效，不能登记退款"
        elif total_refundable <= 0:
            reason = "已无可退余额"
        elif detail.is_locked:
            reason = "记录已被结算锁定，暂时不能登记退款"
        self._set_eligible(not reason, reason or "可退金额按各人剩余份额计算")
        self.amount_ok = False
        self.submit_button.setEnabled(False)
        self.preview_table.setRowCount(0)
        self.preview_total.setText(money_text(0))
        self.preview_hint.setText("输入金额后预览分配")

    def _set_eligible(self, eligible: bool, message: str) -> None:
        self.eligible = eligible
        self.amount_ok = False
        self.amount_input.setEnabled(eligible)
        self.date_edit.setEnabled(eligible)
        self.submit_button.setEnabled(False)
        self.hint.setText(message)
        self.hint.setVisible(bool(message))
        if eligible:
            self.hint.setStyleSheet(f"color:{PALETTE.text_muted};")
        else:
            self.hint.setStyleSheet(f"color:{PALETTE.danger};")

    # ------------------------------------------------------------------ 预览
    def _on_amount_changed(self, _text: str = "") -> None:
        self.amount_error.setVisible(False)
        self.amount_ok = False
        self.submit_button.setEnabled(False)
        if not self.eligible or not self.transaction_id:
            return
        try:
            amount = parse_money(self.amount_input.text())
        except BusinessError:
            self.preview_table.setRowCount(0)
            self.preview_total.setText(money_text(0))
            self.preview_hint.setText("输入金额后预览分配")
            return
        try:
            preview = self.context.refund.preview(
                self.user_id, self.transaction_id, amount.cents
            )
        except BusinessError as exc:
            self.amount_error.setText(exc.message)
            self.amount_error.setVisible(True)
            self.preview_table.setRowCount(0)
            self.preview_total.setText(money_text(0))
            self.preview_hint.setText(exc.message)
            return
        self.amount_ok = True
        self.submit_button.setEnabled(True)
        self.preview_table.set_rows(
            [
                [
                    line.display_name,
                    money_text(line.refundable_cents),
                    money_text(line.amount_cents),
                ]
                for line in preview
            ]
        )
        self.preview_total.setText(money_text(sum(line.amount_cents for line in preview)))
        self.preview_hint.setText(
            f"共 {len(preview)} 人，尾分按成员加入顺序补齐"
        )

    # ------------------------------------------------------------------ 提交
    def _submit(self) -> None:
        self.amount_error.setVisible(False)
        if not self.eligible or not self.amount_ok or not self.transaction_id:
            show_error(self, self.hint.text() or "请先填写有效的退款金额")
            return
        try:
            amount = parse_money(self.amount_input.text())
        except BusinessError as exc:
            self.amount_error.setText(exc.message)
            self.amount_error.setVisible(True)
            return
        received_at = self.date_edit.date().toPython()
        self.submit_button.setEnabled(False)
        self.submit_button.setText("提交中…")
        try:
            self.context.refund.register(
                self.user_id, self.transaction_id, amount.cents, received_at
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        finally:
            self.submit_button.setEnabled(True)
            self.submit_button.setText("提交退款")
        show_toast(self.window, "退款已生效" if self._is_personal() else "已提交审核")
        self.window.refresh_nav()
        self.window.navigate("detail", transaction_id=self.transaction_id)

    def _back(self) -> None:
        if self.transaction_id:
            self.window.navigate("detail", transaction_id=self.transaction_id)
        else:
            self.window.navigate("home")

    def _is_personal(self) -> bool:
        card = getattr(self.window, "ledger_card", None)
        ledger = getattr(card, "ledger", None)
        return ledger is not None and ledger.is_personal()


__all__ = ["RefundPage"]
