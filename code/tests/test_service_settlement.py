"""结算与还款服务测试（M6）。

覆盖净额计算、转账建议、生成与锁定、还款登记与确认、取消与撤回、
以及未决事项、越权、超额、版本冲突、幂等等分支，对应 REQ-012、REQ-017、
REQ-018、REQ-019 与 UML 图 9、图 10、图 11。
"""

from __future__ import annotations

import json

import helpers as h
from ledger.core.enums import (
    AdjustmentStatus,
    RefundStatus,
    RepaymentStatus,
    Role,
    SettlementStatus,
    TargetType,
    TransactionStatus,
)
from ledger.core.errors import ErrorCode
from ledger.core.events import EventBus
from ledger.core.ids import new_id
from ledger.domain.settlement import Repayment
from ledger.services.settlement_service import SettlementService
from ledger.services.views import BalanceCard

_NAMES = ["甲", "乙", "丙"]


def _setup(repos, count: int = 3):
    """构造账本与成员，第一个成员为 OWNER。"""
    users = [
        h.add_user(repos, phone=f"1370000000{index + 1}", nickname=_NAMES[index])
        for index in range(count)
    ]
    ledger = h.add_ledger(repos, users[0], name="旅行账本")
    members = [
        h.add_member(
            repos,
            ledger,
            users[index],
            role=Role.OWNER if index == 0 else Role.MEMBER,
            join_seq=index,
        )
        for index in range(count)
    ]
    return ledger, users, members


def _add_trip(repos, ledger, users, members):
    """甲垫付 120 元，三人各摊 40 元。"""
    return h.add_transaction(
        repos,
        ledger,
        users[0],
        members[0],
        amount_cents=12000,
        status=TransactionStatus.EFFECTIVE,
        participant_ids=[member.member_id for member in members],
        note="门票",
    )


def _net(cards: list[BalanceCard]) -> dict[str, int]:
    return {card.name: card.balance.net_cents for card in cards}


def _items(repos, settlement_id: str) -> dict[str, object]:
    """按应付成员标识索引转账建议。"""
    return {
        item.from_member_id: item
        for item in repos.settlements.items(settlement_id)
    }


def _locked_plan(repos, users, members, service: SettlementService):
    """生成并锁定方案，返回 (settlement, 建议字典)。"""
    ledger = repos.ledgers.by_id(members[0].ledger_id)
    settlement = service.create(users[0].user_id, ledger.ledger_id)
    service.lock(users[0].user_id, settlement.settlement_id, 1)
    return settlement, _items(repos, settlement.settlement_id)


def test_balances_three_members_sum_to_zero(repos) -> None:
    ledger, users, members = _setup(repos)
    _add_trip(repos, ledger, users, members)
    service = SettlementService(repos)

    cards = service.balances(users[1].user_id, ledger.ledger_id)
    assert _net(cards) == {"甲": 8000, "乙": -4000, "丙": -4000}
    assert sum(card.balance.net_cents for card in cards) == 0
    by_name = {card.name: card.balance for card in cards}
    assert (by_name["甲"].receivable_cents, by_name["甲"].payable_cents) == (8000, 0)
    assert (by_name["乙"].receivable_cents, by_name["乙"].payable_cents) == (0, 4000)
    assert by_name["丙"].current_round_remaining_cents == 4000


def test_create_draft_items_basis_and_view(repos) -> None:
    ledger, users, members = _setup(repos)
    transaction = _add_trip(repos, ledger, users, members)
    service = SettlementService(repos)

    settlement = service.create(users[0].user_id, ledger.ledger_id)
    assert settlement.status is SettlementStatus.DRAFT
    assert settlement.version == 1
    assert repos.settlements.snapshot(settlement.settlement_id) is None

    items = repos.settlements.items(settlement.settlement_id)
    assert {
        (item.from_member_id, item.to_member_id, item.amount_cents) for item in items
    } == {
        (members[1].member_id, members[0].member_id, 4000),
        (members[2].member_id, members[0].member_id, 4000),
    }
    for item in items:
        basis = json.loads(item.basis)
        assert basis["source_transaction_ids"] == [transaction.transaction_id]
        assert basis["matched_cents"] == item.amount_cents

    view = service.current(users[1].user_id, ledger.ledger_id)
    assert view is not None
    assert view.status_text == "草稿"
    assert view.can_lock and view.can_cancel
    assert view.snapshot_at is None
    assert {(line.from_name, line.to_name) for line in view.lines} == {("乙", "甲"), ("丙", "甲")}
    assert all(line.paid_cents == 0 and line.remaining_cents == 4000 for line in view.lines)
    assert not view.repayments


