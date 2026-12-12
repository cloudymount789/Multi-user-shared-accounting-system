"""一致性审查两处账目正确性缺陷的回归测试（REQ-010、REQ-011、REQ-017）。

一是结算锁定后的原支出不能再走普通更正或普通退款，只能走关联调整；
二是存在待处理的还款登记时取消结算必须失败，不得替用户自动撤回登记。
"""

from __future__ import annotations

from dataclasses import dataclass

import helpers as h
from ledger.core.clock import today
from ledger.core.enums import (
    CorrectionType,
    RepaymentStatus,
    Role,
    SettlementStatus,
    TargetType,
    TransactionStatus,
)
from ledger.core.errors import ErrorCode
from ledger.domain.identity import Ledger, LedgerMember, User
from ledger.domain.transaction import Category, Transaction
from ledger.infra.repositories import RepositorySet
from ledger.services.refund_service import RefundService
from ledger.services.review_service import ReviewService
from ledger.services.settlement_service import SettlementService


@dataclass(frozen=True)
class Scene:
    """两人共享账本场景。"""

    owner: User
    other: User
    ledger: Ledger
    owner_member: LedgerMember
    other_member: LedgerMember
    category: Category


def make_scene(repos: RepositorySet) -> Scene:
    """建立甲乙两人的共享账本。"""
    owner = h.add_user(repos, nickname="甲")
    other = h.add_user(repos, nickname="乙")
    ledger = h.add_ledger(repos, owner, name="共享账本")
    owner_member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    other_member = h.add_member(repos, ledger, other)
    category = h.add_category(repos, ledger, name="餐饮")
    return Scene(owner, other, ledger, owner_member, other_member, category)


def make_effective(
    repos: RepositorySet, scene: Scene, amount_cents: int = 10000
) -> Transaction:
    """直接落一条已生效、甲乙各半的共享支出。"""
    half = amount_cents // 2
    return h.add_transaction(
        repos,
        scene.ledger,
        scene.owner,
        scene.owner_member,
        amount_cents=amount_cents,
        category=scene.category,
        status=TransactionStatus.EFFECTIVE,
        splits=[
            (scene.owner_member.member_id, half),
            (scene.other_member.member_id, amount_cents - half),
        ],
    )


def lock_into_settlement(
    repos: RepositorySet, scene: Scene, transaction: Transaction
) -> None:
    """把原支出纳入已锁定方案，形成结算快照。"""
    h.add_settlement(
        repos,
        scene.ledger,
        scene.owner,
        items=[(scene.other_member.member_id, scene.owner_member.member_id, 5000)],
        status=SettlementStatus.LOCKED,
        transaction_ids=[transaction.transaction_id],
    )


def test_locked_transaction_blocks_correction_and_refund(repos) -> None:
    """REQ-010、REQ-011：锁定后的原支出不能再申请更正，也不能再登记退款。"""
    scene = make_scene(repos)
    transaction = make_effective(repos, scene)
    lock_into_settlement(repos, scene, transaction)

    error = h.expect_error(
        ErrorCode.E_STATE,
        ReviewService(repos).request_correction,
        scene.owner.user_id,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        CorrectionType.CORRECT,
        "金额记错了",
        {"amount_cents": 9000},
    )
    assert "关联调整" in error.message

    error = h.expect_error(
        ErrorCode.E_STATE,
        RefundService(repos).register,
        scene.owner.user_id,
        transaction.transaction_id,
        1000,
        today(),
    )
    assert "关联调整" in error.message

    stored = repos.transactions.by_id(transaction.transaction_id, with_splits=True)
    assert stored.amount_cents == 10000
    assert [split.share_cents for split in stored.splits] == [5000, 5000]
    assert repos.corrections.list_pending(scene.ledger.ledger_id) == []
    assert repos.refunds.list_by_original(transaction.transaction_id) == []


def test_cancel_blocked_by_pending_repayment(repos) -> None:
    """REQ-017：有待处理还款登记时拒绝取消，登记保持原状。"""
    scene = make_scene(repos)
    transaction = make_effective(repos, scene)
    lock_into_settlement(repos, scene, transaction)
    settlement = repos.settlements.open_for_ledger(scene.ledger.ledger_id)
    item = repos.settlements.items(settlement.settlement_id)[0]

    service = SettlementService(repos)
    repayment = service.register_repayment(scene.other.user_id, item.item_id, 4000)
    version = repos.settlements.by_id(settlement.settlement_id).version

    error = h.expect_error(
        ErrorCode.E_STATE,
        service.cancel,
        scene.owner.user_id,
        settlement.settlement_id,
        "改期重算",
        version,
    )
    assert "还款登记" in error.message

    stored = repos.settlements.by_id(settlement.settlement_id)
    assert stored.status is SettlementStatus.LOCKED
    assert stored.version == version
    assert repos.settlements.repayment(repayment.repayment_id).status is (
        RepaymentStatus.PENDING
    )

    withdrawn = service.withdraw_repayment(
        scene.other.user_id, repayment.repayment_id, repayment.version
    )
    assert withdrawn.status is RepaymentStatus.WITHDRAWN
    cancelled = service.cancel(
        scene.owner.user_id, settlement.settlement_id, "改期重算", version
    )
    assert cancelled.status is SettlementStatus.CANCELLED
