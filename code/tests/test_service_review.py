"""ReviewService 服务测试：审核、驳回、更正与作废。

覆盖 REQ-008、REQ-009、REQ-010、REQ-011、REQ-022。
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

import helpers as h
from ledger.core.clock import today
from ledger.core.enums import (
    CorrectionType,
    Direction,
    LedgerType,
    RefundStatus,
    RequestStatus,
    ReviewAction,
    Role,
    SettlementStatus,
    TargetType,
    TransactionStatus,
)
from ledger.core.errors import ErrorCode
from ledger.core.events import EventBus
from ledger.domain.identity import Ledger, LedgerMember, User
from ledger.domain.refund import Refund
from ledger.domain.transaction import Category, Transaction
from ledger.infra.repositories import RepositorySet
from ledger.services.entry_service import EntryService
from ledger.services.refund_service import RefundService
from ledger.services.review_service import ReviewService
from ledger.services.views import ReviewRow, TransactionDetail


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
def review(repos: RepositorySet) -> ReviewService:
    """审核服务。"""
    return ReviewService(repos)


def make_effective(
    repos: RepositorySet,
    entry: EntryService,
    review: ReviewService,
    scene: Scene,
    amount_cents: int = 12000,
    shares: list[tuple[str, int]] | None = None,
) -> Transaction:
    """录入并审核通过一条共享支出。"""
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
    review.approve(scene.owner.user_id, TargetType.TRANSACTION, transaction.transaction_id, transaction.version)
    return repos.transactions.by_id(transaction.transaction_id, with_splits=True)


def add_effective_refund(
    repos: RepositorySet,
    transaction: Transaction,
    scene: Scene,
    amount_cents: int,
    allocations: list[tuple[str, int]],
) -> Refund:
    """直接写入一笔已生效退款，用于构造更正与作废的约束场景。"""
    return h.add_refund(
        repos,
        transaction,
        scene.owner,
        amount_cents=amount_cents,
        status=RefundStatus.EFFECTIVE,
        allocations=allocations,
    )


def test_approve_shared_transaction_keeps_two_records_and_publishes_event(repos, entry, scene):
    """REQ-008：通过后生效，提交与审核各一条记录，并发出领域事件。"""
    bus = EventBus()
    seen: list[object] = []
    bus.subscribe("TransactionApproved", seen.append)
    service = ReviewService(repos, events=bus)
    transaction = entry.create(
        scene.user_b.user_id,
        scene.ledger.ledger_id,
        Direction.EXPENSE,
        12000,
        scene.category.category_id,
        scene.owner_member.member_id,
        scene.all_member_ids,
    )

    service.approve(scene.owner.user_id, TargetType.TRANSACTION, transaction.transaction_id, 1)

    approved = repos.transactions.by_id(transaction.transaction_id)
    assert approved.status is TransactionStatus.EFFECTIVE
    assert approved.version == 2
    records = repos.reviews.list_by_target(
        TargetType.TRANSACTION, transaction.transaction_id
    )
    assert [record.action for record in records] == [
        ReviewAction.SUBMIT,
        ReviewAction.APPROVE,
    ]
    assert records[0].reviewer_id == scene.user_b.user_id
    assert records[1].reviewer_id == scene.owner.user_id
    assert len(seen) == 1
    assert seen[0].payload["transaction_id"] == transaction.transaction_id


def test_old_version_conflict_then_repeat_approve_is_state_error(repos, entry, review, scene):
    """REQ-008：旧版本不能再次批准，重复批准按状态错误拒绝。"""
    transaction = entry.create(
        scene.owner.user_id,
        scene.ledger.ledger_id,
        Direction.EXPENSE,
        5000,
        scene.category.category_id,
        scene.owner_member.member_id,
        scene.all_member_ids,
    )
    h.expect_error(
        ErrorCode.E_CONFLICT,
        review.approve,
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        99,
    )
    review.approve(
        scene.owner.user_id, TargetType.TRANSACTION, transaction.transaction_id, 1
    )
    h.expect_error(
        ErrorCode.E_STATE,
        review.approve,
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        2,
    )


def test_reject_requires_reason_and_keeps_it(repos, entry, review, scene):
    """REQ-008：驳回必须填写原因，原因保留供提交者查看。"""
    transaction = entry.create(
        scene.owner.user_id,
        scene.ledger.ledger_id,
        Direction.EXPENSE,
        5000,
        scene.category.category_id,
        scene.owner_member.member_id,
        scene.all_member_ids,
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        review.reject,
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        "  ",
        1,
    )
    review.reject(
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        "金额与票据不符",
        1,
    )
    rejected = repos.transactions.by_id(transaction.transaction_id)
    assert rejected.status is TransactionStatus.REJECTED
    record = repos.reviews.list_by_target(
        TargetType.TRANSACTION, transaction.transaction_id
    )[-1]
    assert record.reason == "金额与票据不符"
    assert record.to_status == str(TransactionStatus.REJECTED)


def test_ordinary_member_cannot_review_or_list_pending(repos, entry, review, scene):
    """REQ-004、REQ-008：普通成员没有审核权限。"""
    transaction = entry.create(
        scene.owner.user_id,
        scene.ledger.ledger_id,
        Direction.EXPENSE,
        5000,
        scene.category.category_id,
        scene.owner_member.member_id,
        scene.all_member_ids,
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        review.approve,
        scene.user_b.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        1,
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN, review.pending, scene.user_b.user_id, scene.ledger.ledger_id
    )


def test_owner_self_review_records_submit_and_approve(repos, entry, review, scene):
    """REQ-004：账主可自审，提交与审核分别留痕。"""
    transaction = entry.create(
        scene.owner.user_id,
        scene.ledger.ledger_id,
        Direction.EXPENSE,
        8000,
        scene.category.category_id,
        scene.owner_member.member_id,
        scene.all_member_ids,
    )
    review.approve(
        scene.owner.user_id, TargetType.TRANSACTION, transaction.transaction_id, 1
    )
    records = review.history(scene.owner.user_id, TargetType.TRANSACTION, transaction.transaction_id)
    assert [record.action for record in records] == [
        ReviewAction.SUBMIT,
        ReviewAction.APPROVE,
    ]
    assert all(record.reviewer_id == scene.owner.user_id for record in records)


def test_pending_merges_transactions_and_refunds(repos, entry, review, scene):
    """REQ-008：审核中心同时列出待审核收支与退款。"""
    pending_tx = entry.create(
        scene.owner.user_id,
        scene.ledger.ledger_id,
        Direction.EXPENSE,
        5000,
        scene.category.category_id,
        scene.owner_member.member_id,
        scene.all_member_ids,
    )
    effective_tx = make_effective(repos, entry, review, scene, amount_cents=9000)
    refund = RefundService(repos).register(
        scene.owner.user_id, effective_tx.transaction_id, 1000, today()
    )

    rows = review.pending(scene.owner.user_id, scene.ledger.ledger_id)
    assert all(isinstance(row, ReviewRow) for row in rows)
    targets = {(row.target_type, row.target_id) for row in rows}
    assert (str(TargetType.TRANSACTION), pending_tx.transaction_id) in targets
    assert (str(TargetType.REFUND), refund.refund_id) in targets


def test_shared_correction_pending_then_applied(repos, entry, review, scene):
    """REQ-010：共享账更正先待处理，批准后换新版本并保留旧快照。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=12000)
    request = review.request_correction(
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "金额录错",
        {
            "amount_cents": 10200,
            "shares": [
                [scene.owner_member.member_id, 3400],
                [scene.member_b.member_id, 3400],
                [scene.member_c.member_id, 3400],
            ],
        },
    )
    assert request.status is RequestStatus.PENDING
    unchanged = repos.transactions.by_id(transaction.transaction_id, with_splits=True)
    assert unchanged.amount_cents == 12000

    h.expect_error(
        ErrorCode.E_CONFLICT,
        review.decide_correction,
        scene.owner.user_id,
        request.request_id,
        True,
        "同意",
        1,
    )
    still_pending = repos.corrections.by_id(request.request_id)
    assert still_pending.status is RequestStatus.PENDING

    decided = review.decide_correction(
        scene.owner.user_id, request.request_id, True, "同意", unchanged.version
    )
    assert decided.status is RequestStatus.APPROVED
    updated = repos.transactions.by_id(transaction.transaction_id, with_splits=True)
    assert updated.amount_cents == 10200
    assert [split.share_cents for split in updated.splits] == [3400, 3400, 3400]
    assert updated.current_version_no == 2
    assert updated.version == 3
    versions = repos.transactions.versions(transaction.transaction_id)
    assert len(versions) == 1
    assert versions[0].version_no == 1
    detail = entry.detail(scene.owner.user_id, transaction.transaction_id)
    assert isinstance(detail, TransactionDetail)
    assert sum(line.share_cents for line in detail.splits) == 10200