def test_create_rejects_pending_review_and_correction(repos) -> None:
    ledger, users, members = _setup(repos)
    transaction = _add_trip(repos, ledger, users, members)
    h.add_transaction(
        repos, ledger, users[1], members[1],
        amount_cents=5000, status=TransactionStatus.PENDING_REVIEW,
    )
    h.add_refund(
        repos, transaction, users[0], amount_cents=1000,
        allocations=[(members[0].member_id, 1000)],
    )
    service = SettlementService(repos)
    error = h.expect_error(
        ErrorCode.E_STATE, service.create, users[0].user_id, ledger.ledger_id
    )
    assert "待审核收支 1 笔" in str(error)
    assert "待审核退款 1 笔" in str(error)
    assert error.blockers == ["待审核收支 1 笔", "待审核退款 1 笔"]

    h.add_correction(repos, ledger, TargetType.TRANSACTION, transaction.transaction_id, users[1])
    error = h.expect_error(
        ErrorCode.E_STATE, service.create, users[0].user_id, ledger.ledger_id
    )
    assert "待处理更正 1 件" in str(error)


def test_create_rejects_zero_balance_open_plan_and_member(repos) -> None:
    ledger, users, members = _setup(repos)
    service = SettlementService(repos)
    h.expect_error(ErrorCode.E_STATE, service.create, users[0].user_id, ledger.ledger_id)
    h.expect_error(ErrorCode.E_FORBIDDEN, service.create, users[1].user_id, ledger.ledger_id)

    _add_trip(repos, ledger, users, members)
    settlement = service.create(users[0].user_id, ledger.ledger_id)
    error = h.expect_error(
        ErrorCode.E_STATE, service.create, users[0].user_id, ledger.ledger_id
    )
    assert "未结清方案" in str(error)
    assert repos.settlements.open_for_ledger(ledger.ledger_id).settlement_id == (
        settlement.settlement_id
    )


def test_lock_saves_frozen_snapshot_and_publishes_event(repos) -> None:
    ledger, users, members = _setup(repos)
    transaction = _add_trip(repos, ledger, users, members)
    received: list[object] = []
    bus = EventBus()
    bus.subscribe("SettlementLocked", received.append)
    service = SettlementService(repos, events=bus)

    settlement = service.create(users[0].user_id, ledger.ledger_id)
    locked = service.lock(users[0].user_id, settlement.settlement_id, 1)
    assert locked.status is SettlementStatus.LOCKED
    assert locked.version == 2
    assert [event.type for event in received] == ["SettlementLocked"]

    snapshot = repos.settlements.snapshot(settlement.settlement_id)
    assert snapshot is not None
    assert snapshot.ledger_version == repos.ledgers.by_id(ledger.ledger_id).version
    assert snapshot.transaction_id_list() == [transaction.transaction_id]
    rows = {row["member_id"]: row["net_cents"] for row in snapshot.balance_rows()}
    assert rows == {
        members[0].member_id: 8000,
        members[1].member_id: -4000,
        members[2].member_id: -4000,
    }
    actions = {log.action for log in repos.logs.query(ledger_id=ledger.ledger_id)}
    assert {"CREATE", "LOCK"} <= actions

    # 锁定后再记一笔，快照保持不变
    h.add_transaction(
        repos, ledger, users[1], members[1], amount_cents=3000,
        status=TransactionStatus.EFFECTIVE,
        participant_ids=[member.member_id for member in members],
    )
    again = repos.settlements.snapshot(settlement.settlement_id)
    assert again.member_balances == snapshot.member_balances
    assert again.transaction_id_list() == [transaction.transaction_id]

    h.expect_error(
        ErrorCode.E_CONFLICT, service.lock, users[0].user_id, settlement.settlement_id, 1
    )
    h.expect_error(
        ErrorCode.E_STATE, service.lock, users[0].user_id, settlement.settlement_id, 2
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN, service.lock, users[1].user_id, settlement.settlement_id, 2
    )


