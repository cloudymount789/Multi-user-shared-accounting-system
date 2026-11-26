"""RefundService 服务测试：可退额度、按比例分配、登记、撤回与重提。

覆盖 REQ-007、REQ-009、REQ-011、REQ-020。
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

import helpers as h
from ledger.core.clock import today
from ledger.core.enums import (
    Direction,
    LedgerType,
    RefundStatus,
    ReviewAction,
    Role,
    TargetType,
    TransactionStatus,
)
from ledger.core.errors import ErrorCode
from ledger.domain.identity import Ledger, LedgerMember, User
from ledger.domain.transaction import Category, Transaction
from ledger.infra.repositories import RepositorySet
from ledger.services.entry_service import EntryService
from ledger.services.refund_service import RefundAllocationPreview, RefundService
from ledger.services.review_service import ReviewService
from ledger.services.views import RefundRow


@dataclass(frozen=True)
class Scene:
    """共享账本测试场景。"""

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


def make_scene(repos: RepositorySet) -> Scene:
    """建立三人共享账本。"""
    owner = h.add_user(repos, nickname="甲")
    user_b = h.add_user(repos, nickname="乙")
    user_c = h.add_user(repos, nickname="丙")
    ledger = h.add_ledger(repos, owner, name="共享账本")
    owner_member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    member_b = h.add_member(repos, ledger, user_b)
    member_c = h.add_member(repos, ledger, user_c)
    category = h.add_category(repos, ledger, name="餐饮")
    return Scene(owner, user_b, user_c, ledger, owner_member, member_b, member_c, category)


@pytest.fixture()
def scene(repos: RepositorySet) -> Scene:
    """三人共享账本。"""
    return make_scene(repos)


@pytest.fixture()
def entry(repos: RepositorySet) -> EntryService:
    """记账服务。"""
    return EntryService(repos)


@pytest.fixture()
def refunds(repos: RepositorySet) -> RefundService:
    """退款服务。"""
    return RefundService(repos)


@pytest.fixture()
def review(repos: RepositorySet) -> ReviewService:
    """审核服务。"""
    return ReviewService(repos)


def make_effective(
    repos: RepositorySet,
    entry: EntryService,
    review: ReviewService,
    scene: Scene,
    amount_cents: int = 10000,
    shares: list[tuple[str, int]] | None = None,
    direction: Direction = Direction.EXPENSE,
    category: Category | None = None,
) -> Transaction:
    """录入并审核通过一条共享记录。"""
    transaction = entry.create(
        scene.owner.user_id,
        scene.ledger.ledger_id,
        direction,
        amount_cents,
        (category or scene.category).category_id,
        scene.owner_member.member_id,
        participant_member_ids=None if shares else scene.all_member_ids,
        shares=shares,
    )
    if transaction.status is TransactionStatus.PENDING_REVIEW:
        review.approve(
            scene.owner.user_id,
            TargetType.TRANSACTION,
            transaction.transaction_id,
            transaction.version,
        )
    return repos.transactions.by_id(transaction.transaction_id, with_splits=True)


def allocations_sum(refund_id: str, repos: RepositorySet) -> dict[str, int]:
    """把退款分配转成成员到金额的字典。"""
    return {
        item.member_id: item.amount_cents
        for item in repos.refunds.allocations(refund_id)
    }


def refundable_map(balances) -> dict[str, int]:
    """把可退余额列表转成字典。"""
    return {balance.member_id: balance.refundable_cents for balance in balances}


def test_preview_seventy_thirty_refund_twenty(repos, entry, review, refunds, scene):
    """REQ-011：原份额 70/30 元退 20 元应分为 14/6 元。"""
    transaction = make_effective(
        repos,
        entry,
        review,
        scene,
        amount_cents=10000,
        shares=[
            (scene.owner_member.member_id, 7000),
            (scene.member_b.member_id, 3000),
        ],
    )
    lines = refunds.preview(
        scene.owner.user_id, transaction.transaction_id, 2000
    )
    assert all(isinstance(line, RefundAllocationPreview) for line in lines)
    assert {line.member_id: line.amount_cents for line in lines} == {
        scene.owner_member.member_id: 1400,
        scene.member_b.member_id: 600,
    }
    assert {line.member_id: line.refundable_cents for line in lines} == {
        scene.owner_member.member_id: 7000,
        scene.member_b.member_id: 3000,
    }
    assert [line.display_name for line in lines] == ["甲", "乙"]


def test_preview_ten_yuan_three_way_after_full_shares(repos, entry, review, refunds, scene):
    """REQ-007、REQ-011：三人各 40 元可退，退 10 元分为 3.34/3.33/3.33。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=12000)
    lines = refunds.preview(scene.owner.user_id, transaction.transaction_id, 1000)
    assert [line.amount_cents for line in lines] == [334, 333, 333]
    assert sum(line.amount_cents for line in lines) == 1000


