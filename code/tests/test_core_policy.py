"""权限矩阵的单元测试。"""

from __future__ import annotations

from ledger.core.enums import Role
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.policy import PermissionAction, PermissionPolicy

_OWNER_ACTIONS = set(PermissionAction)
_ADMIN_ACTIONS = {
    PermissionAction.RECORD,
    PermissionAction.REVIEW,
    PermissionAction.SETTLE,
    PermissionAction.MANAGE_SHARED_BUDGET,
    PermissionAction.VIEW,
    PermissionAction.EXPORT,
    PermissionAction.VIEW_LOG,
}
_MEMBER_ACTIONS = {
    PermissionAction.RECORD,
    PermissionAction.VIEW,
    PermissionAction.EXPORT,
    PermissionAction.VIEW_LOG,
}
_EXITED_ACTIONS = {
    PermissionAction.VIEW,
    PermissionAction.EXPORT,
    PermissionAction.VIEW_LOG,
}


def test_role_matrix_all_actions() -> None:
    expected = {
        Role.OWNER: _OWNER_ACTIONS,
        Role.ADMIN: _ADMIN_ACTIONS,
        Role.MEMBER: _MEMBER_ACTIONS,
    }
    for role, actions in expected.items():
        for action in PermissionAction:
            actual = PermissionPolicy.can(role, action)
            assert actual == (action in actions), f"{role} {action} 判定不符"


def test_exited_member_only_views_old_records() -> None:
    for role in Role:
        for action in PermissionAction:
            actual = PermissionPolicy.can(role, action, exited=True)
            assert actual == (action in _EXITED_ACTIONS), f"退出成员 {action} 判定不符"


def test_personal_ledger_treated_as_owner() -> None:
    for role in (Role.ADMIN, Role.MEMBER):
        for action in PermissionAction:
            assert PermissionPolicy.can(role, action, personal=True)


def test_require_passes_for_allowed_action() -> None:
    for action in PermissionAction:
        PermissionPolicy.require(Role.OWNER, action)
    PermissionPolicy.require(Role.MEMBER, PermissionAction.RECORD)


def test_require_rejects_forbidden_action() -> None:
    try:
        PermissionPolicy.require(Role.MEMBER, PermissionAction.REVIEW)
    except BusinessError as exc:
        assert exc.code == ErrorCode.E_FORBIDDEN
        assert exc.field == "permission"
        assert "审核" in str(exc)
    else:
        raise AssertionError("普通成员审核应当被拒绝")


def test_unknown_role_or_action_is_denied() -> None:
    assert not PermissionPolicy.can("UNKNOWN", PermissionAction.VIEW)
    assert not PermissionPolicy.can(Role.MEMBER, "UNKNOWN")
