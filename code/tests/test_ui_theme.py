"""主题回归：系统深色模式下也必须强制亮色，菜单与滚动区不能出现黑底。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from PySide6.QtGui import QColor, QPalette  # noqa: E402
from PySide6.QtWidgets import QMenu, QScrollArea  # noqa: E402

from ledger.ui.theme import APP_QSS, PALETTE, apply_theme  # noqa: E402
from ledger.ui.widgets import ensure_app  # noqa: E402


def test_apply_theme_overrides_dark_system_palette() -> None:
    app = ensure_app()
    dark = QPalette()
    dark.setColor(QPalette.ColorRole.Window, QColor("#1E1E1E"))
    dark.setColor(QPalette.ColorRole.Base, QColor("#111111"))
    app.setPalette(dark)
    assert app.palette().color(QPalette.ColorRole.Window).name() == "#1e1e1e"

    apply_theme(app)

    assert app.palette().color(QPalette.ColorRole.Window).name() == PALETTE.background.lower()
    assert app.palette().color(QPalette.ColorRole.Base).name() == PALETTE.surface.lower()
    menu = QMenu()
    scroll = QScrollArea()
    assert menu.palette().color(QPalette.ColorRole.Window).name() == PALETTE.background.lower()
    assert scroll.palette().color(QPalette.ColorRole.Window).name() == PALETTE.background.lower()


def test_stylesheet_covers_popup_and_scroll_widgets() -> None:
    for selector in (
        "QMenu {",
        "QMenu::item",
        "QComboBox QAbstractItemView",
        "QScrollArea",
        "QCalendarWidget QAbstractItemView",
        "QListView, QTreeView, QTableView",
    ):
        assert selector in APP_QSS
