"""通用界面控件：圆角卡片、按钮、状态标签、表格、弹窗与提示。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ledger.ui.theme import PALETTE, apply_theme, money_text, status_meta


class Card(QFrame):
    """白底、细边框、圆角的内容卡片。"""

    def __init__(self, parent: QWidget | None = None, padding: int = 20, spacing: int = 12) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(padding, padding, padding, padding)
        self.body.setSpacing(spacing)


class StatCard(Card):
    """首页统计卡：标题、数值、辅助说明。"""

    def __init__(self, title: str, value: str = "¥0.00", hint: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent, padding=18, spacing=6)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("Secondary")
        self.value_label = QLabel(value)
        self.value_label.setObjectName("Money")
        self.hint_label = QLabel(hint)
        self.hint_label.setObjectName("Muted")
        self.body.addWidget(self.title_label)
        self.body.addWidget(self.value_label)
        self.body.addWidget(self.hint_label)
        self.setMinimumHeight(118)

    def update_value(self, value: str, hint: str = "") -> None:
        self.value_label.setText(value)
        self.hint_label.setText(hint)


class Pill(QLabel):
    """状态标签：颜色加文字，不只靠颜色区分。"""

    def __init__(self, status: str = "PENDING_REVIEW", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_status(status)

    def set_status(self, status: str) -> None:
        text, fg, bg = status_meta(status)
        self.setText(f" {text} ")
        self.setStyleSheet(
            f"color:{fg}; background:{bg}; border-radius:8px; padding:2px 8px; font-size:12px; font-weight:600;"
        )


class SectionTitle(QLabel):
    """卡片内的分区标题。"""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("H3")


class PrimaryButton(QPushButton):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("Primary")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(38)


class GhostButton(QPushButton):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(38)


class DangerButton(QPushButton):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("Danger")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(38)


class LinkButton(QPushButton):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("Link")
        self.setCursor(Qt.CursorShape.PointingHandCursor)


class Field(QWidget):
    """带标题的输入行。"""

    def __init__(
        self,
        label: str,
        widget: QWidget,
        hint: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        title = QLabel(label)
        title.setObjectName("Secondary")
        layout.addWidget(title)
        layout.addWidget(widget)
        self.hint = QLabel(hint)
        self.hint.setObjectName("Muted")
        self.hint.setVisible(bool(hint))
        layout.addWidget(self.hint)


class DataTable(QTableWidget):
    """只读数据表，统一表头、行高与空态。"""

    def __init__(self, headers: Sequence[str], parent: QWidget | None = None) -> None:
        super().__init__(0, len(headers), parent)
        self.setHorizontalHeaderLabels(list(headers))
        self.verticalHeader().setVisible(False)
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.horizontalHeader().setHighlightSections(False)
        self.verticalHeader().setDefaultSectionSize(40)

    def set_rows(self, rows: Sequence[Sequence[Any]]) -> None:
        self.setRowCount(len(rows))
        for r, values in enumerate(rows):
            for c, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if c == 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                else:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                self.setItem(r, c, item)

    def selected_index(self) -> int:
        rows = self.selectionModel().selectedRows() if self.selectionModel() else []
        return rows[0].row() if rows else -1


class EmptyState(QWidget):
    """空态：一句说明加一个可执行按钮。"""

    def __init__(
        self,
        message: str,
        action: str = "",
        on_action: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(10)
        icon = QLabel("○")
        icon.setStyleSheet(f"color:{PALETTE.text_muted}; font-size:32px;")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text = QLabel(message)
        text.setObjectName("Muted")
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(icon)
        layout.addWidget(text)
        if action and on_action:
            button = GhostButton(action)
            button.clicked.connect(on_action)
            row = QHBoxLayout()
            row.addStretch(1)
            row.addWidget(button)
            row.addStretch(1)
            layout.addLayout(row)


class BaseDialog(QDialog):
    """统一风格的弹窗基类：标题、内容区、底部按钮。"""

    def __init__(self, title: str, parent: QWidget | None = None, width: int = 460) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(width)
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(24, 22, 24, 20)
        self.outer.setSpacing(14)
        title_label = QLabel(title)
        title_label.setObjectName("H2")
        self.outer.addWidget(title_label)
        self.content = QVBoxLayout()
        self.content.setSpacing(10)
        self.outer.addLayout(self.content)
        self.footer = QHBoxLayout()
        self.footer.addStretch(1)
        self.outer.addLayout(self.footer)

    def add_button(self, text: str, primary: bool = False) -> QPushButton:
        button = PrimaryButton(text) if primary else GhostButton(text)
        self.footer.addWidget(button)
        return button


class TextInputDialog(BaseDialog):
    """单行文本输入弹窗，用于驳回原因、取消原因、邀请手机号等。"""

    def __init__(self, title: str, label: str, parent: QWidget | None = None, password: bool = False) -> None:
        super().__init__(title, parent)
        self.input = QLineEdit()
        if password:
            self.input.setEchoMode(QLineEdit.EchoMode.Password)
        self.input.setMinimumHeight(38)
        self.content.addWidget(QLabel(label))
        self.content.addWidget(self.input)
        self.cancel_button = self.add_button("取消")
        self.ok_button = self.add_button("确定", primary=True)
        self.cancel_button.clicked.connect(self.reject)
        self.ok_button.clicked.connect(self.accept)

    def value(self) -> str:
        return self.input.text().strip()


def confirm(parent: QWidget, title: str, message: str) -> bool:
    """二次确认弹窗。"""
    dialog = BaseDialog(title, parent, width=380)
    label = QLabel(message)
    label.setWordWrap(True)
    dialog.content.addWidget(label)
    cancel = dialog.add_button("取消")
    ok = dialog.add_button("确定", primary=True)
    cancel.clicked.connect(dialog.reject)
    ok.clicked.connect(dialog.accept)
    return dialog.exec() == QDialog.DialogCode.Accepted


def show_error(parent: QWidget, message: str) -> None:
    """错误提示：红色文字弹窗，不用系统图标。"""
    dialog = BaseDialog("操作未完成", parent, width=400)
    label = QLabel(message)
    label.setWordWrap(True)
    label.setStyleSheet(f"color:{PALETTE.danger};")
    dialog.content.addWidget(label)
    ok = dialog.add_button("知道了", primary=True)
    ok.clicked.connect(dialog.accept)
    dialog.exec()


def show_toast(parent: QWidget, message: str, kind: str = "success") -> None:
    """底部浮动提示，2.6 秒后自动消失。"""
    window = parent.window()
    colors = {"success": PALETTE.success, "error": PALETTE.danger, "info": PALETTE.primary}
    toast = QLabel(message, window)
    toast.setStyleSheet(
        f"background:{colors.get(kind, PALETTE.primary)}; color:white; border-radius:10px;"
        "padding:10px 18px; font-size:13px;"
    )
    toast.adjustSize()
    x = (window.width() - toast.width()) // 2
    y = window.height() - toast.height() - 36
    toast.move(x, y)
    toast.show()
    toast.raise_()
    QTimer.singleShot(2600, toast.deleteLater)


def heading(text: str, level: int = 2) -> QLabel:
    label = QLabel(text)
    label.setObjectName("H1" if level == 1 else "H2")
    return label


def muted(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("Muted")
    return label


def money_label(cents: int, small: bool = False, sign: bool = False) -> QLabel:
    label = QLabel(money_text(cents, sign=sign))
    label.setObjectName("MoneySmall" if small else "Money")
    if cents < 0:
        label.setStyleSheet(f"color:{PALETTE.danger};")
    return label


def stretch_row(*widgets: QWidget, spacing: int = 12) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(spacing)
    for widget in widgets:
        row.addWidget(widget)
    return row


def bold(label: QLabel) -> QLabel:
    font = QFont(label.font())
    font.setBold(True)
    label.setFont(font)
    return label


APP: QApplication | None = None


def ensure_app() -> QApplication:
    """测试与截图脚本共用的 QApplication 单例，启动时强制亮色。"""
    global APP  # pylint: disable=global-statement
    if APP is None:
        APP = QApplication.instance() or QApplication([])
        apply_theme(APP)
    return APP
