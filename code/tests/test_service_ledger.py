"""LedgerService 服务测试：建账、成员、邀请、角色、转让、退出与移出。

对应 REQ-001、REQ-002、REQ-003、REQ-004、REQ-024。用例通过 IdentityService
注册真实账号（含默认个人账），再验证账本服务的行为与返回结构。
"""

from __future__ import annotations

from datetime import timedelta

import helpers as h
import pytest

from ledger.core.clock import now
from ledger.core.enums import (
    InvitationStatus,
    LedgerType,
    MemberStatus,
    RefundStatus,
    Role,
    TransactionStatus,
    TransferStatus,
)
from ledger.core.errors import ErrorCode
from ledger.core.events import EventBus
from ledger.services.identity_service import IdentityService
from ledger.services.ledger_service import LedgerService
from ledger.services.views import LedgerCard, MemberCard

PASSWORD = "abc123"
PHONE_A = "13800002001"
PHONE_B = "13800002002"
PHONE_C = "13800002003"
PHONE_D = "13800002004"


@pytest.fixture()
def bus() -> EventBus:
    """事件总线，用于断言 MemberExited。"""
    return EventBus()


@pytest.fixture()
def identity(repos) -> IdentityService:
    """注册账号用的身份服务。"""
    return IdentityService(repos)


@pytest.fixture()
def ledger(repos, bus) -> LedgerService:
    """装配了事件总线的账本服务。"""
    return LedgerService(repos, events=bus)


def _user(identity: IdentityService, phone: str, nickname: str):
    """注册一个账号，同时得到默认个人账。"""
    return identity.register(phone, PASSWORD, nickname)


def _shared(ledger: LedgerService, owner, name: str = "旅行账本"):
    """新建共享账本。"""
    return ledger.create(owner.user_id, name, LedgerType.SHARED)


def _join(ledger: LedgerService, owner, shared, invitee):
    """邀请并接受，返回成员关系。"""
    invitation = ledger.invite(owner.user_id, shared.ledger_id, invitee.phone)
    return ledger.accept_invitation(invitee.user_id, invitation.token)


def _member(repos, shared, user):
    """按用户取成员关系。"""
    return repos.members.by_ledger_user(shared.ledger_id, user.user_id)


# ---------------------------------------------------------------- 建账与可见性


def test_create_shared_ledger_sets_owner_member_and_categories(repos, identity, ledger) -> None:
    """共享账创建者成为 OWNER，join_seq 从 1 开始，默认类别齐全。"""
    owner = _user(identity, PHONE_A, "甲")
    shared = _shared(ledger, owner)

    assert shared.owner_id == owner.user_id
    assert shared.type is LedgerType.SHARED
    member = _member(repos, shared, owner)
    assert member.role is Role.OWNER
    assert member.status is MemberStatus.ACTIVE
    assert member.join_seq == 1

    categories = repos.categories.list_by_ledger(shared.ledger_id)
    assert [category.name for category in categories] == [
        "餐饮", "交通", "购物", "居住", "娱乐", "医疗", "工资", "其他",
    ]

    card = ledger.get(owner.user_id, shared.ledger_id)
    assert isinstance(card, LedgerCard)
    assert card.role is Role.OWNER
    assert card.member_count == 1
    assert card.pending_count == 0

    listed = {item.ledger.ledger_id: item for item in ledger.list_for_user(owner.user_id)}
    assert len(listed) == 2
    assert listed[shared.ledger_id].role is Role.OWNER
    assert any(item.ledger.is_personal() for item in listed.values())


def test_list_for_user_returns_cards_with_role_count_and_pending(repos, identity, ledger) -> None:
    """列表返回个人账与共享账两张卡，待办数等于待审核收支加退款加更正。"""
    owner = _user(identity, PHONE_A, "甲")
    friend = _user(identity, PHONE_B, "乙")
    shared = _shared(ledger, owner)
    _join(ledger, owner, shared, friend)
    owner_member = _member(repos, shared, owner)
    friend_member = _member(repos, shared, friend)

    # 一笔待审核收支 + 一笔已生效支出上的待审核退款 + 一项更正申请
    h.add_transaction(repos, shared, friend, friend_member, amount_cents=900)
    effective = h.add_transaction(
        repos, shared, owner, owner_member, amount_cents=1000,
        status=TransactionStatus.EFFECTIVE,
        participant_ids=[owner_member.member_id, friend_member.member_id],
    )
    h.add_refund(repos, effective, friend, amount_cents=200, status=RefundStatus.PENDING_REVIEW)
    h.add_correction(repos, shared, "TRANSACTION", effective.transaction_id, friend)

    cards = {card.ledger.ledger_id: card for card in ledger.list_for_user(owner.user_id)}
    assert len(cards) == 2

    personal = cards[[key for key, card in cards.items() if card.ledger.is_personal()][0]]
    assert personal.role is Role.OWNER
    assert personal.pending_count == 0

    shared_card = cards[shared.ledger_id]
    assert isinstance(shared_card, LedgerCard)
    assert shared_card.role is Role.OWNER
    assert shared_card.member_count == 2
    assert shared_card.pending_count == 3


