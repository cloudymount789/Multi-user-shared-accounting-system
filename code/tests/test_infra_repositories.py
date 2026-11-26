"""仓储层与数据库约束的集成测试。

覆盖 CRUD 往返、唯一约束、版本冲突、外键、交易过滤分页、结算快照、预算周期唯一，
末尾附带领域服务与聚合内剩余额度校验的冒烟用例。
"""

from __future__ import annotations

import tempfile
from datetime import date, datetime
from pathlib import Path

import helpers as h
from ledger.core.enums import (
    CorrectionType, Direction, RefundStatus, RepaymentStatus, ReviewAction, Role,
    SettlementStatus, TargetType, TransactionStatus,
)
from ledger.core.errors import ErrorCode
from ledger.core.ids import new_id
from ledger.domain.identity import Session
from ledger.domain.readmodel import IdempotencyRecord, QueryCondition
from ledger.domain.refund import Refund, RefundAllocation
from ledger.domain.services import BudgetEvaluator, SettlementCalculator
from ledger.domain.settlement import Repayment, SettlementSnapshot
from ledger.domain.transaction import Split, Transaction, TransactionVersion
from ledger.infra.attachments import LocalAttachmentStorage
from ledger.infra.idempotency import IdempotencyGuard, stable_hash
from ledger.infra.seed import seed_demo

def _setup(repos, count: int = 3):
    """构造一个账本与若干成员，返回 (ledger, users, members)。"""
    users = [
        h.add_user(repos, phone=f"1380000000{index + 1}", nickname=f"成员{index + 1}")
        for index in range(count)
    ]
    ledger = h.add_ledger(repos, users[0])
    members = [
        h.add_member(
            repos, ledger, users[index],
            role=Role.OWNER if index == 0 else Role.MEMBER, join_seq=index,
        ) for index in range(count)
    ]
    return ledger, users, members

def test_schema_has_26_tables_and_foreign_keys_on(db) -> None:
    names = db.table_names()
    assert len(names) == 26
    assert {"transactions", "settlements", "idempotency_records", "attachments"} <= set(names)
    assert db.fetchone("PRAGMA foreign_keys")[0] == 1

def test_user_session_crud_and_duplicate_phone(repos) -> None:
    user = h.add_user(repos, phone="13800000001", nickname="甲")
    assert repos.users.by_phone("13800000001").verify_password(h.PASSWORD)
    user.nickname = "甲改"
    repos.users.update(user)
    assert repos.users.by_id(user.user_id).nickname == "甲改"
    h.expect_error(ErrorCode.E_VALIDATION, h.add_user, repos, phone="13800000001")

    session = Session(session_id=new_id(), user_id=user.user_id, token="tok-1")
    repos.sessions.add(session)
    assert repos.sessions.by_token("tok-1").user_id == user.user_id
    repos.sessions.revoke(session.session_id)
    assert repos.sessions.by_token("tok-1").revoked_at is not None

def test_ledger_member_unique_and_version_conflict(repos) -> None:
    ledger, users, _ = _setup(repos, 2)
    assert repos.ledgers.list_for_user(users[0].user_id)[0].ledger_id == ledger.ledger_id
    assert repos.members.by_ledger_user(ledger.ledger_id, users[1].user_id).role is Role.MEMBER
    h.expect_error(ErrorCode.E_VALIDATION, h.add_member, repos, ledger, users[0])

    ledger.name = "新名称"
    repos.ledgers.update(ledger, expected_version=1)
    assert ledger.version == 2
    assert repos.ledgers.by_id(ledger.ledger_id).name == "新名称"
    h.expect_error(ErrorCode.E_CONFLICT, repos.ledgers.update, ledger, 1)

def test_foreign_key_violation_rejected(repos) -> None:
    user = h.add_user(repos)
    transaction = Transaction(
        transaction_id=new_id(), ledger_id="missing-ledger",
        recorder_id=user.user_id, payer_id=user.user_id,
        direction=Direction.EXPENSE, amount_cents=1000,
        occurred_at=datetime(2026, 3, 1, 12, 0),
    )
    h.expect_error(ErrorCode.E_VALIDATION, repos.transactions.add, transaction)

