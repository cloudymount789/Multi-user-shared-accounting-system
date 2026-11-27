"""亮色主题：颜色、字号、圆角与全局样式表。"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class Palette:
    """界面配色，蓝色主色，浅灰背景，白色卡片。"""

    primary: str = "#2563EB"
    primary_hover: str = "#1D4ED8"
    primary_soft: str = "#EFF6FF"
    background: str = "#F4F6FB"
    surface: str = "#FFFFFF"
    surface_alt: str = "#F9FAFB"
    border: str = "#E6EAF2"
    border_strong: str = "#D8DEE9"
    text: str = "#0F172A"
    text_secondary: str = "#475569"
    text_muted: str = "#94A3B8"
    success: str = "#15803D"
    success_soft: str = "#DCFCE7"
    warning: str = "#B45309"
    warning_soft: str = "#FEF3C7"
    danger: str = "#DC2626"
    danger_soft: str = "#FEE2E2"
    info_soft: str = "#DBEAFE"
    neutral_soft: str = "#F1F5F9"


PALETTE = Palette()


def light_palette() -> QPalette:
    """显式构造亮色调色板。

    系统处于深色模式时，Qt 会把窗口、菜单、弹出列表的默认底色切成深色，
    只写 QSS 无法覆盖 QMenu、QComboBox 弹出层、QScrollArea 视口等控件，
    因此启动时统一设置调色板，保证界面始终是亮色（Windows 深色模式下尤其必要）。
    """
    colors = {
        QPalette.ColorRole.Window: PALETTE.background,
        QPalette.ColorRole.WindowText: PALETTE.text,
        QPalette.ColorRole.Base: PALETTE.surface,
        QPalette.ColorRole.AlternateBase: PALETTE.surface_alt,
        QPalette.ColorRole.ToolTipBase: PALETTE.surface,
        QPalette.ColorRole.ToolTipText: PALETTE.text,
        QPalette.ColorRole.Text: PALETTE.text,
        QPalette.ColorRole.Button: PALETTE.surface,
        QPalette.ColorRole.ButtonText: PALETTE.text,
        QPalette.ColorRole.BrightText: PALETTE.danger,
        QPalette.ColorRole.Highlight: PALETTE.primary,
        QPalette.ColorRole.HighlightedText: "#FFFFFF",
        QPalette.ColorRole.Link: PALETTE.primary,
        QPalette.ColorRole.PlaceholderText: PALETTE.text_muted,
        QPalette.ColorRole.Light: "#FFFFFF",
        QPalette.ColorRole.Midlight: PALETTE.border,
        QPalette.ColorRole.Mid: PALETTE.border_strong,
        QPalette.ColorRole.Dark: "#CBD5E1",
        QPalette.ColorRole.Shadow: PALETTE.text_muted,
    }
    palette = QPalette()
    for role, color in colors.items():
        palette.setColor(role, QColor(color))
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(PALETTE.text_muted))
    return palette


def apply_theme(app: QApplication) -> None:
    """把 Fusion 风格、亮色调色板与全局 QSS 一起应用到应用实例。"""
    app.setStyle("Fusion")
    app.setPalette(light_palette())
    hints = app.styleHints()
    setter = getattr(hints, "setColorScheme", None)
    if setter is not None:
        try:
            setter(Qt.ColorScheme.Light)
        except (RuntimeError, TypeError):
            pass
    app.setStyleSheet(APP_QSS)

FONT_FAMILY = '"Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif'

STATUS_STYLE: dict[str, tuple[str, str, str]] = {
    "PENDING_REVIEW": ("待审核", PALETTE.warning, PALETTE.warning_soft),
    "EFFECTIVE": ("已生效", PALETTE.success, PALETTE.success_soft),
    "REJECTED": ("已驳回", PALETTE.danger, PALETTE.danger_soft),
    "WITHDRAWN": ("已撤回", PALETTE.text_muted, PALETTE.neutral_soft),
    "VOIDED": ("已作废", PALETTE.text_muted, PALETTE.neutral_soft),
    "DRAFT": ("草稿", PALETTE.text_secondary, PALETTE.neutral_soft),
    "LOCKED": ("已锁定", PALETTE.primary, PALETTE.primary_soft),
    "PARTIALLY_PAID": ("部分收款", PALETTE.warning, PALETTE.warning_soft),
    "CLOSED": ("已归档", PALETTE.success, PALETTE.success_soft),
    "CANCELLED": ("已取消", PALETTE.text_muted, PALETTE.neutral_soft),
    "CONFIRMED": ("已确认", PALETTE.success, PALETTE.success_soft),
    "PENDING": ("待确认", PALETTE.warning, PALETTE.warning_soft),
}


def status_meta(status: str) -> tuple[str, str, str]:
    """返回状态的中文文案、前景色、背景色。"""
    return STATUS_STYLE.get(status, (status, PALETTE.text_secondary, PALETTE.neutral_soft))


APP_QSS = f"""
* {{
    font-family: {FONT_FAMILY};
    font-size: 14px;
    color: {PALETTE.text};
}}
QWidget#Root {{
    background: {PALETTE.background};
}}
QFrame#Sidebar {{
    background: {PALETTE.surface};
    border-right: 1px solid {PALETTE.border};
}}
QFrame#TopBar {{
    background: {PALETTE.surface};
    border-bottom: 1px solid {PALETTE.border};
}}
QFrame#Card {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border};
    border-radius: 14px;
}}
QLabel#Brand {{
    font-size: 20px;
    font-weight: 700;
    color: {PALETTE.primary};
}}
QLabel#H1 {{
    font-size: 24px;
    font-weight: 700;
}}
QLabel#H2 {{
    font-size: 18px;
    font-weight: 600;
}}
QLabel#H3 {{
    font-size: 15px;
    font-weight: 600;
}}
QLabel#Muted {{
    color: {PALETTE.text_muted};
    font-size: 13px;
}}
QLabel#Secondary {{
    color: {PALETTE.text_secondary};
    font-size: 13px;
}}
QLabel#Money {{
    font-size: 26px;
    font-weight: 700;
}}
QLabel#MoneySmall {{
    font-size: 18px;
    font-weight: 600;
}}
QPushButton {{
    border-radius: 10px;
    padding: 8px 16px;
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border_strong};
}}
QPushButton:hover {{
    background: {PALETTE.surface_alt};
}}
QPushButton#Primary {{
    background: {PALETTE.primary};
    color: #FFFFFF;
    border: 1px solid {PALETTE.primary};
    font-weight: 600;
}}
QPushButton#Primary:hover {{
    background: {PALETTE.primary_hover};
    border-color: {PALETTE.primary_hover};
}}
QPushButton#Primary:disabled {{
    background: #BFDBFE;
    border-color: #BFDBFE;
    color: #FFFFFF;
}}
QPushButton#Danger {{
    background: {PALETTE.danger_soft};
    color: {PALETTE.danger};
    border: 1px solid #FCA5A5;
}}
QPushButton#Danger:hover {{
    background: #FECACA;
}}
QPushButton#Link {{
    background: transparent;
    border: none;
    color: {PALETTE.primary};
    padding: 4px 6px;
}}
QPushButton#Link:hover {{
    color: {PALETTE.primary_hover};
    background: {PALETTE.primary_soft};
}}
QPushButton#Nav {{
    text-align: left;
    padding: 10px 14px;
    border: none;
    border-radius: 10px;
    background: transparent;
    color: {PALETTE.text_secondary};
    font-size: 14px;
}}
QPushButton#Nav:hover {{
    background: {PALETTE.surface_alt};
}}
QPushButton#Nav:checked {{
    background: {PALETTE.primary_soft};
    color: {PALETTE.primary};
    font-weight: 600;
}}
QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox, QTextEdit {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border_strong};
    border-radius: 10px;
    padding: 7px 10px;
    selection-background-color: {PALETTE.primary_soft};
    selection-color: {PALETTE.text};
}}
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTextEdit:focus {{
    border: 1px solid {PALETTE.primary};
}}
QLineEdit:disabled, QComboBox:disabled, QDateEdit:disabled {{
    background: {PALETTE.neutral_soft};
    color: {PALETTE.text_muted};
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
}}
QTableWidget {{
    background: {PALETTE.surface};
    border: none;
    gridline-color: transparent;
    selection-background-color: {PALETTE.primary_soft};
    selection-color: {PALETTE.text};
    alternate-background-color: {PALETTE.surface_alt};
}}
QTableWidget::item {{
    padding: 8px 10px;
    border-bottom: 1px solid {PALETTE.border};
}}
QHeaderView::section {{
    background: {PALETTE.surface};
    color: {PALETTE.text_muted};
    border: none;
    border-bottom: 1px solid {PALETTE.border};
    padding: 8px 10px;
    font-size: 13px;
    font-weight: 600;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 4px 2px;
}}
QScrollBar::handle:vertical {{
    background: #CBD5E1;
    border-radius: 5px;
    min-height: 30px;
}}
QScrollBar::handle:vertical:hover {{
    background: #94A3B8;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
}}
QScrollBar::handle:horizontal {{
    background: #CBD5E1;
    border-radius: 5px;
    min-width: 30px;
}}
QTabWidget::pane {{
    border: none;
}}
QTabBar::tab {{
    background: transparent;
    color: {PALETTE.text_secondary};
    padding: 8px 16px;
    border-radius: 8px;
    margin-right: 6px;
}}
QTabBar::tab:selected {{
    background: {PALETTE.primary_soft};
    color: {PALETTE.primary};
    font-weight: 600;
}}
QProgressBar {{
    background: {PALETTE.neutral_soft};
    border: none;
    border-radius: 5px;
    height: 10px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background: {PALETTE.primary};
    border-radius: 5px;
}}
QCheckBox {{
    spacing: 8px;
    color: {PALETTE.text_secondary};
}}
QDialog {{
    background: {PALETTE.background};
}}
QMessageBox {{
    background: {PALETTE.surface};
}}
QToolTip {{
    background: {PALETTE.text};
    color: #FFFFFF;
    border: none;
    padding: 6px 8px;
    border-radius: 6px;
}}
QMainWindow, QDialog, QStackedWidget {{
    background: {PALETTE.background};
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QMenu {{
    background: {PALETTE.surface};
    color: {PALETTE.text};
    border: 1px solid {PALETTE.border};
    border-radius: 8px;
    padding: 6px;
}}
QMenu::item {{
    padding: 6px 20px;
    border-radius: 6px;
    color: {PALETTE.text};
}}
QMenu::item:selected {{
    background: {PALETTE.primary_soft};
    color: {PALETTE.primary};
}}
QMenu::separator {{
    height: 1px;
    background: {PALETTE.border};
    margin: 4px 8px;
}}
QComboBox QAbstractItemView {{
    background: {PALETTE.surface};
    color: {PALETTE.text};
    border: 1px solid {PALETTE.border};
    outline: 0;
    selection-background-color: {PALETTE.primary_soft};
    selection-color: {PALETTE.primary};
}}
QListView, QTreeView, QTableView {{
    background: {PALETTE.surface};
    color: {PALETTE.text};
    alternate-background-color: {PALETTE.surface_alt};
    selection-background-color: {PALETTE.primary_soft};
    selection-color: {PALETTE.text};
}}
QTabWidget::pane {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border};
    border-radius: 12px;
}}
QCalendarWidget QWidget {{
    background: {PALETTE.surface};
    color: {PALETTE.text};
}}
QCalendarWidget QAbstractItemView {{
    background: {PALETTE.surface};
    color: {PALETTE.text};
    selection-background-color: {PALETTE.primary};
    selection-color: #FFFFFF;
}}
QCalendarWidget QToolButton {{
    background: transparent;
    color: {PALETTE.text};
    border: none;
    padding: 4px 8px;
}}
"""


def money_text(cents: int, sign: bool = False) -> str:
    """把分格式化为 ¥1,280.00；sign=True 时正数带 + 号。"""
    prefix = ""
    if sign and cents > 0:
        prefix = "+"
    return f"{prefix}¥{cents / 100:,.2f}"
