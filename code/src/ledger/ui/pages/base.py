"""页面基类与页面间通信约定。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from ledger.core.errors import BusinessError
from ledger.ui.widgets import show_error

if TYPE_CHECKING:
    from ledger.app import AppContext
    from ledger.ui.main_window import MainWindow


class Page(QWidget):
    """所有业务页面的基类。

    ``window`` 提供当前用户、当前账本与导航能力；页面只通过服务层取数，
    不直接访问仓储。
    """

    title: str = ""
    subtitle: str = ""

    def __init__(self, context: AppContext, window: MainWindow) -> None:
        super().__init__()
        self.context = context
        self.window = window
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(24, 20, 24, 20)
        self.outer.setSpacing(16)
        if self.title:
            header = QVBoxLayout()
            header.setSpacing(4)
            title = QLabel(self.title)
            title.setObjectName("H1")
            header.addWidget(title)
            if self.subtitle:
                subtitle = QLabel(self.subtitle)
                subtitle.setObjectName("Muted")
                header.addWidget(subtitle)
            self.outer.addLayout(header)

    @property
    def user_id(self) -> str:
        return self.window.user.user_id

    @property
    def ledger_id(self) -> str:
        return self.window.ledger_id

    def refresh(self, **kwargs: Any) -> None:
        """页面显示或数据变化时刷新，子类覆盖。"""

    def guard_call(self, func, *args, **kwargs):
        """执行服务调用，把业务错误转成可读提示。"""
        try:
            return func(*args, **kwargs)
        except BusinessError as exc:
            show_error(self, exc.message)
            return None
