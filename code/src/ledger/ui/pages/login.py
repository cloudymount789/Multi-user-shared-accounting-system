"""登录与注册页：左侧品牌渐变区，右侧白色表单卡。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
)

from ledger.app import AppContext
from ledger.core.errors import BusinessError
from ledger.services.identity_service import PASSWORD_MIN_LENGTH
from ledger.ui.pages.base import Page
from ledger.ui.theme import PALETTE
from ledger.ui.widgets import Card, Field, LinkButton, PrimaryButton, muted

if TYPE_CHECKING:
    from ledger.ui.main_window import MainWindow

FEATURES: tuple[str, ...] = (
    "多人一起记账，分摊自动算清",
    "提交、审核、退款、结算一条链路",
    "每笔操作留痕，账目随时可查",
)
DEMO_HINT = "演示账号：13800000001 · 密码 Passw0rd!"


class LoginPage(Page):
    """手机号加密码登录，注册态增加昵称与确认密码。"""

    title = ""

    def __init__(self, context: AppContext, window: MainWindow) -> None:
        super().__init__(context, window)
        self.outer.setContentsMargins(0, 0, 0, 0)
        self.outer.setSpacing(0)
        self.mode = "login"

        split = QHBoxLayout()
        split.setContentsMargins(0, 0, 0, 0)
        split.setSpacing(0)
        split.addWidget(self._build_hero(), 5)
        split.addWidget(self._build_form_pane(), 6)
        self.outer.addLayout(split)
        self._apply_mode()

    # ------------------------------------------------------------------ 左侧品牌区

    def _build_hero(self) -> QFrame:
        hero = QFrame()
        hero.setObjectName("LoginHero")
        hero.setMinimumWidth(420)
        hero.setStyleSheet(
            "QFrame#LoginHero {"
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:1,"
            f" stop:0 {PALETTE.primary_hover}, stop:0.55 {PALETTE.primary}, stop:1 #60A5FA);"
            "}"
        )
        layout = QVBoxLayout(hero)
        layout.setContentsMargins(64, 56, 64, 44)
        layout.setSpacing(0)
        layout.addStretch(1)

        brand = QLabel("共享账本")
        brand.setStyleSheet("color:#FFFFFF; font-size:34px; font-weight:700;")
        layout.addWidget(brand)
        slogan = QLabel("把一起花的钱算清楚")
        slogan.setStyleSheet("color:rgba(255,255,255,0.92); font-size:17px;")
        layout.addWidget(slogan)
        layout.addSpacing(40)

        for feature in FEATURES:
            row = QHBoxLayout()
            row.setSpacing(10)
            dot = QLabel("●")
            dot.setStyleSheet("color:rgba(255,255,255,0.7); font-size:9px;")
            dot.setAlignment(Qt.AlignmentFlag.AlignTop)
            text = QLabel(feature)
            text.setStyleSheet("color:rgba(255,255,255,0.92); font-size:14px;")
            row.addWidget(dot)
            row.addWidget(text, 1)
            layout.addLayout(row)
            layout.addSpacing(16)

        layout.addStretch(1)
        footer = QLabel("软件工程实验三 · 桌面记账应用")
        footer.setStyleSheet("color:rgba(255,255,255,0.66); font-size:12px;")
        layout.addWidget(footer)
        return hero

    # ------------------------------------------------------------------ 右侧表单

    def _build_form_pane(self) -> QFrame:
        pane = QFrame()
        pane.setObjectName("LoginPane")
        pane.setStyleSheet(f"QFrame#LoginPane {{ background: {PALETTE.background}; }}")
        outside = QVBoxLayout(pane)
        outside.setContentsMargins(48, 40, 48, 40)
        outside.setSpacing(0)
        outside.addStretch(1)

        card = Card(padding=28, spacing=14)
        card.setFixedWidth(380)
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(40)
        shadow.setOffset(0, 12)
        shadow.setColor(QColor(15, 23, 42, 38))
        card.setGraphicsEffect(shadow)

        self.heading = QLabel("登录")
        self.heading.setObjectName("H1")
        self.subheading = muted("用手机号进入你的账本")
        card.body.addWidget(self.heading)
        card.body.addWidget(self.subheading)
        card.body.addSpacing(4)

        self.phone_input = self._line_edit("11 位手机号")
        self.phone_input.setMaxLength(11)
        self.password_input = self._line_edit("至少 6 位")
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.nickname_input = self._line_edit("用于成员列表展示")
        self.confirm_input = self._line_edit("再输入一次密码")
        self.confirm_input.setEchoMode(QLineEdit.EchoMode.Password)

        self.phone_field = Field("手机号", self.phone_input)
        self.password_field = Field("密码", self.password_input)
        self.nickname_field = Field("昵称", self.nickname_input)
        self.confirm_field = Field("确认密码", self.confirm_input)
        card.body.addWidget(self.phone_field)
        card.body.addWidget(self.password_field)
        card.body.addWidget(self.nickname_field)
        card.body.addWidget(self.confirm_field)

        self.error_label = QLabel("")
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(f"color:{PALETTE.danger}; font-size:12px;")
        self.error_label.setVisible(False)
        card.body.addWidget(self.error_label)

        self.submit = PrimaryButton("登录")
        self.submit.setMinimumHeight(40)
        self.submit.clicked.connect(self._submit)
        card.body.addWidget(self.submit)

        switch_row = QHBoxLayout()
        switch_row.setSpacing(4)
        self.switch_hint = muted("没有账号？")
        self.switch_button = LinkButton("立即注册")
        self.switch_button.clicked.connect(self._toggle_mode)
        switch_row.addStretch(1)
        switch_row.addWidget(self.switch_hint)
        switch_row.addWidget(self.switch_button)
        switch_row.addStretch(1)
        card.body.addLayout(switch_row)

        demo = QLabel(DEMO_HINT)
        demo.setObjectName("Muted")
        demo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        demo.setStyleSheet(f"color:{PALETTE.text_muted}; font-size:12px;")
        card.body.addWidget(demo)

        self.password_input.returnPressed.connect(self._submit)
        self.confirm_input.returnPressed.connect(self._submit)
        outside.addWidget(card, 0, Qt.AlignmentFlag.AlignHCenter)
        outside.addStretch(1)
        return pane

    @staticmethod
    def _line_edit(placeholder: str) -> QLineEdit:
        field = QLineEdit()
        field.setPlaceholderText(placeholder)
        field.setMinimumHeight(38)
        field.setClearButtonEnabled(True)
        return field

    # ------------------------------------------------------------------ 状态与提交

    def _toggle_mode(self) -> None:
        self.mode = "register" if self.mode == "login" else "login"
        self._apply_mode()

    def _apply_mode(self) -> None:
        register = self.mode == "register"
        self.heading.setText("注册" if register else "登录")
        self.subheading.setText(
            "注册后自动拥有一个个人账本" if register else "用手机号进入你的账本"
        )
        self.nickname_field.setVisible(register)
        self.confirm_field.setVisible(register)
        self.submit.setText("创建账号" if register else "登录")
        self.switch_hint.setText("已有账号？" if register else "没有账号？")
        self.switch_button.setText("返回登录" if register else "立即注册")
        self._set_error("")
        self.phone_input.setFocus()

    def _submit(self) -> None:
        phone = self.phone_input.text().strip()
        password = self.password_input.text()
        if not phone:
            self._set_error("请输入手机号")
            self.phone_input.setFocus()
            return
        if not (phone.isdigit() and len(phone) == 11):
            self._set_error("手机号应为 11 位数字")
            self.phone_input.setFocus()
            return
        if not password:
            self._set_error("请输入密码")
            self.password_input.setFocus()
            return
        if self.mode == "register":
            self._submit_register(phone, password)
        else:
            self._submit_login(phone, password)

    def _submit_login(self, phone: str, password: str) -> None:
        self._set_busy(True)
        try:
            session, user = self.context.identity.login(phone, password)
        except BusinessError as exc:
            self._set_error(exc.message)
            return
        finally:
            self._set_busy(False)
        self._clear_inputs()
        self.window.enter_shell(session, user)

    def _submit_register(self, phone: str, password: str) -> None:
        nickname = self.nickname_input.text().strip()
        if not nickname:
            self._set_error("请输入昵称")
            self.nickname_input.setFocus()
            return
        if len(password) < PASSWORD_MIN_LENGTH:
            self._set_error(f"密码长度不能少于 {PASSWORD_MIN_LENGTH} 位")
            self.password_input.setFocus()
            return
        if password != self.confirm_input.text():
            self._set_error("两次输入的密码不一致")
            self.confirm_input.setFocus()
            return

        self._set_busy(True)
        try:
            self.context.identity.register(phone, password, nickname)
        except BusinessError as exc:
            self._set_error(exc.message)
            return
        finally:
            self._set_busy(False)

        try:
            session, user = self.context.identity.login(phone, password)
        except BusinessError:
            self._clear_inputs()
            self.mode = "register"
            self._toggle_mode()
            self._set_error("注册成功，请使用新账号登录")
            return
        self._clear_inputs()
        self.window.enter_shell(session, user)

    def _set_busy(self, busy: bool) -> None:
        self.submit.setEnabled(not busy)
        if busy:
            self.submit.setText("提交中…")
        else:
            self.submit.setText("创建账号" if self.mode == "register" else "登录")

    def _set_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))

    def _clear_inputs(self) -> None:
        self.phone_input.clear()
        self.password_input.clear()
        self.nickname_input.clear()
        self.confirm_input.clear()

    def refresh(self, **kwargs: Any) -> None:
        """回到登录页时清空输入、复位为登录态。"""
        if self.mode != "login":
            self._toggle_mode()
        self._clear_inputs()
        self._set_error("")
        self.phone_input.setFocus()


__all__ = ["LoginPage"]
