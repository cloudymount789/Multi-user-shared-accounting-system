"""退款分配与额度约束的边界用例。

覆盖 REQ-006、REQ-007、REQ-010、REQ-011、REQ-014，用例编号与
`analyze/unit_cases.md` 的 RF-01—RF-22 对应。夹具与断言写法沿用
`tests/test_service_refund.py`，构造数据统一走 `tests/helpers.py`。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime

import pytest

import helpers as h
from ledger.core.clock import today
from ledger.core.enums import (
    CorrectionType,
    Direction,
    LedgerType,
    RefundStatus,
    RequestStatus,
    Role,
    TargetType,
    TransactionStatus,
)
from ledger.core.errors import ErrorCode
from ledger.core.events import EventBus
from ledger.core.money import MAX_CENTS
from ledger.domain.identity import Ledger, LedgerMember, User
from ledger.domain.refund import (
    CorrectionRequest,
    MemberRefundBalance,
    Refund,
    RefundAllocation,
)
from ledger.domain.transaction import Category, Transaction
from ledger.infra.repositories import RepositorySet
from ledger.services.entry_service import EntryService
from ledger.services.refund_service import RefundService
from ledger.services.review_service import ReviewService


@dataclass(frozen=True)
class SharedScene:
    """三人共享账本：甲为账主，乙、丙为普通成员。"""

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
        return [
            self.owner_member.member_id,
            self.member_b.member_id,
            self.member_c.member_id,
        ]


def build_scene(repos: RepositorySet) -> SharedScene:
    """建立三人共享账本与餐饮类别。"""
    owner = h.add_user(repos, nickname="甲")
    user_b = h.add_user(repos, nickname="乙")
    user_c = h.add_user(repos, nickname="丙")
    ledger = h.add_ledger(repos, owner, name="共享账本")
    owner_member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    member_b = h.add_member(repos, ledger, user_b)
    member_c = h.add_member(repos, ledger, user_c)
    category = h.add_category(repos, ledger, name="餐饮")
    return SharedScene(
        owner, user_b, user_c, ledger, owner_member, member_b, member_c, category
    )


@pytest.fixture()
def scene(repos: RepositorySet) -> SharedScene:
    """三人共享账本。"""
    return build_scene(repos)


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
    """审核与更正服务。"""
    return ReviewService(repos)


def make_effective(
    repos: RepositorySet,
    entry: EntryService,
    review: ReviewService,
    scene: SharedScene,
    amount_cents: int = 10000,
    shares: list[tuple[str, int]] | None = None,
) -> Transaction:
    """录入并审核通过一条共享支出，返回带分摊的记录。"""
    transaction = entry.create(
        scene.owner.user_id,
        scene.ledger.ledger_id,
        Direction.EXPENSE,
        amount_cents,
        scene.category.category_id,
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


def approve_refund(
    repos: RepositorySet, review: ReviewService, owner: User, refund: Refund
) -> Refund:
    """批准一笔待审核退款并返回重新加载的退款。"""
    review.approve(owner.user_id, TargetType.REFUND, refund.refund_id, refund.version)
    return repos.refunds.by_id(refund.refund_id)


def allocations_of(repos: RepositorySet, refund: Refund) -> dict[str, int]:
    """把一次退款的分配转成成员到金额的字典。"""
    return {
        item.member_id: item.amount_cents
        for item in repos.refunds.allocations(refund.refund_id)
    }


def refundable_of(
    refunds: RefundService, owner: User, transaction: Transaction
) -> dict[str, int]:
    """当前剩余可退额。"""
    return {
        balance.member_id: balance.refundable_cents
        for balance in refunds.remaining(owner.user_id, transaction.transaction_id)
    }


def balances_of(
    refunds: RefundService, owner: User, transaction: Transaction
) -> dict[str, tuple[int, int, int]]:
    """逐人（当前份额、累计已退、剩余可退）。"""
    return {
        balance.member_id: (
            balance.current_share_cents,
            balance.refunded_total_cents,
            balance.refundable_cents,
        )
        for balance in refunds.remaining(owner.user_id, transaction.transaction_id)
    }


def test_rf01_seventy_thirty_refund_twenty_splits_14_6(
    repos, entry, review, refunds, scene
):
    """RF-01：原份额 70/30 元退 20 元应分为 14/6 元。"""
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

    lines = refunds.preview(scene.owner.user_id, transaction.transaction_id, 2000)
    assert [(line.display_name, line.amount_cents) for line in lines] == [
        ("甲", 1400),
        ("乙", 600),
    ]
    assert [line.refundable_cents for line in lines] == [7000, 3000]

    refund = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 2000, date(2026, 10, 5)
    )
    assert refund.amount_cents == 2000
    assert refund.refund_no == 1
    assert allocations_of(repos, refund) == {
        scene.owner_member.member_id: 1400,
        scene.member_b.member_id: 600,
    }
    assert {
        item.member_id: item.refundable_before
        for item in repos.refunds.allocations(refund.refund_id)
    } == {scene.owner_member.member_id: 7000, scene.member_b.member_id: 3000}
    assert refundable_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: 7000,
        scene.member_b.member_id: 3000,
    }


def test_rf02_three_way_ten_yuan_splits_334_333_333(
    repos, entry, review, refunds, scene
):
    """RF-02：三人各 40 元可退，退 10 元分为 3.34/3.33/3.33。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=12000)

    lines = refunds.preview(scene.owner.user_id, transaction.transaction_id, 1000)
    assert [line.amount_cents for line in lines] == [334, 333, 333]
    assert sum(line.amount_cents for line in lines) == 1000

    refund = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 1000, today()
    )
    approve_refund(repos, review, scene.owner, refund)
    assert allocations_of(repos, refund) == {
        scene.owner_member.member_id: 334,
        scene.member_b.member_id: 333,
        scene.member_c.member_id: 333,
    }