def test_get_and_members_require_membership(repos, identity, ledger) -> None:
    """非成员不能打开账本或看成员；成员卡手机号脱敏。"""
    owner = _user(identity, PHONE_A, "甲")
    friend = _user(identity, PHONE_B, "乙")
    outsider = _user(identity, PHONE_C, "丙")
    shared = _shared(ledger, owner)
    _join(ledger, owner, shared, friend)

    h.expect_error(ErrorCode.E_FORBIDDEN, ledger.get, outsider.user_id, shared.ledger_id)
    h.expect_error(ErrorCode.E_FORBIDDEN, ledger.members, outsider.user_id, shared.ledger_id)
    h.expect_error(ErrorCode.E_NOT_FOUND, ledger.get, owner.user_id, "missing-ledger")

    cards = ledger.members(owner.user_id, shared.ledger_id)
    assert len(cards) == 2
    assert all(isinstance(card, MemberCard) for card in cards)
    assert all(card.phone_masked == f"{card.phone_masked[:3]}****{card.phone_masked[-4:]}" for card in cards)
    assert all("****" in card.phone_masked for card in cards)
    myself = [card for card in cards if card.is_self]
    assert len(myself) == 1 and myself[0].member.user_id == owner.user_id


# ---------------------------------------------------------------- 邀请


def test_invitation_needs_acceptance_and_cannot_repeat(repos, identity, ledger) -> None:
    """未接受不算成员；接受后建立 MEMBER；重复接受抛 E_STATE 且不重复建成员。"""
    owner = _user(identity, PHONE_A, "甲")
    friend = _user(identity, PHONE_B, "乙")
    shared = _shared(ledger, owner)

    invitation = ledger.invite(owner.user_id, shared.ledger_id, friend.phone)
    assert invitation.status is InvitationStatus.PENDING
    assert invitation.expires_at - invitation.created_at == timedelta(days=7)
    assert len(repos.members.list_by_ledger(shared.ledger_id)) == 1
    assert friend.user_id not in [
        member.user_id for member in repos.members.list_by_ledger(shared.ledger_id)
    ]

    member = ledger.accept_invitation(friend.user_id, invitation.token)
    assert member.role is Role.MEMBER
    assert member.status is MemberStatus.ACTIVE
    assert repos.invitations.by_token(invitation.token).status is InvitationStatus.ACCEPTED

    h.expect_error(
        ErrorCode.E_STATE, ledger.accept_invitation, friend.user_id, invitation.token
    )
    assert len(repos.members.list_by_ledger(shared.ledger_id)) == 2
    assert ledger.get(friend.user_id, shared.ledger_id).member_count == 2


def test_accept_invitation_checks_token_phone_and_expiry(repos, identity, ledger) -> None:
    """token 不存在、手机号不匹配、邀请过期都拒绝加入。"""
    owner = _user(identity, PHONE_A, "甲")
    friend = _user(identity, PHONE_B, "乙")
    outsider = _user(identity, PHONE_C, "丙")
    shared = _shared(ledger, owner)
    invitation = ledger.invite(owner.user_id, shared.ledger_id, friend.phone)

    h.expect_error(ErrorCode.E_NOT_FOUND, ledger.accept_invitation, friend.user_id, "bad-token")
    h.expect_error(
        ErrorCode.E_FORBIDDEN, ledger.accept_invitation, outsider.user_id, invitation.token
    )

    invitation.expires_at = now() - timedelta(minutes=1)
    repos.invitations.update(invitation)
    h.expect_error(
        ErrorCode.E_STATE, ledger.accept_invitation, friend.user_id, invitation.token
    )
    assert repos.invitations.by_token(invitation.token).status is InvitationStatus.EXPIRED
    assert len(repos.members.list_by_ledger(shared.ledger_id)) == 1