def test_register_pending_then_approve_updates_remaining_once(
    repos, entry, review, refunds, scene
):
    """REQ-008、REQ-011：共享退款批准前不冲减，批准后仅冲减一次。"""
    transaction = make_effective(
        repos,
        entry,
        review,
        scene,
        amount_cents=10000,
        shares=[
            (scene.owner_member.member_id, 7000),
            (scene.member_b.member_id, 3000),
        ],
    )
    refund = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 2000, today()
    )
    assert refund.status is RefundStatus.PENDING_REVIEW
    assert allocations_sum(refund.refund_id, repos) == {
        scene.owner_member.member_id: 1400,
        scene.member_b.member_id: 600,
    }
    assert refundable_map(
        refunds.remaining(scene.owner.user_id, transaction.transaction_id)
    ) == {scene.owner_member.member_id: 7000, scene.member_b.member_id: 3000}

    review.approve(
        scene.owner.user_id, TargetType.REFUND, refund.refund_id, refund.version
    )
    approved = repos.refunds.by_id(refund.refund_id)
    assert approved.status is RefundStatus.EFFECTIVE
    assert refundable_map(
        refunds.remaining(scene.owner.user_id, transaction.transaction_id)
    ) == {scene.owner_member.member_id: 5600, scene.member_b.member_id: 2400}
    h.expect_error(
        ErrorCode.E_STATE,
        review.approve,
        scene.owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        approved.version,
    )


def test_refund_no_increments_per_original(repos, entry, review, refunds, scene):
    """REQ-011：同一原支出的退款序号从 1 递增。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=12000)
    first = refunds.register(scene.owner.user_id, transaction.transaction_id, 1000, today())
    second = refunds.register(scene.owner.user_id, transaction.transaction_id, 1000, today())
    assert (first.refund_no, second.refund_no) == (1, 2)


def test_over_refund_is_rejected(repos, entry, review, refunds, scene):
    """REQ-011：本次退款不得超过全部剩余可退额。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=10000)
    h.expect_error(
        ErrorCode.E_LIMIT,
        refunds.preview,
        scene.owner.user_id,
        transaction.transaction_id,
        10001,
    )
    h.expect_error(
        ErrorCode.E_LIMIT,
        refunds.register,
        scene.owner.user_id,
        transaction.transaction_id,
        10001,
        today(),
    )
    assert repos.refunds.list_by_original(transaction.transaction_id) == []


def test_register_requires_effective_expense(repos, entry, review, refunds, scene):
    """REQ-011：原支出必须已生效且方向为支出。"""
    pending = entry.create(
        scene.owner.user_id,
        scene.ledger.ledger_id,
        Direction.EXPENSE,
        5000,
        scene.category.category_id,
        scene.owner_member.member_id,
        scene.all_member_ids,
    )
    h.expect_error(
        ErrorCode.E_STATE,
        refunds.register,
        scene.owner.user_id,
        pending.transaction_id,
        100,
        today(),
    )

    income = make_effective(
        repos,
        entry,
        review,
        scene,
        amount_cents=5000,
        shares=[(scene.owner_member.member_id, 5000)],
        direction=Direction.INCOME,
        category=h.add_category(
            repos, scene.ledger, name="工资", direction=Direction.INCOME
        ),
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        refunds.register,
        scene.owner.user_id,
        income.transaction_id,
        100,
        today(),
    )