def test_rf03_120_yuan_sequence_30_20_70_and_full_refund_blocks_next(
    repos, entry, review, refunds, scene
):
    """RF-03：120 元三人各 40 元依次退 30、20、70，退满后再退失败。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=12000)
    owner_id = scene.owner_member.member_id
    b_id = scene.member_b.member_id
    c_id = scene.member_c.member_id

    first = refunds.register(scene.owner.user_id, transaction.transaction_id, 3000, today())
    approve_refund(repos, review, scene.owner, first)
    assert allocations_of(repos, first) == {owner_id: 1000, b_id: 1000, c_id: 1000}
    assert balances_of(refunds, scene.owner, transaction) == {
        owner_id: (4000, 1000, 3000),
        b_id: (4000, 1000, 3000),
        c_id: (4000, 1000, 3000),
    }

    second = refunds.register(scene.owner.user_id, transaction.transaction_id, 2000, today())
    approve_refund(repos, review, scene.owner, second)
    assert allocations_of(repos, second) == {owner_id: 667, b_id: 667, c_id: 666}
    assert balances_of(refunds, scene.owner, transaction) == {
        owner_id: (4000, 1667, 2333),
        b_id: (4000, 1667, 2333),
        c_id: (4000, 1666, 2334),
    }
    remaining = refundable_of(refunds, scene.owner, transaction)
    assert sum(remaining.values()) == 7000

    third = refunds.register(scene.owner.user_id, transaction.transaction_id, 7000, today())
    approve_refund(repos, review, scene.owner, third)
    assert allocations_of(repos, third) == {owner_id: 2333, b_id: 2333, c_id: 2334}
    assert balances_of(refunds, scene.owner, transaction) == {
        owner_id: (4000, 4000, 0),
        b_id: (4000, 4000, 0),
        c_id: (4000, 4000, 0),
    }

    h.expect_error(
        ErrorCode.E_LIMIT,
        refunds.register,
        scene.owner.user_id,
        transaction.transaction_id,
        1,
        today(),
    )
    h.expect_error(
        ErrorCode.E_LIMIT,
        refunds.preview,
        scene.owner.user_id,
        transaction.transaction_id,
        1,
    )


def test_rf04_zero_negative_and_over_limit_amounts_rejected(
    repos, entry, review, refunds, scene
):
    """RF-04：退款金额 0、负数、超上限都被拒绝，不落任何退款。"""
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
    for amount_cents in (0, -1, -2000):
        h.expect_error(
            ErrorCode.E_VALIDATION,
            refunds.preview,
            scene.owner.user_id,
            transaction.transaction_id,
            amount_cents,
        )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        refunds.register,
        scene.owner.user_id,
        transaction.transaction_id,
        -1,
        today(),
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        refunds.register,
        scene.owner.user_id,
        transaction.transaction_id,
        MAX_CENTS + 1,
        today(),
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        Refund,
        refund_id="refund-x",
        ledger_id=scene.ledger.ledger_id,
        original_transaction_id=transaction.transaction_id,
        payer_id=scene.owner.user_id,
        recorder_id=scene.owner.user_id,
        amount_cents=0,
        received_at=date(2026, 10, 5),
    )
    assert repos.refunds.list_by_original(transaction.transaction_id) == []
    assert refundable_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: 7000,
        scene.member_b.member_id: 3000,
    }


def test_rf05_over_remaining_total_and_missing_records(
    repos, entry, review, refunds, scene
):
    """RF-05：超过剩余可退合计抛 E_LIMIT，记录不存在抛 E_NOT_FOUND。"""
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
    assert refundable_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: 7000,
        scene.member_b.member_id: 3000,
    }

    h.expect_error(
        ErrorCode.E_NOT_FOUND,
        refunds.preview,
        scene.owner.user_id,
        "transaction-not-exist",
        100,
    )
    h.expect_error(
        ErrorCode.E_NOT_FOUND,
        refunds.withdraw,
        scene.owner.user_id,
        "refund-not-exist",
        1,
    )


def test_rf06_domain_allocation_and_balance_invariants(scene):
    """RF-06：分配额不得超本人剩余，余额与分配金额不得为负。"""
    h.expect_error(
        ErrorCode.E_VALIDATION,
        RefundAllocation,
        allocation_id="allocation-1",
        refund_id="refund-1",
        member_id=scene.owner_member.member_id,
        amount_cents=800,
        refundable_before=700,
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        RefundAllocation,
        allocation_id="allocation-2",
        refund_id="refund-1",
        member_id=scene.owner_member.member_id,
        amount_cents=-1,
        refundable_before=700,
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        MemberRefundBalance,
        member_id=scene.member_b.member_id,
        current_share_cents=700,
        refunded_total_cents=800,
        refundable_cents=-100,
    )
    balance = MemberRefundBalance(
        member_id=scene.member_b.member_id,
        current_share_cents=700,
        refunded_total_cents=700,
        refundable_cents=0,
    )
    assert balance.current_share_cents == 700
    assert balance.refundable_cents == 0


def test_rf07_approval_rechecks_single_member_quota(
    repos, entry, review, refunds, scene
):
    """RF-07：生效时按最新份额重算，单人分配超其剩余即拒绝。"""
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
    pending = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 2000, today()
    )

    correction = review.request_correction(
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "份额录错",
        {
            "shares": [
                [scene.owner_member.member_id, 1000],
                [scene.member_b.member_id, 9000],
            ]
        },
    )
    review.decide_correction(
        scene.owner.user_id, correction.request_id, True, "同意更正", transaction.version
    )
    assert refundable_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: 1000,
        scene.member_b.member_id: 9000,
    }

    error = h.expect_error(
        ErrorCode.E_LIMIT,
        review.approve,
        scene.owner.user_id,
        TargetType.REFUND,
        pending.refund_id,
        pending.version,
    )
    assert "分配超过剩余可退额" in str(error)
    assert repos.refunds.by_id(pending.refund_id).status is RefundStatus.PENDING_REVIEW
    assert refundable_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: 1000,
        scene.member_b.member_id: 9000,
    }


def test_rf08_fractional_and_non_integer_amounts_rejected(
    repos, entry, review, refunds, scene
):
    """RF-08：非整数分、字符串、None、布尔都按非法金额拒绝。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=10000)
    for amount_cents in (2000.5, 2000.001, "2000", None, True):
        h.expect_error(
            ErrorCode.E_VALIDATION,
            refunds.preview,
            scene.owner.user_id,
            transaction.transaction_id,
            amount_cents,
        )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        refunds.register,
        scene.owner.user_id,
        transaction.transaction_id,
        2000.5,
        today(),
    )
    assert repos.refunds.list_by_original(transaction.transaction_id) == []