def test_transaction_roundtrip_with_splits(repos) -> None:
    ledger, users, members = _setup(repos)
    category = h.add_category(repos, ledger, name="餐饮")
    transaction = h.add_transaction(
        repos, ledger, users[0], members[0], amount_cents=10000, category=category,
        status=TransactionStatus.EFFECTIVE, note="晚饭",
        participant_ids=[member.member_id for member in members],
    )
    loaded = repos.transactions.by_id(transaction.transaction_id, with_splits=True)
    assert loaded.category_id == category.category_id
    assert loaded.payer_member_id == members[0].member_id
    assert [split.share_cents for split in loaded.splits] == [3334, 3333, 3333]
    assert sum(split.share_cents for split in loaded.splits) == 10000

def test_transaction_list_filters_and_paging(repos) -> None:
    ledger, users, members = _setup(repos)
    food = h.add_category(repos, ledger, name="餐饮")
    traffic = h.add_category(repos, ledger, name="交通")
    salary = h.add_category(repos, ledger, name="工资", direction=Direction.INCOME)
    m1, m2, m3 = members
    specs = [
        (m1, 10000, food, Direction.EXPENSE, datetime(2026, 3, 5, 12), "晚餐",
         TransactionStatus.EFFECTIVE, [m1, m2]),
        (m2, 20000, traffic, Direction.EXPENSE, datetime(2026, 3, 20, 12), "打车",
         TransactionStatus.PENDING_REVIEW, [m1, m3]),
        (m3, 30000, food, Direction.EXPENSE, datetime(2026, 3, 25, 12), "午餐",
         TransactionStatus.EFFECTIVE, [m2, m3]),
        (m1, 5000, salary, Direction.INCOME, datetime(2026, 4, 1, 12), "工资",
         TransactionStatus.EFFECTIVE, [m1]),
        (m2, 12000, traffic, Direction.EXPENSE, datetime(2026, 4, 2, 12), "晚餐聚会",
         TransactionStatus.WITHDRAWN, [m1, m2]),
    ]
    for payer, amount, category, direction, moment, note, status, participants in specs:
        h.add_transaction(
            repos, ledger, users[0], payer, amount_cents=amount, category=category,
            direction=direction, occurred_at=moment, note=note, status=status,
            participant_ids=[member.member_id for member in participants],
        )

    all_rows = repos.transactions.list(ledger.ledger_id)
    assert len(all_rows) == 5
    assert all_rows[0].occurred_at.date() == date(2026, 4, 2)
    assert len(repos.transactions.list(ledger.ledger_id, status=TransactionStatus.EFFECTIVE)) == 3
    march_dinner = QueryCondition(
        direction=Direction.EXPENSE, date_from=date(2026, 3, 1),
        date_to=date(2026, 3, 31), keyword="晚餐",
    )
    assert [row.note for row in repos.transactions.list(ledger.ledger_id, march_dinner)] == ["晚餐"]
    by_category = repos.transactions.list(
        ledger.ledger_id, QueryCondition(category_ids=[food.category_id])
    )
    assert {row.note for row in by_category} == {"晚餐", "午餐"}
    by_member = repos.transactions.list(
        ledger.ledger_id, QueryCondition(member_ids=[m3.member_id])
    )
    assert len(by_member) == 2
    by_amount = repos.transactions.list(
        ledger.ledger_id, QueryCondition(amount_min_cents=12000, amount_max_cents=30000)
    )
    assert len(by_amount) == 3
    income = repos.transactions.list(ledger.ledger_id, QueryCondition(direction=Direction.INCOME))
    assert [row.amount_cents for row in income] == [5000]
    page = repos.transactions.list(
        ledger.ledger_id, limit=2, offset=0, order_by="amount_cents", descending=False
    )
    assert [row.amount_cents for row in page] == [5000, 10000]
    assert repos.transactions.list(ledger.ledger_id, limit=1, offset=4)[0].note == "晚餐"
    h.expect_error(ErrorCode.E_VALIDATION, repos.transactions.list,
                   ledger.ledger_id, order_by="note; DROP TABLE transactions")

def test_transaction_version_conflict_and_history(repos) -> None:
    ledger, users, members = _setup(repos)
    transaction = h.add_transaction(repos, ledger, users[0], members[0])
    loaded = repos.transactions.by_id(transaction.transaction_id)
    loaded.note = "更正备注"
    repos.transactions.update(loaded, expected_version=1)
    assert repos.transactions.by_id(transaction.transaction_id).version == 2
    h.expect_error(ErrorCode.E_CONFLICT, repos.transactions.update, loaded, 1)

    version = TransactionVersion(
        version_id=new_id(), transaction_id=transaction.transaction_id, version_no=1,
        snapshot='{"amount_cents": 10000}', changed_by=users[0].user_id, reason="首次录入",
    )
    repos.transactions.add_version(version)
    assert [item.version_no for item in repos.transactions.versions(transaction.transaction_id)] == [1]
    duplicate = TransactionVersion(
        version_id=new_id(), transaction_id=transaction.transaction_id,
        version_no=1, snapshot="{}", changed_by=users[0].user_id,
    )
    h.expect_error(ErrorCode.E_VALIDATION, repos.transactions.add_version, duplicate)

