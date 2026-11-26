"""成员与权限页：成员列表、邀请、角色调整、账主转让、移出与退出。"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ledger.app import AppContext
from ledger.core.enums import MemberStatus, Role
from ledger.core.errors import BusinessError
from ledger.services.views import MemberCard
from ledger.ui.main_window import member_status_text, role_text, time_text
from ledger.ui.pages.base import Page
from ledger.ui.theme import PALETTE
from ledger.ui.widgets import (
    BaseDialog,
    Card,
    DangerButton,
    DataTable,
    GhostButton,
    PrimaryButton,
    SectionTitle,
    TextInputDialog,
    confirm,
    muted,
    show_error,
    show_toast,
)

if TYPE_CHECKING:
    from ledger.ui.main_window import MainWindow

MEMBER_STATUS_STYLE: dict[MemberStatus, tuple[str, str]] = {
    MemberStatus.ACTIVE: (PALETTE.success, PALETTE.success_soft),
    MemberStatus.INVITED: (PALETTE.warning, PALETTE.warning_soft),
    MemberStatus.EXITED: (PALETTE.text_muted, PALETTE.neutral_soft),
    MemberStatus.REMOVED: (PALETTE.text_muted, PALETTE.neutral_soft),
}


class MembersPage(Page):
    """成员表与账主操作，危险动作都要二次确认。"""

    title = ""

    def __init__(self, context: AppContext, window: MainWindow) -> None:
        super().__init__(context, window)
        self.cards: list[MemberCard] = []
        self.outer.addWidget(self._build_member_card())
        self.outer.addWidget(self._build_exit_card())
        self.outer.addStretch(1)

    # ------------------------------------------------------------------ 布局

    def _build_member_card(self) -> Card:
        card = Card()
        header = QHBoxLayout()
        header.setSpacing(12)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(SectionTitle("成员列表"))
        titles.addWidget(muted("账主可以调整角色、转让账本或移出成员"))
        header.addLayout(titles)
        header.addStretch(1)
        self.invite_button = PrimaryButton("邀请成员")
        self.invite_button.clicked.connect(self._invite)
        header.addWidget(self.invite_button, 0, Qt.AlignmentFlag.AlignTop)
        card.body.addLayout(header)

        self.table = DataTable(["昵称", "角色", "状态", "加入时间"])
        header_view = self.table.horizontalHeader()
        header_view.setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 120)
        self.table.setColumnWidth(2, 110)
        self.table.setColumnWidth(3, 190)
        self.table.itemSelectionChanged.connect(self._sync_actions)
        card.body.addWidget(self.table)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.admin_button = GhostButton("设为管理员")
        self.admin_button.clicked.connect(lambda: self._set_role(Role.ADMIN))
        self.member_button = GhostButton("设为成员")
        self.member_button.clicked.connect(lambda: self._set_role(Role.MEMBER))
        self.transfer_button = GhostButton("转让账主")
        self.transfer_button.clicked.connect(self._transfer)
        self.remove_button = DangerButton("移出成员")
        self.remove_button.clicked.connect(self._remove)
        actions.addWidget(self.admin_button)
        actions.addWidget(self.member_button)
        actions.addWidget(self.transfer_button)
        actions.addStretch(1)
        actions.addWidget(self.remove_button)
        card.body.addLayout(actions)
        return card

    def _build_exit_card(self) -> Card:
        card = Card()
        row = QHBoxLayout()
        row.setSpacing(12)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(SectionTitle("退出账本"))
        titles.addWidget(muted("退出前会检查未结清往来与本人相关的未决事项"))
        row.addLayout(titles)
        row.addStretch(1)
        self.exit_button = DangerButton("退出账本")
        self.exit_button.clicked.connect(self._exit)
        row.addWidget(self.exit_button, 0, Qt.AlignmentFlag.AlignVCenter)
        card.body.addLayout(row)
        return card

    # ------------------------------------------------------------------ 刷新

    def refresh(self, **kwargs: Any) -> None:
        if not self.ledger_id:
            return
        cards = self.guard_call(
            self.context.ledger.members, self.user_id, self.ledger_id
        )
        self.cards = cards or []
        self.table.setFixedHeight(min(44 + 40 * len(self.cards), 480))
        self.table.setRowCount(len(self.cards))
        for index, card in enumerate(self.cards):
            member = card.member
            label = card.nickname + ("（我）" if card.is_self else "")
            name_item = QTableWidgetItem(label)
            name_item.setToolTip(card.phone_masked)
            self.table.setItem(index, 0, name_item)
            self.table.setItem(index, 1, QTableWidgetItem(role_text(member.role)))
            self.table.setCellWidget(index, 2, self._status_cell(member.status))
            self.table.setItem(index, 3, QTableWidgetItem(time_text(member.joined_at)))
        self._sync_permissions()
        self._sync_actions()

    def _sync_permissions(self) -> None:
        owner = self.window.is_owner and not self.window.is_exited
        personal = bool(
            self.window.ledger_card and self.window.ledger_card.ledger.is_personal()
        )
        self.invite_button.setVisible(owner and not personal)
        for button in (
            self.admin_button,
            self.member_button,
            self.transfer_button,
            self.remove_button,
        ):
            button.setVisible(owner)
        self.exit_button.setEnabled(not self.window.is_exited)

    def _sync_actions(self) -> None:
        card = self._selected()
        owner = self.window.is_owner and not self.window.is_exited
        manageable = (
            owner
            and card is not None
            and not card.is_self
            and card.member.status is MemberStatus.ACTIVE
            and card.member.role is not Role.OWNER
        )
        self.admin_button.setEnabled(
            bool(manageable and card and card.member.role is Role.MEMBER)
        )
        self.member_button.setEnabled(
            bool(manageable and card and card.member.role is Role.ADMIN)
        )
        self.transfer_button.setEnabled(bool(manageable))
        self.remove_button.setEnabled(bool(manageable))

    def _selected(self) -> MemberCard | None:
        index = self.table.selected_index()
        if 0 <= index < len(self.cards):
            return self.cards[index]
        return None

    @staticmethod
    def _status_cell(status: MemberStatus) -> QWidget:
        foreground, background = MEMBER_STATUS_STYLE.get(
            status, (PALETTE.text_secondary, PALETTE.neutral_soft)
        )
        label = QLabel(f" {member_status_text(status)} ")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setStyleSheet(
            f"color:{foreground}; background:{background}; border-radius:8px;"
            "padding:2px 8px; font-size:12px; font-weight:600;"
        )
        holder = QWidget()
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(0)
        layout.addWidget(label)
        layout.addStretch(1)
        return holder

    # ------------------------------------------------------------------ 邀请

    def _invite(self) -> None:
        dialog = TextInputDialog("邀请成员", "对方手机号", self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        phone = dialog.value()
        if not phone:
            show_error(self, "请输入手机号")
            return
        try:
            invitation = self.context.ledger.invite(
                self.user_id, self.ledger_id, phone
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        self._show_invitation(invitation.token, invitation.expires_at)
        self.refresh()

    def _show_invitation(self, token: str, expires_at: datetime | None) -> None:
        QApplication.clipboard().setText(token)
        dialog = BaseDialog("邀请已创建", self, width=460)
        dialog.content.addWidget(muted("邀请码已复制到剪贴板，发给对方即可"))
        code = QLineEdit(token)
        code.setReadOnly(True)
        code.setMinimumHeight(38)
        dialog.content.addWidget(code)
        dialog.content.addWidget(muted(f"有效期至 {time_text(expires_at)}"))
        ok = dialog.add_button("知道了", primary=True)
        ok.clicked.connect(dialog.accept)
        dialog.exec()

    # ------------------------------------------------------------------ 账主操作

    def _set_role(self, role: Role) -> None:
        card = self._selected()
        if card is None:
            return
        label = "管理员" if role is Role.ADMIN else "普通成员"
        if not confirm(self, "调整角色", f"把「{card.nickname}」设为{label}？"):
            return
        try:
            self.context.ledger.set_role(
                self.user_id, self.ledger_id, card.member.member_id, role
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        show_toast(self.window, f"已设为{label}")
        self.refresh()
        self.window.refresh_nav()

    def _transfer(self) -> None:
        card = self._selected()
        if card is None:
            return
        if not confirm(
            self,
            "转让账主",
            f"转让后你将成为管理员，「{card.nickname}」成为账主。对方接受后才会生效。",
        ):
            return
        try:
            self.context.ledger.request_transfer(
                self.user_id, self.ledger_id, card.member.member_id
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        show_toast(self.window, "转让请求已发出，等待对方接受")
        self.refresh()

    def _remove(self) -> None:
        card = self._selected()
        if card is None:
            return
        if not confirm(
            self,
            "移出成员",
            f"确定把「{card.nickname}」移出账本？历史记录会保留，对方不能再访问。",
        ):
            return
        try:
            self.context.ledger.remove(
                self.user_id, self.ledger_id, card.member.member_id
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        show_toast(self.window, "成员已移出")
        self.refresh()
        self.window.refresh_nav()

    # ------------------------------------------------------------------ 退出

    def _exit(self) -> None:
        try:
            result = self.context.ledger.check_exit(self.user_id, self.ledger_id)
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        if not result.passed:
            blockers = "\n".join(f"· {item}" for item in result.blockers)
            show_error(self, f"退出前需要先处理以下事项：\n{blockers}")
            return
        if not confirm(
            self,
            "退出账本",
            "退出后只能查看本人参与的旧账，且不能再记账。确定退出吗？",
        ):
            return
        try:
            self.context.ledger.exit(self.user_id, self.ledger_id)
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        show_toast(self.window, "已退出账本")
        self.window.logout()


__all__ = ["MembersPage"]
