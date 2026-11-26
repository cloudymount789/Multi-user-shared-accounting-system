"""QueryService 服务测试：组合查询、个人汇总、分类与成员统计。"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from ledger.core.enums import (
    Direction,
    LedgerType,
    MemberStatus,
    RefundStatus,
    Role,
    SettlementStatus,
    TransactionStatus,
)
from ledger.domain.readmodel import QueryCondition
from ledger.domain.settlement import Repayment
import helpers as h
from ledger.services.query_service import QueryService


def _shared_ledger(repos):
    owner = h.add_user(repos, nickname="甲")
    ledger = h.add_ledger(repos, owner, name="旅行账")
    return owner, ledger, h.add_member(repos, ledger, owner, role=Role.OWNER)


def test_query_combines_four_conditions_and_paginates(repos):
    owner, ledger, owner_member = _shared_ledger(repos)
    other_user = h.add_user(repos, nickname="乙")
    other = h.add_member(repos, ledger, other_user)
    food = h.add_category(repos, ledger, name="餐饮")
    transport = h.add_category(repos, ledger, name="交通")

    target = h.add_transaction(
        repos, ledger, owner, owner_member, amount_cents=5000, category=food,
        occurred_at=datetime(2026, 10, 5, 12, 0), note="午餐",
        status=TransactionStatus.EFFECTIVE,
    )
    h.add_transaction(
        repos, ledger, other_user, other, amount_cents=12000, category=transport,
        occurred_at=datetime(2026, 10, 6, 9, 0), note="打车",
        status=TransactionStatus.EFFECTIVE,
    )
    h.add_transaction(
        repos, ledger, owner, owner_member, amount_cents=3000, category=food,
        occurred_at=datetime(2026, 11, 1, 9, 0), note="午餐",
        status=TransactionStatus.EFFECTIVE,
    )

    condition = QueryCondition(
        category_ids=[food.category_id],
        member_ids=[owner_member.member_id],
        date_from=date(2026, 10, 1),
        date_to=date(2026, 10, 31),
        amount_min_cents=4000,
        amount_max_cents=6000,
        direction=Direction.EXPENSE,
        keyword="午餐",
    )
    rows = QueryService(repos).query(owner.user_id, ledger.ledger_id, condition)
    assert [row.transaction.transaction_id for row in rows] == [target.transaction_id]
    assert rows[0].category_name == "餐饮"
    assert rows[0].payer_name == "甲"
    assert rows[0].participant_names == ["甲", "乙"]

    page = QueryService(repos).query(owner.user_id, ledger.ledger_id, condition, limit=1)
    assert len(page) == 1

    with pytest.raises(Exception) as excinfo:
        QueryCondition(date_from=date(2026, 10, 31), date_to=date(2026, 10, 1))
    assert getattr(excinfo.value, "code", "") == "E_VALIDATION"
    with pytest.raises(Exception) as excinfo:
        QueryCondition(amount_min_cents=6000, amount_max_cents=4000)
    assert getattr(excinfo.value, "code", "") == "E_VALIDATION"


def test_query_member_matches_payer_not_only_split(repos):
    owner, ledger, owner_member = _shared_ledger(repos)
    payer_user = h.add_user(repos, nickname="乙")
    payer = h.add_member(repos, ledger, payer_user)
    # 乙付款但只有甲参与分摊，按成员查询仍应命中付款人乙
    paid_for_other = h.add_transaction(
        repos, ledger, payer_user, payer, amount_cents=2000,
        participant_ids=[owner_member.member_id], status=TransactionStatus.EFFECTIVE,
    )
    rows = QueryService(repos).query(
        owner.user_id,
        ledger.ledger_id,
        QueryCondition(member_ids=[payer.member_id]),
    )
    assert [row.transaction.transaction_id for row in rows] == [
        paid_for_other.transaction_id
    ]


def test_exited_member_only_sees_own_old_records(repos):
    owner, ledger, owner_member = _shared_ledger(repos)
    exited_user = h.add_user(repos, nickname="乙")
    exited = h.add_member(
        repos, ledger, exited_user, status=MemberStatus.EXITED
    )
    old = h.add_transaction(
        repos, ledger, owner, owner_member, amount_cents=8000,
        participant_ids=[owner_member.member_id, exited.member_id],
        status=TransactionStatus.EFFECTIVE,
    )
    h.add_transaction(
        repos, ledger, owner, owner_member, amount_cents=3000,
        participant_ids=[owner_member.member_id],
        status=TransactionStatus.EFFECTIVE,
    )
    rows = QueryService(repos).query(
        exited_user.user_id, ledger.ledger_id, QueryCondition()
    )
    assert [row.transaction.transaction_id for row in rows] == [old.transaction_id]


def test_personal_summary_private_plus_shared_share_excludes_pending(repos):
    owner, ledger, owner_member = _shared_ledger(repos)
    other = h.add_member(repos, ledger, h.add_user(repos, nickname="乙"))
    category = h.add_category(repos, ledger, name="餐饮")
    # 仅本人参与的私人消费 20 元，共享消费本人份额 40 元，待审核 10 元
    h.add_transaction(
        repos, ledger, owner, owner_member, amount_cents=2000, category=category,
        participant_ids=[owner_member.member_id], occurred_at=datetime(2026, 10, 3, 10, 0),
        status=TransactionStatus.EFFECTIVE,
    )
    h.add_transaction(
        repos, ledger, owner, owner_member, amount_cents=8000, category=category,
        participant_ids=[owner_member.member_id, other.member_id],
        occurred_at=datetime(2026, 10, 4, 10, 0), status=TransactionStatus.EFFECTIVE,
    )
    h.add_transaction(
        repos, ledger, owner, owner_member, amount_cents=1000, category=category,
        participant_ids=[owner_member.member_id], occurred_at=datetime(2026, 10, 5, 10, 0),
    )
    h.add_transaction(
        repos, ledger, owner, owner_member, amount_cents=5000, category=category,
        direction=Direction.INCOME, participant_ids=[owner_member.member_id],
        occurred_at=datetime(2026, 10, 6, 10, 0), status=TransactionStatus.EFFECTIVE,
    )
    summary = QueryService(repos).personal_summary(
        owner.user_id, ledger.ledger_id, 2026, 10
    )
    assert summary.gross_consumption_cents == 6000
    assert summary.net_consumption_cents == 6000
    assert summary.refund_amount_cents == 0
    assert summary.income_cents == 5000
    assert summary.by_category == {"餐饮": 6000}


def test_refund_hits_received_month_not_original_month(repos):
    owner = h.add_user(repos, nickname="甲")
    ledger = h.add_ledger(repos, owner, name="私人账", ledger_type=LedgerType.PERSONAL)
    member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    category = h.add_category(repos, ledger, name="购物")
    original = h.add_transaction(
        repos, ledger, owner, member, amount_cents=12000, category=category,
        participant_ids=[member.member_id], occurred_at=datetime(2026, 10, 10, 10, 0),
        status=TransactionStatus.EFFECTIVE,
    )
    h.add_refund(
        repos, original, owner, amount_cents=3000, received_at=date(2026, 11, 15),
        status=RefundStatus.EFFECTIVE,
    )
    service = QueryService(repos)
    october = service.personal_summary(owner.user_id, ledger.ledger_id, 2026, 10)
    november = service.personal_summary(owner.user_id, ledger.ledger_id, 2026, 11)
    assert october.gross_consumption_cents == 12000
    assert october.refund_amount_cents == 0
    assert october.net_consumption_cents == 12000
    assert november.gross_consumption_cents == 0
    assert november.refund_amount_cents == 3000
    assert november.net_consumption_cents == -3000
    assert november.by_category == {"购物": -3000}


def test_category_summary_and_member_statistics_use_settlement_basis(repos):
    owner, ledger, owner_member = _shared_ledger(repos)
    second_user = h.add_user(repos, nickname="乙")
    second = h.add_member(repos, ledger, second_user)
    food = h.add_category(repos, ledger, name="餐饮")
    transport = h.add_category(repos, ledger, name="交通")

    first = h.add_transaction(
        repos, ledger, owner, owner_member, amount_cents=10000, category=food,
        occurred_at=datetime(2026, 10, 5, 10, 0),
        splits=[(owner_member.member_id, 6000), (second.member_id, 4000)],
        status=TransactionStatus.EFFECTIVE,
    )
    h.add_transaction(
        repos, ledger, second_user, second,
        amount_cents=4000, category=transport,
        occurred_at=datetime(2026, 10, 6, 10, 0),
        splits=[(owner_member.member_id, 2000), (second.member_id, 2000)],
        status=TransactionStatus.EFFECTIVE,
    )
    h.add_refund(
        repos, first, owner, amount_cents=2000, received_at=date(2026, 10, 20),
        status=RefundStatus.EFFECTIVE,
        allocations=[(owner_member.member_id, 1200), (second.member_id, 800)],
    )

    service = QueryService(repos)
    categories = service.category_summary(
        owner.user_id, ledger.ledger_id, date(2026, 10, 1), date(2026, 10, 31)
    )
    assert categories == {"餐饮": 4800, "交通": 2000}

    settlement = h.add_settlement(
        repos, ledger, owner,
        items=[(second.member_id, owner_member.member_id, 1200)],
        status=SettlementStatus.LOCKED,
    )
    item = settlement.items[0]
    repos.settlements.add_repayment(
        Repayment(
            repayment_id="repayment-1",
            settlement_id=settlement.settlement_id,
            item_id=item.item_id,
            payer_id=second.member_id,
            payee_id=owner_member.member_id,
            amount_cents=200,
            status="CONFIRMED",
            confirmed_at=datetime(2026, 10, 21, 10, 0),
        )
    )

    rows = service.member_statistics(
        owner.user_id, ledger.ledger_id, date(2026, 10, 1), date(2026, 10, 31)
    )
    by_member = {row.statistics.member_id: row for row in rows}
    owner_stats = by_member[owner_member.member_id].statistics
    second_stats = by_member[second.member_id].statistics
    assert owner_stats.paid_cents == 10000
    assert owner_stats.share_cents == 8000
    assert owner_stats.refunded_cents == 1200
    assert second_stats.paid_cents == 4000
    assert second_stats.share_cents == 6000
    assert second_stats.refunded_cents == 800
    assert second_stats.confirmed_repayment_cents == 200
    assert owner_stats.receivable_cents == 1000
    assert second_stats.payable_cents == 1000
    assert owner_stats.receivable_cents - second_stats.payable_cents == 0