def test_rf09_received_date_normalisation_and_invalid_values(
    repos, entry, review, refunds, scene
):
    """RF-09：到账日期接受 datetime 与 ISO 文本，非法格式与空值被拒。"""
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
    from_datetime = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 100, datetime(2026, 11, 1, 10, 30)
    )
    assert from_datetime.received_at == date(2026, 11, 1)
    from_text = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 100, "2026-11-01"
    )
    assert from_text.received_at == date(2026, 11, 1)
    assert from_text.refund_no == 2

    h.expect_error(
        ErrorCode.E_VALIDATION,
        refunds.register,
        scene.owner.user_id,
        transaction.transaction_id,
        100,
        "2026/01/01",
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        refunds.register,
        scene.owner.user_id,
        transaction.transaction_id,
        100,
        None,
    )


def test_rf10_allocation_sum_and_per_member_cap_hold_for_any_amount(
    repos, entry, review, refunds, scene
):
    """RF-10：任意金额下分配合计恒等于退款额，且逐人不超剩余可退。"""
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
    for amount_cents in (1, 99, 4321, 9999, 10000):
        lines = refunds.preview(
            scene.owner.user_id, transaction.transaction_id, amount_cents
        )
        assert sum(line.amount_cents for line in lines) == amount_cents
        assert all(line.amount_cents <= line.refundable_cents for line in lines)

    refund = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 4321, today()
    )
    approve_refund(repos, review, scene.owner, refund)
    assert allocations_of(repos, refund) == {
        scene.owner_member.member_id: 3025,
        scene.member_b.member_id: 1296,
    }
    assert refundable_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: 3975,
        scene.member_b.member_id: 1704,
    }

    for amount_cents in (1, 5678, 5679):
        lines = refunds.preview(
            scene.owner.user_id, transaction.transaction_id, amount_cents
        )
        assert sum(line.amount_cents for line in lines) == amount_cents
        assert all(line.amount_cents <= line.refundable_cents for line in lines)
    h.expect_error(
        ErrorCode.E_LIMIT,
        refunds.preview,
        scene.owner.user_id,
        transaction.transaction_id,
        5680,
    )