def test_reinvite_after_exit_restores_same_member_id(repos, identity, ledger) -> None:
    """退出后重新受邀恢复 ACTIVE，沿用原 member_id 并保留历史行。"""
    owner = _user(identity, PHONE_A, "甲")
    friend = _user(identity, PHONE_B, "乙")
    shared = _shared(ledger, owner)
    member = _join(ledger, owner, shared, friend)
    original_id = member.member_id

    ledger.exit(friend.user_id, shared.ledger_id)
    assert repos.members.by_id(original_id).status is MemberStatus.EXITED

    again = _join(ledger, owner, shared, friend)
    assert again.member_id == original_id
    assert again.status is MemberStatus.ACTIVE
    assert again.exited_at is None
    assert len(repos.members.list_by_ledger(shared.ledger_id)) == 2


def test_invite_requires_owner_and_rejects_existing_member(repos, identity, ledger) -> None:
    """普通成员不能邀请，已在账本内的手机号不能再邀请，个人账不能邀请。"""
    owner = _user(identity, PHONE_A, "甲")
    friend = _user(identity, PHONE_B, "乙")
    shared = _shared(ledger, owner)
    _join(ledger, owner, shared, friend)

    h.expect_error(
        ErrorCode.E_STATE, ledger.invite, owner.user_id, shared.ledger_id, friend.phone
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN, ledger.invite, friend.user_id, shared.ledger_id, PHONE_C
    )
    personal = ledger.list_for_user(owner.user_id)
    personal_id = [card.ledger for card in personal if card.ledger.is_personal()][0].ledger_id
    h.expect_error(ErrorCode.E_STATE, ledger.invite, owner.user_id, personal_id, PHONE_C)
    h.expect_error(ErrorCode.E_VALIDATION, ledger.invite, owner.user_id, shared.ledger_id, "123")


# ---------------------------------------------------------------- 角色与转让


def test_set_role_owner_only_and_owner_untouchable(repos, identity, ledger) -> None:
    """仅账主可设 ADMIN/MEMBER；不能改账主；不能直接把成员设为 OWNER。"""
    owner = _user(identity, PHONE_A, "甲")
    manager = _user(identity, PHONE_B, "乙")
    plain = _user(identity, PHONE_C, "丙")
    shared = _shared(ledger, owner)
    _join(ledger, owner, shared, manager)
    _join(ledger, owner, shared, plain)
    manager_member = _member(repos, shared, manager)
    owner_member = _member(repos, shared, owner)

    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        ledger.set_role,
        manager.user_id,
        shared.ledger_id,
        manager_member.member_id,
        Role.ADMIN,
    )

    promoted = ledger.set_role(
        owner.user_id, shared.ledger_id, manager_member.member_id, Role.ADMIN
    )
    assert promoted.role is Role.ADMIN
    assert repos.members.by_id(manager_member.member_id).role is Role.ADMIN

    h.expect_error(
        ErrorCode.E_STATE,
        ledger.set_role,
        owner.user_id,
        shared.ledger_id,
        owner_member.member_id,
        Role.MEMBER,
    )
    h.expect_error(
        ErrorCode.E_VALIDATION,
        ledger.set_role,
        owner.user_id,
        shared.ledger_id,
        _member(repos, shared, plain).member_id,
        Role.OWNER,
    )
    assert any(log.action == "SET_ROLE" for log in repos.logs.query())


def test_transfer_ownership_after_acceptance(repos, identity, ledger) -> None:
    """转让需接任者接受；接受后账主更新，原账主降为 ADMIN。"""
    owner = _user(identity, PHONE_A, "甲")
    heir = _user(identity, PHONE_B, "乙")
    shared = _shared(ledger, owner)
    _join(ledger, owner, shared, heir)
    heir_member = _member(repos, shared, heir)
    owner_member = _member(repos, shared, owner)

    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        ledger.request_transfer,
        heir.user_id,
        shared.ledger_id,
        owner_member.member_id,
    )
    transfer = ledger.request_transfer(owner.user_id, shared.ledger_id, heir_member.member_id)
    assert transfer.status is TransferStatus.PENDING
    assert repos.ledgers.by_id(shared.ledger_id).owner_id == owner.user_id

    h.expect_error(ErrorCode.E_FORBIDDEN, ledger.accept_transfer, owner.user_id, transfer.transfer_id)
    ledger.accept_transfer(heir.user_id, transfer.transfer_id)

    assert repos.ledgers.by_id(shared.ledger_id).owner_id == heir.user_id
    assert repos.members.by_id(owner_member.member_id).role is Role.ADMIN
    assert repos.members.by_id(heir_member.member_id).role is Role.OWNER
    assert repos.transfers.by_id(transfer.transfer_id).status is TransferStatus.ACCEPTED
    assert ledger.get(heir.user_id, shared.ledger_id).role is Role.OWNER

    h.expect_error(ErrorCode.E_STATE, ledger.accept_transfer, heir.user_id, transfer.transfer_id)


