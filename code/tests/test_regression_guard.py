"""幂等与权限入口缺陷的回归用例。

对应 REQ-003、REQ-016、REQ-020、REQ-024：幂等键按账本隔离、命中前先校验权限、
同键不同内容拒绝、预算评估不越权写入他人个人预算，以及退款可退额与类别建议的
可见性校验。每条用例在修复前失败，修复后通过。
"""

from __future__ import annotations

from datetime import date

import pytest

import helpers as h
from ledger.core.clock import today
from ledger.core.enums import (
    BudgetScope,
    Direction,
    LedgerType,
    MemberStatus,
    Role,
    TransactionStatus,
)
from ledger.core.errors import BusinessError, ErrorCode
from ledger.services.budget_service import BudgetService
from ledger.services.common import AccessGuard
from ledger.services.entry_service import EntryService
from ledger.services.refund_service import RefundService


def _service(repos) -> EntryService:
    return EntryService(repos, AccessGuard(repos))


# ---------------------------------------------------------------- 缺陷 1
def test_create_idempotency_key_isolated_by_ledger(repos) -> None:
    """REQ-020、REQ-024：不同账本用同一个幂等键，不能互相命中。"""
    jia = h.add_user(repos, phone="13920000001", nickname="甲")
    yi = h.add_user(repos, phone="13920000002", nickname="乙")
    jia_ledger = h.add_ledger(repos, jia, name="甲的账本")
    jia_member = h.add_member(repos, jia_ledger, jia, role=Role.OWNER)
    yi_ledger = h.add_ledger(repos, yi, name="乙的账本")
    yi_member = h.add_member(repos, yi_ledger, yi, role=Role.OWNER)
    jia_category = h.add_category(repos, jia_ledger, name="餐饮")
    yi_category = h.add_category(repos, yi_ledger, name="交通")
    service = _service(repos)

    first = service.create(
        actor_id=jia.user_id,
        ledger_id=jia_ledger.ledger_id,
        direction=Direction.EXPENSE,
        amount_cents=10000,
        category_id=jia_category.category_id,
        payer_member_id=jia_member.member_id,
        participant_member_ids=[jia_member.member_id],
        idempotency_key="k1",
    )
    second = service.create(
        actor_id=yi.user_id,
        ledger_id=yi_ledger.ledger_id,
        direction=Direction.EXPENSE,
        amount_cents=20000,
        category_id=yi_category.category_id,
        payer_member_id=yi_member.member_id,
        participant_member_ids=[yi_member.member_id],
        idempotency_key="k1",
    )

    assert second.transaction_id != first.transaction_id, (
        "乙用自己的账本、同一个键提交，拿回的却是甲的交易；幂等记录应按账本隔离"
    )
    assert second.ledger_id == yi_ledger.ledger_id
    assert second.amount_cents == 20000
    assert len(repos.transactions.list(yi_ledger.ledger_id)) == 1


def test_create_idempotency_hit_still_requires_record_permission(repos) -> None:
    """REQ-024：幂等命中不能排在权限校验之前，退出成员不能借旧键取回交易。"""
    jia = h.add_user(repos, phone="13920000003", nickname="甲")
    yi = h.add_user(repos, phone="13920000004", nickname="乙")
    ledger = h.add_ledger(repos, jia, name="家庭账")
    jia_member = h.add_member(repos, ledger, jia, role=Role.OWNER)
    yi_member = h.add_member(repos, ledger, yi, status=MemberStatus.EXITED)
    category = h.add_category(repos, ledger, name="餐饮")
    service = _service(repos)

    first = service.create(
        actor_id=jia.user_id,
        ledger_id=ledger.ledger_id,
        direction=Direction.EXPENSE,
        amount_cents=10000,
        category_id=category.category_id,
        payer_member_id=jia_member.member_id,
        participant_member_ids=[jia_member.member_id],
        idempotency_key="k-perm",
    )

    with pytest.raises(BusinessError) as error:
        service.create(
            actor_id=yi.user_id,
            ledger_id=ledger.ledger_id,
            direction=Direction.EXPENSE,
            amount_cents=10000,
            category_id=category.category_id,
            payer_member_id=yi_member.member_id,
            participant_member_ids=[yi_member.member_id],
            idempotency_key="k-perm",
        )

    assert error.value.code == ErrorCode.E_FORBIDDEN, (
        f"实际抛出 {error.value.code}；退出成员没有记账权限，应先被权限校验拒绝"
    )
    assert [item.transaction_id for item in repos.transactions.list(ledger.ledger_id)] == [
        first.transaction_id
    ]


