"""结算页：生成方案、锁定、取消，转账建议与还款登记。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ledger.core.enums import (
    AdjustmentStatus,
    AdjustmentType,
    RepaymentStatus,
    Role,
    SettlementStatus,
)
from ledger.core.errors import BusinessError
from ledger.core.money import parse_money
from ledger.domain.settlement import BalanceAdjustment, Repayment, Settlement
from ledger.services.views import RepaymentRow, SettlementLine, SettlementView
from ledger.ui.pages.base import Page
from ledger.ui.theme import PALETTE, money_text, status_meta
from ledger.ui.widgets import (
    BaseDialog,
    Card,
    DangerButton,
    DataTable,
    GhostButton,
    LinkButton,
    Pill,
    PrimaryButton,
    SectionTitle,
    TextInputDialog,
    confirm,
    muted,
    show_error,
    show_toast,
)

_REPAYMENT_TEXT = {
    RepaymentStatus.PENDING: "待确认",
    RepaymentStatus.CONFIRMED: "已确认",
    RepaymentStatus.WITHDRAWN: "已撤回",
    RepaymentStatus.REJECTED: "已驳回",
}
_ADJUSTMENT_TEXT = {
    AdjustmentStatus.PENDING: "待处理",
    AdjustmentStatus.CONFIRMED: "已确认",
    AdjustmentStatus.REJECTED: "已驳回",
    AdjustmentStatus.SETTLED: "已纳入结算",
}
_ADJUSTMENT_TYPE_TEXT = {
    AdjustmentType.REFUND: "退款差额",
    AdjustmentType.CORRECTION: "更正差额",
    AdjustmentType.REPAYMENT_FIX: "还款修正",
}
_SETTLE_STATES = (SettlementStatus.LOCKED, SettlementStatus.PARTIALLY_PAID)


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


def _time_text(value: datetime | None) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if value else "—"


class SettlementPage(Page):
    """结算与还款（REQ-012、REQ-017、REQ-018、REQ-019、REQ-021）。"""

    title = "结算"
    subtitle = "生成转账建议，登记并确认线下还款"

    def __init__(self, context, window) -> None:
        super().__init__(context, window)
        self._view: SettlementView | None = None
        self._member_names: dict[str, str] = {}
        self._self_member_id: str | None = None
        self._toast_anchor = QWidget(self)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet(f"color:{PALETTE.danger}; font-size:13px;")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        self.outer.addWidget(self.error_label)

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

        self.state_host = QWidget()
        self.state_layout = QVBoxLayout(self.state_host)
        self.state_layout.setContentsMargins(0, 0, 0, 0)
        self.state_layout.setSpacing(12)
        self.body_layout.addWidget(self.state_host)

        self.transfer_card, self.transfer_table, self.transfer_hint = self._table_card(
            "转账建议", ["应付方", "应收方", "金额", "已付", "剩余", "操作"]
        )
        self.repayment_card, self.repayment_table, self.repayment_hint = (
            self._table_card(
                "还款登记", ["付款人", "收款人", "金额", "状态", "时间", "操作"]
            )
        )
        self.history_card, self.history_table, self.history_hint = self._table_card(
            "历史方案",
            ["创建时间", "状态", "笔数", "合计", "锁定时间", "取消原因"],
        )
        self.adjustment_button = GhostButton("登记差额")
        self.adjustment_button.clicked.connect(self._record_adjustment)
        self.adjustment_card, self.adjustment_table, self.adjustment_hint = (
            self._table_card(
                "后续差额",
                ["来源", "应付方", "应收方", "金额", "状态", "时间"],
                self.adjustment_button,
            )
        )

    def _table_card(
        self, title: str, headers: list[str], action: QWidget | None = None
    ) -> tuple[Card, DataTable, QLabel]:
        """卡片加表格，返回提示标签供显示条数。"""
        card = Card()
        header = QHBoxLayout()
        header.addWidget(SectionTitle(title))
        header.addStretch(1)
        hint = muted("")
        header.addWidget(hint)
        if action is not None:
            header.addWidget(action)
        card.body.addLayout(header)
        table = DataTable(headers)
        table.setMinimumHeight(200)
        card.body.addWidget(table)
        self.body_layout.addWidget(card)
        return card, table, hint

    # ------------------------------------------------------------------ 数据
    def refresh(self, **kwargs: Any) -> None:
        """重新读取当前方案、历史方案与差额。"""
        self._load_members()
        view: SettlementView | None = None
        try:
            view = self.context.settlement.current(self.user_id, self.ledger_id)
        except BusinessError as exc:
            self._set_error(exc.message)
        else:
            self._clear_error()
        self._view = view
        self._render_state(view)
        self._render_transfer(view)
        self._render_repayments(view)
        self._render_history()
        self._render_adjustments()

    def _load_members(self) -> None:
        """成员昵称与本人成员标识，用于按钮可见性。"""
        self._member_names = {}
        self._self_member_id = None
        try:
            cards = self.context.ledger.members(self.user_id, self.ledger_id)
        except BusinessError as exc:
            self._set_error(exc.message)
            return
        for card in cards:
            self._member_names[card.member.member_id] = card.nickname
            if card.is_self:
                self._self_member_id = card.member.member_id

    def _member_label(self, member_id: str) -> str:
        return self._member_names.get(member_id, member_id)

    def _role(self) -> Role | None:
        try:
            return Role(str(self.window.role))
        except ValueError:
            return None

    def _can_settle(self) -> bool:
        return self._role() in (Role.OWNER, Role.ADMIN)

    # ------------------------------------------------------------------ 当前方案
    def _render_state(self, view: SettlementView | None) -> None:
        """状态卡或空态。"""
        _clear_layout(self.state_layout)
        if view is None:
            self.state_layout.addWidget(self._empty_state())
            self.transfer_card.hide()
            self.repayment_card.hide()
            return
        self.transfer_card.show()
        self.repayment_card.show()
        settlement = view.settlement
        card = Card()

        top = QHBoxLayout()
        top.addWidget(SectionTitle("当前结算方案"))
        top.addWidget(Pill(str(settlement.status)))
        top.addStretch(1)

        if view.can_lock:
            lock = PrimaryButton("确认锁定")
            lock.setEnabled(self._can_settle())
            if not self._can_settle():
                lock.setToolTip("只有账主或管理员可以锁定结算方案")
            lock.clicked.connect(lambda _=False, item=settlement: self._lock(item))
            top.addWidget(lock)
        if view.can_cancel:
            cancel = DangerButton("取消方案")
            cancel.setEnabled(self._can_settle())
            if not self._can_settle():
                cancel.setToolTip("只有账主或管理员可以取消结算方案")
            cancel.clicked.connect(
                lambda _=False, item=settlement: self._cancel(item)
            )
            top.addWidget(cancel)
        card.body.addLayout(top)

        metrics = QHBoxLayout()
        metrics.setSpacing(24)
        total = sum(line.item.amount_cents for line in view.lines)
        paid = sum(line.paid_cents for line in view.lines)
        remaining = sum(line.remaining_cents for line in view.lines)
        for title, value in (
            ("应收应付合计", money_text(total)),
            ("已付", money_text(paid)),
            ("剩余", money_text(remaining)),
        ):
            metrics.addLayout(self._metric(title, value))
        metrics.addStretch(1)
        card.body.addLayout(metrics)

        meta = QHBoxLayout()
        meta.setSpacing(24)
        meta.addWidget(muted(f"锁定时间：{_time_text(settlement.locked_at)}"))
        meta.addWidget(muted(f"快照时间：{_time_text(view.snapshot_at)}"))
        meta.addWidget(
            muted(f"取消原因：{settlement.cancel_reason or '—'}")
        )
        meta.addStretch(1)
        card.body.addLayout(meta)

        if not self._can_settle():
            card.body.addWidget(
                muted("只有账主或管理员可以生成、锁定或取消结算方案")
            )
        self.state_layout.addWidget(card)

    def _empty_state(self) -> QWidget:
        """无方案时的空态与生成按钮。"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 24, 0, 24)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title = QLabel("还没有结算方案")
        title.setObjectName("H2")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint = muted("所有成员净额为 0 时会提示无需生成")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        button = PrimaryButton("生成方案")
        button.setEnabled(self._can_settle())
        if not self._can_settle():
            button.setToolTip("只有账主或管理员可以生成结算方案")
        button.clicked.connect(self._create)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button)
        row.addStretch(1)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addLayout(row)
        return widget

    def _metric(self, title: str, value: str) -> QVBoxLayout:
        layout = QVBoxLayout()
        layout.setSpacing(2)
        name = QLabel(title)
        name.setObjectName("Muted")
        number = QLabel(value)
        number.setObjectName("MoneySmall")
        layout.addWidget(name)
        layout.addWidget(number)
        return layout

    # ------------------------------------------------------------------ 转账建议
    def _render_transfer(self, view: SettlementView | None) -> None:
        self.transfer_table.setRowCount(0)
        if view is None:
            return
        lines = view.lines
        self.transfer_table.set_rows(
            [
                [
                    line.from_name,
                    line.to_name,
                    money_text(line.item.amount_cents),
                    money_text(line.paid_cents),
                    money_text(line.remaining_cents),
                    "",
                ]
                for line in lines
            ]
        )
        for index, line in enumerate(lines):
            self.transfer_table.setCellWidget(
                index, 5, self._transfer_actions(line, view)
            )
        self.transfer_hint.setText(f"共 {len(lines)} 笔")

    def _transfer_actions(
        self, line: SettlementLine, view: SettlementView
    ) -> QWidget:
        """转账行操作：只有应付方本人且方案已锁定可登记。"""
        box = QWidget()
        layout = QHBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        status = view.settlement.status
        if line.remaining_cents <= 0:
            layout.addWidget(muted("已结清"))
        elif (
            self._self_member_id == line.item.from_member_id
            and status in _SETTLE_STATES
        ):
            button = LinkButton("登记还款")
            button.clicked.connect(
                lambda _=False, item=line: self._register(item)
            )
            layout.addWidget(button)
        elif status not in _SETTLE_STATES:
            layout.addWidget(muted("方案未锁定"))
        else:
            layout.addWidget(muted("仅应付方可登记"))
        layout.addStretch(1)
        return box

    def _register(self, line: SettlementLine) -> None:
        """登记一笔线下还款。"""
        dialog = _AmountDialog(
            "登记还款",
            f"{line.from_name} → {line.to_name}，剩余 {money_text(line.remaining_cents)}",
            self,
        )
        if dialog.exec() != _AmountDialog.DialogCode.Accepted:
            return
        amount = dialog.cents()
        if amount > line.remaining_cents:
            show_error(
                self,
                f"登记金额不能超过剩余应付额，剩余 {money_text(line.remaining_cents)}",
            )
            return
        try:
            self.context.settlement.register_repayment(
                self.user_id, line.item.item_id, amount
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._toast("已登记还款，等待收款人确认")
        self.refresh()

    # ------------------------------------------------------------------ 还款
    def _render_repayments(self, view: SettlementView | None) -> None:
        self.repayment_table.setRowCount(0)
        if view is None:
            return
        rows = view.repayments
        self.repayment_table.set_rows(
            [
                [
                    row.payer_name,
                    row.payee_name,
                    money_text(row.repayment.amount_cents),
                    _REPAYMENT_TEXT.get(row.repayment.status, str(row.repayment.status)),
                    _time_text(row.repayment.registered_at),
                    "",
                ]
                for row in rows
            ]
        )
        for index, row in enumerate(rows):
            self.repayment_table.setCellWidget(
                index, 5, self._repayment_actions(row)
            )
        self.repayment_hint.setText(f"共 {len(rows)} 笔")

    def _repayment_actions(self, row: RepaymentRow) -> QWidget:
        """按身份与状态给出确认、撤回、拒绝。"""
        box = QWidget()
        layout = QHBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        repayment = row.repayment
        pending = repayment.status is RepaymentStatus.PENDING
        if pending and self._self_member_id == repayment.payee_id:
            confirm_button = LinkButton("确认")
            confirm_button.clicked.connect(
                lambda _=False, item=repayment: self._confirm_repayment(item)
            )
            reject_button = LinkButton("拒绝")
            reject_button.clicked.connect(
                lambda _=False, item=repayment: self._reject_repayment(item)
            )
            layout.addWidget(confirm_button)
            layout.addWidget(reject_button)
        if pending and self._self_member_id == repayment.payer_id:
            withdraw_button = LinkButton("撤回")
            withdraw_button.clicked.connect(
                lambda _=False, item=repayment: self._withdraw_repayment(item)
            )
            layout.addWidget(withdraw_button)
        if layout.count() == 0:
            layout.addWidget(muted("—"))
        layout.addStretch(1)
        return box

    def _confirm_repayment(self, repayment: Repayment) -> None:
        try:
            self.context.settlement.confirm_repayment(
                self.user_id, repayment.repayment_id, repayment.version
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._toast("已确认收款")
        self.refresh()

    def _withdraw_repayment(self, repayment: Repayment) -> None:
        try:
            self.context.settlement.withdraw_repayment(
                self.user_id, repayment.repayment_id, repayment.version
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._toast("已撤回还款登记")
        self.refresh()

    def _reject_repayment(self, repayment: Repayment) -> None:
        dialog = TextInputDialog("拒绝还款", "拒绝原因（必填）", self)
        if dialog.exec() != TextInputDialog.DialogCode.Accepted:
            return
        reason = dialog.value()
        if not reason:
            show_error(self, "拒绝原因不能为空")
            return
        try:
            self.context.settlement.reject_repayment(
                self.user_id, repayment.repayment_id, reason, repayment.version
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._toast("已拒绝还款登记")
        self.refresh()

    # ------------------------------------------------------------------ 方案操作
    def _create(self) -> None:
        """生成结算方案，阻塞项逐条列出。"""
        if not self._can_settle():
            show_error(self, "只有账主或管理员可以生成结算方案")
            return
        try:
            self.context.settlement.create(self.user_id, self.ledger_id)
        except BusinessError as exc:
            blockers = getattr(exc, "blockers", None) or []
            if blockers:
                show_error(self, "\n".join(f"• {item}" for item in blockers))
            else:
                show_error(self, exc.message)
            return
        self._toast("结算方案已生成")
        self.refresh()

    def _lock(self, settlement: Settlement) -> None:
        if not confirm(
            self,
            "锁定结算方案",
            "锁定后保存快照，转账金额不能再修改，确定继续？",
        ):
            return
        try:
            self.context.settlement.lock(
                self.user_id, settlement.settlement_id, settlement.version
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._toast("结算方案已锁定")
        self.refresh()

    def _cancel(self, settlement: Settlement) -> None:
        """取消方案：原因必填并二次确认。"""
        dialog = TextInputDialog("取消结算方案", "取消原因（必填）", self)
        if dialog.exec() != TextInputDialog.DialogCode.Accepted:
            return
        reason = dialog.value()
        if not reason:
            show_error(self, "取消原因不能为空")
            return
        if not confirm(
            self,
            "确认取消",
            "取消后待确认的还款登记会一并撤回，确定继续？",
        ):
            return
        try:
            self.context.settlement.cancel(
                self.user_id, settlement.settlement_id, reason, settlement.version
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._toast("结算方案已取消")
        self.refresh()

    # ------------------------------------------------------------------ 历史与差额
    def _render_history(self) -> None:
        try:
            views = self.context.settlement.history(self.user_id, self.ledger_id)
        except BusinessError as exc:
            self._set_error(exc.message)
            views = []
        self.history_table.set_rows(
            [
                [
                    _time_text(view.settlement.created_at),
                    status_meta(str(view.settlement.status))[0],
                    f"{len(view.lines)} 笔",
                    money_text(sum(line.item.amount_cents for line in view.lines)),
                    _time_text(view.settlement.locked_at),
                    view.settlement.cancel_reason or "—",
                ]
                for view in views
            ]
        )
        self.history_hint.setText(f"共 {len(views)} 个方案")

    def _render_adjustments(self) -> None:
        self.adjustment_button.setVisible(self._can_settle())
        try:
            adjustments = self.context.settlement.adjustments(
                self.user_id, self.ledger_id
            )
        except BusinessError as exc:
            self._set_error(exc.message)
            adjustments = []
        self.adjustment_table.set_rows(
            [self._adjustment_row(item) for item in adjustments]
        )
        self.adjustment_hint.setText(f"共 {len(adjustments)} 条")

    def _record_adjustment(self) -> None:
        """把结清后的新增差额登记为下一轮待处理项，差额表保持只读。"""
        if not self._can_settle():
            show_error(self, "只有账主或管理员可以登记差额")
            return
        if not confirm(
            self,
            "登记差额",
            "按当前真实净额生成下一轮待处理差额，已归档的结算方案不变。确定继续？",
        ):
            return
        try:
            adjustments = self.context.settlement.record_adjustment(
                self.user_id, self.ledger_id
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._toast(f"已登记 {len(adjustments)} 条差额")
        self.refresh()

    def _adjustment_row(self, item: BalanceAdjustment) -> list[str]:
        return [
            _ADJUSTMENT_TYPE_TEXT.get(item.type, str(item.type)),
            self._member_label(item.from_member_id),
            self._member_label(item.to_member_id),
            money_text(item.amount_cents),
            _ADJUSTMENT_TEXT.get(item.status, str(item.status)),
            _time_text(item.created_at),
        ]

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
    """还款金额输入，校验失败在弹窗内用红字提示。"""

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