# ---------------------------------------------------------------- 退出检查


def test_owner_cannot_exit_before_transfer(repos, identity, ledger) -> None:
    """账主未完成交接时退出被阻塞；转让完成后同一账主可以退出。"""
    owner = _user(identity, PHONE_A, "甲")
    heir = _user(identity, PHONE_B, "乙")
    shared = _shared(ledger, owner)
    _join(ledger, owner, shared, heir)

    result = ledger.check_exit(owner.user_id, shared.ledger_id)
    assert result.passed is False
    assert any("转让" in blocker for blocker in result.blockers)
    h.expect_error(ErrorCode.E_STATE, ledger.exit, owner.user_id, shared.ledger_id)
    assert _member(repos, shared, owner).status is MemberStatus.ACTIVE

    transfer = ledger.request_transfer(
        owner.user_id, shared.ledger_id, _member(repos, shared, heir).member_id
    )
    ledger.accept_transfer(heir.user_id, transfer.transfer_id)

    after = ledger.check_exit(owner.user_id, shared.ledger_id)
    assert after.passed is True, after.blockers
    ledger.exit(owner.user_id, shared.ledger_id)
    exited = repos.members.by_ledger_user(shared.ledger_id, owner.user_id)
    assert exited.status is MemberStatus.EXITED
    assert exited.exited_at is not None


def test_exit_blocked_by_related_pending_review(repos, identity, ledger) -> None:
    """即使净额为零，存在与本人相关的待审核收支也不能退出或被移出。"""
    owner = _user(identity, PHONE_A, "甲")
    friend = _user(identity, PHONE_B, "乙")
    shared = _shared(ledger, owner)
    _join(ledger, owner, shared, friend)
    friend_member = _member(repos, shared, friend)

    h.add_transaction(repos, shared, friend, friend_member, amount_cents=1200)

    result = ledger.check_exit(friend.user_id, shared.ledger_id)
    assert result.passed is False
    assert any("待审核" in blocker for blocker in result.blockers)
    h.expect_error(ErrorCode.E_STATE, ledger.exit, friend.user_id, shared.ledger_id)
    h.expect_error(
        ErrorCode.E_STATE,
        ledger.remove,
        owner.user_id,
        shared.ledger_id,
        friend_member.member_id,
    )


def test_exit_blocked_by_nonzero_net_balance(repos, identity, ledger) -> None:
    """账面净额不为零时退出被阻塞，提示应收或应付金额。"""
    owner = _user(identity, PHONE_A, "甲")
    friend = _user(identity, PHONE_B, "乙")
    shared = _shared(ledger, owner)
    _join(ledger, owner, shared, friend)
    owner_member = _member(repos, shared, owner)
    friend_member = _member(repos, shared, friend)

    h.add_transaction(
        repos, shared, owner, owner_member, amount_cents=1000,
        status=TransactionStatus.EFFECTIVE,
        participant_ids=[owner_member.member_id, friend_member.member_id],
    )

    debtor = ledger.check_exit(friend.user_id, shared.ledger_id)
    assert debtor.passed is False
    assert any("应付" in blocker for blocker in debtor.blockers)
    creditor = ledger.check_exit(owner.user_id, shared.ledger_id)
    assert any("应收" in blocker for blocker in creditor.blockers)
    h.expect_error(ErrorCode.E_STATE, ledger.exit, friend.user_id, shared.ledger_id)


def test_exit_blocked_by_open_settlement_item(repos, identity, ledger) -> None:
    """未结清方案中本人还有未付清的转账建议时不能退出。"""
    owner = _user(identity, PHONE_A, "甲")
    friend = _user(identity, PHONE_B, "乙")
    shared = _shared(ledger, owner)
    _join(ledger, owner, shared, friend)
    owner_member = _member(repos, shared, owner)
    friend_member = _member(repos, shared, friend)

    h.add_settlement(
        repos,
        shared,
        owner,
        items=[(friend_member.member_id, owner_member.member_id, 3000)],
    )

    result = ledger.check_exit(friend.user_id, shared.ledger_id)
    assert result.passed is False
    assert any("未结清方案" in blocker for blocker in result.blockers)
    h.expect_error(ErrorCode.E_STATE, ledger.exit, friend.user_id, shared.ledger_id)


# ---------------------------------------------------------------- 退出与移出