def test_rf11_tail_cent_follows_fixed_member_order(
    repos, entry, review, refunds, scene
):
    """RF-11：尾分按 join_seq 补，与分摊入参顺序无关；零份额成员不参与。"""
    transaction = make_effective(
        repos,
        entry,
        review,
        scene,
        amount_cents=12000,
        shares=[
            (scene.member_c.member_id, 4000),
            (scene.owner_member.member_id, 4000),
            (scene.member_b.member_id, 4000),
        ],
    )
    one = refunds.preview(scene.owner.user_id, transaction.transaction_id, 1)
    assert {line.member_id: line.amount_cents for line in one} == {
        scene.owner_member.member_id: 1,
        scene.member_b.member_id: 0,
        scene.member_c.member_id: 0,
    }
    two = refunds.preview(scene.owner.user_id, transaction.transaction_id, 2)
    assert {line.member_id: line.amount_cents for line in two} == {
        scene.owner_member.member_id: 1,
        scene.member_b.member_id: 1,
        scene.member_c.member_id: 0,
    }

    zero_share = make_effective(
        repos,
        entry,
        review,
        scene,
        amount_cents=10000,
        shares=[
            (scene.owner_member.member_id, 10000),
            (scene.member_b.member_id, 0),
        ],
    )
    lines = refunds.preview(scene.owner.user_id, zero_share.transaction_id, 1000)
    assert [(line.member_id, line.amount_cents) for line in lines] == [
        (scene.owner_member.member_id, 1000)
    ]


def test_rf12_pending_refund_does_not_touch_official_quota(
    repos, entry, review, refunds, scene
):
    """RF-12：待审核退款不冲减额度，批准后只冲减一次。"""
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
    first = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 1000, today()
    )
    second = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 2000, today()
    )
    assert balances_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: (7000, 0, 7000),
        scene.member_b.member_id: (3000, 0, 3000),
    }
    assert repos.refunds.effective_allocations(transaction.transaction_id) == []

    approve_refund(repos, review, scene.owner, first)
    assert balances_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: (7000, 700, 6300),
        scene.member_b.member_id: (3000, 300, 2700),
    }
    approve_refund(repos, review, scene.owner, second)
    assert balances_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: (7000, 2100, 4900),
        scene.member_b.member_id: (3000, 900, 2100),
    }
    assert len(repos.refunds.effective_allocations(transaction.transaction_id)) == 4