def test_personal_refund_is_effective_immediately(repos, entry, refunds):
    """REQ-008、REQ-011：个人退款保存即生效并直接冲减可退额。"""
    owner = h.add_user(repos, nickname="个人用户")
    ledger = h.add_ledger(repos, owner, ledger_type=LedgerType.PERSONAL)
    member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    category = h.add_category(repos, ledger, name="日常")
    transaction = entry.create(
        owner.user_id,
        ledger.ledger_id,
        Direction.EXPENSE,
        1000,
        category.category_id,
        member.member_id,
        [member.member_id],
    )
    refund = refunds.register(owner.user_id, transaction.transaction_id, 400, today())
    assert refund.status is RefundStatus.EFFECTIVE
    assert refundable_map(
        refunds.remaining(owner.user_id, transaction.transaction_id)
    ) == {member.member_id: 600}
    h.expect_error(
        ErrorCode.E_LIMIT,
        refunds.preview,
        owner.user_id,
        transaction.transaction_id,
        601,
    )


def test_register_is_idempotent(repos, entry, review, refunds, scene):
    """REQ-020：同一幂等键重复登记返回已有退款。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=10000)
    first = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 1000, today(), "refund-001"
    )
    second = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 1000, today(), "refund-001"
    )
    assert second.refund_id == first.refund_id
    assert len(repos.refunds.list_by_original(transaction.transaction_id)) == 1


def test_withdraw_and_resubmit_pending_refund(repos, entry, review, refunds, scene):
    """REQ-009、REQ-011：待审核退款可撤回并修改后重提，保留历史。"""
    transaction = make_effective(
        repos,
        entry,
        review,
        scene,
        amount_cents=10000,
        shares=[
            (scene.owner_member.member_id, 7000),
            (scene.member_b.member_id, 3000),
        ],
    )
    refund = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 2000, today()
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        refunds.withdraw,
        scene.user_b.user_id,
        refund.refund_id,
        refund.version,
    )
    withdrawn = refunds.withdraw(
        scene.owner.user_id, refund.refund_id, refund.version
    )
    assert withdrawn.status is RefundStatus.WITHDRAWN
    assert withdrawn.version == 2

    updated = refunds.resubmit(
        scene.owner.user_id, refund.refund_id, {"amount_cents": 1000}, withdrawn.version
    )
    assert updated.status is RefundStatus.PENDING_REVIEW
    assert updated.amount_cents == 1000
    assert updated.version == 3
    assert allocations_sum(refund.refund_id, repos) == {
        scene.owner_member.member_id: 700,
        scene.member_b.member_id: 300,
    }
    actions = [
        record.action
        for record in repos.reviews.list_by_target(TargetType.REFUND, refund.refund_id)
    ]
    assert actions == [
        ReviewAction.SUBMIT,
        ReviewAction.WITHDRAW,
        ReviewAction.RESUBMIT,
    ]


def test_full_refund_sequence_for_120_three_people(repos, entry, review, refunds, scene):
    """REQ-011：120 元三人各 40 元，依次退 30、20、70 元，退完后再次退款失败。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=12000)
    for amount in (3000, 2000, 7000):
        refund = refunds.register(
            scene.owner.user_id, transaction.transaction_id, amount, today()
        )
        review.approve(
            scene.owner.user_id, TargetType.REFUND, refund.refund_id, refund.version
        )

    assert refundable_map(
        refunds.remaining(scene.owner.user_id, transaction.transaction_id)
    ) == {
        scene.owner_member.member_id: 0,
        scene.member_b.member_id: 0,
        scene.member_c.member_id: 0,
    }
    refunded: dict[str, int] = {}
    for allocation in repos.refunds.effective_allocations(transaction.transaction_id):
        refunded[allocation.member_id] = (
            refunded.get(allocation.member_id, 0) + allocation.amount_cents
        )
    assert refunded == {
        scene.owner_member.member_id: 4000,
        scene.member_b.member_id: 4000,
        scene.member_c.member_id: 4000,
    }
    h.expect_error(
        ErrorCode.E_LIMIT,
        refunds.register,
        scene.owner.user_id,
        transaction.transaction_id,
        1,
        today(),
    )


