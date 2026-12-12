"""REQ-025 并发抽查：20 个使用者各自 5 次组合查询与 5 次保存。"""

from __future__ import annotations

import statistics
import sys
import tempfile
import threading
import time
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from perf_check import _prepare as prepare_bulk  # noqa: E402

from ledger.app import create_context  # noqa: E402
from ledger.core.enums import Direction  # noqa: E402
from ledger.domain.readmodel import QueryCondition  # noqa: E402


def _prepare(path: str) -> tuple[str, str]:
    context = create_context(path)
    ledger_id, owner_id, _ = prepare_bulk(context)
    context.close()
    return ledger_id, owner_id


def _worker(
    context,
    ledger_id: str,
    owner_id: str,
    start: threading.Event,
    results: list,
    index: int,
) -> None:
    condition = QueryCondition(
        date_from=date(2025, 1, 1),
        date_to=date(2026, 12, 31),
        amount_min_cents=1,
        amount_max_cents=999_999_99,
        keyword="",
    )
    members = context.ledger.members(owner_id, ledger_id)
    categories = context.entry.suggest_categories(
        owner_id, ledger_id, Direction.EXPENSE
    )
    start.wait()
    for round_index in range(5):
        started = time.perf_counter()
        try:
            context.query.query(owner_id, ledger_id, condition, limit=50)
            ok = True
        except Exception:  # pylint: disable=broad-except
            ok = False
        results.append(("query", (time.perf_counter() - started) * 1000, ok))

        started = time.perf_counter()
        try:
            context.entry.create(
                actor_id=owner_id,
                ledger_id=ledger_id,
                direction=Direction.EXPENSE,
                amount_cents=3000 + round_index,
                category_id=categories[0].category_id,
                payer_member_id=members[0].member.member_id,
                participant_member_ids=[m.member.member_id for m in members],
                occurred_at=datetime.now(),
                note=f"并发保存 {index}-{round_index}",
                idempotency_key=f"perf-{index}-{round_index}",
            )
            ok = True
        except Exception:  # pylint: disable=broad-except
            ok = False
        results.append(("save", (time.perf_counter() - started) * 1000, ok))


def main() -> int:
    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "perf.db")
        ledger_id, owner_id = _prepare(path)
        start = threading.Event()
        results: list[tuple[str, float, bool]] = []
        lock = threading.Lock()

        def run(index: int) -> None:
            context = create_context(path, migrate=False)
            local: list[tuple[str, float, bool]] = []
            _worker(context, ledger_id, owner_id, start, local, index)
            context.close()
            with lock:
                results.extend(local)

        threads = [threading.Thread(target=run, args=(index,)) for index in range(20)]
        for thread in threads:
            thread.start()
        started = time.perf_counter()
        start.set()
        for thread in threads:
            thread.join()
        elapsed = (time.perf_counter() - started) * 1000

        query_times = [value for kind, value, ok in results if kind == "query" and ok]
        save_times = [value for kind, value, ok in results if kind == "save" and ok]
        query_ok = sum(1 for value in query_times if value <= 1000)
        save_ok = sum(1 for value in save_times if value <= 2000)
        print(f"并发 20 人，总耗时 {elapsed:.0f}ms")
        print(f"查询成功 {len(query_times)}/100，1s 内 {query_ok}/100")
        if query_times:
            print(f"查询 P95 {statistics.quantiles(query_times, n=20)[18]:.1f}ms")
        print(f"保存成功 {len(save_times)}/100，2s 内 {save_ok}/100")
        if save_times:
            print(f"保存 P95 {statistics.quantiles(save_times, n=20)[18]:.1f}ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