def test_refund_allocations_and_effective_filter(repos) -> None:
    ledger, users, members = _setup(repos, 2)
    transaction = h.add_transaction(
        repos, ledger, users[0], members[0], amount_cents=10000,
        status=TransactionStatus.EFFECTIVE,
        participant_ids=[members[0].member_id, members[1].member_id],
    )
    refund = h.add_refund(
        repos, transaction, users[0], amount_cents=4000,
        allocations=[(members[0].member_id, 2000), (members[1].member_id, 2000)],
    )
    assert sum(item.amount_cents for item in repos.refunds.allocations(refund.refund_id)) == 4000
    assert repos.refunds.effective_allocations(transaction.transaction_id) == []
    assert repos.refunds.next_refund_no(transaction.transaction_id) == 2
    refund.approve(users[1].user_id)
    repos.refunds.update(refund, expected_version=1)
    assert len(repos.refunds.effective_allocations(transaction.transaction_id)) == 2
    assert repos.refunds.by_id(refund.refund_id, with_allocations=True).allocations
    h.expect_error(
        ErrorCode.E_VALIDATION, repos.refunds.add_allocations, refund.refund_id,
        [RefundAllocation(
            allocation_id=new_id(), refund_id=refund.refund_id,
            member_id=members[0].member_id, amount_cents=1000, refundable_before=5000,
        )],
    )

def test_settlement_snapshot_items_and_open_unique(repos) -> None:
    ledger, users, members = _setup(repos)
    m1, m2, m3 = members
    settlement = h.add_settlement(
        repos, ledger, users[0],
        items=[(m2.member_id, m1.member_id, 5000), (m3.member_id, m1.member_id, 3000)],
        balances=[{"member_id": m1.member_id, "net_cents": 8000}],
        transaction_ids=["tx-1", "tx-2"], ledger_version=7,
    )
    assert settlement.status is SettlementStatus.DRAFT
    assert sum(item.amount_cents for item in repos.settlements.items(settlement.settlement_id)) == 8000
    snapshot = repos.settlements.snapshot(settlement.settlement_id)
    assert snapshot.ledger_version == 7
    assert snapshot.transaction_id_list() == ["tx-1", "tx-2"]
    assert snapshot.balance_rows()[0]["member_id"] == m1.member_id
    loaded = repos.settlements.by_id(settlement.settlement_id, with_children=True)
    assert loaded.snapshot is not None and len(loaded.items) == 2
    assert repos.settlements.open_for_ledger(ledger.ledger_id).settlement_id == settlement.settlement_id
    h.expect_error(ErrorCode.E_VALIDATION, h.add_settlement, repos, ledger, users[0],
                   items=[(m2.member_id, m1.member_id, 100)])
    h.expect_error(ErrorCode.E_VALIDATION, repos.settlements.add_snapshot,
                   SettlementSnapshot(new_id(), settlement.settlement_id, 8))

def test_settlement_lock_repayment_confirm_flow(repos) -> None:
    ledger, users, members = _setup(repos)
    m1, m2, m3 = members
    settlement = h.add_settlement(
        repos, ledger, users[0],
        items=[(m2.member_id, m1.member_id, 5000), (m3.member_id, m1.member_id, 3000)],
        balances=[{"member_id": m1.member_id, "net_cents": 8000}],
        status=SettlementStatus.LOCKED,
    )
    assert settlement.status is SettlementStatus.LOCKED
    loaded = repos.settlements.by_id(settlement.settlement_id, with_children=True)
    item = next(item for item in loaded.items if item.amount_cents == 5000)
    repayment = loaded.register_repayment(
        new_id(), item.item_id, m2.member_id, m1.member_id, 5000
    )
    repos.settlements.add_repayment(repayment)
    repos.settlements.update(loaded, expected_version=2)
    h.expect_error(
        ErrorCode.E_LIMIT, loaded.register_repayment, new_id(),
        item.item_id, m2.member_id, m1.member_id, 1,
    )

    again = repos.settlements.by_id(settlement.settlement_id, with_children=True)
    confirmed = again.confirm_repayment(repayment.repayment_id, users[0].user_id)
    assert confirmed.status is RepaymentStatus.CONFIRMED
    repos.settlements.update_repayment(confirmed, expected_version=1)
    repos.settlements.add_confirmation(again.confirmations[0])
    repos.settlements.update(again, expected_version=3)
    stored = repos.settlements.by_id(settlement.settlement_id)
    assert stored.status is SettlementStatus.PARTIALLY_PAID
    assert repos.settlements.confirmation(repayment.repayment_id) is not None
    assert repos.settlements.repayment(repayment.repayment_id).confirmed_at is not None

