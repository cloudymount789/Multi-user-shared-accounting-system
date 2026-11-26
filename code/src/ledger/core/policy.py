"""权限策略，按架构文档第 8 节的矩阵判定。"""

from __future__ import annotations

from enum import StrEnum

from .enums import Role
from .errors import BusinessError, ErrorCode


class PermissionAction(StrEnum):
    """账本内需要鉴权的动作。"""

    RECORD = "RECORD"
    REVIEW = "REVIEW"
    SETTLE = "SETTLE"
    MANAGE_MEMBER = "MANAGE_MEMBER"
    INVITE = "INVITE"
    TRANSFER_OWNER = "TRANSFER_OWNER"
    MANAGE_SHARED_BUDGET = "MANAGE_SHARED_BUDGET"
    VIEW = "VIEW"
    EXPORT = "EXPORT"
    VIEW_LOG = "VIEW_LOG"


_ACTION_LABELS: dict[str, str] = {
    "RECORD": "记账",
    "REVIEW": "审核",
    "SETTLE": "结算",
    "MANAGE_MEMBER": "管理成员",
    "INVITE": "邀请成员",
    "TRANSFER_OWNER": "转让所有权",
    "MANAGE_SHARED_BUDGET": "管理共享预算",
    "VIEW": "查看",
    "EXPORT": "导出",
    "VIEW_LOG": "查看日志",
}

_ALL_ACTIONS = frozenset(PermissionAction)

_MATRIX: dict[Role, frozenset[PermissionAction]] = {
    Role.OWNER: _ALL_ACTIONS,
    Role.ADMIN: frozenset(
        {
            PermissionAction.RECORD,
            PermissionAction.REVIEW,
            PermissionAction.SETTLE,
            PermissionAction.MANAGE_SHARED_BUDGET,
            PermissionAction.VIEW,
            PermissionAction.EXPORT,
            PermissionAction.VIEW_LOG,
        }
    ),
    Role.MEMBER: frozenset(
        {
            PermissionAction.RECORD,
            PermissionAction.VIEW,
            PermissionAction.EXPORT,
            PermissionAction.VIEW_LOG,
        }
    ),
}

# 退出成员只能处理本人参与的旧账、收付款与往来更正
_EXITED_ACTIONS = frozenset(
    {
        PermissionAction.VIEW,
        PermissionAction.EXPORT,
        PermissionAction.VIEW_LOG,
    }
)


class PermissionPolicy:
    """纯函数式权限判定，个人账视为 OWNER。"""

    @classmethod
    def can(
        cls,
        role: Role,
        action: PermissionAction,
        personal: bool = False,
        exited: bool = False,
    ) -> bool:
        """判断角色是否具备动作权限，个人账只有本人并视为 OWNER。"""
        try:
            role_value = Role(role)
            action_value = PermissionAction(action)
        except ValueError:
            return False

        if exited:
            return action_value in _EXITED_ACTIONS
        if personal:
            return action_value in _ALL_ACTIONS
        return action_value in _MATRIX.get(role_value, frozenset())

    @classmethod
    def require(
        cls,
        role: Role,
        action: PermissionAction,
        personal: bool = False,
        exited: bool = False,
    ) -> None:
        """校验权限，不足时抛 E_FORBIDDEN。"""
        if cls.can(role, action, personal=personal, exited=exited):
            return
        try:
            action_value = PermissionAction(action)
        except ValueError:
            action_value = None
        label = _ACTION_LABELS.get(
            action_value.value if action_value else str(action),
            str(action),
        )
        raise BusinessError(ErrorCode.E_FORBIDDEN, f"当前身份无权执行“{label}”操作", "permission")
