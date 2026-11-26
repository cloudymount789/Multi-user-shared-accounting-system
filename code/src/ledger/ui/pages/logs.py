"""操作日志页：时间、操作者、对象与结果筛选，行详情弹窗。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

from PySide6.QtCore import QDate
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QTextEdit,
    QWidget,
)

from ledger.core.enums import Role
from ledger.core.errors import BusinessError
from ledger.domain.readmodel import OperationLog
from ledger.services.views import MemberCard
from ledger.ui.pages.base import Page
from ledger.ui.theme import PALETTE
from ledger.ui.widgets import (
    BaseDialog,
    Card,
    DataTable,
    Field,
    PrimaryButton,
    SectionTitle,
    muted,
)

_ACTION_TEXT = {
    "CREATE": "新增",
    "CREATE_LEDGER": "创建账本",
    "UPDATE": "修改",
    "DELETE": "删除",
    "SUBMIT": "提交",
    "APPROVE": "审核通过",
    "REJECT": "审核驳回",
    "WITHDRAW": "撤回",
    "RESUBMIT": "修改重提",
    "CORRECT": "申请更正",
    "VOID": "申请作废",
    "LOCK": "锁定方案",
    "CANCEL": "取消方案",
    "REGISTER": "注册账号",
    "CONFIRM": "确认收款",
    "ADJUST": "登记差额",
    "BUDGET_CREATE": "新建预算",
    "BUDGET_UPDATE": "修改预算额度",
    "BUDGET_UPDATE_DATES": "修改预算日期",
    "BUDGET_DISABLE": "停用预算",
    "DATA_EXPORT": "导出数据",
    "INVITE": "邀请成员",
    "ACCEPT_INVITATION": "接受邀请",
    "SET_ROLE": "调整角色",
    "TRANSFER_OWNER": "转让账主",
    "EXIT_LEDGER": "退出账本",
    "REMOVE_MEMBER": "移出成员",
    "LOGIN": "登录",
    "LOGOUT": "退出登录",
    "UPDATE_NICKNAME": "修改昵称",
}
_TARGET_TEXT = {
    "TRANSACTION": "收支",
    "REFUND": "退款",
    "BUDGET": "预算",
    "SETTLEMENT": "结算方案",
    "REPAYMENT": "还款",
    "MEMBER": "成员",
    "LEDGER": "账本",
    "USER": "用户",
    "EXPORT": "导出",
    "BALANCE_ADJUSTMENT": "往来差额",
    "SESSION": "会话",
}
_TARGET_OPTIONS = (
    "TRANSACTION",
    "REFUND",
    "BUDGET",
    "SETTLEMENT",
    "REPAYMENT",
    "BALANCE_ADJUSTMENT",
    "MEMBER",
    "LEDGER",
    "USER",
    "EXPORT",
)
_RESULT_OPTIONS = (("SUCCESS", "成功"), ("FAILED", "失败"))


class LogsPage(Page):
    """操作日志查询（REQ-022）。"""

    title = "日志"
    subtitle = "查看账本内的关键操作与前后值"

    def __init__(self, context, window) -> None:
        super().__init__(context, window)
        self._logs: list[OperationLog] = []
        self._members: list[MemberCard] = []
        self._names: dict[str, str] = {}
        self._loaded_ledger_id: str | None = None

        self._build_filters()
        table_card = Card()
        header = QHBoxLayout()
        header.addWidget(SectionTitle("操作记录"))
        header.addStretch(1)
        self.count_hint = muted("")
        header.addWidget(self.count_hint)
        table_card.body.addLayout(header)
        self.log_table = DataTable(["时间", "操作者", "动作", "对象", "结果"])
        self.log_table.cellClicked.connect(self._show_detail)
        table_card.body.addWidget(self.log_table, 1)
        self.outer.addWidget(table_card, 1)

    def _build_filters(self) -> None:
        card = Card()
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(12)

        today = date.today()
        self.start_edit = QDateEdit(QDate(today.year, today.month, today.day))
        self.start_edit.setDate(
            QDate.fromString(
                (today - timedelta(days=30)).isoformat(), "yyyy-MM-dd"
            )
        )
        self.start_edit.setCalendarPopup(True)
        self.start_edit.setDisplayFormat("yyyy-MM-dd")
        self.start_edit.setMinimumHeight(38)
        self.end_edit = QDateEdit(QDate(today.year, today.month, today.day))
        self.end_edit.setCalendarPopup(True)
        self.end_edit.setDisplayFormat("yyyy-MM-dd")
        self.end_edit.setMinimumHeight(38)

        self.actor_combo = QComboBox()
        self.actor_combo.setMinimumHeight(38)
        self.actor_combo.addItem("全部操作者", None)

        self.target_combo = QComboBox()
        self.target_combo.setMinimumHeight(38)
        self.target_combo.addItem("全部对象", None)
        for value in _TARGET_OPTIONS:
            self.target_combo.addItem(_TARGET_TEXT[value], value)

        self.result_combo = QComboBox()
        self.result_combo.setMinimumHeight(38)
        self.result_combo.addItem("全部结果", None)
        for value, text in _RESULT_OPTIONS:
            self.result_combo.addItem(text, value)

        self.query_button = PrimaryButton("查询")
        self.query_button.clicked.connect(self.refresh)
        action_box = QWidget()
        action_layout = QHBoxLayout(action_box)
        action_layout.setContentsMargins(0, 22, 0, 0)
        action_layout.addWidget(self.query_button)
        action_layout.addStretch(1)

        grid.addWidget(Field("开始日期", self.start_edit), 0, 0)
        grid.addWidget(Field("结束日期", self.end_edit), 0, 1)
        grid.addWidget(Field("操作者", self.actor_combo), 0, 2)
        grid.addWidget(Field("对象类型", self.target_combo), 0, 3)
        grid.addWidget(Field("结果", self.result_combo), 0, 4)
        grid.addWidget(action_box, 0, 5)
        for column in range(5):
            grid.setColumnStretch(column, 1)
        card.body.addLayout(grid)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet(f"color:{PALETTE.danger}; font-size:13px;")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        card.body.addWidget(self.error_label)

        self.member_hint = muted("普通成员只能看到本人相关的操作日志")
        self.member_hint.hide()
        card.body.addWidget(self.member_hint)
        self.outer.addWidget(card)

    # ------------------------------------------------------------------ 数据
    def refresh(self, **kwargs: Any) -> None:
        """按筛选条件查询日志。"""
        self._load_members()
        start = self.start_edit.date().toPython()
        end = self.end_edit.date().toPython()
        if start > end:
            self._set_error("开始日期不能晚于结束日期")
            self._logs = []
            self.log_table.setRowCount(0)
            self.count_hint.setText("条件不合法")
            return
        self._clear_error()

        actor_filter = self.actor_combo.currentData()
        target_type = self.target_combo.currentData()
        result = self.result_combo.currentData()
        try:
            logs = self.context.audit.query(
                self.user_id,
                self.ledger_id,
                date_from=start,
                date_to=end,
                actor_filter=actor_filter,
                target_type=target_type,
                result=result,
            )
        except BusinessError as exc:
            self._set_error(exc.message)
            self._logs = []
            self.log_table.setRowCount(0)
            self.count_hint.setText("查询失败")
            return
        self._logs = list(logs)
        self.log_table.set_rows([self._log_row(log) for log in self._logs])
        self._paint_results()
        self.count_hint.setText(f"共 {len(self._logs)} 条")

    def _load_members(self) -> None:
        """加载成员用于操作者下拉与昵称显示。"""
        try:
            self._members = self.context.ledger.members(
                self.user_id, self.ledger_id
            )
        except BusinessError as exc:
            self._set_error(exc.message)
            self._members = []
        self._names = {
            card.member.user_id: card.nickname for card in self._members
        }
        if self._loaded_ledger_id != self.ledger_id:
            self._loaded_ledger_id = self.ledger_id
            self.actor_combo.setCurrentIndex(0)
        self.actor_combo.blockSignals(True)
        current = self.actor_combo.currentData()
        self.actor_combo.clear()
        self.actor_combo.addItem("全部操作者", None)
        for card in self._members:
            self.actor_combo.addItem(card.nickname, card.member.user_id)
        index = self.actor_combo.findData(current)
        self.actor_combo.setCurrentIndex(max(index, 0))
        self.actor_combo.blockSignals(False)

        privileged = self._role() in (Role.OWNER, Role.ADMIN)
        self.actor_combo.setEnabled(privileged)
        if privileged:
            self.member_hint.hide()
        else:
            self.actor_combo.setCurrentIndex(0)
            self.member_hint.show()

    def _role(self) -> Role | None:
        try:
            return Role(str(self.window.role))
        except ValueError:
            return None

    def _log_row(self, log: OperationLog) -> list[str]:
        actor = self._names.get(log.actor_id, log.actor_id)
        target_label = _TARGET_TEXT.get(log.target_type, log.target_type or "—")
        target = (
            f"{target_label} · {log.target_id[:8]}"
            if log.target_id
            else target_label
        )
        action = _ACTION_TEXT.get(log.action, log.action)
        if log.action == "REGISTER" and log.target_type == "REPAYMENT":
            action = "登记还款"
        return [
            log.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            actor,
            action,
            target,
            "成功" if log.result == "SUCCESS" else "失败",
        ]

    def _paint_results(self) -> None:
        """结果列用颜色区分，同时保留文字。"""
        for row, log in enumerate(self._logs):
            item = self.log_table.item(row, 4)
            if item is None:
                continue
            color = PALETTE.success if log.result == "SUCCESS" else PALETTE.danger
            item.setForeground(QBrush(QColor(color)))

    # ------------------------------------------------------------------ 详情
    def _show_detail(self, row: int, _column: int) -> None:
        if row < 0 or row >= len(self._logs):
            return
        log = self._logs[row]
        dialog = _LogDetailDialog(
            log, self._names.get(log.actor_id, log.actor_id), self
        )
        dialog.exec()

    def _set_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))

    def _clear_error(self) -> None:
        if self.error_label.isVisible() or self.error_label.text():
            self.error_label.clear()
            self.error_label.hide()


def _pretty(raw: str | None) -> str:
    """格式化前后值 JSON，解析失败时保留原文。"""
    if not raw:
        return "（无）"
    try:
        return json.dumps(json.loads(raw), ensure_ascii=False, indent=2)
    except (json.JSONDecodeError, TypeError):
        return raw


class _LogDetailDialog(BaseDialog):
    """日志详情：前后值、原因与 traceId。"""

    def __init__(
        self, log: OperationLog, actor_name: str, parent: QWidget | None = None
    ) -> None:
        super().__init__("日志详情", parent, width=560)
        target = f"{log.target_type or '—'} · {log.target_id or '—'}"
        for label, value in (
            ("时间", log.created_at.strftime("%Y-%m-%d %H:%M:%S")),
            ("操作者", actor_name),
            ("动作", _ACTION_TEXT.get(log.action, log.action)),
            ("对象", target),
            ("结果", "成功" if log.result == "SUCCESS" else "失败"),
            ("原因", log.reason or "—"),
            ("traceId", log.trace_id or "—"),
        ):
            row = QHBoxLayout()
            name = QLabel(label)
            name.setObjectName("Muted")
            name.setMinimumWidth(64)
            value_label = QLabel(str(value))
            value_label.setWordWrap(True)
            row.addWidget(name)
            row.addWidget(value_label, 1)
            self.content.addLayout(row)

        self.content.addWidget(QLabel("前值"))
        before = QTextEdit()
        before.setReadOnly(True)
        before.setPlainText(_pretty(log.before))
        before.setMinimumHeight(110)
        self.content.addWidget(before)

        self.content.addWidget(QLabel("后值"))
        after = QTextEdit()
        after.setReadOnly(True)
        after.setPlainText(_pretty(log.after))
        after.setMinimumHeight(110)
        self.content.addWidget(after)

        ok = self.add_button("关闭", primary=True)
        ok.clicked.connect(self.accept)
