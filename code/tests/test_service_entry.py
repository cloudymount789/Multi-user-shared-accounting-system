"""EntryService 服务测试：录入、均分、自定义分摊、列表详情、撤回与重提。

覆盖 REQ-005、REQ-006、REQ-007、REQ-009、REQ-020、REQ-024。
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

import helpers as h
from ledger.core.enums import (
    Direction,
    LedgerType,
    MemberStatus,
    ReviewAction,
    Role,
    SettlementStatus,
    TargetType,
    TransactionStatus,
)
from ledger.core.errors import ErrorCode
from ledger.domain.identity import Ledger, LedgerMember, User
from ledger.domain.transaction import Category, Transaction
from ledger.infra.repositories import RepositorySet
from ledger.services.entry_service import EntryService
from ledger.services.views import SplitLine, TransactionDetail


@dataclass(frozen=True)
class SharedLedger:
    """共享账本测试场景：账主甲、成员乙丙与一个支出类别。"""

    owner: User
    user_b: User
    user_c: User
    ledger: Ledger
    owner_member: LedgerMember
    member_b: LedgerMember
    member_c: LedgerMember
    category: Category

    @property
    def all_member_ids(self) -> list[str]:
        return [self.owner_member.member_id, self.member_b.member_id, self.member_c.member_id]


def make_shared(repos: RepositorySet) -> SharedLedger:
    """建立三人共享账本。"""
    owner = h.add_user(repos, nickname="甲")
    user_b = h.add_user(repos, nickname="乙")
    user_c = h.add_user(repos, nickname="丙")
    ledger = h.add_ledger(repos, owner, name="共享账本")
    owner_member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    member_b = h.add_member(repos, ledger, user_b)
    member_c = h.add_member(repos, ledger, user_c)
    category = h.add_category(repos, ledger, name="餐饮")
    return SharedLedger(
        owner, user_b, user_c, ledger, owner_member, member_b, member_c, category
    )


@pytest.fixture()
def service(repos: RepositorySet) -> EntryService:
    """基于内存仓储集合的记账服务。"""
    return EntryService(repos)


@pytest.fixture()
def shared(repos: RepositorySet) -> SharedLedger:
    """三人共享账本场景。"""
    return make_shared(repos)


def shares_of(transaction: Transaction) -> list[tuple[str, int]]:
    """把分摊转成 (成员, 分) 列表。"""
    return [(split.member_id, split.share_cents) for split in transaction.splits]


def test_create_shared_120_three_people_each_40(repos, service, shared):
    """REQ-005：三人共同消费 120 元由甲付款，每人 40 元并进入待审核。"""
    transaction = service.create(
        shared.user_b.user_id,
        shared.ledger.ledger_id,
        Direction.EXPENSE,
        12000,
        shared.category.category_id,
        shared.owner_member.member_id,
        shared.all_member_ids,
    )

    assert transaction.status is TransactionStatus.PENDING_REVIEW
    assert transaction.payer_member_id == shared.owner_member.member_id
    assert transaction.payer_id == shared.owner.user_id
    assert transaction.recorder_id == shared.user_b.user_id
    assert transaction.amount_cents == 12000
    assert shares_of(transaction) == [
        (shared.owner_member.member_id, 4000),
        (shared.member_b.member_id, 4000),
        (shared.member_c.member_id, 4000),
    ]
    records = repos.reviews.list_by_target(
        TargetType.TRANSACTION, transaction.transaction_id
    )
    assert [record.action for record in records] == [ReviewAction.SUBMIT]
    assert records[0].reviewer_id == shared.user_b.user_id
    assert records[0].to_status == str(TransactionStatus.PENDING_REVIEW)


def test_preview_even_ten_yuan_three_people(repos, service, shared):
    """REQ-007：10 元三人均分为 3.34、3.33、3.33，顺序按加入顺序稳定。"""
    lines = service.preview_even(
        shared.owner.user_id, shared.ledger.ledger_id, 1000, shared.all_member_ids
    )

    assert isinstance(lines[0], SplitLine)
    assert [line.share_cents for line in lines] == [334, 333, 333]
    assert [line.display_name for line in lines] == ["甲", "乙", "丙"]
    assert sum(line.share_cents for line in lines) == 1000
    again = service.preview_even(
        shared.owner.user_id,
        shared.ledger.ledger_id,
        1000,
        list(reversed(shared.all_member_ids)),
    )
    assert [line.share_cents for line in again] == [334, 333, 333]


def test_preview_custom_validates_total(repos, service, shared):
    """REQ-006：7 元加 3 元对应 10 元通过，7 元加 2.99 元失败。"""
    good = service.preview_custom(
        shared.owner.user_id,
        shared.ledger.ledger_id,
        1000,
        [(shared.owner_member.member_id, 700), (shared.member_b.member_id, 300)],
    )
    assert [line.share_cents for line in good] == [700, 300]

    error = h.expect_error(
        ErrorCode.E_VALIDATION,
        service.preview_custom,
        shared.owner.user_id,
        shared.ledger.ledger_id,
        1000,
        [(shared.owner_member.member_id, 700), (shared.member_b.member_id, 299)],
    )
    assert error.field in ("shares", "total_cents")


def test_create_rejects_invalid_amounts(repos, service, shared):
    """REQ-006：0.01 与 999999.99 通过，0、负数、越界与浮点失败。"""
    for amount in (1, 99_999_999):
        transaction = service.create(
            shared.owner.user_id,
            shared.ledger.ledger_id,
            Direction.EXPENSE,
            amount,
            shared.category.category_id,
            shared.owner_member.member_id,
            [shared.owner_member.member_id],
        )
        assert transaction.amount_cents == amount

    before = len(repos.transactions.list(shared.ledger.ledger_id))
    for amount in (0, -1, 100_000_000, 1.5, True, "10"):
        h.expect_error(
            ErrorCode.E_VALIDATION,
            service.create,
            shared.owner.user_id,
            shared.ledger.ledger_id,
            Direction.EXPENSE,
            amount,
            shared.category.category_id,
            shared.owner_member.member_id,
            [shared.owner_member.member_id],
        )
    assert len(repos.transactions.list(shared.ledger.ledger_id)) == before


def test_create_rejects_duplicate_or_foreign_members(repos, service, shared):
    """REQ-007：参与者不重复，付款人与参与者必须是本账本有效成员。"""
    h.expect_error(
        ErrorCode.E_VALIDATION,
        service.create,
        shared.owner.user_id,
        shared.ledger.ledger_id,
        Direction.EXPENSE,
        1000,
        shared.category.category_id,
        shared.owner_member.member_id,
        [shared.member_b.member_id, shared.member_b.member_id],
    )

    other_owner = h.add_user(repos, nickname="外账用户")
    other_ledger = h.add_ledger(repos, other_owner, name="另一个账本")
    foreign_member = h.add_member(repos, other_ledger, other_owner, role=Role.OWNER)
    h.expect_error(
        ErrorCode.E_NOT_FOUND,
        service.create,
        shared.owner.user_id,
        shared.ledger.ledger_id,
        Direction.EXPENSE,
        1000,
        shared.category.category_id,
        foreign_member.member_id,
        [shared.owner_member.member_id],
    )

    shared.member_b.exit()
    repos.members.update(shared.member_b)
    error = h.expect_error(
        ErrorCode.E_VALIDATION,
        service.create,
        shared.owner.user_id,
        shared.ledger.ledger_id,
        Direction.EXPENSE,
        1000,
        shared.category.category_id,
        shared.member_b.member_id,
        [shared.owner_member.member_id],
    )
    assert error.field == "payer_member_id"


def test_create_rejects_category_from_other_ledger(repos, service, shared):
    """REQ-005：类别必须属于本账本。"""
    other_owner = h.add_user(repos, nickname="外账用户")
    other_ledger = h.add_ledger(repos, other_owner, name="另一个账本")
    other_member = h.add_member(repos, other_ledger, other_owner, role=Role.OWNER)
    other_category = h.add_category(repos, other_ledger, name="交通")

    error = h.expect_error(
        ErrorCode.E_VALIDATION,
        service.create,
        shared.owner.user_id,
        shared.ledger.ledger_id,
        Direction.EXPENSE,
        1000,
        other_category.category_id,
        shared.owner_member.member_id,
        [shared.owner_member.member_id],
    )
    assert error.field == "category_id"
    assert other_member.ledger_id == other_ledger.ledger_id


def test_create_personal_ledger_is_effective(repos, service):
    """REQ-008：个人记录保存即生效，审核记录直接指向已生效。"""
    owner = h.add_user(repos, nickname="个人用户")
    ledger = h.add_ledger(repos, owner, ledger_type=LedgerType.PERSONAL)
    member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    category = h.add_category(repos, ledger, name="日常")

    transaction = service.create(
        owner.user_id,
        ledger.ledger_id,
        Direction.EXPENSE,
        1234,
        category.category_id,
        member.member_id,
        [member.member_id],
    )
    assert transaction.status is TransactionStatus.EFFECTIVE
    record = repos.reviews.list_by_target(
        TargetType.TRANSACTION, transaction.transaction_id
    )[0]
    assert record.to_status == str(TransactionStatus.EFFECTIVE)


def test_create_is_idempotent(repos, service, shared):
    """REQ-020：同一幂等键重复提交返回已有记录，不重复落账。"""
    first = service.create(
        shared.owner.user_id,
        shared.ledger.ledger_id,
        Direction.EXPENSE,
        5000,
        shared.category.category_id,
        shared.owner_member.member_id,
        shared.all_member_ids,
        idempotency_key="entry-001",
    )
    second = service.create(
        shared.owner.user_id,
        shared.ledger.ledger_id,
        Direction.EXPENSE,
        5000,
        shared.category.category_id,
        shared.owner_member.member_id,
        shared.all_member_ids,
        idempotency_key="entry-001",
    )

    assert second.transaction_id == first.transaction_id
    assert len(repos.transactions.list(shared.ledger.ledger_id)) == 1


def test_list_shared_member_sees_all_and_exited_sees_related(repos, service, shared):
    """REQ-024：共享成员可见全部，退出成员只看本人相关记录。"""
    related = service.create(
        shared.owner.user_id,
        shared.ledger.ledger_id,
        Direction.EXPENSE,
        6000,
        shared.category.category_id,
        shared.owner_member.member_id,
        [shared.owner_member.member_id, shared.member_b.member_id],
    )
    unrelated = service.create(
        shared.user_b.user_id,
        shared.ledger.ledger_id,
        Direction.EXPENSE,
        3000,
        shared.category.category_id,
        shared.member_b.member_id,
        [shared.member_b.member_id, shared.member_c.member_id],
    )

    assert {row.transaction.transaction_id for row in service.list(
        shared.user_c.user_id, shared.ledger.ledger_id
    )} == {related.transaction_id, unrelated.transaction_id}

    shared.owner_member.exit()
    repos.members.update(shared.owner_member)
    visible = service.list(shared.owner.user_id, shared.ledger.ledger_id)
    assert [row.transaction.transaction_id for row in visible] == [related.transaction_id]

    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        service.detail,
        shared.owner.user_id,
        unrelated.transaction_id,
    )


def test_detail_returns_splits_versions_reviews_refunds_and_lock(repos, service, shared):
    """REQ-010、REQ-011：详情给出份额、版本、审核、退款、可退余额与锁定状态。"""
    transaction = service.create(
        shared.owner.user_id,
        shared.ledger.ledger_id,
        Direction.EXPENSE,
        9000,
        shared.category.category_id,
        shared.owner_member.member_id,
        shared.all_member_ids,
    )
    detail = service.detail(shared.owner.user_id, transaction.transaction_id)
    assert isinstance(detail, TransactionDetail)
    assert [line.share_cents for line in detail.splits] == [3000, 3000, 3000]
    assert detail.row.payer_name == "甲"
    assert detail.row.recorder_name == "甲"
    assert detail.versions == []
    assert [record.action for record in detail.reviews] == [ReviewAction.SUBMIT]
    assert detail.refunds == []
    assert [balance.refundable_cents for balance in detail.refundable] == [3000, 3000, 3000]
    assert detail.is_locked is False

    h.add_settlement(
        repos,
        shared.ledger,
        shared.owner,
        items=[(shared.member_b.member_id, shared.owner_member.member_id, 6000)],
        status=SettlementStatus.LOCKED,
        transaction_ids=[transaction.transaction_id],
    )
    locked_detail = service.detail(shared.owner.user_id, transaction.transaction_id)
    assert locked_detail.is_locked is True


def test_withdraw_then_resubmit_keeps_history(repos, service, shared):
    """REQ-009：撤回后修改金额重提，版本号加一并保留旧版本快照。"""
    transaction = service.create(
        shared.owner.user_id,
        shared.ledger.ledger_id,
        Direction.EXPENSE,
        12000,
        shared.category.category_id,
        shared.owner_member.member_id,
        shared.all_member_ids,
    )
    withdrawn = service.withdraw(
        shared.owner.user_id, transaction.transaction_id, transaction.version
    )
    assert withdrawn.status is TransactionStatus.WITHDRAWN
    assert withdrawn.version == 2

    updated = service.resubmit(
        shared.owner.user_id,
        transaction.transaction_id,
        {"amount_cents": 9000},
        withdrawn.version,
    )
    assert updated.status is TransactionStatus.PENDING_REVIEW
    assert updated.amount_cents == 9000
    assert updated.current_version_no == 2
    assert updated.version == 3
    assert [split.share_cents for split in updated.splits] == [3000, 3000, 3000]

    versions = repos.transactions.versions(transaction.transaction_id)
    assert len(versions) == 1
    assert versions[0].version_no == 1
    assert '"amount_cents": 12000' in versions[0].snapshot


def test_withdraw_and_edit_rules(repos, service, shared):
    """REQ-009：只有提交者可撤回，已生效记录不能直接撤回或重提。"""
    transaction = service.create(
        shared.user_b.user_id,
        shared.ledger.ledger_id,
        Direction.EXPENSE,
        5000,
        shared.category.category_id,
        shared.member_b.member_id,
        [shared.member_b.member_id],
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        service.withdraw,
        shared.owner.user_id,
        transaction.transaction_id,
        transaction.version,
    )
    h.expect_error(
        ErrorCode.E_CONFLICT,
        service.withdraw,
        shared.user_b.user_id,
        transaction.transaction_id,
        99,
    )

    transaction.status = TransactionStatus.EFFECTIVE
    repos.transactions.update(transaction, transaction.version)
    effective_version = transaction.version
    h.expect_error(
        ErrorCode.E_STATE,
        service.withdraw,
        shared.user_b.user_id,
        transaction.transaction_id,
        effective_version,
    )
    h.expect_error(
        ErrorCode.E_STATE,
        service.resubmit,
        shared.user_b.user_id,
        transaction.transaction_id,
        {"note": "改备注"},
        effective_version,
    )


def test_suggest_categories_filters_direction(repos, service, shared):
    """REQ-005：类别建议按方向过滤。"""
    h.add_category(repos, shared.ledger, name="工资", direction=Direction.INCOME)
    expense = service.suggest_categories(
        shared.owner.user_id, shared.ledger.ledger_id, Direction.EXPENSE
    )
    income = service.suggest_categories(
        shared.owner.user_id, shared.ledger.ledger_id, "INCOME"
    )
    assert [category.name for category in expense] == ["餐饮"]
    assert [category.name for category in income] == ["工资"]
    assert shared.member_c.status is MemberStatus.ACTIVE