def test_correction_constraints_with_effective_refund(repos, entry, review, scene):
    """REQ-010、REQ-011：有退款时总额与逐人份额不得低于已退，付款人与成员受限。"""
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
    add_effective_refund(
        repos,
        transaction,
        scene,
        amount_cents=2000,
        allocations=[
            (scene.owner_member.member_id, 1400),
            (scene.member_b.member_id, 600),
        ],
    )

    h.expect_error(
        ErrorCode.E_LIMIT,
        review.request_correction,
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "改小",
        {
            "amount_cents": 1900,
            "shares": [
                [scene.owner_member.member_id, 1400],
                [scene.member_b.member_id, 500],
            ],
        },
    )
    h.expect_error(
        ErrorCode.E_LIMIT,
        review.request_correction,
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "份额低于已退",
        {
            "amount_cents": 9900,
            "shares": [
                [scene.owner_member.member_id, 9400],
                [scene.member_b.member_id, 500],
            ],
        },
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        review.request_correction,
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "只改总额",
        {"amount_cents": 9000},
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        review.request_correction,
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "换付款人",
        {"payer_member_id": scene.member_b.member_id},
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        review.request_correction,
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "删掉已退成员",
        {
            "amount_cents": 8000,
            "shares": [[scene.owner_member.member_id, 8000]],
        },
    )

    request = review.request_correction(
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "调整为 80 元",
        {
            "amount_cents": 8000,
            "shares": [
                [scene.owner_member.member_id, 5000],
                [scene.member_b.member_id, 3000],
            ],
        },
    )
    review.decide_correction(
        scene.owner.user_id, request.request_id, True, "同意", transaction.version
    )
    detail = entry.detail(scene.owner.user_id, transaction.transaction_id)
    assert [balance.refundable_cents for balance in detail.refundable] == [3600, 2400]


