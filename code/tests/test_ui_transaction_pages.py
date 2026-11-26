"""交易相关四个页面的离屏渲染测试。

使用内存库加演示数据，构造 FakeWindow 代替主窗口，只验证页面能取数、
布局与截图；不依赖 MainWindow 的真实实现。
"""

from __future__ import annotations

import os
from pathlib import Path

import gc

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from PySide6.QtWidgets import QApplication, QWidget

from ledger.app import create_context
from ledger.infra.seed import DEMO_PASSWORD
from ledger.ui.pages.detail import DetailPage
from ledger.ui.pages.entry import EntryPage
from ledger.ui.pages.refund import RefundPage
from ledger.ui.pages.review import ReviewPage
from ledger.ui.theme import APP_QSS
from ledger.ui.widgets import ensure_app

EVIDENCE = Path(__file__).resolve().parents[2] / "evidence"


class FakeWindow(QWidget):
    """实现页面契约要求的最小窗口接口。"""

    def __init__(self, context, user, token: str, ledger_card) -> None:
        super().__init__()
        self.context = context
        self.user = user
        self.token = token
        self.ledger_id = ledger_card.ledger.ledger_id
        self.role = ledger_card.role
        self.ledger_card = ledger_card
        self.navigations: list[tuple[str, dict[str, object]]] = []
        self.current_refreshes = 0
        self.nav_refreshes = 0
        self.logged_out = False

    def navigate(self, name: str, **kwargs: object) -> None:
        self.navigations.append((name, kwargs))

    def set_ledger(self, ledger_id: str) -> None:
        self.ledger_id = ledger_id

    def refresh_current(self) -> None:
        self.current_refreshes += 1

    def refresh_nav(self) -> None:
        self.nav_refreshes += 1

    def logout(self) -> None:
        self.logged_out = True


def _save(page, app: QApplication, name: str) -> Path:
    """离屏渲染一页并保存截图，返回文件路径。"""
    page.setObjectName("Root")
    page.resize(1440, 900)
    page.show()
    app.processEvents()
    path = EVIDENCE / f"ui-{name}.png"
    assert page.grab().save(str(path)), f"截图保存失败：{path}"
    assert path.exists(), f"截图文件不存在：{path}"
    assert path.stat().st_size > 1000, f"截图文件为空：{path}"
    page.close()
    page.deleteLater()
    app.processEvents()
    return path


def test_transaction_pages_render() -> None:
    app = ensure_app()
    app.setStyle("Fusion")
    app.setStyleSheet(APP_QSS)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    context = create_context(":memory:")
    try:
        seed = context.seed()
        _session, user = context.identity.login("13800000001", DEMO_PASSWORD)
        card = context.ledger.get(user.user_id, seed.ledger.ledger_id)
        window = FakeWindow(context, user, _session.token, card)
        transaction_id = seed.transactions[0].transaction_id

        entry = EntryPage(context, window)
        entry.refresh()
        assert entry.preview_table.rowCount() >= 0
        _save(entry, app, "entry")

        detail = DetailPage(context, window)
        detail.refresh(transaction_id=transaction_id)
        assert detail.transaction_id == transaction_id
        _save(detail, app, "detail")

        review = ReviewPage(context, window)
        review.refresh()
        assert review.pending_rows or review.processed_rows
        _save(review, app, "review")

        refund = RefundPage(context, window)
        refund.refresh(transaction_id=transaction_id)
        assert refund.transaction_id == transaction_id
        _save(refund, app, "refund")
    finally:
        context.close()
        app.processEvents()
        gc.collect()


__all__ = ["FakeWindow", "test_transaction_pages_render"]
