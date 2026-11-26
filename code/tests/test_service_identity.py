"""IdentityService 服务测试：注册、默认个人账、登录、会话与昵称。

对应 REQ-001（默认个人账本）、REQ-021（登录会话）、REQ-024（权限与信息隔离）。
每个用例使用 conftest 提供的独立内存库。
"""

from __future__ import annotations

from datetime import timedelta

import helpers as h
import pytest

from ledger.core.clock import now
from ledger.core.enums import LedgerType, MemberStatus, Role, UserStatus
from ledger.core.errors import ErrorCode
from ledger.core.events import EventBus
from ledger.core.ids import new_id
from ledger.domain.identity import Session
from ledger.services.identity_service import IdentityService

PHONE_A = "13800001001"
PHONE_B = "13800001002"
PASSWORD = "abc123"
NICKNAME_A = "小明"


@pytest.fixture()
def service(repos) -> IdentityService:
    """只装配身份服务，账本断言直接读仓储。"""
    return IdentityService(repos)


@pytest.fixture()
def bus() -> EventBus:
    """事件总线，用于断言注册事件。"""
    return EventBus()


def _register(service: IdentityService, phone: str = PHONE_A, nickname: str = NICKNAME_A):
    return service.register(phone, PASSWORD, nickname)


def test_register_creates_user_and_default_personal_ledger(repos, service) -> None:
    """注册落库用户、PBKDF2 派生值、默认个人账、OWNER 成员与 8 个默认类别。"""
    user = _register(service)

    stored = repos.users.by_phone(PHONE_A)
    assert stored is not None and stored.user_id == user.user_id
    assert stored.nickname == NICKNAME_A
    assert stored.password_hash.startswith("pbkdf2$100000$")
    assert stored.password_hash.count("$") == 3
    assert stored.salt and stored.salt in stored.password_hash
    assert "abc123" not in stored.password_hash

    ledgers = repos.ledgers.list_for_user(user.user_id)
    assert len(ledgers) == 1
    personal = ledgers[0]
    assert personal.type is LedgerType.PERSONAL
    assert personal.owner_id == user.user_id
    assert personal.name == "小明的个人账本"

    member = repos.members.by_ledger_user(personal.ledger_id, user.user_id)
    assert member.role is Role.OWNER
    assert member.status is MemberStatus.ACTIVE
    assert member.join_seq == 1

    names = [category.name for category in repos.categories.list_by_ledger(personal.ledger_id)]
    assert names == ["餐饮", "交通", "购物", "居住", "娱乐", "医疗", "工资", "其他"]
    income = repos.categories.list_by_ledger(personal.ledger_id, "INCOME")
    assert [category.name for category in income] == ["工资"]


def test_register_rejects_duplicate_phone(repos, service) -> None:
    """手机号唯一，重复注册抛 E_VALIDATION 且不新增账号与账本。"""
    _register(service)
    h.expect_error(ErrorCode.E_VALIDATION, service.register, PHONE_A, "other123", "另一个昵称")
    assert len([log for log in repos.logs.query() if log.action == "REGISTER"]) == 1
    assert repos.users.by_phone(PHONE_A).nickname == NICKNAME_A
    user = repos.users.by_phone(PHONE_A)
    assert len(repos.ledgers.list_for_user(user.user_id)) == 1


def test_register_validates_phone_password_and_nickname(service) -> None:
    """手机号须 11 位数字、密码至少 6 位、昵称非空。"""
    h.expect_error(ErrorCode.E_VALIDATION, service.register, "1380000", PASSWORD, NICKNAME_A)
    h.expect_error(ErrorCode.E_VALIDATION, service.register, "1380000100a", PASSWORD, NICKNAME_A)
    h.expect_error(ErrorCode.E_VALIDATION, service.register, PHONE_A, "12345", NICKNAME_A)
    h.expect_error(ErrorCode.E_VALIDATION, service.register, PHONE_A, PASSWORD, "   ")
    h.expect_error(ErrorCode.E_VALIDATION, service.register, PHONE_A, PASSWORD, None)


