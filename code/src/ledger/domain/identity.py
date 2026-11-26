"""身份与账本领域对象。

对应 UML 图 1（领域模型总览）、图 4（身份与账本成员），
业务规则见 REQ-001、REQ-002、REQ-003、REQ-004、REQ-021、REQ-024。
所有字段采用 UML 属性的 snake_case 命名，金额一律使用整数分。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..core.clock import now
from ..core.enums import (
    InvitationStatus,
    LedgerStatus,
    LedgerType,
    MemberStatus,
    Role,
    TransferStatus,
    UserStatus,
)
from ..core.errors import BusinessError, ErrorCode

_PBKDF2_ITERATIONS = 120_000
_MIN_PASSWORD_LENGTH = 8


def _require_text(value: str, field_name: str, label: str) -> str:
    """校验必填文本，空值抛 E_VALIDATION。"""
    if not isinstance(value, str) or not value.strip():
        raise BusinessError(ErrorCode.E_VALIDATION, f"{label}不能为空", field_name)
    return value.strip()


@dataclass
class User:
    """用户账号（图 1 身份与账本 / 图 4；REQ-001、REQ-004、REQ-024）。

    手机号是登录标识且全局唯一；密码只保存派生值与盐，不保存明文。
    """

    user_id: str
    phone: str
    nickname: str
    password_hash: str = ""
    salt: str = ""
    status: UserStatus = UserStatus.ACTIVE
    created_at: datetime = field(default_factory=now)

    def __post_init__(self) -> None:
        _require_text(self.user_id, "user_id", "用户标识")
        _require_text(self.phone, "phone", "手机号")
        _require_text(self.nickname, "nickname", "昵称")
        if not isinstance(self.status, UserStatus):
            self.status = UserStatus(str(self.status))

    def set_password(self, password: str) -> None:
        """设置密码，生成随机盐并保存 PBKDF2 派生值。"""
        if not isinstance(password, str) or len(password) < _MIN_PASSWORD_LENGTH:
            raise BusinessError(
                ErrorCode.E_VALIDATION,
                f"密码长度不能少于 {_MIN_PASSWORD_LENGTH} 位",
                "password",
            )
        self.salt = secrets.token_hex(16)
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(self.salt), _PBKDF2_ITERATIONS
        )
        self.password_hash = digest.hex()

    def verify_password(self, password: str) -> bool:
        """校验密码，缺少盐或派生值时直接判为不匹配。"""
        if not self.salt or not self.password_hash:
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(self.salt), _PBKDF2_ITERATIONS
        )
        return hmac.compare_digest(digest.hex(), self.password_hash)

    def lock(self) -> None:
        """锁定账号，锁定后不能登录。"""
        self.status = UserStatus.LOCKED

    def activate(self) -> None:
        """恢复账号为正常状态。"""
        self.status = UserStatus.ACTIVE


@dataclass
class Session:
    """登录会话（图 4；REQ-021、REQ-024）。

    会话以 token 为检索键，权限变更时可以整体吊销。
    """

    session_id: str
    user_id: str
    token: str
    issued_at: datetime = field(default_factory=now)
    expires_at: datetime = field(default_factory=lambda: now() + timedelta(days=7))
    revoked_at: datetime | None = None
    client_info: str = ""

    def is_active(self, at: datetime | None = None) -> bool:
        """判断会话在指定时刻是否仍然有效。"""
        moment = at or now()
        return self.revoked_at is None and moment < self.expires_at

    def revoke(self, at: datetime | None = None) -> None:
        """吊销会话，重复吊销保持首次时间。"""
        if self.revoked_at is None:
            self.revoked_at = at or now()


@dataclass
class Ledger:
    """账本聚合根（图 1、图 4；REQ-001、REQ-003、REQ-004）。

    个人账只有本人，共享账至少一名成员；账主必须是有效成员。
    """

    ledger_id: str
    name: str
    type: LedgerType
    owner_id: str
    currency: str = "CNY"
    status: LedgerStatus = LedgerStatus.ACTIVE
    version: int = 1
    created_at: datetime = field(default_factory=now)

    def __post_init__(self) -> None:
        _require_text(self.ledger_id, "ledger_id", "账本标识")
        _require_text(self.name, "name", "账本名称")
        _require_text(self.owner_id, "owner_id", "账主标识")
        if not isinstance(self.type, LedgerType):
            self.type = LedgerType(str(self.type))
        if not isinstance(self.status, LedgerStatus):
            self.status = LedgerStatus(str(self.status))
        if not isinstance(self.currency, str) or not self.currency.strip():
            raise BusinessError(ErrorCode.E_VALIDATION, "币种不能为空", "currency")

    def is_personal(self) -> bool:
        """判断是否为个人账本。"""
        return self.type is LedgerType.PERSONAL

    def archive(self) -> None:
        """归档账本，归档后不再接受新记录。"""
        self.status = LedgerStatus.ARCHIVED
        self.version += 1


@dataclass
class LedgerMember:
    """账本成员关系（图 1、图 4；REQ-002、REQ-003、REQ-004、REQ-007）。

    join_seq 决定分摊尾分顺序，同一账本同一用户只能有一条成员记录。
    """

    member_id: str
    ledger_id: str
    user_id: str
    role: Role = Role.MEMBER
    status: MemberStatus = MemberStatus.ACTIVE
    display_name: str = ""
    join_seq: int = 0
    joined_at: datetime = field(default_factory=now)
    exited_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_text(self.member_id, "member_id", "成员标识")
        _require_text(self.ledger_id, "ledger_id", "账本标识")
        _require_text(self.user_id, "user_id", "用户标识")
        if not isinstance(self.role, Role):
            self.role = Role(str(self.role))
        if not isinstance(self.status, MemberStatus):
            self.status = MemberStatus(str(self.status))

    def is_active(self) -> bool:
        """判断成员是否处于正常在册状态。"""
        return self.status is MemberStatus.ACTIVE

    def exit(self, at: datetime | None = None) -> None:
        """退出账本，历史记录保留。"""
        if not self.is_active():
            raise BusinessError(ErrorCode.E_STATE, "只有正常成员可以退出账本", "status")
        self.status = MemberStatus.EXITED
        self.exited_at = at or now()

    def remove(self) -> None:
        """被管理员移出账本，历史记录保留。"""
        if not self.is_active():
            raise BusinessError(ErrorCode.E_STATE, "只有正常成员可以被移出", "status")
        self.status = MemberStatus.REMOVED
        self.exited_at = now()


@dataclass
class Invitation:
    """账本邀请（图 1、图 4；REQ-002）。

    token 全局唯一并带有有效期，接受后状态变为 ACCEPTED。
    """

    invitation_id: str
    ledger_id: str
    inviter_id: str
    token: str
    expires_at: datetime
    phone: str = ""
    channel: str = "PHONE"
    invitee_id: str | None = None
    status: InvitationStatus = InvitationStatus.PENDING
    created_at: datetime = field(default_factory=now)

    def __post_init__(self) -> None:
        if not isinstance(self.status, InvitationStatus):
            self.status = InvitationStatus(str(self.status))

    def is_expired(self, at: datetime | None = None) -> bool:
        """判断邀请是否已过期。"""
        return (at or now()) >= self.expires_at

    def accept(self, invitee_id: str, at: datetime | None = None) -> None:
        """接受邀请，过期或非待接受状态抛 E_STATE。"""
        if self.status is not InvitationStatus.PENDING:
            raise BusinessError(ErrorCode.E_STATE, "邀请已处理，不能重复接受", "status")
        if self.is_expired(at):
            self.status = InvitationStatus.EXPIRED
            raise BusinessError(ErrorCode.E_STATE, "邀请已过期", "expires_at")
        self.status = InvitationStatus.ACCEPTED
        self.invitee_id = invitee_id


@dataclass
class OwnershipTransfer:
    """账主转让（图 4；REQ-004）。

    转让双方各是一条用户记录，接受后原账主降为管理员。
    """

    transfer_id: str
    ledger_id: str
    from_user_id: str
    to_user_id: str
    status: TransferStatus = TransferStatus.PENDING
    requested_at: datetime = field(default_factory=now)
    accepted_at: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, TransferStatus):
            self.status = TransferStatus(str(self.status))
        if self.from_user_id == self.to_user_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "不能转让给自己", "to_user_id")

    def accept(self, at: datetime | None = None) -> None:
        """接受转让。"""
        if self.status is not TransferStatus.PENDING:
            raise BusinessError(ErrorCode.E_STATE, "转让已处理", "status")
        self.status = TransferStatus.ACCEPTED
        self.accepted_at = at or now()

    def cancel(self) -> None:
        """发起人取消转让。"""
        if self.status is not TransferStatus.PENDING:
            raise BusinessError(ErrorCode.E_STATE, "转让已处理", "status")
        self.status = TransferStatus.CANCELLED


@dataclass
class ExitCheckResult:
    """退出检查结果（图 5 值对象；REQ-003）。

    由 ExitCheckPort 返回，不持久化；blockers 列出阻塞退出的具体事项。
    """

    passed: bool
    blockers: list[str] = field(default_factory=list)
