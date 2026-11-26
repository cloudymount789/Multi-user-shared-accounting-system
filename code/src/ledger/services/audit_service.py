"""操作日志服务：写入关键操作日志并按权限范围查询。

对应架构文档第 6 节 AuditService 与 REQ-022。
账主与管理员可查全账本，普通成员及退出成员只查本人作为操作者的记录。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from ledger.core.enums import MemberStatus, Role
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.policy import PermissionAction
from ledger.domain.readmodel import OperationLog
from ledger.infra.repositories import RepositorySet
from ledger.services.common import AccessGuard, write_log

_SUPPORTED_RESULTS = ("SUCCESS", "FAILED")


def _as_date(value: date | None, field_name: str) -> date | None:
    """可选的日期参数校验。"""
    if value is None:
        return None
    if isinstance(value, datetime) or not isinstance(value, date):
        raise BusinessError(ErrorCode.E_VALIDATION, "日期必须是 date", field_name)
    return value


class AuditService:
    """操作日志应用服务（REQ-022）。"""

    def __init__(self, repos: RepositorySet, guard: AccessGuard | None = None) -> None:
        self.repos = repos
        self.guard = guard or AccessGuard(repos)

    def log(
        self,
        actor_id: str,
        ledger_id: str,
        action: str,
        target_type: str,
        target_id: str,
        result: str = "SUCCESS",
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        reason: str | None = None,
    ) -> None:
        """写一条操作日志，失败操作记为 FAILED 但同样留痕。"""
        self.guard.ledger(ledger_id)
        self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        if result not in _SUPPORTED_RESULTS:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "日志结果只能是 SUCCESS 或 FAILED", "result"
            )
        with self.repos.logs.db.transaction():
            write_log(
                self.repos,
                actor_id,
                ledger_id,
                action,
                target_type,
                target_id,
                result=result,
                before=before,
                after=after,
                reason=reason or "",
            )

    def query(
        self,
        actor_id: str,
        ledger_id: str,
        date_from: date | None = None,
        date_to: date | None = None,
        actor_filter: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        result: str | None = None,
    ) -> list[OperationLog]:
        """按时间、操作者、对象类型、业务记录与结果查询日志。

        ``actor_filter`` 对应契约中的第二个 actor_id；同名参数无法在 Python
        签名中重复，因此过滤器改名，语义不变。
        """
        self.guard.ledger(ledger_id)
        member = self.guard.require(actor_id, ledger_id, PermissionAction.VIEW_LOG)
        start = _as_date(date_from, "date_from")
        end = _as_date(date_to, "date_to")
        if start is not None and end is not None and start > end:
            raise BusinessError(ErrorCode.E_VALIDATION, "开始日期不能晚于结束日期", "date_from")
        if result is not None and result not in _SUPPORTED_RESULTS:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "日志结果只能是 SUCCESS 或 FAILED", "result"
            )

        privileged = (
            member.role in (Role.OWNER, Role.ADMIN)
            and member.status is MemberStatus.ACTIVE
        )
        effective_actor = None if privileged else member.user_id
        if privileged and actor_filter:
            effective_actor = actor_filter
        return self.repos.logs.query(
            ledger_id=ledger_id,
            date_from=start,
            date_to=end,
            actor_id=effective_actor,
            target_type=target_type or None,
            target_id=target_id or None,
            result=result or None,
        )