def test_rf13_reject_keeps_reason_and_quota(repos, entry, review, refunds, scene):
    """RF-13：驳回保留原因、额度不变，且驳回后不能再驳回或撤回。"""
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
    review.reject(
        scene.owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        "金额与凭证不符",
        refund.version,
    )
    rejected = repos.refunds.by_id(refund.refund_id)
    assert rejected.status is RefundStatus.REJECTED
    assert rejected.version == 2
    assert [
        (record.action.value, record.reason)
        for record in repos.reviews.list_by_target(TargetType.REFUND, refund.refund_id)
    ] == [("SUBMIT", ""), ("REJECT", "金额与凭证不符")]
    assert refundable_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: 7000,
        scene.member_b.member_id: 3000,
    }

    h.expect_error(
        ErrorCode.E_STATE,
        review.reject,
        scene.owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        "再次驳回",
        rejected.version,
    )
    h.expect_error(
        ErrorCode.E_STATE,
        refunds.withdraw,
        scene.owner.user_id,
        refund.refund_id,
        rejected.version,
    )


def test_rf14_resubmit_after_reject_rebuilds_allocations(
    repos, entry, review, refunds, scene
):
    """RF-14：驳回后修改重提，分配按新金额重算并保留审核历史。"""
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
    review.reject(
        scene.owner.user_id, TargetType.REFUND, refund.refund_id, "金额有误", refund.version
    )
    rejected = repos.refunds.by_id(refund.refund_id)

    h.expect_error(
        ErrorCode.E_VALIDATION,
        refunds.resubmit,
        scene.owner.user_id,
        refund.refund_id,
        {"note": "只改备注"},
        rejected.version,
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        refunds.resubmit,
        scene.owner.user_id,
        refund.refund_id,
        ["不是字典"],
        rejected.version,
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        refunds.resubmit,
        scene.user_b.user_id,
        refund.refund_id,
        {"amount_cents": 500},
        rejected.version,
    )

    updated = refunds.resubmit(
        scene.owner.user_id,
        refund.refund_id,
        {"amount_cents": 500, "received_at": "2026-11-01"},
        rejected.version,
    )
    assert updated.status is RefundStatus.PENDING_REVIEW
    assert updated.amount_cents == 500
    assert updated.received_at == date(2026, 11, 1)
    assert updated.version == 3
    assert allocations_of(repos, updated) == {
        scene.owner_member.member_id: 350,
        scene.member_b.member_id: 150,
    }
    assert [
        record.action.value
        for record in repos.reviews.list_by_target(TargetType.REFUND, refund.refund_id)
    ] == ["SUBMIT", "REJECT", "RESUBMIT"]
    assert refundable_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: 7000,
        scene.member_b.member_id: 3000,
    }


def test_rf15_correction_excludes_own_effect_before_reallocating(
    repos, entry, review, refunds, scene
):
    """RF-15：误录 20 元改为 10 元，先排除本笔影响，新分配 7/3、剩余 63/27。"""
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
        scene.owner.user_id, transaction.transaction_id, 2000, date(2026, 10, 5)
    )
    approve_refund(repos, review, scene.owner, refund)

    request = review.request_correction(
        scene.owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        CorrectionType.CORRECT,
        "退款金额录成 20 元，实际 10 元",
        {"amount_cents": 1000},
    )
    review.decide_correction(scene.owner.user_id, request.request_id, True, "同意")
    corrected = repos.refunds.by_id(refund.refund_id)

    assert corrected.amount_cents == 1000
    assert corrected.received_at == date(2026, 10, 5)
    assert corrected.version == 3
    assert allocations_of(repos, corrected) == {
        scene.owner_member.member_id: 700,
        scene.member_b.member_id: 300,
    }
    assert balances_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: (7000, 700, 6300),
        scene.member_b.member_id: (3000, 300, 2700),
    }


def test_rf16_correction_beyond_remaining_is_rejected(
    repos, entry, review, refunds, scene
):
    """RF-16：更正超出排除本笔后的剩余合计被拒，原分配与额度保持不变。"""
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
    approve_refund(repos, review, scene.owner, refund)

    h.expect_error(
        ErrorCode.E_LIMIT,
        review.request_correction,
        scene.owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        CorrectionType.CORRECT,
        "改大金额",
        {"amount_cents": 10001},
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        review.request_correction,
        scene.owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        CorrectionType.CORRECT,
        "改成零",
        {"amount_cents": 0},
    )
    assert repos.corrections.list_pending(scene.ledger.ledger_id) == []
    assert allocations_of(repos, refund) == {
        scene.owner_member.member_id: 1400,
        scene.member_b.member_id: 600,
    }
    assert balances_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: (7000, 1400, 5600),
        scene.member_b.member_id: (3000, 600, 2400),
    }


