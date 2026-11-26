"""AuditService 服务测试：写入日志、条件过滤与越权可见范围。"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

import helpers as h
from ledger.core.enums import MemberStatus, Role
from ledger.core.errors import ErrorCode
from ledger.services.audit_service import AuditService


def _setup():
    repos = h.make_repos(h.make_db())
    owner = h.add_user(repos, nickname="甲")
    ledger = h.add_ledger(repos, owner, name="日志账")
    owner_member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    member_user = h.add_user(repos, nickname="乙")
    member = h.add_member(repos, ledger, member_user)
    return repos, owner, ledger, owner_member, member_user, member


def test_log_writes_and_query_filters_by_time_actor_target_result():
    repos, owner, ledger, _, member_user, member = _setup()
    service = AuditService(repos)
    today = date.today()
    service.log(
        owner.user_id, ledger.ledger_id, "TRANSACTION_APPROVE", "TRANSACTION", "tx-1",
        before={"status": "PENDING_REVIEW"}, after={"status": "EFFECTIVE"},
        reason="审核通过",
    )
    service.log(
        member_user.user_id, ledger.ledger_id, "REFUND_SUBMIT", "REFUND", "rf-1",
        result="FAILED", reason="余额不足",
    )

    all_logs = service.query(owner.user_id, ledger.ledger_id)
    assert len(all_logs) == 2
    filtered = service.query(
        owner.user_id, ledger.ledger_id,
        date_from=today, date_to=today,
        actor_filter=member_user.user_id, target_type="REFUND", result="FAILED",
    )
    assert len(filtered) == 1
    assert filtered[0].target_id == "rf-1"
    assert filtered[0].result == "FAILED"
    assert "余额不足" == filtered[0].reason

    h.expect_error(
        ErrorCode.E_VALIDATION,
        service.query,
        owner.user_id, ledger.ledger_id, today, today - timedelta(days=1),
    )


def test_normal_member_only_reads_own_logs():
    repos, owner, ledger, _, member_user, _ = _setup()
    service = AuditService(repos)
    service.log(owner.user_id, ledger.ledger_id, "BUDGET_CREATE", "BUDGET", "bg-1")
    service.log(member_user.user_id, ledger.ledger_id, "REFUND_SUBMIT", "REFUND", "rf-1")

    logs = service.query(member_user.user_id, ledger.ledger_id)
    assert len(logs) == 1
    assert logs[0].actor_id == member_user.user_id
    # 普通成员即使显式传他人标识也被收窄到本人
    narrowed = service.query(
        member_user.user_id, ledger.ledger_id, actor_filter=owner.user_id
    )
    assert [log.actor_id for log in narrowed] == [member_user.user_id]


def test_exited_member_reads_only_own_history_and_non_member_is_rejected():
    repos, owner, ledger, _, member_user, member = _setup()
    service = AuditService(repos)
    service.log(owner.user_id, ledger.ledger_id, "BUDGET_CREATE", "BUDGET", "bg-1")
    service.log(member_user.user_id, ledger.ledger_id, "REFUND_SUBMIT", "REFUND", "rf-1")
    member.status = MemberStatus.EXITED
    repos.members.update(member)

    logs = service.query(member_user.user_id, ledger.ledger_id)
    assert [log.target_id for log in logs] == ["rf-1"]

    stranger = h.add_user(repos, nickname="丙")
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        service.log,
        stranger.user_id, ledger.ledger_id, "X", "Y", "z",
    )


def test_log_persists_before_and_after_as_json_text():
    repos, owner, ledger, _, _, _ = _setup()
    AuditService(repos).log(
        owner.user_id, ledger.ledger_id, "BUDGET_UPDATE", "BUDGET", "bg-1",
        before={"amount_cents": 10000}, after={"amount_cents": 8000},
    )
    stored = repos.logs.query(ledger_id=ledger.ledger_id)[0]
    assert stored.before is not None and "10000" in stored.before
    assert stored.after is not None and "8000" in stored.after
    with pytest.raises(Exception):
        AuditService(repos).log(
            owner.user_id, ledger.ledger_id, "  ", "BUDGET", "bg-1"
        )