def test_register_confirm_partial_then_closed(repos) -> None:  # pylint: disable=too-many-locals
    ledger, users, members = _setup(repos)
    _add_trip(repos, ledger, users, members)
    received: list[object] = []
    bus = EventBus()
    bus.subscribe("SettlementClosed", received.append)
    service = SettlementService(repos, events=bus)

    settlement, items = _locked_plan(repos, users, members, service)
    item_b = items[members[1].member_id]
    view = service.current(users[0].user_id, ledger.ledger_id)
    assert view is not None and view.settlement.status is SettlementStatus.LOCKED

    repayment = service.register_repayment(users[1].user_id, item_b.item_id, 4000)
    assert repayment.status is RepaymentStatus.PENDING
    assert repayment.version == 1
    assert (repayment.payer_id, repayment.payee_id) == (
        members[1].member_id, members[0].member_id,
    )
    view = service.current(users[0].user_id, ledger.ledger_id)
    line = next(line for line in view.lines if line.item.item_id == item_b.item_id)
    assert (line.paid_cents, line.remaining_cents) == (0, 4000)
    assert view.repayments[0].payer_name == "乙"
    assert view.repayments[0].payee_name == "甲"
    assert view.repayments[0].confirmed is False

    h.expect_error(
        ErrorCode.E_LIMIT, service.register_repayment, users[1].user_id, item_b.item_id, 1
    )

    confirmed = service.confirm_repayment(users[0].user_id, repayment.repayment_id, 1)
    assert confirmed.status is RepaymentStatus.CONFIRMED
    assert confirmed.version == 2
    assert confirmed.confirmed_at is not None
    assert repos.settlements.by_id(settlement.settlement_id).status is (
        SettlementStatus.PARTIALLY_PAID
    )
    assert repos.settlements.confirmation(repayment.repayment_id).confirmed_by == users[0].user_id
    view = service.current(users[1].user_id, ledger.ledger_id)
    line = next(line for line in view.lines if line.item.item_id == item_b.item_id)
    assert (line.paid_cents, line.remaining_cents) == (4000, 0)
    assert view.status_text == "部分已还"
    assert not view.can_lock and not view.can_cancel
    assert view.repayments[0].confirmed is True
    h.expect_error(
        ErrorCode.E_STATE, service.confirm_repayment, users[0].user_id,
        repayment.repayment_id, 2,
    )

    item_c = items[members[2].member_id]
    repayment_c = service.register_repayment(users[2].user_id, item_c.item_id, 4000)
    service.confirm_repayment(users[0].user_id, repayment_c.repayment_id, 1)
    closed = repos.settlements.by_id(settlement.settlement_id)
    assert closed.status is SettlementStatus.CLOSED
    assert closed.closed_at is not None
    assert [event.type for event in received] == ["SettlementClosed"]
    assert service.current(users[0].user_id, ledger.ledger_id) is None
    assert _net(service.balances(users[0].user_id, ledger.ledger_id)) == {
        "甲": 0, "乙": 0, "丙": 0,
    }


def test_repayment_permissions_and_limits(repos) -> None:
    ledger, users, members = _setup(repos)
    _add_trip(repos, ledger, users, members)
    service = SettlementService(repos)
    settlement, items = _locked_plan(repos, users, members, service)
    item_b = items[members[1].member_id]

    h.expect_error(
        ErrorCode.E_FORBIDDEN, service.register_repayment, users[0].user_id, item_b.item_id, 100
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN, service.register_repayment, users[2].user_id, item_b.item_id, 100
    )
    h.expect_error(
        ErrorCode.E_LIMIT, service.register_repayment, users[1].user_id, item_b.item_id, 4001
    )
    h.expect_error(
        ErrorCode.E_VALIDATION, service.register_repayment, users[1].user_id, item_b.item_id, 0
    )
    repayment = service.register_repayment(users[1].user_id, item_b.item_id, 4000)

    h.expect_error(
        ErrorCode.E_FORBIDDEN, service.confirm_repayment, users[1].user_id,
        repayment.repayment_id, 1,
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN, service.confirm_repayment, users[2].user_id,
        repayment.repayment_id, 1,
    )
    h.expect_error(
        ErrorCode.E_CONFLICT, service.confirm_repayment, users[0].user_id,
        repayment.repayment_id, 99,
    )

    # 手工写入一笔超过应付额的登记，确认时被剩余额度拦下
    over = Repayment(
        repayment_id=new_id(),
        settlement_id=settlement.settlement_id,
        item_id=item_b.item_id,
        payer_id=item_b.from_member_id,
        payee_id=item_b.to_member_id,
        amount_cents=4001,
    )
    repos.settlements.add_repayment(over)
    h.expect_error(
        ErrorCode.E_LIMIT, service.confirm_repayment, users[0].user_id,
        over.repayment_id, 1,
    )