def test_budget_period_unique_alerts_and_version(repos) -> None:
    ledger, _, _ = _setup(repos, 1)
    budget = h.add_budget(
        repos, ledger, amount_cents=100000,
        start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
    )
    period = h.add_budget_period(repos, budget, date(2026, 3, 1), date(2026, 3, 31))
    assert repos.budgets.period_for(budget.budget_id, date(2026, 3, 15)).period_id == period.period_id
    h.expect_error(ErrorCode.E_VALIDATION, h.add_budget_period, repos, budget,
                   date(2026, 3, 1), date(2026, 3, 31))
    h.add_budget_alert(repos, period, 80, consumed_cents=80000)
    h.expect_error(ErrorCode.E_VALIDATION, h.add_budget_alert, repos, period, 80)
    assert len(repos.budgets.alerts(period.period_id)) == 1
    assert budget.period_for(date(2026, 3, 15)) == (date(2026, 3, 1), date(2026, 3, 31))
    assert budget.evaluate(85000) == [80]
    assert budget.evaluate(120000) == [80, 100]
    period.used_cents = 85000
    repos.budgets.update_period(period, expected_version=1)
    assert period.version == 2
    h.expect_error(ErrorCode.E_CONFLICT, repos.budgets.update_period, period, 1)

def test_idempotency_repository_and_guard(repos) -> None:
    record = IdempotencyRecord(
        scope="transaction", request_key="req-1",
        request_hash=stable_hash({"amount": 100}), result_ref="tx-1",
    )
    repos.idempotency.put(record)
    assert repos.idempotency.get("transaction", "req-1").result_ref == "tx-1"
    h.expect_error(ErrorCode.E_IDEMPOTENT, repos.idempotency.put, record)
    guard = IdempotencyGuard(repos.idempotency, scope="transaction")
    assert guard.replay("req-1", {"amount": 100}) is not None
    assert guard.replay("req-missing", {"amount": 100}) is None
    h.expect_error(ErrorCode.E_IDEMPOTENT, guard.ensure_new, "req-1", {"amount": 100})
    h.expect_error(ErrorCode.E_IDEMPOTENT, guard.replay, "req-1", {"amount": 200})
    guard.remember("req-2", {"amount": 300}, "tx-2")
    assert repos.idempotency.get("transaction", "req-2").result_ref == "tx-2"

def test_operation_log_and_correction_records(repos) -> None:
    ledger, users, members = _setup(repos, 2)
    transaction = h.add_transaction(repos, ledger, users[1], members[1])
    h.add_log(repos, users[0], "CREATE", ledger=ledger, created_at=datetime(2026, 3, 1, 9))
    h.add_log(repos, users[0], "APPROVE", ledger=ledger, created_at=datetime(2026, 3, 2, 9))
    h.add_log(repos, users[1], "LOGIN", created_at=datetime(2026, 3, 2, 10))
    assert [log.action for log in repos.logs.query(ledger_id=ledger.ledger_id)] == [
        "APPROVE", "CREATE",
    ]
    assert len(repos.logs.query(ledger_id=ledger.ledger_id, date_from=date(2026, 3, 2))) == 1
    assert len(repos.logs.query(actor_id=users[1].user_id)) == 1

    request = h.add_correction(
        repos, ledger, TargetType.TRANSACTION, transaction.transaction_id, users[1],
        correction_type=CorrectionType.CORRECT, after_draft={"amount_cents": 9000},
    )
    assert repos.corrections.list_pending(ledger.ledger_id)[0].request_id == request.request_id
    request.approve(users[0].user_id)
    repos.corrections.update(request)
    assert repos.corrections.list_pending(ledger.ledger_id) == []
    h.add_review(
        repos, TargetType.TRANSACTION, transaction.transaction_id, users[1],
        ReviewAction.SUBMIT, "NEW", "PENDING_REVIEW",
    )
    records = repos.reviews.list_by_target(TargetType.TRANSACTION, transaction.transaction_id)
    assert [record.action for record in records] == [ReviewAction.SUBMIT]