def test_rf17_void_restores_quota_and_keeps_history(
    repos, entry, review, refunds, scene
):
    """RF-17：作废已生效退款后额度恢复 70/30，历史保留且不能再更正。"""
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
    approve_refund(repos, review, scene.owner, refund)

    request = review.request_correction(
        scene.owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        CorrectionType.VOID,
        "退款实际未到账",
        {},
    )
    review.decide_correction(scene.owner.user_id, request.request_id, True, "同意作废")
    voided = repos.refunds.by_id(refund.refund_id)

    assert voided.status is RefundStatus.VOIDED
    assert refundable_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: 7000,
        scene.member_b.member_id: 3000,
    }
    rows = refunds.list_for_transaction(scene.user_b.user_id, transaction.transaction_id)
    assert [row.refund.status for row in rows] == [RefundStatus.VOIDED]
    assert [line.share_cents for line in rows[0].allocations] == [1400, 600]

    h.expect_error(
        ErrorCode.E_STATE,
        review.request_correction,
        scene.owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        CorrectionType.CORRECT,
        "作废后再改",
        {"amount_cents": 500},
    )


def test_rf18_multiple_partial_refunds_accumulate_per_member(
    repos, entry, review, refunds, scene
):
    """RF-18：70/30 依次退 10、20、30，累计 42/18、剩余 28/12。"""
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
    expected_allocations = [
        {scene.owner_member.member_id: 700, scene.member_b.member_id: 300},
        {scene.owner_member.member_id: 1400, scene.member_b.member_id: 600},
        {scene.owner_member.member_id: 2100, scene.member_b.member_id: 900},
    ]
    for amount_cents, expected in zip((1000, 2000, 3000), expected_allocations):
        refund = refunds.register(
            scene.owner.user_id, transaction.transaction_id, amount_cents, today()
        )
        approve_refund(repos, review, scene.owner, refund)
        assert allocations_of(repos, refund) == expected

    assert balances_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: (7000, 4200, 2800),
        scene.member_b.member_id: (3000, 1800, 1200),
    }
    remaining = refundable_of(refunds, scene.owner, transaction)
    assert sum(remaining.values()) == 4000
    lines = refunds.preview(scene.owner.user_id, transaction.transaction_id, 4000)
    assert {line.member_id: line.amount_cents for line in lines} == {
        scene.owner_member.member_id: 2800,
        scene.member_b.member_id: 1200,
    }


def test_rf19_personal_refund_effective_and_self_corrected(repos, entry):
    """RF-19：个人账退款保存即生效，本人更正与作废直接批准，并发布事件。"""
    owner = h.add_user(repos, nickname="个人用户")
    ledger = h.add_ledger(repos, owner, ledger_type=LedgerType.PERSONAL)
    member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    category = h.add_category(repos, ledger, name="日常")
    bus = EventBus()
    published: list[dict[str, object]] = []
    bus.subscribe("RefundEffective", lambda event: published.append(event.payload))
    refunds = RefundService(repos, events=bus)
    review = ReviewService(repos, events=bus)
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
    assert refundable_of(refunds, owner, transaction) == {member.member_id: 600}

    correct = review.request_correction(
        owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        CorrectionType.CORRECT,
        "金额记错",
        {"amount_cents": 300},
    )
    assert correct.status is RequestStatus.APPROVED
    assert repos.refunds.by_id(refund.refund_id).amount_cents == 300
    assert refundable_of(refunds, owner, transaction) == {member.member_id: 700}

    void = review.request_correction(
        owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        CorrectionType.VOID,
        "退款未到账",
        {},
    )
    assert void.status is RequestStatus.APPROVED
    assert repos.refunds.by_id(refund.refund_id).status is RefundStatus.VOIDED
    assert refundable_of(refunds, owner, transaction) == {member.member_id: 1000}
    assert [payload["amount_cents"] for payload in published] == [400, 300, 0]

    plain = RefundService(repos)
    again = plain.register(owner.user_id, transaction.transaction_id, 100, today())
    assert again.status is RefundStatus.EFFECTIVE
    assert refundable_of(plain, owner, transaction) == {member.member_id: 900}