def test_withdraw_and_reject_repayment(repos) -> None:
    ledger, users, members = _setup(repos)
    _add_trip(repos, ledger, users, members)
    service = SettlementService(repos)
    settlement, items = _locked_plan(repos, users, members, service)
    item_b = items[members[1].member_id]

    repayment = service.register_repayment(users[1].user_id, item_b.item_id, 1500)
    h.expect_error(
        ErrorCode.E_FORBIDDEN, service.withdraw_repayment, users[2].user_id,
        repayment.repayment_id, 1,
    )
    withdrawn = service.withdraw_repayment(users[1].user_id, repayment.repayment_id, 1)
    assert withdrawn.status is RepaymentStatus.WITHDRAWN
    h.expect_error(
        ErrorCode.E_STATE, service.confirm_repayment, users[0].user_id,
        repayment.repayment_id, 2,
    )

    again = service.register_repayment(users[1].user_id, item_b.item_id, 4000)
    h.expect_error(
        ErrorCode.E_FORBIDDEN, service.reject_repayment, users[1].user_id,
        again.repayment_id, "没收到", 1,
    )
    h.expect_error(
        ErrorCode.E_VALIDATION, service.reject_repayment, users[0].user_id,
        again.repayment_id, "   ", 1,
    )
    rejected = service.reject_repayment(users[0].user_id, again.repayment_id, "没收到", 1)
    assert rejected.status is RepaymentStatus.REJECTED
    assert rejected.reject_reason == "没收到"
    assert repos.settlements.by_id(settlement.settlement_id).status is SettlementStatus.LOCKED
    assert [log.action for log in repos.logs.query(ledger_id=ledger.ledger_id)][:2] == [
        "REJECT", "REGISTER",
    ]


def test_cancel_blocked_by_pending_repayment(repos) -> None:
    ledger, users, members = _setup(repos)
    _add_trip(repos, ledger, users, members)
    service = SettlementService(repos)
    settlement, items = _locked_plan(repos, users, members, service)
    item_b = items[members[1].member_id]
    repayment = service.register_repayment(users[1].user_id, item_b.item_id, 4000)

    h.expect_error(
        ErrorCode.E_FORBIDDEN, service.cancel, users[1].user_id,
        settlement.settlement_id, "越权", 3,
    )
    error = h.expect_error(
        ErrorCode.E_STATE, service.cancel, users[0].user_id,
        settlement.settlement_id, "改期重算", 3,
    )
    assert "还款登记" in str(error)
    stored = repos.settlements.repayment(repayment.repayment_id)
    assert stored.status is RepaymentStatus.PENDING
    assert repos.settlements.by_id(settlement.settlement_id).status is (
        SettlementStatus.LOCKED
    )

    withdrawn = service.withdraw_repayment(
        users[1].user_id, repayment.repayment_id, stored.version
    )
    assert withdrawn.status is RepaymentStatus.WITHDRAWN
    cancelled = service.cancel(users[0].user_id, settlement.settlement_id, "改期重算", 3)
    assert cancelled.status is SettlementStatus.CANCELLED
    assert cancelled.cancel_reason == "改期重算"
    assert cancelled.version == 4
    h.expect_error(
        ErrorCode.E_STATE, service.confirm_repayment, users[0].user_id,
        repayment.repayment_id, withdrawn.version,
    )

    new_plan = service.create(users[0].user_id, ledger.ledger_id)
    assert new_plan.status is SettlementStatus.DRAFT
    h.expect_error(
        ErrorCode.E_VALIDATION, service.cancel, users[0].user_id, new_plan.settlement_id, "", 1
    )


