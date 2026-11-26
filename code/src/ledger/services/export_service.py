"""明细导出服务：按查询条件与可见范围生成带 BOM 的 CSV。

对应架构文档第 6 节 ExportService 与 REQ-023、REQ-024。
导出内容包含收支行与已生效退款行，退款行通过原支出编号关联原交易。
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from ledger.core.enums import Direction, MemberStatus, RefundStatus
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.ids import new_id
from ledger.core.policy import PermissionAction
from ledger.domain.identity import LedgerMember
from ledger.domain.readmodel import QueryCondition
from ledger.domain.refund import Refund
from ledger.domain.transaction import Transaction
from ledger.infra.repositories import RepositorySet
from ledger.services.common import AccessGuard, write_log
from ledger.services.query_service import QueryService
from ledger.services.views import ExportResult, TransactionRow

_HEADER = [
    "日期", "方向", "金额", "类别", "付款人", "参与人", "份额", "状态",
    "退款标识", "原支出编号",
]
_DIRECTION_TEXT = {Direction.EXPENSE: "支出", Direction.INCOME: "收入"}
_STATUS_TEXT = {
    "PENDING_REVIEW": "待审核",
    "EFFECTIVE": "已生效",
    "REJECTED": "已驳回",
    "WITHDRAWN": "已撤回",
    "VOIDED": "已作废",
}


def _money(cents: int) -> str:
    """整数分转两位小数文本，不使用浮点。"""
    sign = "-" if cents < 0 else ""
    value = abs(cents)
    return f"{sign}{value // 100}.{value % 100:02d}"


class ExportService:
    """CSV 导出应用服务（REQ-023）。"""

    def __init__(
        self,
        repos: RepositorySet,
        guard: AccessGuard | None = None,
        events: object | None = None,
    ) -> None:
        self.repos = repos
        self.guard = guard or AccessGuard(repos)
        self.events = events

    def export_csv(
        self,
        actor_id: str,
        ledger_id: str,
        condition: QueryCondition | None = None,
        path: str | Path = "",
    ) -> ExportResult:
        """导出可见明细，返回文件路径、数据行数与账本名。"""
        ledger = self.guard.ledger(ledger_id)
        member = self.guard.require(actor_id, ledger_id, PermissionAction.EXPORT)
        condition = QueryCondition() if condition is None else condition
        if not isinstance(condition, QueryCondition):
            raise BusinessError(ErrorCode.E_VALIDATION, "导出条件类型不正确", "condition")
        if path is None or not str(path).strip():
            raise BusinessError(ErrorCode.E_VALIDATION, "导出路径不能为空", "path")
        target = Path(path)

        rows = QueryService(self.repos, self.guard).query(actor_id, ledger_id, condition)
        data = [self._transaction_line(row) for row in rows]
        data.extend(self._refund_lines(member, ledger_id, condition))

        try:
            if target.parent and not target.parent.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(_HEADER)
                writer.writerows(data)
        except OSError as exc:
            raise BusinessError(ErrorCode.E_VALIDATION, "导出文件写入失败", "path") from exc

        export_id = new_id()
        with self.repos.logs.db.transaction():
            write_log(
                self.repos,
                actor_id,
                ledger_id,
                "DATA_EXPORT",
                "EXPORT",
                export_id,
                after={
                    "path": str(target),
                    "rows": len(data),
                    "condition": self._condition_snapshot(condition),
                },
            )
        return ExportResult(path=str(target), rows=len(data), ledger_name=ledger.name)

    # ------------------------------------------------------------------ 行组装
    def _transaction_line(self, row: TransactionRow) -> list[str]:
        """收支行；退款标识为“否”，原支出编号留空。"""
        transaction = row.transaction
        names = row.participant_names
        shares = [
            f"{name}:{_money(split.share_cents)}"
            for name, split in zip(names, transaction.splits)
        ]
        return [
            transaction.occurred_at.strftime("%Y-%m-%d %H:%M"),
            _DIRECTION_TEXT.get(transaction.direction, str(transaction.direction)),
            _money(transaction.amount_cents),
            row.category_name,
            row.payer_name,
            "、".join(names),
            "; ".join(shares),
            _STATUS_TEXT.get(str(transaction.status), str(transaction.status)),
            "否",
            "",
        ]

    def _refund_lines(
        self, member: LedgerMember, ledger_id: str, condition: QueryCondition
    ) -> list[list[str]]:
        """已生效退款行，按收到日期、金额与成员条件筛选。"""
        lines: list[list[str]] = []
        cache: dict[str, Transaction | None] = {}
        refunds: list[Refund] = []
        for transaction in self.repos.transactions.list(ledger_id):
            for refund in self.repos.refunds.list_by_original(
                transaction.transaction_id, RefundStatus.EFFECTIVE
            ):
                refund.allocations = self.repos.refunds.allocations(refund.refund_id)
                refunds.append(refund)
        refunds.sort(key=lambda item: (item.received_at, item.refund_id), reverse=True)

        for refund in refunds:
            if not self._refund_visible(member, refund):
                continue
            if refund.original_transaction_id not in cache:
                cache[refund.original_transaction_id] = self.repos.transactions.by_id(
                    refund.original_transaction_id
                )
            original = cache[refund.original_transaction_id]
            if original is None or not self._refund_matches(condition, refund, original):
                continue
            category = (
                self.repos.categories.by_id(original.category_id)
                if original.category_id
                else None
            )
            names = [
                self.guard.nickname(allocation.member_id)
                for allocation in refund.allocations
            ]
            shares = [
                f"{self.guard.nickname(allocation.member_id)}:"
                f"{_money(allocation.amount_cents)}"
                for allocation in refund.allocations
            ]
            lines.append(
                [
                    refund.received_at.isoformat(),
                    "退款",
                    _money(refund.amount_cents),
                    category.name if category else "未分类",
                    self.guard.nickname(refund.payer_member_id or ""),
                    "、".join(names),
                    "; ".join(shares),
                    _STATUS_TEXT.get(str(refund.status), str(refund.status)),
                    "是",
                    refund.original_transaction_id,
                ]
            )
        return lines

    # ------------------------------------------------------------------ 条件匹配
    def _refund_visible(self, member: LedgerMember, refund: Refund) -> bool:
        """退出成员只导出本人收款或本人参与分配的退款。"""
        if member.status not in (MemberStatus.EXITED, MemberStatus.REMOVED):
            return True
        if refund.payer_member_id == member.member_id:
            return True
        return any(
            allocation.member_id == member.member_id for allocation in refund.allocations
        )

    def _refund_matches(
        self, condition: QueryCondition, refund: Refund, original: Transaction
    ) -> bool:
        """退款行按原支出方向类别与自身到账日期金额匹配查询条件。"""
        if condition.direction is not None and original.direction is not condition.direction:
            return False
        if condition.category_ids and original.category_id not in condition.category_ids:
            return False
        if condition.member_ids:
            member_ids = set(condition.member_ids)
            related = refund.payer_member_id in member_ids or any(
                allocation.member_id in member_ids for allocation in refund.allocations
            )
            if not related:
                return False
        if condition.date_from and refund.received_at < condition.date_from:
            return False
        if condition.date_to and refund.received_at > condition.date_to:
            return False
        if (
            condition.amount_min_cents is not None
            and refund.amount_cents < condition.amount_min_cents
        ):
            return False
        if (
            condition.amount_max_cents is not None
            and refund.amount_cents > condition.amount_max_cents
        ):
            return False
        if condition.keyword and condition.keyword not in (original.note or ""):
            return False
        return True

    def _condition_snapshot(self, condition: QueryCondition) -> dict[str, Any]:
        """日志用的查询条件快照。"""
        return {
            "category_ids": list(condition.category_ids),
            "member_ids": list(condition.member_ids),
            "date_from": condition.date_from.isoformat() if condition.date_from else None,
            "date_to": condition.date_to.isoformat() if condition.date_to else None,
            "amount_min_cents": condition.amount_min_cents,
            "amount_max_cents": condition.amount_max_cents,
            "direction": str(condition.direction) if condition.direction else None,
            "keyword": condition.keyword,
        }