def test_correction_amount_only_resplits_evenly(repos, entry, review, scene):
    """REQ-010：无退款时只改总额，按原参与成员均分并保持合计一致。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=12000)
    request = review.request_correction(
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "改为 102 元",
        {"amount_cents": 10200},
    )
    review.decide_correction(
        scene.owner.user_id, request.request_id, True, "同意", transaction.version
    )
    updated = repos.transactions.by_id(transaction.transaction_id, with_splits=True)
    assert updated.amount_cents == 10200
    assert [split.share_cents for split in updated.splits] == [3400, 3400, 3400]


def test_void_blocked_by_refund_or_settlement_lock(repos, entry, review, scene):
    """REQ-010：有生效退款或已被结算锁定时不允许作废。"""
    refunded = make_effective(repos, entry, review, scene, amount_cents=12000)
    add_effective_refund(
        repos,
        refunded,
        scene,
        amount_cents=1000,
        allocations=[(scene.owner_member.member_id, 1000)],
    )
    h.expect_error(
        ErrorCode.E_STATE,
        review.request_correction,
        scene.owner.user_id,
        TargetType.TRANSACTION,
        refunded.transaction_id,
        CorrectionType.VOID,
        "误录",
        {},
    )

    locked = make_effective(repos, entry, review, scene, amount_cents=5000)
    h.add_settlement(
        repos,
        scene.ledger,
        scene.owner,
        items=[(scene.member_b.member_id, scene.owner_member.member_id, 1000)],
        status=SettlementStatus.LOCKED,
        transaction_ids=[locked.transaction_id],
    )
    h.expect_error(
        ErrorCode.E_STATE,
        review.request_correction,
        scene.owner.user_id,
        TargetType.TRANSACTION,
        locked.transaction_id,
        CorrectionType.VOID,
        "误录",
        {},
    )


def test_void_without_refund_leaves_effective_statistics(repos, entry, review, scene):
    """REQ-010：无退款且未锁定的记录可按流程作废。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=3000)
    request = review.request_correction(
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.VOID,
        "重复录入",
        {},
    )
    review.decide_correction(
        scene.owner.user_id, request.request_id, True, "确认作废", transaction.version
    )
    voided = repos.transactions.by_id(transaction.transaction_id)
    assert voided.status is TransactionStatus.VOIDED
    assert voided.version == 3
    assert repos.reviews.list_by_target(
        TargetType.TRANSACTION, transaction.transaction_id
    )[-1].action is ReviewAction.VOID