def test_cancel_rejected_when_payment_confirmed(repos) -> None:
    ledger, users, members = _setup(repos)
    _add_trip(repos, ledger, users, members)
    service = SettlementService(repos)
    settlement, items = _locked_plan(repos, users, members, service)
    item_b = items[members[1].member_id]
    repayment = service.register_repayment(users[1].user_id, item_b.item_id, 4000)
    service.confirm_repayment(users[0].user_id, repayment.repayment_id, 1)

    version = repos.settlements.by_id(settlement.settlement_id).version
    error = h.expect_error(
        ErrorCode.E_STATE, service.cancel, users[0].user_id,
        settlement.settlement_id, "不干了", version,
    )
    assert "部分已还" in str(error)
    assert repos.settlements.by_id(settlement.settlement_id).status is (
        SettlementStatus.PARTIALLY_PAID
    )


def test_register_repayment_is_idempotent(repos) -> None:
    ledger, users, members = _setup(repos)
    _add_trip(repos, ledger, users, members)
    service = SettlementService(repos)
    settlement, items = _locked_plan(repos, users, members, service)
    item_b = items[members[1].member_id]

    first = service.register_repayment(
        users[1].user_id, item_b.item_id, 1000, idempotency_key="rep-1"
    )
    second = service.register_repayment(
        users[1].user_id, item_b.item_id, 1000, idempotency_key="rep-1"
    )
    assert second.repayment_id == first.repayment_id
    assert len(repos.settlements.list_repayments(settlement.settlement_id)) == 1
    assert repos.idempotency.get("repayment", "rep-1").result_ref == first.repayment_id


def test_current_and_history_views(repos) -> None:
    ledger, users, members = _setup(repos)
    _add_trip(repos, ledger, users, members)
    service = SettlementService(repos)
    settlement = service.create(users[0].user_id, ledger.ledger_id)
    service.cancel(users[0].user_id, settlement.settlement_id, "不测了", 1)

    assert service.current(users[0].user_id, ledger.ledger_id) is None
    history = service.history(users[1].user_id, ledger.ledger_id)
    assert len(history) == 1
    assert history[0].status_text == "已取消"
    assert history[0].settlement.cancel_reason == "不测了"
    assert not history[0].can_lock and not history[0].can_cancel
    assert {line.from_name for line in history[0].lines} == {"乙", "丙"}


def test_adjustments_after_close_follow_refund_allocations(repos) -> None:
    ledger, users, members = _setup(repos)
    transaction = _add_trip(repos, ledger, users, members)
    service = SettlementService(repos)
    settlement, items = _locked_plan(repos, users, members, service)

    for index, member in enumerate(members[1:], start=1):
        item = items[member.member_id]
        repayment = service.register_repayment(users[index].user_id, item.item_id, 4000)
        service.confirm_repayment(users[0].user_id, repayment.repayment_id, 1)
    assert repos.settlements.by_id(settlement.settlement_id).status is SettlementStatus.CLOSED
    assert service.adjustments(users[0].user_id, ledger.ledger_id) == []
    h.expect_error(
        ErrorCode.E_STATE, service.record_adjustment, users[0].user_id, ledger.ledger_id
    )

    h.add_refund(
        repos, transaction, users[0], amount_cents=3000,
        allocations=[
            (members[0].member_id, 1000),
            (members[1].member_id, 1000),
            (members[2].member_id, 1000),
        ],
        status=RefundStatus.EFFECTIVE,
    )
    assert _net(service.balances(users[0].user_id, ledger.ledger_id)) == {
        "甲": -2000, "乙": 1000, "丙": 1000,
    }
    adjustments = service.record_adjustment(users[0].user_id, ledger.ledger_id)
    assert {
        (item.from_member_id, item.to_member_id, item.amount_cents)
        for item in adjustments
    } == {
        (members[0].member_id, members[1].member_id, 1000),
        (members[0].member_id, members[2].member_id, 1000),
    }
    stored = service.adjustments(users[1].user_id, ledger.ledger_id)
    assert len(stored) == 2
    assert all(item.status is AdjustmentStatus.PENDING for item in stored)
    assert all(item.settlement_id == settlement.settlement_id for item in stored)
    cards = service.balances(users[0].user_id, ledger.ledger_id)
    assert {card.name: card.balance.next_round_diff_cents for card in cards} == {
        "甲": -2000, "乙": 1000, "丙": 1000,
    }
    h.expect_error(
        ErrorCode.E_STATE, service.record_adjustment, users[0].user_id, ledger.ledger_id
    )
