"""身份服务：注册、登录、会话与昵称维护。

业务规则对应 REQ-001（默认个人账本）、REQ-004（用户与账本权限）、
REQ-021（登录会话）、REQ-024（权限与个人信息隔离）。
密码只保存 PBKDF2 派生值；会话 token 随机生成并在 7 天后过期。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta

from ledger.core.clock import now
from ledger.core.enums import UserStatus
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.events import DomainEvent, EventBus
from ledger.core.ids import new_id
from ledger.domain.identity import Session, User
from ledger.infra.repositories import RepositorySet

from ledger.services.account import (
    create_personal_ledger,
    mask_phone,
    normalize_phone,
)
from ledger.services.common import AccessGuard, write_log

PBKDF2_ITERATIONS = 100_000
PASSWORD_MIN_LENGTH = 6
SESSION_DAYS = 7
HASH_PREFIX = "pbkdf2"


def hash_password(password: str) -> tuple[str, str]:
    """生成 PBKDF2 派生值，返回 ``(pbkdf2$轮数$盐$散列, 盐)``。

    存储格式与架构约定一致，盐同时单独落库便于排查。
    """
    salt_hex = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), PBKDF2_ITERATIONS
    )
    stored = f"{HASH_PREFIX}${PBKDF2_ITERATIONS}${salt_hex}${digest.hex()}"
    return stored, salt_hex


def verify_password(user: User, password: str) -> bool:
    """校验密码，兼容领域对象早期写入的“裸 hex 散列 + 独立盐”格式。"""
    stored = user.password_hash or ""
    if stored.startswith(f"{HASH_PREFIX}$"):
        parts = stored.split("$")
        if len(parts) != 4:
            return False
        _, iteration_text, salt_hex, expected = parts
        try:
            iterations = int(iteration_text)
            salt = bytes.fromhex(salt_hex)
        except ValueError:
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(digest.hex(), expected)
    if not stored or not user.salt:
        return False
    try:
        salt = bytes.fromhex(user.salt)
    except ValueError:
        return False
    for iterations in (PBKDF2_ITERATIONS, 120_000):
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        if hmac.compare_digest(digest.hex(), stored):
            return True
    return False


def _validate_password(password: object) -> str:
    """密码至少 6 位（REQ-001）。"""
    if not isinstance(password, str) or len(password) < PASSWORD_MIN_LENGTH:
        raise BusinessError(
            ErrorCode.E_VALIDATION,
            f"密码长度不能少于 {PASSWORD_MIN_LENGTH} 位",
            "password",
        )
    return password


def _validate_nickname(nickname: object) -> str:
    """昵称非空，去掉首尾空白。"""
    if not isinstance(nickname, str) or not nickname.strip():
        raise BusinessError(ErrorCode.E_VALIDATION, "昵称不能为空", "nickname")
    return nickname.strip()


class IdentityService:
    """账号与会话用例编排（REQ-001、REQ-004、REQ-021、REQ-024）。

    构造时接受 RepositorySet、可选的 AccessGuard 与 EventBus；
    注册成功会同时建好默认个人账本、OWNER 成员与默认类别。
    """

    def __init__(
        self,
        repos: RepositorySet,
        guard: AccessGuard | None = None,
        events: EventBus | None = None,
    ) -> None:
        self.repos = repos
        self.guard = guard or AccessGuard(repos)
        self.events = events

    # ------------------------------------------------------------------ 注册

    def register(self, phone: str, password: str, nickname: str) -> User:
        """注册账号，手机号唯一，成功后自动创建默认个人账本（REQ-001、REQ-024）。"""
        text = normalize_phone(phone)
        _validate_password(password)
        display_name = _validate_nickname(nickname)
        stored, salt_hex = hash_password(password)
        with self.repos.ledgers.db.transaction():
            if self.repos.users.by_phone(text) is not None:
                raise BusinessError(ErrorCode.E_VALIDATION, "手机号已注册", "phone")
            user = User(
                user_id=new_id(),
                phone=text,
                nickname=display_name,
                password_hash=stored,
                salt=salt_hex,
                created_at=now(),
            )
            self.repos.users.add(user)
            create_personal_ledger(self.repos, user)
            write_log(
                self.repos,
                user.user_id,
                None,
                "REGISTER",
                "USER",
                user.user_id,
                after={"phone": mask_phone(text), "nickname": display_name},
            )
            self._publish(
                "UserRegistered",
                {"user_id": user.user_id, "phone": mask_phone(text)},
            )
            return user

    # ------------------------------------------------------------------ 登录与会话

    def login(self, phone: str, password: str) -> tuple[Session, User]:
        """手机号加密码登录，失败一律抛 E_AUTH，不区分是哪个错（REQ-021）。"""
        text = phone.strip() if isinstance(phone, str) else ""
        user = self.repos.users.by_phone(text) if text else None
        if user is None or user.status is not UserStatus.ACTIVE:
            raise BusinessError(ErrorCode.E_AUTH, "手机号或密码错误", "phone")
        if not isinstance(password, str) or not verify_password(user, password):
            raise BusinessError(ErrorCode.E_AUTH, "手机号或密码错误", "password")

        moment = now()
        session = Session(
            session_id=new_id(),
            user_id=user.user_id,
            token=secrets.token_urlsafe(32),
            issued_at=moment,
            expires_at=moment + timedelta(days=SESSION_DAYS),
        )
        with self.repos.ledgers.db.transaction():
            self.repos.sessions.add(session)
            write_log(
                self.repos,
                user.user_id,
                None,
                "LOGIN",
                "SESSION",
                session.session_id,
                after={"expires_at": session.expires_at.isoformat()},
            )
            return session, user

    def logout(self, token: str) -> None:
        """登出，把会话的 revoked_at 置为当前时间（REQ-021）。"""
        session = self._require_session(token)
        with self.repos.ledgers.db.transaction():
            self.repos.sessions.revoke(session.session_id)
            write_log(
                self.repos,
                session.user_id,
                None,
                "LOGOUT",
                "SESSION",
                session.session_id,
            )

    def resolve(self, token: str) -> User:
        """按 token 取当前用户，校验吊销与过期（REQ-021、REQ-024）。"""
        session = self._require_session(token)
        if session.revoked_at is not None:
            raise BusinessError(ErrorCode.E_AUTH, "登录状态已失效，请重新登录", "token")
        if not session.is_active(now()):
            raise BusinessError(ErrorCode.E_AUTH, "登录状态已过期，请重新登录", "token")
        user = self.repos.users.by_id(session.user_id)
        if user is None or user.status is not UserStatus.ACTIVE:
            raise BusinessError(ErrorCode.E_AUTH, "账号不可用", "token")
        return user

    def _require_session(self, token: str) -> Session:
        """按 token 取会话，空 token 或不存在都抛 E_NOT_FOUND。"""
        text = token.strip() if isinstance(token, str) else ""
        if not text:
            raise BusinessError(ErrorCode.E_VALIDATION, "会话凭证不能为空", "token")
        session = self.repos.sessions.by_token(text)
        if session is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "会话不存在", "token")
        return session

    # ------------------------------------------------------------------ 资料

    def update_nickname(self, actor_id: str, nickname: str) -> User:
        """修改本人昵称，空昵称拒绝（REQ-024）。"""
        display_name = _validate_nickname(nickname)
        user = self.guard.user(actor_id)
        before = {"nickname": user.nickname}
        with self.repos.ledgers.db.transaction():
            user.nickname = display_name
            self.repos.users.update(user)
            write_log(
                self.repos,
                actor_id,
                None,
                "UPDATE_NICKNAME",
                "USER",
                user.user_id,
                before=before,
                after={"nickname": display_name},
            )
            return user

    def _publish(self, event_type: str, payload: dict[str, object]) -> None:
        """发布领域事件，未装配事件总线时静默跳过。"""
        if self.events is None:
            return
        self.events.publish(DomainEvent(type=event_type, payload=payload))


__all__ = [
    "HASH_PREFIX",
    "IdentityService",
    "PBKDF2_ITERATIONS",
    "PASSWORD_MIN_LENGTH",
    "SESSION_DAYS",
    "hash_password",
    "verify_password",
]
