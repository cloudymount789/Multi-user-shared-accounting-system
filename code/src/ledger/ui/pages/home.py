"""首页：本月统计卡、最近记录表与快捷操作。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ledger.app import AppContext
from ledger.core.clock import today
from ledger.core.enums import BudgetScope, Direction, LedgerType
from ledger.core.errors import BusinessError
from ledger.domain.identity import OwnershipTransfer
from ledger.domain.readmodel import QueryCondition
from ledger.ui.main_window import role_text, time_text
from ledger.ui.pages.base import Page
from ledger.ui.theme import PALETTE, money_text
from ledger.ui.widgets import (
    BaseDialog,
    Card,
    DataTable,
    EmptyState,
    GhostButton,
    LinkButton,
    Pill,
    PrimaryButton,
    SectionTitle,
    StatCard,
    TextInputDialog,
    confirm,
    muted,
    show_error,
    show_toast,
)

if TYPE_CHECKING:
    from ledger.ui.main_window import MainWindow

BUDGET_SCOPE_TEXT: dict[BudgetScope, str] = {
    BudgetScope.PERSONAL: "个人预算",
    BudgetScope.SHARED: "共享预算",
    BudgetScope.CATEGORY: "分类预算",
    BudgetScope.ACTIVITY: "活动预算",
}


def _clear_layout(layout: Any) -> None:
    """移除布局内的全部控件与子布局，供提示卡重建转让行。"""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
            continue
        child = item.layout()
        if child is not None:
            _clear_layout(child)


class HomePage(Page):
    """首页概览，数据全部来自服务层读模型。"""

    title = ""

    def __init__(self, context: AppContext, window: MainWindow) -> None:
        super().__init__(context, window)
        self.outer.setSpacing(16)

        self._pending_transfers: list[OwnershipTransfer] = []
        self.accept_transfer_buttons: list[GhostButton] = []
        self.transfer_card, self.transfer_label, self.transfer_rows = (
            self._build_transfer_card()
        )
        self.outer.addWidget(self.transfer_card)

        self.expense_card = StatCard("本月支出", "¥0.00", "本月本人消费")
        self.income_card = StatCard("本月收入", "¥0.00", "工资、报销等收入")
        self.budget_card = StatCard("预算剩余", "未设置", "在预算页新建一个")
        self.pending_card = StatCard("待我处理", "0 件", "本账待审核与待更正")
        stats_row = QHBoxLayout()
        stats_row.setSpacing(16)
        for card in (
            self.expense_card,
            self.income_card,
            self.budget_card,
            self.pending_card,
        ):
            stats_row.addWidget(card, 1)
        self.outer.addLayout(stats_row)

        body = QHBoxLayout()
        body.setSpacing(16)
        body.addWidget(self._build_recent_card(), 2)
        body.addLayout(self._build_side_column(), 1)
        self.outer.addLayout(body, 1)

    # ------------------------------------------------------------------ 布局

    def _build_transfer_card(self) -> tuple[Card, QLabel, QVBoxLayout]:
        """待接受转让的提示卡，默认隐藏，有待办时在顶部展开。"""
        card = Card()
        card.setStyleSheet(
            f"QFrame#Card {{ background:{PALETTE.warning_soft};"
            f" border:1px solid {PALETTE.warning}; }}"
        )
        self.transfer_label = QLabel("")
        self.transfer_label.setObjectName("H3")
        card.body.addWidget(self.transfer_label)
        rows = QVBoxLayout()
        rows.setSpacing(8)
        card.body.addLayout(rows)
        card.hide()
        return card, self.transfer_label, rows

    def _build_recent_card(self) -> Card:
        card = Card()
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(SectionTitle("最近记录"))
        header.addStretch(1)
        more = LinkButton("查询统计")
        more.clicked.connect(lambda: self.window.navigate("stats"))
        header.addWidget(more)
        card.body.addLayout(header)

        self.table = DataTable(["时间", "类别", "说明", "金额", "状态"])
        self.table.setMinimumHeight(360)
        column_header = self.table.horizontalHeader()
        column_header.setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        column_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        column_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        column_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        column_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        column_header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 150)
        self.table.setColumnWidth(1, 100)
        self.table.setColumnWidth(3, 130)
        self.table.setColumnWidth(4, 110)
        card.body.addWidget(self.table, 1)

        self.empty = EmptyState(
            "还没有记录，先记一笔试试",
            "记一笔",
            lambda: self.window.navigate("entry"),
        )
        self.empty.setMinimumHeight(240)
        self.empty.setVisible(False)
        card.body.addWidget(self.empty, 1)
        return card

    def _build_side_column(self) -> QVBoxLayout:
        column = QVBoxLayout()
        column.setSpacing(16)

        actions = Card()
        actions.body.addWidget(SectionTitle("快捷操作"))
        self.entry_button = PrimaryButton("记一笔")
        self.entry_button.clicked.connect(lambda: self.window.navigate("entry"))
        self.create_ledger_button = GhostButton("新建账本")
        self.create_ledger_button.clicked.connect(self._create_ledger)
        self.accept_invitation_button = GhostButton("接受邀请")
        self.accept_invitation_button.clicked.connect(self._accept_invitation)
        self.review_button = GhostButton("审核中心")
        self.review_button.clicked.connect(lambda: self.window.navigate("review"))
        stats_button = GhostButton("查询统计")
        stats_button.clicked.connect(lambda: self.window.navigate("stats"))
        actions.body.addWidget(self.entry_button)
        actions.body.addWidget(self.create_ledger_button)
        actions.body.addWidget(self.accept_invitation_button)
        actions.body.addWidget(self.review_button)
        actions.body.addWidget(stats_button)
        column.addWidget(actions)

        info = Card()
        info.body.addWidget(SectionTitle("账本信息"))
        member_row, self.member_value = self._info_row("成员数")
        role_row, self.role_value = self._info_row("我的角色")
        settlement_row, self.settlement_value = self._info_row("结算状态")
        info.body.addLayout(member_row)
        info.body.addLayout(role_row)
        info.body.addLayout(settlement_row)
        column.addWidget(info)
        column.addStretch(1)
        return column

    @staticmethod
    def _info_row(label: str) -> tuple[QHBoxLayout, QLabel]:
        row = QHBoxLayout()
        row.setSpacing(8)
        value = QLabel("—")
        value.setObjectName("H3")
        value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(muted(label))
        row.addStretch(1)
        row.addWidget(value)
        return row, value

    # ------------------------------------------------------------------ 刷新

    def refresh(self, **kwargs: Any) -> None:
        self._refresh_transfer_prompt()
        if not self.ledger_id:
            return
        self._refresh_stats()
        self._refresh_recent()
        self._refresh_side()

    def _refresh_transfer_prompt(self) -> None:
        """有待接受的账主转让时在顶部给出接受入口。"""
        transfers = self.guard_call(
            self.context.ledger.pending_transfers, self.user_id
        )
        self._pending_transfers = list(transfers or [])
        _clear_layout(self.transfer_rows)
        self.accept_transfer_buttons = []
        if not self._pending_transfers:
            self.transfer_card.hide()
            return
        self.transfer_label.setText(
            f"有 {len(self._pending_transfers)} 个账主转让待接受"
        )
        names = {
            card.ledger.ledger_id: card.ledger.name
            for card in getattr(self.window, "ledger_cards", [])
        }
        for transfer in self._pending_transfers:
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(muted(names.get(transfer.ledger_id, transfer.ledger_id)))
            row.addStretch(1)
            button = GhostButton("接受")
            button.clicked.connect(
                lambda _=False, item=transfer: self._accept_transfer(item)
            )
            row.addWidget(button)
            self.transfer_rows.addLayout(row)
            self.accept_transfer_buttons.append(button)
        self.transfer_card.show()

    def _transfer_ledger_name(self, transfer: OwnershipTransfer) -> str:
        for card in getattr(self.window, "ledger_cards", []):
            if card.ledger.ledger_id == transfer.ledger_id:
                return card.ledger.name
        return transfer.ledger_id

    def _accept_transfer(self, transfer: OwnershipTransfer) -> None:
        name = self._transfer_ledger_name(transfer)
        if not confirm(
            self,
            "接受账主转让",
            f"接受后你将成为「{name}」的账主，原来的账主降为管理员。确定接受？",
        ):
            return
        try:
            self.context.ledger.accept_transfer(self.user_id, transfer.transfer_id)
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self.window.reload_ledgers()
        self.window.set_ledger(transfer.ledger_id)
        self.refresh()
        show_toast(self, f"已接受「{name}」的账主转让")

    def _create_ledger(self) -> None:
        """新建个人或共享账本，成功后切到新账本。"""
        dialog = _CreateLedgerDialog(self)
        if dialog.exec() != _CreateLedgerDialog.DialogCode.Accepted:
            return
        try:
            ledger = self.context.ledger.create(
                self.user_id, dialog.name(), dialog.ledger_type()
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self.window.reload_ledgers()
        self.window.set_ledger(ledger.ledger_id)
        self.refresh()
        show_toast(self, f"已创建「{ledger.name}」")

    def _accept_invitation(self) -> None:
        """接受邀请码加入共享账本，成功后切到该账本。"""
        dialog = TextInputDialog("接受邀请", "邀请码", self)
        if dialog.exec() != TextInputDialog.DialogCode.Accepted:
            return
        token = dialog.value()
        if not token:
            show_error(self, "请输入邀请码")
            return
        try:
            member = self.context.ledger.accept_invitation(self.user_id, token)
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self.window.reload_ledgers()
        self.window.set_ledger(member.ledger_id)
        self.refresh()
        show_toast(self, "已加入账本")

    def _refresh_stats(self) -> None:
        month = today()
        summary = self.guard_call(
            self.context.query.personal_summary,
            self.user_id,
            self.ledger_id,
            month.year,
            month.month,
        )
        if summary is not None:
            self.expense_card.update_value(
                money_text(summary.net_consumption_cents),
                f"{month.year} 年 {month.month} 月，已扣除退款",
            )
            self.income_card.update_value(
                money_text(summary.income_cents), "工资、报销等收入"
            )

        cards = self.guard_call(self.context.budget.list, self.user_id, self.ledger_id)
        if cards:
            first = cards[0]
            remaining = first.budget.amount_cents - first.used_cents
            scope = BUDGET_SCOPE_TEXT.get(first.budget.scope, "预算")
            self.budget_card.update_value(
                money_text(remaining), f"{scope} · 已用 {first.percent}%"
            )
            self.budget_card.value_label.setStyleSheet(
                f"color:{PALETTE.danger};" if remaining < 0 else ""
            )
        else:
            self.budget_card.update_value("未设置", "在预算页新建一个")
            self.budget_card.value_label.setStyleSheet(
                f"color:{PALETTE.text_muted}; font-size:20px;"
            )

        pending = self.window.ledger_card.pending_count if self.window.ledger_card else 0
        self.pending_card.update_value(f"{pending} 件", "本账待审核与待更正")

    def _refresh_recent(self) -> None:
        rows = self.guard_call(
            self.context.query.query,
            self.user_id,
            self.ledger_id,
            QueryCondition(),
            8,
        )
        rows = rows or []
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            transaction = row.transaction
            self.table.setItem(index, 0, QTableWidgetItem(time_text(transaction.occurred_at)))
            self.table.setItem(index, 1, QTableWidgetItem(row.category_name))
            self.table.setItem(index, 2, QTableWidgetItem(transaction.note or "—"))
            amount = QLabel(money_text(transaction.amount_cents))
            amount.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            color = (
                PALETTE.success
                if transaction.direction is Direction.INCOME
                else PALETTE.text
            )
            amount.setStyleSheet(f"color:{color}; padding-right:12px;")
            self.table.setCellWidget(index, 3, amount)
            self.table.setCellWidget(index, 4, self._pill_cell(str(transaction.status)))
        has_rows = bool(rows)
        self.table.setVisible(has_rows)
        self.empty.setVisible(not has_rows)

    def _refresh_side(self) -> None:
        card = self.window.ledger_card
        self.member_value.setText(f"{card.member_count} 人" if card else "—")
        self.role_value.setText(role_text(self.window.role))
        view = self.guard_call(
            self.context.settlement.current, self.user_id, self.ledger_id
        )
        self.settlement_value.setText(view.status_text if view else "未生成方案")
        self.entry_button.setVisible(not self.window.is_exited and self.window.role is not None)
        self.review_button.setVisible(self.window.can_review)

    @staticmethod
    def _pill_cell(status: str) -> QWidget:
        holder = QWidget()
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(0)
        layout.addWidget(Pill(status))
        layout.addStretch(1)
        return holder


class _CreateLedgerDialog(BaseDialog):
    """新建账本弹窗：名称加个人/共享类型，校验失败在弹窗内提示。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("新建账本", parent, width=420)
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("例如：周末露营")
        self.name_input.setMinimumHeight(38)
        self.type_combo = QComboBox()
        self.type_combo.addItem("个人账本", LedgerType.PERSONAL.value)
        self.type_combo.addItem("共享账本", LedgerType.SHARED.value)
        self.type_combo.setMinimumHeight(38)
        self.error = QLabel("")
        self.error.setStyleSheet(f"color:{PALETTE.danger}; font-size:13px;")
        self.error.setWordWrap(True)
        self.error.hide()
        self.content.addWidget(QLabel("账本名称"))
        self.content.addWidget(self.name_input)
        self.content.addWidget(QLabel("账本类型"))
        self.content.addWidget(self.type_combo)
        self.content.addWidget(self.error)
        cancel = self.add_button("取消")
        ok = self.add_button("创建", primary=True)
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self._submit)

    def _submit(self) -> None:
        if not self.name_input.text().strip():
            self.error.setText("账本名称不能为空")
            self.error.show()
            return
        self.accept()

    def name(self) -> str:
        return self.name_input.text().strip()

    def ledger_type(self) -> LedgerType:
        return LedgerType(self.type_combo.currentData())


__all__ = ["HomePage"]