def test_refund_correction_and_void_recompute_remaining(repos, entry, review, scene):
    """REQ-011：误录退款由 20 元改为 10 元再作废，剩余额随之恢复。"""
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
    refund = add_effective_refund(
        repos,
        transaction,
        scene,
        amount_cents=2000,
        allocations=[
            (scene.owner_member.member_id, 1400),
            (scene.member_b.member_id, 600),
        ],
    )
    request = review.request_correction(
        scene.owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        CorrectionType.CORRECT,
        "退少了",
        {"amount_cents": 1000},
    )
    assert request.status is RequestStatus.PENDING
    review.decide_correction(
        scene.owner.user_id, request.request_id, True, "同意", refund.version
    )
    corrected = repos.refunds.by_id(refund.refund_id, with_allocations=True)
    assert corrected.amount_cents == 1000
    assert {item.member_id: item.amount_cents for item in corrected.allocations} == {
        scene.owner_member.member_id: 700,
        scene.member_b.member_id: 300,
    }
    detail = entry.detail(scene.owner.user_id, transaction.transaction_id)
    assert [balance.refundable_cents for balance in detail.refundable] == [6300, 2700]

    void_request = review.request_correction(
        scene.owner.user_id,
        TargetType.REFUND,
        refund.refund_id,
        CorrectionType.VOID,
        "重复登记",
        {},
    )
    review.decide_correction(
        scene.owner.user_id,
        void_request.request_id,
        True,
        "作废该笔退款",
        corrected.version,
    )
    voided = repos.refunds.by_id(refund.refund_id)
    assert voided.status is RefundStatus.VOIDED
    restored = entry.detail(scene.owner.user_id, transaction.transaction_id)
    assert [balance.refundable_cents for balance in restored.refundable] == [7000, 3000]


def test_personal_correction_auto_approved(repos, entry, review):
    """REQ-010：个人账由本人确认，申请即批准并应用。"""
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
    assert transaction.status is TransactionStatus.EFFECTIVE

    request = review.request_correction(
        owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "本人更正",
        {"amount_cents": 800, "shares": [[member.member_id, 800]]},
    )
    assert request.status is RequestStatus.APPROVED
    updated = repos.transactions.by_id(transaction.transaction_id, with_splits=True)
    assert updated.amount_cents == 800
    assert [split.share_cents for split in updated.splits] == [800]


def test_decide_requires_reviewer_and_reason(repos, entry, review, scene):
    """REQ-004、REQ-010：普通成员不能决定，驳回必须写原因。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=6000)
    request = review.request_correction(
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "备注更正",
        {"note": "改备注"},
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        review.decide_correction,
        scene.user_b.user_id,
        request.request_id,
        True,
        "同意",
        transaction.version,
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        review.decide_correction,
        scene.owner.user_id,
        request.request_id,
        False,
        "",
        transaction.version,
    )
    decided = review.decide_correction(
        scene.owner.user_id, request.request_id, False, "材料不足", transaction.version
    )
    assert decided.status is RequestStatus.REJECTED
    assert repos.transactions.by_id(transaction.transaction_id).note == transaction.note


def test_withdraw_correction_only_applicant(repos, entry, review, scene):
    """REQ-009：待处理的更正申请只能由申请人撤回。"""
    transaction = make_effective(repos, entry, review, scene, amount_cents=6000)
    request = review.request_correction(
        scene.user_b.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "备注更正",
        {"note": "改备注"},
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        review.withdraw_correction,
        scene.owner.user_id,
        request.request_id,
    )
    withdrawn = review.withdraw_correction(scene.user_b.user_id, request.request_id)
    assert withdrawn.status is RequestStatus.WITHDRAWN
    h.expect_error(
        ErrorCode.E_STATE,
        review.withdraw_correction,
        scene.user_b.user_id,
        request.request_id,
    )