def test_rf20_same_idempotency_key_with_different_amount(repos, entry, review, refunds, scene):
    """RF-20：同一幂等键对应不同金额时应报冲突，不能静默返回旧退款。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=10000)
    first = refunds.register(
        scene.owner.user_id, transaction.transaction_id, 1000, today(), "refund-dup"
    )
    assert first.amount_cents == 1000

    h.expect_error(
        ErrorCode.E_IDEMPOTENT,
        refunds.register,
        scene.owner.user_id,
        transaction.transaction_id,
        500,
        today(),
        "refund-dup",
    )
    records = repos.refunds.list_by_original(transaction.transaction_id)
    assert [record.amount_cents for record in records] == [1000]


def test_rf21_domain_refund_identifiers_and_review_inputs(scene, repos):
    """RF-21：退款标识、金额、序号、审核人与原因不合法时拒绝。"""
    base = dict(
        ledger_id=scene.ledger.ledger_id,
        original_transaction_id="transaction-1",
        payer_id=scene.owner.user_id,
        recorder_id=scene.owner.user_id,
        amount_cents=1000,
        received_at=date(2026, 10, 5),
    )
    h.expect_error(
        ErrorCode.E_VALIDATION, Refund, refund_id="", **base
    )
    h.expect_error(
        ErrorCode.E_VALIDATION, Refund, refund_id="refund-1", **{**base, "amount_cents": -100}
    )
    h.expect_error(
        ErrorCode.E_VALIDATION, Refund, refund_id="refund-1", **{**base, "amount_cents": 100.5}
    )
    h.expect_error(
        ErrorCode.E_VALIDATION, Refund, refund_id="refund-1", **{**base, "amount_cents": True}
    )
    h.expect_error(
        ErrorCode.E_VALIDATION, Refund, refund_id="refund-1", **{**base, "refund_no": 0}
    )

    refund = Refund(
        refund_id="refund-1",
        status="EFFECTIVE",
        **{**base, "received_at": datetime(2026, 10, 5, 8, 0)},
    )
    assert refund.status is RefundStatus.EFFECTIVE
    assert refund.received_at == date(2026, 10, 5)
    assert refund.refund_no == 1

    pending = Refund(refund_id="refund-2", **base)
    h.expect_error(ErrorCode.E_VALIDATION, pending.approve, "")
    h.expect_error(
        ErrorCode.E_VALIDATION, pending.reject, "", "理由"
    )
    h.expect_error(
        ErrorCode.E_VALIDATION, pending.reject, scene.owner.user_id, "  "
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN, pending.withdraw, scene.user_b.user_id
    )
    h.expect_error(ErrorCode.E_STATE, pending.void, "误录")


def test_rf22_correction_payload_and_request_inputs(scene, repos):
    """RF-22：退款更正的空内容、未知字段、字符串日期与空原因都被拒绝。"""
    refund = Refund(
        refund_id="refund-1",
        ledger_id=scene.ledger.ledger_id,
        original_transaction_id="transaction-1",
        payer_id=scene.owner.user_id,
        recorder_id=scene.owner.user_id,
        amount_cents=1000,
        received_at=date(2026, 10, 5),
        status=RefundStatus.EFFECTIVE,
    )
    h.expect_error(ErrorCode.E_VALIDATION, refund.apply_correction, {}, "user-1", "理由")
    h.expect_error(
        ErrorCode.E_VALIDATION, refund.apply_correction, {"amount_cents": 500}, "", "理由"
    )
    h.expect_error(
        ErrorCode.E_VALIDATION, refund.apply_correction, {"amount_cents": 500}, "user-1", ""
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        refund.apply_correction,
        {"payer_id": "someone-else"},
        "user-1",
        "换收款人",
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        refund.apply_correction,
        {"received_at": "2026-11-01"},
        "user-1",
        "日期写成文本",
    )

    before = refund.apply_correction(
        {"amount_cents": 300, "received_at": datetime(2026, 11, 1, 9, 30)},
        "user-1",
        "误录金额",
    )
    assert before["amount_cents"] == 1000
    assert refund.amount_cents == 300
    assert refund.received_at == date(2026, 11, 1)
    assert refund.version == 2
    snapshot = json.loads(refund.to_snapshot())
    assert snapshot["amount_cents"] == 300
    assert snapshot["received_at"] == "2026-11-01"

    request = CorrectionRequest(
        request_id="request-1",
        ledger_id=scene.ledger.ledger_id,
        target_type="REFUND",
        target_id=refund.refund_id,
        applicant_id=scene.owner.user_id,
        type="CORRECT",
        reason="金额更正",
        status="PENDING",
    )
    assert request.target_type is TargetType.REFUND
    assert request.status is RequestStatus.PENDING
    request.reject("reviewer-1", "不同意")
    assert request.status is RequestStatus.REJECTED
    assert request.reviewer_id == "reviewer-1"

    withdrawable = CorrectionRequest(
        request_id="request-2",
        ledger_id=scene.ledger.ledger_id,
        target_type=TargetType.REFUND,
        target_id=refund.refund_id,
        applicant_id=scene.owner.user_id,
        type=CorrectionType.CORRECT,
        reason="撤回测试",
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN, withdrawable.withdraw, scene.member_b.user_id
    )
    withdrawable.withdraw(scene.owner.user_id)
    assert withdrawable.status is RequestStatus.WITHDRAWN

    h.expect_error(
        ErrorCode.E_VALIDATION,
        CorrectionRequest,
        request_id="request-3",
        ledger_id=scene.ledger.ledger_id,
        target_type=TargetType.REFUND,
        target_id=refund.refund_id,
        applicant_id=scene.owner.user_id,
        type=CorrectionType.CORRECT,
        reason="  ",
    )


def test_rf23_register_requires_effective_expense_and_permission(
    repos, entry, review, refunds, scene
):
    """RF-23：原支出须为已生效支出，共享退款只由提交者、账主或管理员登记。"""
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

    income_category = h.add_category(
        repos, scene.ledger, name="工资", direction=Direction.INCOME
    )
    income = entry.create(
        scene.owner.user_id,
        scene.ledger.ledger_id,
        Direction.INCOME,
        5000,
        income_category.category_id,
        scene.owner_member.member_id,
        [scene.owner_member.member_id],
    )
    review.approve(
        scene.owner.user_id, TargetType.TRANSACTION, income.transaction_id, income.version
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        refunds.register,
        scene.owner.user_id,
        income.transaction_id,
        100,
        today(),
    )

    shared = entry.create(
        scene.user_b.user_id,
        scene.ledger.ledger_id,
        Direction.EXPENSE,
        9000,
        scene.category.category_id,
        scene.owner_member.member_id,
        scene.all_member_ids,
    )
    review.approve(
        scene.owner.user_id, TargetType.TRANSACTION, shared.transaction_id, shared.version
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        refunds.register,
        scene.user_c.user_id,
        shared.transaction_id,
        100,
        today(),
    )
    allowed = refunds.register(
        scene.user_b.user_id, shared.transaction_id, 100, today()
    )
    assert allowed.status is RefundStatus.PENDING_REVIEW
    assert allocations_of(repos, allowed) == {
        scene.owner_member.member_id: 34,
        scene.member_b.member_id: 33,
        scene.member_c.member_id: 33,
    }


def test_rf24_withdraw_pending_refund_then_resubmit(repos, entry, review, refunds, scene):
    """RF-24：待审核退款撤回后修改重提，分配按新金额重算且额度不变。"""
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
    withdrawn = refunds.withdraw(scene.owner.user_id, refund.refund_id, refund.version)
    assert withdrawn.status is RefundStatus.WITHDRAWN
    assert withdrawn.version == 2
    assert refundable_of(refunds, scene.owner, transaction) == {
        scene.owner_member.member_id: 7000,
        scene.member_b.member_id: 3000,
    }

    updated = refunds.resubmit(
        scene.owner.user_id, refund.refund_id, {"amount_cents": 500}, withdrawn.version
    )
    assert updated.status is RefundStatus.PENDING_REVIEW
    assert updated.version == 3
    assert allocations_of(repos, updated) == {
        scene.owner_member.member_id: 350,
        scene.member_b.member_id: 150,
    }
    assert [
        record.action.value
        for record in repos.reviews.list_by_target(TargetType.REFUND, refund.refund_id)
    ] == ["SUBMIT", "WITHDRAW", "RESUBMIT"]