# ---------------------------------------------------------------- 缺陷 2
def test_create_same_key_different_content_rejected(repos) -> None:
    """REQ-020：同键换金额再提交应抛 E_IDEMPOTENT，不能静默返回旧记录。"""
    owner = h.add_user(repos, phone="13920000005", nickname="甲")
    ledger = h.add_ledger(repos, owner, name="家庭账")
    member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    category = h.add_category(repos, ledger, name="餐饮")
    service = _service(repos)

    first = service.create(
        actor_id=owner.user_id,
        ledger_id=ledger.ledger_id,
        direction=Direction.EXPENSE,
        amount_cents=10000,
        category_id=category.category_id,
        payer_member_id=member.member_id,
        participant_member_ids=[member.member_id],
        idempotency_key="k2",
    )

    with pytest.raises(BusinessError) as error:
        service.create(
            actor_id=owner.user_id,
            ledger_id=ledger.ledger_id,
            direction=Direction.EXPENSE,
            amount_cents=20000,
            category_id=category.category_id,
            payer_member_id=member.member_id,
            participant_member_ids=[member.member_id],
            idempotency_key="k2",
        )

    assert error.value.code == ErrorCode.E_IDEMPOTENT
    assert error.value.message == "相同请求键对应不同请求内容", (
        f"实际提示是 {error.value.message!r}，应与 settlement_service 的文案一致"
    )
    assert [item.transaction_id for item in repos.transactions.list(ledger.ledger_id)] == [
        first.transaction_id
    ]


# ---------------------------------------------------------------- 缺陷 3
def test_budget_evaluate_skips_other_members_personal_budget(repos) -> None:
    """REQ-016、REQ-024：普通成员评估预算不得读写他人的个人预算。"""
    jia = h.add_user(repos, phone="13920000006", nickname="甲")
    yi = h.add_user(repos, phone="13920000007", nickname="乙")
    ledger = h.add_ledger(repos, jia, name="家庭账")
    jia_member = h.add_member(repos, ledger, jia, role=Role.OWNER)
    h.add_member(repos, ledger, yi)
    category = h.add_category(repos, ledger, name="餐饮")
    # 甲的份额 800 元，甲的月预算 1000 元，正好到 80%
    h.add_transaction(
        repos,
        ledger,
        jia,
        jia_member,
        amount_cents=80000,
        category=category,
        status=TransactionStatus.EFFECTIVE,
        splits=[(jia_member.member_id, 80000)],
    )
    budget = h.add_budget(
        repos,
        ledger,
        amount_cents=100000,
        scope=BudgetScope.PERSONAL,
        owner=jia,
        start_date=date(today().year, 1, 1),
        end_date=date(today().year, 12, 31),
    )
    service = BudgetService(repos, AccessGuard(repos))

    triggered = service.evaluate(yi.user_id, ledger.ledger_id, today())

    assert triggered == [], "乙的评估不应替甲触发提醒"
    assert repos.budgets.periods(budget.budget_id) == [], (
        "乙的评估往甲的个人预算写入了周期，个人预算只能由本人评估"
    )


# ---------------------------------------------------------------- 缺陷 4a
def test_remaining_rejects_exited_member_unrelated_expense(repos) -> None:
    """REQ-003、REQ-024：退出成员只能读本人相关支出的可退额。"""
    jia = h.add_user(repos, phone="13920000008", nickname="甲")
    yi = h.add_user(repos, phone="13920000009", nickname="乙")
    ledger = h.add_ledger(repos, jia, name="家庭账")
    jia_member = h.add_member(repos, ledger, jia, role=Role.OWNER)
    h.add_member(repos, ledger, yi, status=MemberStatus.EXITED)
    category = h.add_category(repos, ledger, name="餐饮")
    unrelated = h.add_transaction(
        repos,
        ledger,
        jia,
        jia_member,
        amount_cents=10000,
        category=category,
        status=TransactionStatus.EFFECTIVE,
        splits=[(jia_member.member_id, 10000)],
    )
    entry = _service(repos)
    with pytest.raises(BusinessError) as guarded:
        entry.detail(yi.user_id, unrelated.transaction_id)
    assert guarded.value.code == ErrorCode.E_FORBIDDEN

    refunds = RefundService(repos, AccessGuard(repos))
    with pytest.raises(BusinessError) as error:
        refunds.remaining(yi.user_id, unrelated.transaction_id)

    assert error.value.code == ErrorCode.E_FORBIDDEN, (
        f"实际抛出 {error.value.code}；remaining 应与 detail 一致，先做本人相关记录校验"
    )


# ---------------------------------------------------------------- 缺陷 4b
def test_suggest_categories_requires_membership(repos) -> None:
    """REQ-024：非成员不能借 ledger_id 列出他人私人账的类别。"""
    jia = h.add_user(repos, phone="13920000010", nickname="甲")
    bing = h.add_user(repos, phone="13920000011", nickname="丙")
    ledger = h.add_ledger(repos, jia, name="甲的私人账", ledger_type=LedgerType.PERSONAL)
    h.add_member(repos, ledger, jia, role=Role.OWNER)
    h.add_category(repos, ledger, name="餐饮")
    service = _service(repos)

    with pytest.raises(BusinessError) as error:
        service.suggest_categories(bing.user_id, ledger.ledger_id, Direction.EXPENSE)

    assert error.value.code == ErrorCode.E_FORBIDDEN, (
        f"实际抛出 {error.value.code}；类别建议入口也要走 AccessGuard 成员校验"
    )