def test_attachment_repository_and_local_storage(repos) -> None:
    ledger, users, members = _setup(repos, 1)
    transaction = h.add_transaction(repos, ledger, users[0], members[0])
    attachment = h.add_attachment(repos, "TRANSACTION", transaction.transaction_id, users[0])
    assert [item.attachment_id for item in repos.attachments.list_by_owner(
        "TRANSACTION", transaction.transaction_id
    )] == [attachment.attachment_id]
    with tempfile.TemporaryDirectory() as folder:
        storage = LocalAttachmentStorage(Path(folder))
        key = storage.save("票据.jpg", b"fake-image-bytes")
        assert storage.load(key) == b"fake-image-bytes"
        assert storage.save("票据.jpg", b"fake-image-bytes") == key
        storage.delete(key)
        assert not storage.exists(key)
        h.expect_error(ErrorCode.E_VALIDATION, storage.load, "../escape")

def test_seed_demo_idempotent(db) -> None:
    first = seed_demo(db)
    second = seed_demo(db)
    assert [user.nickname for user in second.users] == ["甲", "乙", "丙"]
    assert all(user.verify_password("Passw0rd!") for user in second.users)
    assert first.ledger.ledger_id == second.ledger.ledger_id
    counts = {
        table: db.fetchone(f"SELECT COUNT(*) AS c FROM {table}")["c"]
        for table in ("users", "ledgers", "ledger_members", "categories", "transactions", "splits")
    }
    assert counts == {
        "users": 3, "ledgers": 1, "ledger_members": 3,
        "categories": 7, "transactions": 3, "splits": 9,
    }
    assert second.transactions[0].transaction_id == first.transactions[0].transaction_id

def test_settlement_calculator_and_budget_evaluator() -> None:
    transaction = Transaction(
        transaction_id="t1", ledger_id="l1", recorder_id="u1", payer_id="u1",
        payer_member_id="m1", direction=Direction.EXPENSE, amount_cents=10000,
        occurred_at=datetime(2026, 3, 1, 12), status=TransactionStatus.EFFECTIVE,
        splits=[
            Split(split_id="s1", transaction_id="t1", member_id="m1", share_cents=5000),
            Split(split_id="s2", transaction_id="t1", member_id="m2", share_cents=5000),
        ],
    )
    refund = Refund(
        refund_id="r1", ledger_id="l1", original_transaction_id="t1", payer_id="u1",
        payer_member_id="m1", recorder_id="u1", amount_cents=2000,
        received_at=date(2026, 3, 2), status=RefundStatus.EFFECTIVE,
        allocations=[
            RefundAllocation(
                allocation_id="a1", refund_id="r1", member_id="m1",
                amount_cents=1000, refundable_before=5000,
            ),
            RefundAllocation(
                allocation_id="a2", refund_id="r1", member_id="m2",
                amount_cents=1000, refundable_before=5000,
            ),
        ],
    )
    repayment = Repayment(
        repayment_id="p1", settlement_id="st1", item_id="i1", payer_id="m2",
        payee_id="m1", amount_cents=1000, status=RepaymentStatus.CONFIRMED,
    )
    calculator = SettlementCalculator()
    balances = calculator.net_balances([transaction], [refund], [repayment])
    by_member = {balance.member_id: balance for balance in balances}
    assert sum(balance.net_cents for balance in balances) == 0
    assert (by_member["m1"].net_cents, by_member["m2"].net_cents) == (3000, -3000)
    suggestions = calculator.suggest_transfers(balances)
    assert [(item.from_member_id, item.to_member_id, item.amount_cents) for item in suggestions] == [
        ("m2", "m1", 3000)
    ]
    assert len(calculator.difference(balances, [])) == 1
    evaluator = BudgetEvaluator()
    assert evaluator.thresholds_crossed(100000, 70000, 85000) == [80]
    assert evaluator.thresholds_crossed(100000, 85000, 120000) == [100]
    assert evaluator.thresholds_crossed(100000, 120000, 90000) == []