def test_approval_revalidates_latest_remaining_quota(repos, entry, review, refunds, scene):
    """REQ-011：审核通过前按最新份额重新校验剩余额度。"""
    from ledger.core.enums import CorrectionType

    transaction = make_effective(
        repos,
        entry,
        review,
        scene,
        amount_cents=10000,
        shares=[
            (scene.owner_member.member_id, 7000),
            (scene.member_b.member_id, 3000),
        ],
    )
    refund = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 2000, today()
    )
    correction = review.request_correction(
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "金额更正",
        {
            "amount_cents": 1000,
            "shares": [
                [scene.owner_member.member_id, 700],
                [scene.member_b.member_id, 300],
            ],
        },
    )
    review.decide_correction(
        scene.owner.user_id, correction.request_id, True, "同意", transaction.version
    )
    h.expect_error(
        ErrorCode.E_LIMIT,
        review.approve,
        scene.owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        refund.version,
    )
    still_pending = repos.refunds.by_id(refund.refund_id)
    assert still_pending.status is RefundStatus.PENDING_REVIEW


def test_list_for_transaction_returns_rows(repos, entry, review, refunds, scene):
    """REQ-011：原支出详情可列出历次退款与分配。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=12000)
    first = refunds.register(scene.owner.user_id, transaction.transaction_id, 1000, today())
    second = refunds.register(scene.owner.user_id, transaction.transaction_id, 2000, today())

    rows = refunds.list_for_transaction(scene.user_b.user_id, transaction.transaction_id)
    assert len(rows) == 2
    assert all(isinstance(row, RefundRow) for row in rows)
    assert [row.refund.refund_id for row in rows] == [
        first.refund_id,
        second.refund_id,
    ]
    assert [line.share_cents for line in rows[0].allocations] == [334, 333, 333]
    assert rows[0].recorder_name == "甲"


def test_shared_refund_registration_limited_to_recorder_or_manager(
    repos, entry, review, refunds, scene
):
    """REQ-011：共享退款由原记录提交者、账主或管理员登记。"""
    transaction = entry.create(
        scene.user_b.user_id,
        scene.ledger.ledger_id,
        Direction.EXPENSE,
        9000,
        scene.category.category_id,
        scene.owner_member.member_id,
        scene.all_member_ids,
    )
    review.approve(
        scene.owner.user_id, TargetType.TRANSACTION, transaction.transaction_id, transaction.version
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        refunds.register,
        scene.user_c.user_id,
        transaction.transaction_id,
        1000,
        today(),
    )
    allowed = refunds.register(
        scene.user_b.user_id, transaction.transaction_id, 1000, today()
    )
    assert allowed.status is RefundStatus.PENDING_REVIEW


def test_remaining_reports_share_refunded_and_refundable(repos, entry, review, refunds, scene):
    """REQ-011：剩余可退额 = 当前份额 - 累计生效退款分配。"""
    transaction = make_effective(
        repos,
        entry,
        review,
        scene,
        amount_cents=10000,
        shares=[
            (scene.owner_member.member_id, 7000),
            (scene.member_b.member_id, 3000),
        ],
    )
    refund = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 2000, today()
    )
    review.approve(
        scene.owner.user_id, TargetType.REFUND, refund.refund_id, refund.version
    )
    balances = refunds.remaining(scene.owner.user_id, transaction.transaction_id)
    owner_balance = next(
        balance
        for balance in balances
        if balance.member_id == scene.owner_member.member_id
    )
    assert owner_balance.current_share_cents == 7000
    assert owner_balance.refunded_total_cents == 1400
    assert owner_balance.refundable_cents == 5600
