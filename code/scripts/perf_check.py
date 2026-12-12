"""性能抽查：1 万条收支下的查询、统计与保存耗时（REQ-025 的桌面口径）。"""

from __future__ import annotations

import statistics
import time
from datetime import date, datetime, timedelta

from ledger.app import create_context
from ledger.core.enums import Direction, LedgerType, MemberStatus, Role, TransactionStatus
from ledger.core.ids import new_id
from ledger.domain.identity import Ledger, LedgerMember, User
from ledger.domain.transaction import Category, Split, Transaction
from ledger.domain.readmodel import QueryCondition


def _prepare(context) -> tuple[str, str, str]:
    """建一个共享账，批量写入 1 万条已生效支出与分摊。"""
    repos = context.repos
    owner = User(user_id=new_id(), phone="13900000001", nickname="压测甲")
    owner.set_password("Passw0rd!")
    repos.users.add(owner)
    ledger = Ledger(
        ledger_id=new_id(),
        name="性能测试账本",
        type=LedgerType.SHARED,
        owner_id=owner.user_id,
        created_at=datetime.now(),
    )
    repos.ledgers.add(ledger)
    members = []
    for index, name in enumerate(("压测甲", "压测乙", "压测丙"), start=1):
        user = owner if index == 1 else User(
            user_id=new_id(), phone=f"1390000000{index}", nickname=name
        )
        if index != 1:
            user.set_password("Passw0rd!")
            repos.users.add(user)
        member = LedgerMember(
            member_id=new_id(),
            ledger_id=ledger.ledger_id,
            user_id=user.user_id,
            role=Role.OWNER if index == 1 else Role.MEMBER,
            status=MemberStatus.ACTIVE,
            display_name=name,
            join_seq=index,
        )
        repos.members.add(member)
        members.append(member)
    category = Category(
        category_id=new_id(), name="餐饮", direction=Direction.EXPENSE, ledger_id=ledger.ledger_id
    )
    repos.categories.add(category)

    base = datetime(2025, 1, 1, 12, 0, 0)
    with repos.transactions.db.transaction():
        for index in range(10_000):
            transaction_id = new_id()
            amount = 1000 + index % 900
            repos.transactions.db.execute(
                "INSERT INTO transactions (id, ledger_id, recorder_id, payer_id, payer_member_id,"
                " category_id, direction, amount_cents, occurred_at, note, status,"
                " current_version_no, version, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    transaction_id,
                    ledger.ledger_id,
                    owner.user_id,
                    owner.user_id,
                    members[0].member_id,
                    category.category_id,
                    str(Direction.EXPENSE),
                    amount,
                    (base + timedelta(hours=index)).isoformat(timespec="seconds"),
                    f"压测记录 {index}",
                    str(TransactionStatus.EFFECTIVE),
                    1,
                    1,
                    datetime.now().isoformat(timespec="seconds"),
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
            shares = amount // 3
            remainder = amount - shares * 3
            for position, member in enumerate(members):
                repos.transactions.db.execute(
                    "INSERT INTO splits (id, transaction_id, member_id, share_cents, ratio)"
                    " VALUES (?,?,?,?,?)",
                    (
                        new_id(),
                        transaction_id,
                        member.member_id,
                        shares + (1 if position < remainder else 0),
                        "0.3333",
                    ),
                )
    return ledger.ledger_id, owner.user_id, members[0].member_id


def _timed(func, rounds: int = 20) -> tuple[float, float, float]:
    samples = []
    for _ in range(rounds):
        started = time.perf_counter()
        func()
        samples.append((time.perf_counter() - started) * 1000)
    samples.sort()
    return statistics.mean(samples), samples[int(len(samples) * 0.95) - 1], max(samples)


def main() -> int:
    context = create_context(":memory:")
    ledger_id, owner_id, _ = _prepare(context)
    condition = QueryCondition(
        date_from=date(2025, 3, 1),
        date_to=date(2025, 6, 30),
        amount_min_cents=1000,
        amount_max_cents=1500,
        keyword="压测",
    )
    query_times = []
    for _ in range(100):
        started = time.perf_counter()
        context.query.query(owner_id, ledger_id, condition, limit=50)
        query_times.append((time.perf_counter() - started) * 1000)
    query_ok = sum(1 for value in query_times if value <= 1000)
    print(
        f"组合查询 100 次：1s 内 {query_ok}/100，P95 {statistics.quantiles(query_times, n=20)[18]:.1f}ms，"
        f"最大 {max(query_times):.1f}ms"
    )

    mean, p95, worst = _timed(
        lambda: context.query.personal_summary(owner_id, ledger_id, 2025, 5)
    )
    print(f"个人月汇总：均值 {mean:.1f}ms，P95 {p95:.1f}ms，最大 {worst:.1f}ms")

    members = context.ledger.members(owner_id, ledger_id)
    categories = context.entry.suggest_categories(
        owner_id, ledger_id, Direction.EXPENSE
    )
    save_times = []
    for index in range(100):
        started = time.perf_counter()
        context.entry.create(
            actor_id=owner_id,
            ledger_id=ledger_id,
            direction=Direction.EXPENSE,
            amount_cents=3000 + index,
            category_id=categories[0].category_id,
            payer_member_id=members[0].member.member_id,
            participant_member_ids=[m.member.member_id for m in members],
            occurred_at=datetime.now(),
            note=f"性能抽查新增 {index}",
            idempotency_key=f"perf-save-{index}",
        )
        save_times.append((time.perf_counter() - started) * 1000)
    save_ok = sum(1 for value in save_times if value <= 2000)
    print(
        f"保存 100 次：2s 内 {save_ok}/100，P95 {statistics.quantiles(save_times, n=20)[18]:.1f}ms，"
        f"最大 {max(save_times):.1f}ms"
    )
    context.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
