"""结算模块四个已确认缺陷的回归测试（REQ-015、REQ-017、REQ-019、REQ-021）。

每条用例都先按需求口径断言应有结果，修复前应当失败；
金额一律写成整数分，断言里给出具体数值，不为了跑绿而放宽。

对应问题：
1. 已确认差额被重复计入净额；
2. 共同收入不进结算净额；
3. 锁定不复查草稿期间新生的账目；
4. 存在未结清方案时仍可登记差额。
"""

from __future__ import annotations

import helpers as h
from ledger.core.enums import (
    AdjustmentStatus,
    Direction,
    RefundStatus,
    Role,
    SettlementStatus,
    TransactionStatus,
)
from ledger.core.errors import ErrorCode
from ledger.services.entry_service import EntryService
from ledger.services.settlement_service import SettlementService
from ledger.services.views import BalanceCard

_NAMES = ["甲", "乙", "丙"]


def _setup(repos):
    """三人共享账本，甲为账主，乙丙为普通成员。"""
    users = [
        h.add_user(repos, phone=f"1380000000{index + 1}", nickname=_NAMES[index])
        for index in range(3)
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
        for index in range(3)
    ]
    expense_category = h.add_category(
        repos, ledger, name="餐饮", direction=Direction.EXPENSE
    )
    income_category = h.add_category(
        repos, ledger, name="工资", direction=Direction.INCOME
    )
    return ledger, users, members, expense_category, income_category


def _record(
    repos,
    ledger,
    users,
    members,
    category,
    amount_cents: int,
    payer_index: int = 0,
    direction: Direction = Direction.EXPENSE,
):
    """经助手写入一笔已生效的共享收支，三人均参与。"""
    return h.add_transaction(
        repos,
        ledger,
        users[payer_index],
        members[payer_index],
        amount_cents=amount_cents,
        category=category,
        direction=direction,
        status=TransactionStatus.EFFECTIVE,
        participant_ids=[member.member_id for member in members],
    )


def _member_index(members, member_id: str) -> int:
    return next(
        index for index, member in enumerate(members) if member.member_id == member_id
    )


def _member_name(members, member_id: str) -> str:
    return _NAMES[_member_index(members, member_id)]


def _nets(service: SettlementService, user_id: str, ledger_id: str) -> dict[str, int]:
    cards: list[BalanceCard] = service.balances(user_id, ledger_id)
    return {card.name: card.balance.net_cents for card in cards}


def _suggestions(repos, members, settlement_id: str) -> list[tuple[str, str, int]]:
    rows = [
        (
            _member_name(members, item.from_member_id),
            _member_name(members, item.to_member_id),
            item.amount_cents,
        )
        for item in repos.settlements.items(settlement_id)
    ]
    return sorted(rows, key=lambda row: (_NAMES.index(row[0]), _NAMES.index(row[1])))


def _pay_all(repos, service, users, members, settlement_id: str) -> None:
    """应付方逐笔登记还款，应收方逐笔确认收款。"""
    for item in repos.settlements.items(settlement_id):
        payer_index = _member_index(members, item.from_member_id)
        payee_index = _member_index(members, item.to_member_id)
        repayment = service.register_repayment(
            users[payer_index].user_id, item.item_id, item.amount_cents
        )
        service.confirm_repayment(
            users[payee_index].user_id, repayment.repayment_id, 1
        )


def _confirm_adjustment(service, users, members, adjustment) -> None:
    """差额由提出方之外的往来另一方确认。"""
    requester_index = next(
        index
        for index, user in enumerate(users)
        if user.user_id == adjustment.requested_by
    )
    requester_member_id = members[requester_index].member_id
    other_id = (
        adjustment.to_member_id
        if adjustment.from_member_id == requester_member_id
        else adjustment.from_member_id
    )
    service.decide_adjustment(
        users[_member_index(members, other_id)].user_id,
        adjustment.adjustment_id,
        True,
    )


def test_confirmed_adjustment_does_not_double_count_refund(repos):
    """缺陷 1：结清后退 30 元，确认差额后新一轮仍是甲退乙丙各 10 元。"""
    ledger, users, members, expense_category, _ = _setup(repos)
    service = SettlementService(repos)

    trip = _record(repos, ledger, users, members, expense_category, 12000)
    plan_a = service.create(users[0].user_id, ledger.ledger_id)
    service.lock(users[0].user_id, plan_a.settlement_id, plan_a.version)
    _pay_all(repos, service, users, members, plan_a.settlement_id)
    assert (
        repos.settlements.by_id(plan_a.settlement_id).status is SettlementStatus.CLOSED
    )

    # 甲收到 30 元退款，按份额比例三人各冲减 10 元
    h.add_refund(
        repos,
        trip,
        users[0],
        amount_cents=3000,
        allocations=[(member.member_id, 1000) for member in members],
        status=RefundStatus.EFFECTIVE,
    )
    assert _nets(service, users[0].user_id, ledger.ledger_id) == {
        "甲": -2000,
        "乙": 1000,
        "丙": 1000,
    }

    adjustments = service.record_adjustment(users[0].user_id, ledger.ledger_id)
    for adjustment in adjustments:
        _confirm_adjustment(service, users, members, adjustment)
    stored = service.adjustments(users[0].user_id, ledger.ledger_id)
    assert all(item.status is AdjustmentStatus.CONFIRMED for item in stored)

    # 差额只是历史凭据，确认后净额仍是退款造成的 -20/+10/+10
    assert _nets(service, users[0].user_id, ledger.ledger_id) == {
        "甲": -2000,
        "乙": 1000,
        "丙": 1000,
    }

    plan_b = service.create(users[0].user_id, ledger.ledger_id)
    assert _suggestions(repos, members, plan_b.settlement_id) == [
        ("甲", "乙", 1000),
        ("甲", "丙", 1000),
    ]


