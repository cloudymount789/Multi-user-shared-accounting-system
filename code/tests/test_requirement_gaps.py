"""补齐审计发现的缺口：类别必填、更正进待审、退出旧账可见、差额双方确认。"""

from __future__ import annotations

from datetime import datetime

import pytest

from ledger.core.enums import (
    AdjustmentStatus,
    AdjustmentType,
    CorrectionType,
    Direction,
    LedgerType,
    MemberStatus,
    RequestStatus,
    Role,
    SettlementStatus,
    TargetType,
    TransactionStatus,
)
from ledger.core.errors import BusinessError, ErrorCode
from ledger.domain.settlement import BalanceAdjustment
from ledger.services.common import AccessGuard
from ledger.services.entry_service import EntryService
from ledger.services.ledger_service import LedgerService
from ledger.services.review_service import ReviewService
from ledger.services.settlement_service import SettlementService
from tests.helpers import (
    add_category,
    add_correction,
    add_ledger,
    add_member,
    add_settlement,
    add_transaction,
    add_user,
)


def test_category_is_required(repos):
    owner = add_user(repos, phone="13910000001", nickname="甲")
    ledger = add_ledger(repos, owner, ledger_type=LedgerType.SHARED)
    member = add_member(repos, ledger, owner, role=Role.OWNER)
    entry = EntryService(repos, AccessGuard(repos))
    with pytest.raises(BusinessError) as error:
        entry.create(
            actor_id=owner.user_id,
            ledger_id=ledger.ledger_id,
            direction=Direction.EXPENSE,
            amount_cents=1000,
            category_id=None,
            payer_member_id=member.member_id,
            participant_member_ids=[member.member_id],
        )
    assert error.value.code == ErrorCode.E_VALIDATION


def test_correction_appears_in_pending_and_can_be_approved(repos):
    owner = add_user(repos, phone="13910000002", nickname="甲")
    ledger = add_ledger(repos, owner, ledger_type=LedgerType.SHARED)
    member = add_member(repos, ledger, owner, role=Role.OWNER)
    category = add_category(repos, ledger, name="餐饮", direction=Direction.EXPENSE)
    transaction = add_transaction(
        repos,
        ledger,
        owner,
        member,
        amount_cents=10000,
        category=category,
        status=TransactionStatus.EFFECTIVE,
    )
    correction = add_correction(
        repos,
        ledger,
        TargetType.TRANSACTION,
        transaction.transaction_id,
        owner,
        correction_type=CorrectionType.CORRECT,
    )
    review = ReviewService(repos, AccessGuard(repos))
    pending = review.pending(owner.user_id, ledger.ledger_id)
    assert any(row.target_type == "CORRECTION" and row.target_id == correction.request_id for row in pending)
    decided = review.decide_correction(owner.user_id, correction.request_id, True, None, None)
    assert decided.status is RequestStatus.APPROVED


def test_exited_member_still_sees_old_ledger(repos):
    owner = add_user(repos, phone="13910000003", nickname="甲")
    guest = add_user(repos, phone="13910000004", nickname="乙")
    ledger = add_ledger(repos, owner, ledger_type=LedgerType.SHARED)
    add_member(repos, ledger, owner, role=Role.OWNER)
    add_member(repos, ledger, guest, status=MemberStatus.EXITED)
    service = LedgerService(repos, AccessGuard(repos))
    cards = service.list_for_user(guest.user_id)
    assert [card.ledger.ledger_id for card in cards] == [ledger.ledger_id]


def test_adjustment_needs_the_other_party(repos):
    owner = add_user(repos, phone="13910000005", nickname="甲")
    other = add_user(repos, phone="13910000006", nickname="乙")
    ledger = add_ledger(repos, owner, ledger_type=LedgerType.SHARED)
    owner_member = add_member(repos, ledger, owner, role=Role.OWNER)
    other_member = add_member(repos, ledger, other)
    add_settlement(repos, ledger, owner, status=SettlementStatus.CLOSED)
    adjustment = BalanceAdjustment(
        adjustment_id="adj-1",
        ledger_id=ledger.ledger_id,
        type=AdjustmentType.REFUND,
        from_member_id=owner_member.member_id,
        to_member_id=other_member.member_id,
        amount_cents=600,
        requested_by=owner.user_id,
        created_at=datetime.now(),
    )
    repos.settlements.add_adjustment(adjustment)
    service = SettlementService(repos, AccessGuard(repos))
    with pytest.raises(BusinessError) as error:
        service.decide_adjustment(owner.user_id, adjustment.adjustment_id, True, None)
    assert error.value.code == ErrorCode.E_FORBIDDEN
    decided = service.decide_adjustment(other.user_id, adjustment.adjustment_id, True, None)
    assert decided.status is AdjustmentStatus.CONFIRMED
