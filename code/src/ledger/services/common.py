"""应用服务共用的访问控制与工具函数。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ledger.core.enums import MemberStatus, Role
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.ids import new_id
from ledger.core.policy import PermissionAction, PermissionPolicy
from ledger.domain.identity import Ledger, LedgerMember, User
from ledger.domain.readmodel import OperationLog
from ledger.infra.repositories import RepositorySet


class AccessGuard:
    """统一处理“当前用户能否操作这个账本”的判定。

    界面隐藏不作为权限依据，所有服务入口都走这里（REQ-004、REQ-024）。
    """

    def __init__(self, repos: RepositorySet, policy: PermissionPolicy | None = None) -> None:
        self.repos = repos
        self.policy = policy or PermissionPolicy()

    def ledger(self, ledger_id: str) -> Ledger:
        ledger = self.repos.ledgers.by_id(ledger_id)
        if ledger is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "账本不存在", "ledger_id")
        return ledger

    def member(self, actor_id: str, ledger_id: str) -> LedgerMember:
        member = self.repos.members.by_ledger_user(ledger_id, actor_id)
        if member is None:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "你不是该账本的成员", "ledger_id")
        return member

    def member_by_id(self, ledger_id: str, member_id: str) -> LedgerMember:
        member = self.repos.members.by_id(member_id)
        if member is None or member.ledger_id != ledger_id:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "成员不存在", "member_id")
        return member

    def user(self, user_id: str) -> User:
        user = self.repos.users.by_id(user_id)
        if user is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "用户不存在", "user_id")
        return user

    def nickname(self, member_id: str) -> str:
        member = self.repos.members.by_id(member_id)
        if member is None:
            return "未知成员"
        if member.display_name:
            return member.display_name
        user = self.repos.users.by_id(member.user_id)
        return user.nickname if user else "未知成员"

    def require(self, actor_id: str, ledger_id: str, action: PermissionAction) -> LedgerMember:
        """校验当前用户对账本的动作权限，返回成员关系。"""
        ledger = self.ledger(ledger_id)
        member = self.member(actor_id, ledger_id)
        personal = ledger.type.value == "PERSONAL"
        exited = member.status in (MemberStatus.EXITED, MemberStatus.REMOVED)
        if exited and action not in (
            PermissionAction.VIEW,
            PermissionAction.EXPORT,
            PermissionAction.VIEW_LOG,
        ):
            raise BusinessError(ErrorCode.E_FORBIDDEN, "已退出成员不能执行该操作")
        self.policy.require(member.role, action, personal=personal, exited=exited)
        return member

    def require_role(self, actor_id: str, ledger_id: str, *roles: Role) -> LedgerMember:
        member = self.require(actor_id, ledger_id, PermissionAction.VIEW)
        if member.role not in roles:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "当前角色不能执行该操作")
        return member

    def active_member(self, actor_id: str, ledger_id: str) -> LedgerMember:
        member = self.member(actor_id, ledger_id)
        if member.status != MemberStatus.ACTIVE:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "成员身份已失效")
        return member

    def visible_member_ids(self, ledger_id: str) -> list[str]:
        return [m.member_id for m in self.repos.members.list_by_ledger(ledger_id)]


def check_version(expected_version: int | None, current_version: int) -> None:
    """乐观锁前置校验；expected 为 None 表示不校验。"""
    if expected_version is not None and expected_version != current_version:
        raise BusinessError(ErrorCode.E_CONFLICT, "记录已更新，请刷新后重试", "version")


def parse_day(text: str) -> datetime:
    """把 YYYY-MM-DD 解析为当天零点。"""
    if not isinstance(text, str):
        raise BusinessError(ErrorCode.E_VALIDATION, "日期必须是 YYYY-MM-DD 文本", "date")
    try:
        return datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise BusinessError(ErrorCode.E_VALIDATION, "日期格式应为 YYYY-MM-DD", "date") from exc


def write_log(
    repos: RepositorySet,
    actor_id: str,
    ledger_id: str | None,
    action: str,
    target_type: str,
    target_id: str,
    result: str = "SUCCESS",
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    reason: str = "",
) -> None:
    """写一条操作日志，失败的操作也要留痕但结果记为 FAILED（REQ-022）。"""
    repos.logs.add(
        OperationLog(
            log_id=new_id(),
            actor_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            result=result,
            ledger_id=ledger_id,
            before=json.dumps(before, ensure_ascii=False) if before is not None else None,
            after=json.dumps(after, ensure_ascii=False) if after is not None else None,
            reason=reason,
            trace_id=new_id(),
        )
    )


def ensure_idempotent(
    repos: RepositorySet,
    scope: str,
    request_key: str | None,
    result_ref: str,
    request_hash: str = "",
) -> str | None:
    """幂等键命中时返回已有结果引用，未命中返回 None（REQ-020）。

    传入了请求摘要时会与首次记录比对，同键不同内容抛 E_IDEMPOTENT，
    与 settlement_service 的判定保持一致。
    """
    if not request_key:
        return None
    record = repos.idempotency.get(scope, request_key)
    if record is None:
        return None
    if request_hash and record.request_hash != request_hash:
        raise BusinessError(
            ErrorCode.E_IDEMPOTENT, "相同请求键对应不同请求内容", "idempotency_key"
        )
    return record.result_ref or result_ref


def remember_idempotent(
    repos: RepositorySet,
    scope: str,
    request_key: str | None,
    result_ref: str,
    request_hash: str = "",
) -> None:
    """写入幂等记录，重复键由唯一约束兜底。"""
    if not request_key:
        return
    from ledger.domain.readmodel import IdempotencyRecord

    repos.idempotency.put(
        IdempotencyRecord(scope=scope, request_key=request_key, request_hash=request_hash, result_ref=result_ref)
    )


@dataclass(frozen=True)
class Page:
    """统一分页参数。"""

    limit: int = 50
    offset: int = 0

    def validate(self) -> None:
        if isinstance(self.limit, bool) or not isinstance(self.limit, int):
            raise BusinessError(ErrorCode.E_VALIDATION, "分页大小必须是整数", "limit")
        if self.limit <= 0 or self.limit > 500:
            raise BusinessError(ErrorCode.E_VALIDATION, "分页大小应在 1–500 之间", "limit")
        if isinstance(self.offset, bool) or not isinstance(self.offset, int):
            raise BusinessError(ErrorCode.E_VALIDATION, "偏移量必须是整数", "offset")
        if self.offset < 0:
            raise BusinessError(ErrorCode.E_VALIDATION, "偏移量不能为负", "offset")
