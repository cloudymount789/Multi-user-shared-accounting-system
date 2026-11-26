"""离屏截取全部页面，输出到 evidence 目录，供报告与回归对比。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ledger.app import create_context  # noqa: E402
from ledger.ui.main_window import MainWindow  # noqa: E402
from ledger.ui.theme import APP_QSS  # noqa: E402
from ledger.ui.widgets import ensure_app  # noqa: E402

OUTPUT = Path(__file__).resolve().parents[2] / "evidence"


def main() -> int:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    context = create_context(":memory:")
    context.seed()
    app = ensure_app()
    app.setStyleSheet(APP_QSS)
    window = MainWindow(context)
    window.show()
    app.processEvents()
    window.grab().save(str(OUTPUT / "ui-01-login.png"))

    session, user = context.identity.login("13800000001", "Passw0rd!")
    window.enter_shell(session, user)
    app.processEvents()
    pages = ["home", "stats", "budget", "settlement", "members", "logs", "settings"]
    for index, name in enumerate(pages, start=2):
        window.navigate(name)
        app.processEvents()
        window.grab().save(str(OUTPUT / f"ui-{index:02d}-{name}.png"))

    cards = context.ledger.list_for_user(user.user_id)
    ledger_id = cards[0].ledger.ledger_id
    rows = context.entry.list(user.user_id, ledger_id)
    if rows:
        window.navigate("detail", transaction_id=rows[0].transaction.transaction_id)
        app.processEvents()
        window.grab().save(str(OUTPUT / "ui-09-detail.png"))
        window.navigate("refund", transaction_id=rows[0].transaction.transaction_id)
        app.processEvents()
        window.grab().save(str(OUTPUT / "ui-10-refund.png"))
    window.navigate("entry")
    app.processEvents()
    window.grab().save(str(OUTPUT / "ui-11-entry.png"))
    window.navigate("review")
    app.processEvents()
    window.grab().save(str(OUTPUT / "ui-12-review.png"))

    print(f"截图已输出到 {OUTPUT}")
    context.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