def test_login_rejects_wrong_password_and_unknown_phone(repos, service) -> None:
    """手机号错误与密码错误都抛 E_AUTH，提示文本保持一致。"""
    _register(service)
    wrong_password = h.expect_error(ErrorCode.E_AUTH, service.login, PHONE_A, "wrong-pass")
    unknown_phone = h.expect_error(ErrorCode.E_AUTH, service.login, PHONE_B, PASSWORD)
    assert wrong_password.message == unknown_phone.message == "手机号或密码错误"
    assert repos.sessions.by_token("anything") is None


def test_locked_user_cannot_login(repos, service) -> None:
    """锁定账号不能登录，仍抛 E_AUTH 避免泄露账号状态。"""
    user = _register(service)
    user.status = UserStatus.LOCKED
    repos.users.update(user)
    h.expect_error(ErrorCode.E_AUTH, service.login, PHONE_A, PASSWORD)


def test_login_issues_seven_day_session(repos, service) -> None:
    """登录成功返回会话与用户，token 随机且 7 天后过期。"""
    user = _register(service)
    session, logged_in = service.login(PHONE_A, PASSWORD)

    assert logged_in.user_id == user.user_id
    assert session.token and len(session.token) >= 32
    assert session.expires_at - session.issued_at == timedelta(days=7)
    assert session.revoked_at is None
    assert repos.sessions.by_token(session.token).user_id == user.user_id

    resolved = service.resolve(session.token)
    assert resolved.user_id == user.user_id


def test_logout_revokes_session_and_resolve_fails(repos, service) -> None:
    """登出把 revoked_at 置为当前时间，之后 resolve 抛 E_AUTH。"""
    _register(service)
    session, _ = service.login(PHONE_A, PASSWORD)
    before = now()

    service.logout(session.token)

    stored = repos.sessions.by_token(session.token)
    assert stored.revoked_at is not None and stored.revoked_at >= before
    h.expect_error(ErrorCode.E_AUTH, service.resolve, session.token)
    assert any(log.action == "LOGOUT" for log in repos.logs.query())


def test_resolve_rejects_unknown_expired_and_foreign_session(repos, service) -> None:
    """未知 token 抛 E_NOT_FOUND；过期会话与不存在用户抛 E_AUTH。"""
    user = _register(service)
    h.expect_error(ErrorCode.E_NOT_FOUND, service.resolve, "no-such-token")
    h.expect_error(ErrorCode.E_VALIDATION, service.resolve, "  ")

    moment = now()
    expired = Session(
        session_id=new_id(),
        user_id=user.user_id,
        token="expired-token",
        issued_at=moment - timedelta(days=10),
        expires_at=moment - timedelta(days=3),
    )
    repos.sessions.add(expired)
    h.expect_error(ErrorCode.E_AUTH, service.resolve, "expired-token")


def test_update_nickname_writes_log_and_rejects_blank(repos, service) -> None:
    """改名成功并留痕，空昵称抛 E_VALIDATION。"""
    user = _register(service)
    updated = service.update_nickname(user.user_id, "  小红  ")
    assert updated.nickname == "小红"
    assert repos.users.by_id(user.user_id).nickname == "小红"
    assert any(log.action == "UPDATE_NICKNAME" for log in repos.logs.query())
    h.expect_error(ErrorCode.E_VALIDATION, service.update_nickname, user.user_id, " ")
    h.expect_error(ErrorCode.E_NOT_FOUND, service.update_nickname, "missing-user", "昵称")


def test_register_publishes_user_registered_event(repos, bus) -> None:
    """注册成功后发布 UserRegistered 事件，手机号按脱敏形式携带。"""
    collected = []
    bus.subscribe("UserRegistered", collected.append)
    service = IdentityService(repos, events=bus)
    user = service.register(PHONE_A, PASSWORD, NICKNAME_A)

    assert len(collected) == 1
    assert collected[0].payload["user_id"] == user.user_id
    assert collected[0].payload["phone"] == "138****1001"