def test_exit_member_access_is_limited(repos, identity, ledger, bus) -> None:
    """退出写状态与日志并发布事件；退出后只能看旧账，日常操作全部拒绝。"""
    collected = []
    bus.subscribe("MemberExited", collected.append)
    owner = _user(identity, PHONE_A, "甲")
    friend = _user(identity, PHONE_B, "乙")
    shared = _shared(ledger, owner)
    _join(ledger, owner, shared, friend)
    owner_member = _member(repos, shared, owner)

    ledger.exit(friend.user_id, shared.ledger_id)

    assert len(collected) == 1
    assert collected[0].payload["user_id"] == friend.user_id
    assert repos.members.by_ledger_user(shared.ledger_id, friend.user_id).status is (
        MemberStatus.EXITED
    )
    assert any(log.action == "EXIT_LEDGER" for log in repos.logs.query())

    # 列表保留旧账以便重登后处理本人款项，但旧账之外的新账不可见，日常操作仍被拒绝
    cards = {card.ledger.ledger_id: card for card in ledger.list_for_user(friend.user_id)}
    assert shared.ledger_id in cards
    assert ledger.get(friend.user_id, shared.ledger_id).ledger.ledger_id == shared.ledger_id

    # 日常记账前的权限入口与管理入口全部拒绝
    h.expect_error(
        ErrorCode.E_FORBIDDEN, ledger.invite, friend.user_id, shared.ledger_id, PHONE_C
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        ledger.set_role,
        friend.user_id,
        shared.ledger_id,
        owner_member.member_id,
        Role.ADMIN,
    )
    h.expect_error(ErrorCode.E_STATE, ledger.exit, friend.user_id, shared.ledger_id)
    assert ledger.require_member(friend.user_id, shared.ledger_id).status is (
        MemberStatus.EXITED
    )
    h.expect_error(
        ErrorCode.E_FORBIDDEN, ledger.require_role, friend.user_id, shared.ledger_id, Role.MEMBER
    )


def test_remove_member_requires_owner_and_clean_balance(repos, identity, ledger, bus) -> None:
    """移出仅账主可调用，不能移出账主；检查通过后状态置 REMOVED 并发布事件。"""
    collected = []
    bus.subscribe("MemberExited", collected.append)
    owner = _user(identity, PHONE_A, "甲")
    friend = _user(identity, PHONE_B, "乙")
    plain = _user(identity, PHONE_C, "丙")
    shared = _shared(ledger, owner)
    _join(ledger, owner, shared, friend)
    _join(ledger, owner, shared, plain)
    owner_member = _member(repos, shared, owner)
    friend_member = _member(repos, shared, friend)
    plain_member = _member(repos, shared, plain)

    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        ledger.remove,
        friend.user_id,
        shared.ledger_id,
        plain_member.member_id,
    )
    h.expect_error(
        ErrorCode.E_STATE, ledger.remove, owner.user_id, shared.ledger_id, owner_member.member_id
    )
    h.expect_error(
        ErrorCode.E_NOT_FOUND, ledger.remove, owner.user_id, shared.ledger_id, "missing-member"
    )

    ledger.remove(owner.user_id, shared.ledger_id, friend_member.member_id)
    assert repos.members.by_id(friend_member.member_id).status is MemberStatus.REMOVED
    assert collected and collected[-1].payload["status"] == "REMOVED"
    assert any(log.action == "REMOVE_MEMBER" for log in repos.logs.query())
    h.expect_error(
        ErrorCode.E_STATE, ledger.remove, owner.user_id, shared.ledger_id, friend_member.member_id
    )


# ---------------------------------------------------------------- 个人账规则


def test_personal_ledger_has_no_member_management(repos, identity, ledger) -> None:
    """个人账只有本人：不能邀请、不能设角色、不能退出、不能移出。"""
    user = _user(identity, PHONE_A, "甲")
    card = ledger.list_for_user(user.user_id)[0]
    personal_id = card.ledger.ledger_id
    member_id = repos.members.by_ledger_user(personal_id, user.user_id).member_id

    result = ledger.check_exit(user.user_id, personal_id)
    assert result.passed is False
    assert any("个人账本" in blocker for blocker in result.blockers)

    h.expect_error(ErrorCode.E_STATE, ledger.invite, user.user_id, personal_id, PHONE_B)
    h.expect_error(
        ErrorCode.E_STATE, ledger.set_role, user.user_id, personal_id, member_id, Role.ADMIN
    )
    h.expect_error(
        ErrorCode.E_STATE, ledger.remove, user.user_id, personal_id, member_id
    )
    h.expect_error(ErrorCode.E_STATE, ledger.exit, user.user_id, personal_id)
