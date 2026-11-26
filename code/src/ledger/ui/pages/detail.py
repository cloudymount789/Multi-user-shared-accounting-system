"""记录详情页：状态、金额、分摊、退款、版本历史与按状态出现的操作。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Callable

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ledger.core.enums import CorrectionType, Direction, Role, TargetType, TransactionStatus
from ledger.core.errors import BusinessError
from ledger.core.money import parse_money
from ledger.ui.pages.base import Page
from ledger.ui.theme import PALETTE, money_text, status_meta
from ledger.ui.widgets import (
    BaseDialog,
    Card,
    DataTable,
    DangerButton,
    GhostButton,
    LinkButton,
    Pill,
    PrimaryButton,
    SectionTitle,
    TextInputDialog,
    confirm,
    money_label,
    show_error,
    show_toast,
)


def _clear_layout(layout: QVBoxLayout | QHBoxLayout | QGridLayout) -> None:
    """清空布局，供整页重建。"""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        child = item.layout()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif child is not None:
            _clear_layout(child)  # type: ignore[arg-type]


def _meta_label(title: str, value: str) -> QWidget:
    """一组小标题加内容，用于头部信息格。"""
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(2)
    head = QLabel(title)
    head.setObjectName("Muted")
    body = QLabel(value or "—")
    body.setWordWrap(True)
    layout.addWidget(head)
    layout.addWidget(body)
    return box


class DetailPage(Page):
    """一条收支的完整视图与操作入口。"""

    title = "记录详情"
    subtitle = "份额、退款与版本都在这里"

    def __init__(self, context, window) -> None:
        super().__init__(context, window)
        self.transaction_id: str | None = None
        self.detail = None
        self._loaded_ledger_id: str | None = None
        toolbar = QHBoxLayout()
        back = LinkButton("← 返回首页")
        back.clicked.connect(lambda: self.window.navigate("home"))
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
        scroll.setWidget(host)
        self.outer.addWidget(scroll, 1)
        self._render_empty("从首页或记录列表选择一条记录")

    # ------------------------------------------------------------------ 取数
    def refresh(self, transaction_id: str | None = None, **kwargs: Any) -> None:
        if self._loaded_ledger_id != self.ledger_id:
            self._loaded_ledger_id = self.ledger_id
            self.transaction_id = None
        if transaction_id:
            self.transaction_id = str(transaction_id)
        _clear_layout(self.body)
        self.detail = None
        if not self.transaction_id:
            self._render_empty("从首页或记录列表选择一条记录")
            return
        try:
            detail = self.context.entry.detail(self.user_id, self.transaction_id)
        except BusinessError as exc:
            show_error(self, exc.message)
            self._render_empty("记录无法打开")
            return
        self.detail = detail
        self._render(detail)

    def _render_empty(self, message: str) -> None:
        label = QLabel(message)
        label.setObjectName("Muted")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body.addWidget(label)

    # ------------------------------------------------------------------ 渲染
    def _render(self, detail) -> None:
        transaction = detail.row.transaction
        header = Card()
        top = QHBoxLayout()
        top.setSpacing(10)
        title = QLabel(f"{'支出' if transaction.direction is Direction.EXPENSE else '收入'}"
                       f" · {detail.row.category_name or '未分类'}")
        title.setObjectName("H2")
        top.addWidget(title)
        if (
            transaction.status is TransactionStatus.PENDING_REVIEW
            and transaction.recorder_id == self.user_id
        ):
            self_review = QLabel(" 自审 ")
            self_review.setStyleSheet(
                f"color:{PALETTE.warning}; background:{PALETTE.warning_soft};"
                "border-radius:8px; padding:2px 8px; font-size:12px; font-weight:600;"
            )
            top.addWidget(self_review)
        top.addStretch(1)
        pill = Pill(str(transaction.status))
        top.addWidget(pill)
        header.body.addLayout(top)

        header.body.addWidget(money_label(transaction.amount_cents))
        time_text = transaction.occurred_at.strftime("%Y-%m-%d %H:%M")
        header.body.addWidget(self._meta_grid(detail, time_text))

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._render_actions(actions, detail)
        actions.addStretch(1)
        header.body.addLayout(actions)
        self.body.addWidget(header)

        self.body.addWidget(self._split_card(detail))
        self.body.addWidget(self._refund_card(detail))
        self.body.addWidget(self._version_card(detail))
        self.body.addStretch(1)

    def _meta_grid(self, detail, time_text: str) -> QWidget:
        transaction = detail.row.transaction
        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 6, 0, 0)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(12)
        grid.addWidget(_meta_label("时间", time_text), 0, 0)
        grid.addWidget(_meta_label("付款人", detail.row.payer_name), 0, 1)
        grid.addWidget(_meta_label("录入者", detail.row.recorder_name), 0, 2)
        grid.addWidget(_meta_label("备注", transaction.note), 1, 0, 1, 3)
        return grid_host

    def _render_actions(self, row: QHBoxLayout, detail) -> None:
        transaction = detail.row.transaction
        status = transaction.status
        is_recorder = transaction.recorder_id == self.user_id
        refundable = sum(balance.refundable_cents for balance in detail.refundable)

        if status is TransactionStatus.PENDING_REVIEW and is_recorder:
            self._add_action(row, "撤回", self._withdraw, danger=True)
        if status in (TransactionStatus.REJECTED, TransactionStatus.WITHDRAWN) and is_recorder:
            self._add_action(row, "修改重提", self._resubmit, primary=True)
        if status is TransactionStatus.EFFECTIVE:
            self._add_action(row, "申请更正", self._request_correct)
            if not detail.is_locked:
                self._add_action(row, "申请作废", self._request_void, danger=True)
            if (
                transaction.direction is Direction.EXPENSE
                and refundable > 0
                and not detail.is_locked
                and self._can_register_refund(is_recorder)
            ):
                self._add_action(row, "登记退款", self._go_refund, primary=True)
        if status is TransactionStatus.PENDING_REVIEW and self._can_review():
            self._add_action(row, "通过", self._approve, primary=True)
            self._add_action(row, "驳回", self._reject, danger=True)
        if row.count() == 0:
            hint = QLabel("当前状态下没有可执行的操作")
            hint.setObjectName("Muted")
            row.addWidget(hint)

    @staticmethod
    def _add_action(
        row: QHBoxLayout, text: str, callback: Callable[[], None], *, primary: bool = False,
        danger: bool = False,
    ) -> None:
        if primary:
            button = PrimaryButton(text)
        elif danger:
            button = DangerButton(text)
        else:
            button = GhostButton(text)
        button.clicked.connect(callback)
        row.addWidget(button)

    def _split_card(self, detail) -> Card:
        card = Card()
        card.body.addWidget(SectionTitle("分摊明细"))
        balances = {balance.member_id: balance for balance in detail.refundable}
        rows = []
        for split in detail.splits:
            balance = balances.get(split.member_id)
            rows.append(
                [
                    split.display_name,
                    money_text(split.share_cents),
                    money_text(balance.refunded_total_cents if balance else 0),
                    money_text(balance.refundable_cents if balance else 0),
                ]
            )
        table = DataTable(["成员", "份额", "已退", "剩余可退"])
        table.set_rows(rows)
        table.setMinimumHeight(52 + 40 * max(len(rows), 1))
        card.body.addWidget(table)
        return card

    def _refund_card(self, detail) -> Card:
        card = Card()
        card.body.addWidget(SectionTitle("退款记录"))
        if not detail.refunds:
            empty = QLabel("还没有退款记录")
            empty.setObjectName("Muted")
            card.body.addWidget(empty)
            return card
        table = DataTable(["序号", "金额", "到账日期", "状态", "登记人", "分配"])
        rows = []
        for refund_row in detail.refunds:
            refund = refund_row.refund
            allocation_text = "、".join(
                f"{line.display_name} {money_text(line.share_cents)}"
                for line in refund_row.allocations
            ) or "—"
            rows.append(
                [
                    f"第 {refund.refund_no} 笔",
                    money_text(refund.amount_cents),
                    refund.received_at.isoformat(),
                    status_meta(str(refund.status))[0],
                    refund_row.recorder_name,
                    allocation_text,
                ]
            )
        table.set_rows(rows)
        table.setMinimumHeight(52 + 40 * len(rows))
        card.body.addWidget(table)
        return card

    def _version_card(self, detail) -> Card:
        card = Card()
        header = QHBoxLayout()
        header.addWidget(SectionTitle("版本历史"))
        header.addStretch(1)
        content_host = QWidget()
        content = QVBoxLayout(content_host)
        content.setContentsMargins(0, 0, 0, 0)
        if not detail.versions:
            empty = QLabel("暂无版本变更")
            empty.setObjectName("Muted")
            content.addWidget(empty)
            header_button = LinkButton("展开 0 条")
            header_button.setEnabled(False)
        else:
            table = DataTable(["版本", "金额", "时间", "变更人", "原因"])
            rows = []
            for version in detail.versions:
                try:
                    snapshot = json.loads(version.snapshot or "{}")
                except (TypeError, ValueError):
                    snapshot = {}
                amount = snapshot.get("amount_cents")
                rows.append(
                    [
                        f"v{version.version_no}",
                        money_text(amount) if isinstance(amount, int) else "—",
                        version.created_at.strftime("%Y-%m-%d %H:%M"),
                        version.changed_by[:8],
                        version.reason or "—",
                    ]
                )
            table.set_rows(rows)
            table.setMinimumHeight(52 + 40 * len(rows))
            content.addWidget(table)
            content_host.setVisible(False)
            header_button = LinkButton(f"展开 {len(detail.versions)} 条")

            def toggle(checked: bool = False, host: QWidget = content_host,
                       button=header_button, count=len(detail.versions)) -> None:
                visible = not host.isVisible()
                host.setVisible(visible)
                button.setText(f"收起 {count} 条" if visible else f"展开 {count} 条")

            header_button.clicked.connect(toggle)
        header.addWidget(header_button)
        card.body.addLayout(header)
        card.body.addWidget(content_host)
        return card

    # ------------------------------------------------------------------ 操作
    def _can_register_refund(self, is_recorder: bool) -> bool:
        """共享账只允许原记录提交者、账主与管理员登记退款。"""
        return not self._is_shared() or is_recorder or self._can_review()

    def _can_review(self) -> bool:
        try:
            return Role(str(self.window.role)) in (Role.OWNER, Role.ADMIN)
        except ValueError:
            return False

    def _current_version(self) -> int:
        if self.detail is None:
            return 0
        return self.detail.row.transaction.version

    def _after_action(self, message: str) -> None:
        show_toast(self.window, message)
        self.refresh()
        self.window.refresh_nav()

    def _withdraw(self) -> None:
        if not self.transaction_id:
            return
        if not confirm(self, "撤回记录", "撤回后该记录不再进入审核，可修改后再提交"):
            return
        try:
            self.context.entry.withdraw(
                self.user_id, self.transaction_id, self._current_version()
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._after_action("已撤回")

    def _approve(self) -> None:
        if not self.transaction_id:
            return
        if not confirm(self, "通过审核", "通过后记录立即生效并计入分摊"):
            return
        try:
            self.context.review.approve(
                self.user_id,
                TargetType.TRANSACTION,
                self.transaction_id,
                self._current_version(),
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._after_action("已通过审核")

    def _reject(self) -> None:
        if not self.transaction_id:
            return
        dialog = TextInputDialog("驳回记录", "驳回原因（必填）", self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        reason = dialog.value()
        if not reason:
            show_error(self, "必须填写驳回原因")
            return
        try:
            self.context.review.reject(
                self.user_id,
                TargetType.TRANSACTION,
                self.transaction_id,
                reason,
                self._current_version(),
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._after_action("已驳回")

    def _resubmit(self) -> None:
        if not self.transaction_id:
            return
        try:
            detail = self.context.entry.detail(self.user_id, self.transaction_id)
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        transaction = detail.row.transaction
        dialog = BaseDialog("修改并重提", self, width=440)
        amount_input = QLineEdit(money_text(transaction.amount_cents))
        amount_input.setMinimumHeight(36)
        note_input = QLineEdit(transaction.note)
        note_input.setMinimumHeight(36)
        date_input = self._date_edit(transaction.occurred_at.date())
        dialog.content.addWidget(QLabel("金额（元）"))
        dialog.content.addWidget(amount_input)
        dialog.content.addWidget(QLabel("备注"))
        dialog.content.addWidget(note_input)
        dialog.content.addWidget(QLabel("日期"))
        dialog.content.addWidget(date_input)
        cancel = dialog.add_button("取消")
        ok = dialog.add_button("重新提交", primary=True)
        cancel.clicked.connect(dialog.reject)
        ok.clicked.connect(dialog.accept)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            amount = parse_money(amount_input.text())
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        occurred_at = datetime.combine(date_input.date().toPython(), transaction.occurred_at.time())
        payload: dict[str, object] = {
            "amount_cents": amount.cents,
            "note": note_input.text().strip(),
            "occurred_at": occurred_at,
        }
        try:
            self.context.entry.resubmit(
                self.user_id, self.transaction_id, payload, transaction.version
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._after_action("已修改并重新提交审核")

    def _request_correct(self) -> None:
        self._request_correction(CorrectionType.CORRECT)

    def _request_void(self) -> None:
        self._request_correction(CorrectionType.VOID)

    def _request_correction(self, correction_type: CorrectionType) -> None:
        if not self.transaction_id:
            return
        is_void = correction_type is CorrectionType.VOID
        title = "申请作废" if is_void else "申请更正"
        dialog = BaseDialog(title, self, width=440)
        reason_input = QLineEdit()
        reason_input.setMinimumHeight(36)
        reason_input.setPlaceholderText("说明更正或作废的原因")
        amount_input = QLineEdit()
        if not is_void:
            amount_input.setPlaceholderText("留空表示不修改金额")
            amount_input.setMinimumHeight(36)
        dialog.content.addWidget(QLabel("原因（必填）"))
        dialog.content.addWidget(reason_input)
        if not is_void:
            dialog.content.addWidget(QLabel("新金额（元，选填）"))
            dialog.content.addWidget(amount_input)
        hint = QLabel("共享账提交后由账主或管理员处理，个人账立即生效")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        dialog.content.addWidget(hint)
        cancel = dialog.add_button("取消")
        ok = dialog.add_button("提交申请", primary=True)
        cancel.clicked.connect(dialog.reject)
        ok.clicked.connect(dialog.accept)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        reason = reason_input.text().strip()
        if not reason:
            show_error(self, "必须填写原因")
            return
        after: dict[str, object] = {}
        if not is_void and amount_input.text().strip():
            try:
                after["amount_cents"] = parse_money(amount_input.text()).cents
            except BusinessError as exc:
                show_error(self, exc.message)
                return
        try:
            self.context.review.request_correction(
                self.user_id,
                TargetType.TRANSACTION,
                self.transaction_id,
                correction_type,
                reason,
                after,
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        personal = self._is_personal()
        if is_void:
            message = "记录已作废" if personal else "已提交作废申请"
        else:
            message = "更正已生效" if personal else "已提交更正申请"
        self._after_action(message)

    def _go_refund(self) -> None:
        if self.transaction_id:
            self.window.navigate("refund", transaction_id=self.transaction_id)

    def _is_personal(self) -> bool:
        card = getattr(self.window, "ledger_card", None)
        ledger = getattr(card, "ledger", None)
        return ledger is not None and ledger.is_personal()

    def _is_shared(self) -> bool:
        card = getattr(self.window, "ledger_card", None)
        ledger = getattr(card, "ledger", None)
        return ledger is not None and not ledger.is_personal()

    @staticmethod
    def _date_edit(value):
        from PySide6.QtWidgets import QDateEdit

        edit = QDateEdit()
        edit.setCalendarPopup(True)
        edit.setDisplayFormat("yyyy-MM-dd")
        edit.setDate(QDate(value.year, value.month, value.day))
        edit.setMinimumHeight(36)
        return edit


__all__ = ["DetailPage"]
