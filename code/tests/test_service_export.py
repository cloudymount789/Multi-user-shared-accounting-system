"""ExportService 服务测试：CSV 字段、BOM、条数、退款行与越权。"""

from __future__ import annotations

import csv
from datetime import date, datetime

import helpers as h
from ledger.core.enums import MemberStatus, RefundStatus, Role, TransactionStatus
from ledger.core.errors import ErrorCode
from ledger.domain.readmodel import QueryCondition
from ledger.services.export_service import ExportService

HEADER = [
    "日期", "方向", "金额", "类别", "付款人", "参与人", "份额", "状态",
    "退款标识", "原支出编号",
]


def _read_rows(path):
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    return list(csv.reader(text.splitlines()))


def test_export_csv_has_bom_and_row_count(repos, tmp_path):
    owner = h.add_user(repos, nickname="甲")
    ledger = h.add_ledger(repos, owner, name="导出账")
    owner_member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    second_user = h.add_user(repos, nickname="乙")
    second = h.add_member(repos, ledger, second_user)
    food = h.add_category(repos, ledger, name="餐饮")
    h.add_transaction(
        repos, ledger, owner, owner_member, amount_cents=12000, category=food,
        occurred_at=datetime(2026, 10, 5, 12, 30),
        splits=[(owner_member.member_id, 6000), (second.member_id, 6000)],
        status=TransactionStatus.EFFECTIVE, note="午餐",
    )
    h.add_transaction(
        repos, ledger, second_user, second, amount_cents=3000, category=food,
        occurred_at=datetime(2026, 10, 6, 9, 0),
        splits=[(owner_member.member_id, 1500), (second.member_id, 1500)],
        status=TransactionStatus.EFFECTIVE, note="早餐",
    )
    h.add_transaction(
        repos, ledger, owner, owner_member, amount_cents=999, category=food,
        occurred_at=datetime(2026, 10, 7, 9, 0),
        splits=[(owner_member.member_id, 999)],
    )

    path = tmp_path / "明细" / "ledger.csv"
    result = ExportService(repos).export_csv(owner.user_id, ledger.ledger_id, None, path)
    assert result.rows == 3
    assert result.ledger_name == "导出账"
    assert result.path == str(path)

    rows = _read_rows(path)
    assert rows[0] == HEADER
    assert len(rows) == 4
    statuses = {line[7] for line in rows[1:]}
    assert statuses == {"已生效", "待审核"}
    assert rows[1][1] in ("支出", "收入")
    assert all(line[8] == "否" and line[9] == "" for line in rows[1:])

    logs = repos.logs.query(ledger_id=ledger.ledger_id)
    assert any(log.action == "DATA_EXPORT" and log.actor_id == owner.user_id for log in logs)


def test_export_includes_effective_refund_rows_linked_to_original(repos, tmp_path):
    owner = h.add_user(repos, nickname="甲")
    ledger = h.add_ledger(repos, owner, name="退款账", ledger_type="PERSONAL")
    member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    shopping = h.add_category(repos, ledger, name="购物")
    original = h.add_transaction(
        repos, ledger, owner, member, amount_cents=12000, category=shopping,
        occurred_at=datetime(2026, 10, 10, 10, 0),
        participant_ids=[member.member_id], status=TransactionStatus.EFFECTIVE,
    )
    h.add_refund(
        repos, original, owner, amount_cents=3000, received_at=date(2026, 11, 15),
        status=RefundStatus.EFFECTIVE,
    )
    h.add_refund(
        repos, original, owner, amount_cents=1000, received_at=date(2026, 11, 16),
        status=RefundStatus.PENDING_REVIEW,
    )

    path = tmp_path / "退款.csv"
    result = ExportService(repos).export_csv(owner.user_id, ledger.ledger_id, None, path)
    assert result.rows == 2
    rows = _read_rows(path)
    assert len(rows) == 3
    refund_line = rows[2]
    assert refund_line[0] == "2026-11-15"
    assert refund_line[1] == "退款"
    assert refund_line[2] == "30.00"
    assert refund_line[3] == "购物"
    assert refund_line[8] == "是"
    assert refund_line[9] == original.transaction_id


def test_export_respects_condition_and_exited_visibility(repos, tmp_path):
    owner = h.add_user(repos, nickname="甲")
    ledger = h.add_ledger(repos, owner, name="可见账")
    owner_member = h.add_member(repos, ledger, owner, role=Role.OWNER)
    exited_user = h.add_user(repos, nickname="乙")
    exited = h.add_member(repos, ledger, exited_user, status=MemberStatus.EXITED)
    third_user = h.add_user(repos, nickname="丙")
    third = h.add_member(repos, ledger, third_user)
    food = h.add_category(repos, ledger, name="餐饮")
    transport = h.add_category(repos, ledger, name="交通")

    old = h.add_transaction(
        repos, ledger, third_user, third, amount_cents=8000, category=food,
        occurred_at=datetime(2026, 10, 1, 10, 0),
        splits=[(third.member_id, 4000), (exited.member_id, 4000)],
        status=TransactionStatus.EFFECTIVE,
    )
    h.add_refund(
        repos, old, third_user, amount_cents=2000, received_at=date(2026, 10, 20),
        status=RefundStatus.EFFECTIVE,
        allocations=[(third.member_id, 1000), (exited.member_id, 1000)],
    )
    unrelated = h.add_transaction(
        repos, ledger, third_user, third, amount_cents=3000, category=transport,
        occurred_at=datetime(2026, 10, 2, 10, 0),
        splits=[(third.member_id, 3000)], status=TransactionStatus.EFFECTIVE,
    )

    path = tmp_path / "退出成员.csv"
    result = ExportService(repos).export_csv(exited_user.user_id, ledger.ledger_id, None, path)
    text = path.read_text(encoding="utf-8-sig")
    assert result.rows == 2
    assert old.transaction_id in text
    assert unrelated.transaction_id not in text

    filtered = tmp_path / "按类别.csv"
    condition = QueryCondition(category_ids=[transport.category_id])
    result = ExportService(repos).export_csv(
        owner.user_id, ledger.ledger_id, condition, filtered
    )
    assert result.rows == 1
    filtered_text = filtered.read_text(encoding="utf-8-sig")
    assert "30.00" in filtered_text
    assert "80.00" not in filtered_text

    stranger = h.add_user(repos, nickname="丁")
    h.expect_error(
        ErrorCode.E_FORBIDDEN,
        ExportService(repos).export_csv,
        stranger.user_id, ledger.ledger_id, None, tmp_path / "越权.csv",
    )