def test_shared_income_enters_net_balances(repos):
    """缺陷 2：甲代收 120 元共同收入，净额甲 -8000、乙丙各 +4000。"""
    ledger, users, members, _, income_category = _setup(repos)
    service = SettlementService(repos)

    _record(
        repos,
        ledger,
        users,
        members,
        income_category,
        12000,
        direction=Direction.INCOME,
    )
    nets = _nets(service, users[0].user_id, ledger.ledger_id)
    assert nets == {"甲": -8000, "乙": 4000, "丙": 4000}
    assert sum(nets.values()) == 0

    plan = service.create(users[0].user_id, ledger.ledger_id)
    assert _suggestions(repos, members, plan.settlement_id) == [
        ("甲", "乙", 4000),
        ("甲", "丙", 4000),
    ]


def test_lock_rejects_changed_accounts(repos):
    """缺陷 3：草稿期间新增支出后锁定应报 E_CONFLICT，不写旧建议之外的快照。"""
    ledger, users, members, expense_category, _ = _setup(repos)
    service = SettlementService(repos)

    _record(repos, ledger, users, members, expense_category, 12000)
    plan = service.create(users[0].user_id, ledger.ledger_id)
    assert _suggestions(repos, members, plan.settlement_id) == [
        ("乙", "甲", 4000),
        ("丙", "甲", 4000),
    ]

    # 草稿期间又有一笔共享支出生效：乙付 90 元，三人各 30 元
    late = _record(repos, ledger, users, members, expense_category, 9000, payer_index=1)

    error = h.expect_error(
        ErrorCode.E_CONFLICT,
        service.lock,
        users[0].user_id,
        plan.settlement_id,
        plan.version,
    )
    assert "账目已变化" in str(error)
    assert "重新生成方案" in str(error)
    assert (
        repos.settlements.by_id(plan.settlement_id).status is SettlementStatus.DRAFT
    )
    assert repos.settlements.snapshot(plan.settlement_id) is None
    detail = EntryService(repos).detail(users[0].user_id, late.transaction_id)
    assert detail.is_locked is False


def _closed_round(repos, service, ledger, users, members, expense_category):
    """做一轮完整结算并归档，作为已归档方案。"""
    _record(repos, ledger, users, members, expense_category, 12000)
    plan = service.create(users[0].user_id, ledger.ledger_id)
    service.lock(users[0].user_id, plan.settlement_id, plan.version)
    _pay_all(repos, service, users, members, plan.settlement_id)
    assert repos.settlements.by_id(plan.settlement_id).status is SettlementStatus.CLOSED


def _half_paid_round(repos, service, ledger, users, members, expense_category):
    """再做一轮，只让乙付清自己那 40 元，丙仍欠 40 元。"""
    _record(repos, ledger, users, members, expense_category, 12000)
    plan = service.create(users[0].user_id, ledger.ledger_id)
    service.lock(users[0].user_id, plan.settlement_id, plan.version)
    item = next(
        item
        for item in repos.settlements.items(plan.settlement_id)
        if item.from_member_id == members[1].member_id
    )
    repayment = service.register_repayment(users[1].user_id, item.item_id, 4000)
    service.confirm_repayment(users[0].user_id, repayment.repayment_id, 1)
    assert (
        repos.settlements.by_id(plan.settlement_id).status
        is SettlementStatus.PARTIALLY_PAID
    )
    return plan


def test_record_adjustment_rejected_while_plan_open(repos):
    """缺陷 4：方案 B 只收一半时，不能把本轮欠款再登记成下一轮差额。"""
    ledger, users, members, expense_category, _ = _setup(repos)
    service = SettlementService(repos)

    _closed_round(repos, service, ledger, users, members, expense_category)
    _half_paid_round(repos, service, ledger, users, members, expense_category)

    error = h.expect_error(
        ErrorCode.E_STATE,
        service.record_adjustment,
        users[0].user_id,
        ledger.ledger_id,
    )
    assert "未结清" in str(error)
    assert service.adjustments(users[0].user_id, ledger.ledger_id) == []
