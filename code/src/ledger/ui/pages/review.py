"""审核中心：待审核与已处理分段、通过、驳回与自审提示。"""

from __future__ import annotations

from datetime import datetime, time
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ledger.core.enums import Role, TransactionStatus
from ledger.core.errors import BusinessError
from ledger.services.views import ReviewRow
from ledger.ui.pages.base import Page
from ledger.ui.theme import PALETTE, money_text, status_meta
from ledger.ui.widgets import (
    Card,
    DangerButton,
    EmptyState,
    Pill,
    PrimaryButton,
    TextInputDialog,
    confirm,
    show_error,
    show_toast,
)

_TYPE_TEXT = {"TRANSACTION": "收支", "REFUND": "退款", "CORRECTION": "更正"}
_TYPE_STYLE = {
    "TRANSACTION": (PALETTE.primary, PALETTE.primary_soft),
    "REFUND": (PALETTE.warning, PALETTE.warning_soft),
    "CORRECTION": (PALETTE.text_secondary, PALETTE.neutral_soft),
}


def _segment(text: str) -> QPushButton:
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


def _clear_layout(layout: QVBoxLayout | QHBoxLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        child = item.layout()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif child is not None:
            _clear_layout(child)  # type: ignore[arg-type]


class ReviewPage(Page):
    """审核中心，卡片式列出待审核与已处理事项。"""

    title = "审核中心"
    subtitle = "待审核的收支与退款集中处理"

    def __init__(self, context, window) -> None:
        super().__init__(context, window)
        self.mode = "pending"
        self.pending_rows: list[ReviewRow] = []
        self.processed_rows: list[ReviewRow] = []

        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.pending_button = _segment("待审核")
        self.processed_button = _segment("已处理")
        self.pending_button.setChecked(True)
        self.mode_group.addButton(self.pending_button)
        self.mode_group.addButton(self.processed_button)
        toolbar.addWidget(self.pending_button)
        toolbar.addWidget(self.processed_button)
        toolbar.addStretch(1)
        self.count_label = QLabel("")
        self.count_label.setObjectName("Muted")
        toolbar.addWidget(self.count_label)
        self.outer.addLayout(toolbar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        self.body = QVBoxLayout(host)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(12)
        scroll.setWidget(host)
        self.outer.addWidget(scroll, 1)

        self.pending_button.toggled.connect(self._on_mode_changed)
        self.processed_button.toggled.connect(self._on_mode_changed)
        self.refresh()

    # ------------------------------------------------------------------ 取数
    def refresh(self, **kwargs: Any) -> None:
        if not self._has_review_role():
            self.pending_rows = []
            self.processed_rows = []
            self._render()
            return
        try:
            self.pending_rows = self.context.review.pending(self.user_id, self.ledger_id)
        except BusinessError as exc:
            show_error(self, exc.message)
            self.pending_rows = []
        self.processed_rows = self._load_processed()
        self._render()

    def _has_review_role(self) -> bool:
        """普通成员没有审核权限，直接给空态，避免刷新时弹错误。"""
        try:
            return Role(str(self.window.role)) in (Role.OWNER, Role.ADMIN)
        except (AttributeError, ValueError):
            return False

    def _load_processed(self) -> list[ReviewRow]:
        """已处理列表：从收支列表与退款记录还原非待审核事项。"""
        rows: list[ReviewRow] = []
        try:
            transaction_rows = self.context.entry.list(self.user_id, self.ledger_id)
        except BusinessError:
            return rows
        for row in transaction_rows:
            transaction = row.transaction
            if transaction.status is TransactionStatus.PENDING_REVIEW:
                continue
            rows.append(
                ReviewRow(
                    target_type="TRANSACTION",
                    target_id=transaction.transaction_id,
                    title=row.category_name or transaction.note or "收支记录",
                    amount_cents=transaction.amount_cents,
                    submitter_name=row.recorder_name,
                    occurred_at=transaction.occurred_at,
                    status=str(transaction.status),
                    version=transaction.version,
                )
            )
            try:
                detail = self.context.entry.detail(
                    self.user_id, transaction.transaction_id
                )
            except BusinessError:
                continue
            for refund_row in detail.refunds:
                refund = refund_row.refund
                if refund.status.value == "PENDING_REVIEW":
                    continue
                rows.append(
                    ReviewRow(
                        target_type="REFUND",
                        target_id=refund.refund_id,
                        title=f"退款 · {transaction.note or '原支出'}",
                        amount_cents=refund.amount_cents,
                        submitter_name=refund_row.recorder_name,
                        occurred_at=datetime.combine(refund.received_at, time.min),
                        status=str(refund.status),
                        version=refund.version,
                    )
                )
        rows.sort(key=lambda item: (item.occurred_at, item.target_id), reverse=True)
        return rows

    def _on_mode_changed(self, checked: bool) -> None:
        if not checked:
            return
        self.mode = "pending" if self.pending_button.isChecked() else "processed"
        self._render()

    # ------------------------------------------------------------------ 渲染
    def _render(self) -> None:
        _clear_layout(self.body)
        rows = self.pending_rows if self.mode == "pending" else self.processed_rows
        self.count_label.setText(f"共 {len(rows)} 项")
        if not rows:
            message = "暂无待审核记录" if self.mode == "pending" else "暂无已处理记录"
            self.body.addWidget(EmptyState(message))
            self.body.addStretch(1)
            return
        for row in rows:
            self.body.addWidget(self._card(row))
        self.body.addStretch(1)

    def _card(self, row: ReviewRow) -> Card:
        card = Card(padding=18, spacing=10)
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(self._type_badge(row.target_type))
        title = QLabel(row.title or "未命名事项")
        title.setObjectName("H3")
        title.setWordWrap(True)
        top.addWidget(title, 1)
        if self._is_self(row):
            own = QLabel(" 自审 ")
            own.setStyleSheet(
                f"color:{PALETTE.warning}; background:{PALETTE.warning_soft};"
                "border-radius:8px; padding:2px 8px; font-size:12px; font-weight:600;"
            )
            top.addWidget(own)
        if self.mode == "processed":
            top.addWidget(Pill(row.status))
        amount = QLabel(money_text(row.amount_cents))
        amount.setObjectName("MoneySmall")
        top.addWidget(amount, 0, Qt.AlignmentFlag.AlignRight)
        card.body.addLayout(top)

        meta = QLabel(
            f"提交人 {row.submitter_name}　·　"
            f"{row.occurred_at.strftime('%Y-%m-%d %H:%M')}　·　v{row.version}"
        )
        meta.setObjectName("Muted")
        card.body.addWidget(meta)

        if self.mode == "pending":
            footer = QHBoxLayout()
            footer.addStretch(1)
            approve = PrimaryButton("通过")
            reject = DangerButton("驳回")
            approve.clicked.connect(lambda _=False, item=row: self._approve(item))
            reject.clicked.connect(lambda _=False, item=row: self._reject(item))
            footer.addWidget(approve)
            footer.addWidget(reject)
            card.body.addLayout(footer)
        else:
            status_text = status_meta(row.status)[0]
            note = QLabel(f"当前状态：{status_text}")
            note.setObjectName("Secondary")
            card.body.addWidget(note)
        return card

    def _type_badge(self, target_type: str) -> QLabel:
        text = _TYPE_TEXT.get(str(target_type), str(target_type))
        fg, bg = _TYPE_STYLE.get(str(target_type), (PALETTE.text_secondary, PALETTE.neutral_soft))
        badge = QLabel(f" {text} ")
        badge.setStyleSheet(
            f"color:{fg}; background:{bg}; border-radius:8px;"
            "padding:2px 8px; font-size:12px; font-weight:600;"
        )
        return badge

    def _is_self(self, row: ReviewRow) -> bool:
        nickname = getattr(getattr(self.window, "user", None), "nickname", "")
        return bool(nickname) and row.submitter_name == nickname

    # ------------------------------------------------------------------ 操作
    def _approve(self, row: ReviewRow) -> None:
        if not confirm(self, "通过审核", f"确认通过“{row.title or '该记录'}”？"):
            return
        try:
            if row.target_type == "CORRECTION":
                self.context.review.decide_correction(
                    self.user_id, row.target_id, True, None, row.version
                )
            else:
                self.context.review.approve(
                    self.user_id, row.target_type, row.target_id, row.version
                )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        show_toast(self.window, "已通过审核")
        self.refresh()
        self.window.refresh_nav()

    def _reject(self, row: ReviewRow) -> None:
        dialog = TextInputDialog("驳回", "驳回原因（必填）", self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        reason = dialog.value()
        if not reason:
            show_error(self, "必须填写驳回原因")
            return
        try:
            if row.target_type == "CORRECTION":
                self.context.review.decide_correction(
                    self.user_id, row.target_id, False, reason, row.version
                )
            else:
                self.context.review.reject(
                    self.user_id, row.target_type, row.target_id, reason, row.version
                )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        show_toast(self.window, "已驳回")
        self.refresh()
        self.window.refresh_nav()


__all__ = ["ReviewPage"]
