"""审核与更正服务：待审核列表、通过驳回、更正与作废申请。

业务规则见 REQ-008、REQ-009、REQ-010、REQ-011、REQ-022，
接口契约见架构文档第 6 节 ReviewService。
"""

from __future__ import annotations

import json
from datetime import date, datetime, time

from ledger.core.allocate import allocate_by_ratio, split_evenly, validate_shares
from ledger.core.enums import (
    CorrectionType,
    RefundStatus,
    RequestStatus,
    ReviewAction,
    TargetType,
    TransactionStatus,
)
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.events import DomainEvent, EventBus
from ledger.core.ids import new_id
from ledger.core.policy import PermissionAction
from ledger.domain.identity import Ledger, LedgerMember
from ledger.domain.refund import CorrectionRequest, Refund
from ledger.domain.transaction import ReviewRecord, Transaction, TransactionVersion
from ledger.infra.repositories import RepositorySet
from ledger.services.common import AccessGuard, check_version, write_log
from ledger.services.entry_service import (
    ensure_amount,
    ensure_direction,
    ensure_reason,
    is_related_to_member,
    refundable_balances,
    replace_refund_allocations,
    replace_splits,
    transaction_is_locked,
    transaction_snapshot,
    user_display_name,
    validate_category,
)
from ledger.services.views import ReviewRow

_TRANSACTION_AFTER_FIELDS = frozenset(
    {
        "type",
        "amount_cents",
        "note",
        "occurred_at",
        "category_id",
        "direction",
        "payer_id",
        "payer_member_id",
        "shares",
        "splits",
        "participant_member_ids",
    }
)
_REFUND_AFTER_FIELDS = frozenset({"type", "amount_cents", "received_at", "allocations"})


def _as_datetime(value: object, field_name: str) -> datetime:
    """把入参或 JSON 文本还原为 datetime。"""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError as exc:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "发生时间格式不正确", field_name
            ) from exc
    raise BusinessError(ErrorCode.E_VALIDATION, "发生时间必须是 datetime", field_name)


def _as_date(value: object, field_name: str) -> date:
    """把入参或 JSON 文本还原为业务日期。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "到账日期格式不正确", field_name
            ) from exc
    raise BusinessError(ErrorCode.E_VALIDATION, "到账日期必须是 date", field_name)


def _effective_refunded(repos: RepositorySet, transaction_id: str) -> dict[str, int]:
    """统计原支出下逐人累计生效退款额。"""
    totals: dict[str, int] = {}
    for allocation in repos.refunds.effective_allocations(transaction_id):
        totals[allocation.member_id] = (
            totals.get(allocation.member_id, 0) + allocation.amount_cents
        )
    return totals


def _lock_error(message: str, field: str = "status") -> BusinessError:
    """构造结算锁定相关的状态错误。"""
    return BusinessError(ErrorCode.E_STATE, message, field)


class ReviewService:
    """审核、更正与作废编排（REQ-008、REQ-010、REQ-011）。"""

    def __init__(
        self,
        repos: RepositorySet,
        guard: AccessGuard | None = None,
        events: EventBus | None = None,
    ) -> None:
        self.repos = repos
        self.guard = guard or AccessGuard(repos)
        self.events = events
        self._db = repos.transactions.db

    # ------------------------------------------------------------------ 内部工具
    def _publish(self, event_type: str, **payload: object) -> None:
        """发布领域事件，未装配事件总线时跳过。"""
        if self.events is not None:
            self.events.publish(DomainEvent(type=event_type, payload=dict(payload)))

    def _load_transaction(self, transaction_id: str) -> Transaction:
        """按标识加载收支，包含分摊。"""
        transaction = self.repos.transactions.by_id(transaction_id, with_splits=True)
        if transaction is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "收支记录不存在", "transaction_id")
        return transaction

    def _load_refund(self, refund_id: str) -> Refund:
        """按标识加载退款，包含分配。"""
        refund = self.repos.refunds.by_id(refund_id, with_allocations=True)
        if refund is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "退款记录不存在", "refund_id")
        return refund

    def _ledger(self, ledger_id: str) -> Ledger:
        """读取账本，用于判断个人账或共享账。"""
        return self.guard.ledger(ledger_id)

    def _require_visible(
        self, actor_id: str, ledger_id: str, transaction: Transaction
    ) -> LedgerMember:
        """校验查看权限，退出成员只能看与本人相关的记录。"""
        member = self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        if member.status.value in ("EXITED", "REMOVED"):
            if transaction.recorder_id != actor_id and not is_related_to_member(
                transaction, member.member_id
            ):
                raise BusinessError(
                    ErrorCode.E_FORBIDDEN, "只能查看与本人相关的记录", "transaction_id"
                )
        return member

    def _add_review(
        self,
        target_type: TargetType,
        target_id: str,
        reviewer_id: str,
        action: ReviewAction,
        from_status: str,
        to_status: str,
        reason: str = "",
        version_no: int = 1,
    ) -> None:
        """补一条审核或更正留痕。"""
        self.repos.reviews.add(
            ReviewRecord(
                review_id=new_id(),
                target_type=target_type,
                target_id=target_id,
                reviewer_id=reviewer_id,
                action=action,
                from_status=from_status,
                to_status=to_status,
                reason=reason,
                version_no=version_no,
            )
        )

    def _transaction_row(self, transaction: Transaction) -> ReviewRow:
        """把待审核收支转换为审核列表行。"""
        title = ""
        if transaction.category_id:
            category = self.repos.categories.by_id(transaction.category_id)
            title = category.name if category else ""
        title = title or transaction.note or "收支记录"
        return ReviewRow(
            target_type=str(TargetType.TRANSACTION),
            target_id=transaction.transaction_id,
            title=title,
            amount_cents=transaction.amount_cents,
            submitter_name=user_display_name(self.repos, transaction.recorder_id),
            occurred_at=transaction.occurred_at,
            status=str(transaction.status),
            version=transaction.version,
        )

    def _refund_row(self, refund: Refund, transaction: Transaction) -> ReviewRow:
        """把待审核退款转换为审核列表行。"""
        title = f"退款 · {transaction.note or '原支出'}"
        return ReviewRow(
            target_type=str(TargetType.REFUND),
            target_id=refund.refund_id,
            title=title,
            amount_cents=refund.amount_cents,
            submitter_name=user_display_name(self.repos, refund.recorder_id),
            occurred_at=datetime.combine(refund.received_at, time.min),
            status=str(refund.status),
            version=refund.version,
        )

    def _correction_row(self, request: CorrectionRequest) -> ReviewRow:
        """把待处理的更正或作废申请转换为审核列表行（REQ-010）。"""
        amount = 0
        for raw in (request.after_draft, request.before_snapshot):
            try:
                payload = json.loads(raw or "{}")
            except (TypeError, ValueError):
                continue
            value = payload.get("amount_cents") if isinstance(payload, dict) else None
            if isinstance(value, int) and value > 0:
                amount = value
                break
        title = "作废申请" if request.type is CorrectionType.VOID else "更正申请"
        return ReviewRow(
            target_type="CORRECTION",
            target_id=request.request_id,
            title=title,
            amount_cents=amount,
            submitter_name=user_display_name(self.repos, request.applicant_id),
            occurred_at=request.created_at,
            status=str(request.status),
            version=self._target_version(request.target_type, request.target_id),
            reason=request.reason,
        )

    # ------------------------------------------------------------------ 待审核与历史
    def pending(self, actor_id: str, ledger_id: str) -> list[ReviewRow]:
        """返回待审核的收支、退款、更正与作废申请，按发生时间倒序（REQ-008、REQ-010）。"""
        self.guard.require(actor_id, ledger_id, PermissionAction.REVIEW)
        rows: list[ReviewRow] = [
            self._transaction_row(transaction)
            for transaction in self.repos.transactions.list(
                ledger_id, status=TransactionStatus.PENDING_REVIEW
            )
        ]
        for transaction in self.repos.transactions.list(ledger_id):
            for refund in self.repos.refunds.list_by_original(
                transaction.transaction_id, RefundStatus.PENDING_REVIEW
            ):
                rows.append(self._refund_row(refund, transaction))
        rows.extend(
            self._correction_row(request)
            for request in self.repos.corrections.list_pending(ledger_id)
        )
        rows.sort(key=lambda row: (row.occurred_at, row.target_id), reverse=True)
        return rows

    def history(
        self, actor_id: str, target_type: TargetType | str, target_id: str
    ) -> list[ReviewRecord]:
        """返回某个收支或退款的审核历史。"""
        target = TargetType(str(target_type))
        if target is TargetType.TRANSACTION:
            transaction = self._load_transaction(target_id)
            self._require_visible(actor_id, transaction.ledger_id, transaction)
        else:
            refund = self._load_refund(target_id)
            transaction = self._load_transaction(refund.original_transaction_id)
            self._require_visible(actor_id, refund.ledger_id, transaction)
        return self.repos.reviews.list_by_target(target, target_id)

    # ------------------------------------------------------------------ 审核通过驳回
    def _ensure_refund_quota(self, refund: Refund, transaction: Transaction) -> None:
        """审核前按最新份额与生效退款重新校验可退额度（REQ-011）。"""
        if transaction.status is not TransactionStatus.EFFECTIVE:
            raise BusinessError(
                ErrorCode.E_STATE, "原支出未生效，不能批准退款", "original_transaction_id"
            )
        balances = {
            balance.member_id: balance.refundable_cents
            for balance in refundable_balances(self.repos, transaction)
        }
        allocations = refund.allocations or self.repos.refunds.allocations(refund.refund_id)
        total = sum(allocation.amount_cents for allocation in allocations)
        if total != refund.amount_cents:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "退款分配合计与退款额不一致", "allocations"
            )
        if total > sum(balances.values()):
            raise BusinessError(
                ErrorCode.E_LIMIT,
                f"退款金额 {total} 分超过剩余可退总额 {sum(balances.values())} 分",
                "amount_cents",
            )
        for allocation in allocations:
            available = balances.get(allocation.member_id, 0)
            if allocation.amount_cents > available:
                raise BusinessError(
                    ErrorCode.E_LIMIT,
                    f"成员 {allocation.member_id} 的退款分配超过剩余可退额 {available} 分",
                    "allocations",
                )

    def approve(
        self,
        actor_id: str,
        target_type: TargetType | str,
        target_id: str,
        expected_version: int,
    ) -> None:
        """审核通过收支或退款，写审核记录并发领域事件（REQ-008）。"""
        target = TargetType(str(target_type))
        with self._db.transaction():
            if target is TargetType.TRANSACTION:
                transaction = self._load_transaction(target_id)
                self.guard.require(
                    actor_id, transaction.ledger_id, PermissionAction.REVIEW
                )
                check_version(expected_version, transaction.version)
                from_status = str(transaction.status)
                transaction.approve(actor_id)
                self.repos.transactions.update(transaction, expected_version)
                self._add_review(
                    target,
                    target_id,
                    actor_id,
                    ReviewAction.APPROVE,
                    from_status,
                    str(transaction.status),
                    version_no=transaction.current_version_no,
                )
                write_log(
                    self.repos,
                    actor_id,
                    transaction.ledger_id,
                    "APPROVE",
                    "TRANSACTION",
                    target_id,
                )
                self._publish(
                    "TransactionApproved",
                    transaction_id=target_id,
                    ledger_id=transaction.ledger_id,
                    actor_id=actor_id,
                )
                return

            refund = self._load_refund(target_id)
            self.guard.require(actor_id, refund.ledger_id, PermissionAction.REVIEW)
            transaction = self._load_transaction(refund.original_transaction_id)
            check_version(expected_version, refund.version)
            self._ensure_refund_quota(refund, transaction)
            from_status = str(refund.status)
            refund.approve(actor_id)
            self.repos.refunds.update(refund, expected_version)
            self._add_review(
                target,
                target_id,
                actor_id,
                ReviewAction.APPROVE,
                from_status,
                str(refund.status),
            )
            write_log(
                self.repos,
                actor_id,
                refund.ledger_id,
                "APPROVE",
                "REFUND",
                target_id,
            )
            self._publish(
                "RefundEffective",
                refund_id=target_id,
                transaction_id=refund.original_transaction_id,
                ledger_id=refund.ledger_id,
                amount_cents=refund.amount_cents,
                actor_id=actor_id,
            )

    def reject(
        self,
        actor_id: str,
        target_type: TargetType | str,
        target_id: str,
        reason: str,
        expected_version: int,
    ) -> None:
        """驳回收支或退款，原因必填（REQ-008）。"""
        target = TargetType(str(target_type))
        reason_text = ensure_reason(reason)
        with self._db.transaction():
            if target is TargetType.TRANSACTION:
                transaction = self._load_transaction(target_id)
                self.guard.require(
                    actor_id, transaction.ledger_id, PermissionAction.REVIEW
                )
                check_version(expected_version, transaction.version)
                from_status = str(transaction.status)
                transaction.reject(actor_id, reason_text)
                self.repos.transactions.update(transaction, expected_version)
                self._add_review(
                    target,
                    target_id,
                    actor_id,
                    ReviewAction.REJECT,
                    from_status,
                    str(transaction.status),
                    reason=reason_text,
                    version_no=transaction.current_version_no,
                )
                write_log(
                    self.repos,
                    actor_id,
                    transaction.ledger_id,
                    "REJECT",
                    "TRANSACTION",
                    target_id,
                    reason=reason_text,
                )
                return

            refund = self._load_refund(target_id)
            self.guard.require(actor_id, refund.ledger_id, PermissionAction.REVIEW)
            check_version(expected_version, refund.version)
            from_status = str(refund.status)
            refund.reject(actor_id, reason_text)
            self.repos.refunds.update(refund, expected_version)
            self._add_review(
                target,
                target_id,
                actor_id,
                ReviewAction.REJECT,
                from_status,
                str(refund.status),
                reason=reason_text,
            )
            write_log(
                self.repos,
                actor_id,
                refund.ledger_id,
                "REJECT",
                "REFUND",
                target_id,
                reason=reason_text,
            )

    # ------------------------------------------------------------------ 更正草稿
    def _correction_shares(
        self, ledger_id: str, amount_cents: int, raw: object
    ) -> list[tuple[str, int]]:
        """解析并校验更正后的分摊，允许保留已退出成员。"""
        if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
            raise BusinessError(ErrorCode.E_VALIDATION, "分摊明细必须是列表", "shares")
        pairs: list[tuple[str, int]] = []
        for item in raw:
            if isinstance(item, dict):
                member_id = item.get("member_id")
                share_cents = item.get("share_cents", item.get("amount_cents"))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                member_id, share_cents = item
            else:
                raise BusinessError(
                    ErrorCode.E_VALIDATION, "分摊明细格式不正确", "shares"
                )
            member = self.repos.members.by_id(str(member_id))
            if member is None or member.ledger_id != ledger_id:
                raise BusinessError(ErrorCode.E_NOT_FOUND, "成员不存在", "shares")
            if isinstance(share_cents, bool) or not isinstance(share_cents, int):
                raise BusinessError(
                    ErrorCode.E_VALIDATION, "份额必须是整数分", "shares"
                )
            pairs.append((member.member_id, share_cents))
        validate_shares(amount_cents, pairs)
        order = {
            member.member_id: member.join_seq
            for member in self.repos.members.list_by_ledger(ledger_id)
        }
        pairs.sort(key=lambda row: (order.get(row[0], 0), row[0]))
        return pairs

    def _prepare_transaction_after(
        self, transaction: Transaction, after: dict[str, object], correction_type: CorrectionType
    ) -> tuple[dict[str, object], list[tuple[str, int]] | None]:
        """校验更正内容，返回可直接应用的字段与新分摊。"""
        if not isinstance(after, dict):
            raise BusinessError(ErrorCode.E_VALIDATION, "更正内容必须是字典", "after")
        if correction_type is CorrectionType.VOID:
            return {}, None

        unknown = set(after) - _TRANSACTION_AFTER_FIELDS
        if unknown:
            raise BusinessError(
                ErrorCode.E_VALIDATION,
                f"不支持更正的字段：{'、'.join(sorted(unknown))}",
                "after",
            )
        for field_name in ("payer_id", "payer_member_id"):
            if field_name in after and after[field_name] != getattr(transaction, field_name):
                raise BusinessError(
                    ErrorCode.E_VALIDATION, "已生效记录不能更换付款人", field_name
                )
        if "direction" in after:
            if ensure_direction(after["direction"]) is not transaction.direction:
                raise BusinessError(
                    ErrorCode.E_VALIDATION, "已生效记录不能修改收支方向", "direction"
                )

        amount_cents = after.get("amount_cents", transaction.amount_cents)
        ensure_amount(amount_cents)
        direction = ensure_direction(transaction.direction)
        if "category_id" in after:
            validate_category(
                self.repos, transaction.ledger_id, after["category_id"], direction  # type: ignore[arg-type]
            )
        occurred_at = _as_datetime(
            after.get("occurred_at", transaction.occurred_at), "occurred_at"
        )
        note = after.get("note", transaction.note)
        if not isinstance(note, str):
            raise BusinessError(ErrorCode.E_VALIDATION, "备注必须是文本", "note")

        refunded = _effective_refunded(self.repos, transaction.transaction_id)
        total_refunded = sum(refunded.values())
        if amount_cents < total_refunded:
            raise BusinessError(
                ErrorCode.E_LIMIT,
                f"新总额 {amount_cents} 分低于累计已退 {total_refunded} 分",
                "amount_cents",
            )

        shares_raw = after.get("shares") or after.get("splits")
        participant_ids = after.get("participant_member_ids")
        if shares_raw is not None:
            pairs = self._correction_shares(
                transaction.ledger_id, amount_cents, shares_raw
            )
        elif participant_ids:
            ordered = []
            seen: set[str] = set()
            for member_id in participant_ids:
                member = self.repos.members.by_id(str(member_id))
                if member is None or member.ledger_id != transaction.ledger_id:
                    raise BusinessError(ErrorCode.E_NOT_FOUND, "成员不存在", "participant_member_ids")
                if member.member_id not in seen:
                    seen.add(member.member_id)
                    ordered.append(member)
            ordered.sort(key=lambda item: (item.join_seq, item.member_id))
            pairs = split_evenly(amount_cents, [member.member_id for member in ordered])
        elif amount_cents != transaction.amount_cents:
            if refunded:
                raise BusinessError(
                    ErrorCode.E_VALIDATION,
                    "已有生效退款，调整总额时需提供新的分摊",
                    "shares",
                )
            pairs = split_evenly(
                amount_cents, [split.member_id for split in transaction.splits]
            )
        else:
            pairs = [(split.member_id, split.share_cents) for split in transaction.splits]

        validate_shares(amount_cents, pairs)
        new_ids = {member_id for member_id, _ in pairs}
        deleted = set(refunded) - new_ids
        if deleted:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "已退款成员不能从分摊中删除", "shares"
            )
        for member_id, share_cents in pairs:
            if share_cents < refunded.get(member_id, 0):
                raise BusinessError(
                    ErrorCode.E_LIMIT,
                    f"成员 {member_id} 的新份额低于本人已退 {refunded[member_id]} 分",
                    "shares",
                )

        payload: dict[str, object] = {}
        if amount_cents != transaction.amount_cents:
            payload["amount_cents"] = amount_cents
        if note != transaction.note:
            payload["note"] = note
        if occurred_at != transaction.occurred_at:
            payload["occurred_at"] = occurred_at
        if "category_id" in after and after["category_id"] != transaction.category_id:
            payload["category_id"] = after["category_id"]
        return payload, pairs

    def _prepare_refund_after(
        self, refund: Refund, transaction: Transaction, after: dict[str, object]
    ) -> tuple[dict[str, object], list[tuple[str, int, int]]]:
        """校验退款更正，按排除本笔后的剩余额重新分配（REQ-011）。"""
        if not isinstance(after, dict):
            raise BusinessError(ErrorCode.E_VALIDATION, "更正内容必须是字典", "after")
        unknown = set(after) - _REFUND_AFTER_FIELDS
        if unknown:
            raise BusinessError(
                ErrorCode.E_VALIDATION,
                f"不支持更正的字段：{'、'.join(sorted(unknown))}",
                "after",
            )
        amount_cents = after.get("amount_cents", refund.amount_cents)
        ensure_amount(amount_cents)
        received_at = _as_date(
            after.get("received_at", refund.received_at), "received_at"
        )

        other: dict[str, int] = {}
        for allocation in self.repos.refunds.effective_allocations(
            transaction.transaction_id
        ):
            if allocation.refund_id == refund.refund_id:
                continue
            other[allocation.member_id] = (
                other.get(allocation.member_id, 0) + allocation.amount_cents
            )
        remaining = [
            (split.member_id, max(split.share_cents - other.get(split.member_id, 0), 0))
            for split in transaction.splits
        ]
        total_remaining = sum(value for _, value in remaining)
        if amount_cents > total_remaining:
            raise BusinessError(
                ErrorCode.E_LIMIT,
                f"退款金额 {amount_cents} 分超过剩余可退总额 {total_remaining} 分",
                "amount_cents",
            )
        weights = [(member_id, value) for member_id, value in remaining if value > 0]
        allocated = allocate_by_ratio(amount_cents, weights)
        lookup = dict(remaining)
        rows = [
            (member_id, share_cents, lookup.get(member_id, 0))
            for member_id, share_cents in allocated
        ]
        payload: dict[str, object] = {"amount_cents": amount_cents, "received_at": received_at}
        return payload, rows

    # ------------------------------------------------------------------ 应用更正
    def _apply_transaction_request(
        self,
        actor_id: str,
        request: CorrectionRequest,
        expected_version: int | None = None,
    ) -> None:
        """把已批准的收支更正或作废写回聚合。"""
        transaction = self._load_transaction(request.target_id)
        if transaction.status is not TransactionStatus.EFFECTIVE:
            raise BusinessError(
                ErrorCode.E_STATE, "只有已生效记录可以更正或作废", "status"
            )
        current_version = transaction.version
        if expected_version is not None:
            check_version(expected_version, current_version)
        before = transaction_snapshot(transaction)

        if request.type is CorrectionType.VOID:
            if self.repos.refunds.list_by_original(
                transaction.transaction_id, RefundStatus.EFFECTIVE
            ):
                raise BusinessError(
                    ErrorCode.E_STATE, "存在生效退款，不能作废原支出", "status"
                )
            if transaction_is_locked(self.repos, transaction):
                raise _lock_error("已锁定记录不能作废，请走关联调整")
            transaction.void(request.reason)
            self.repos.transactions.update(transaction, current_version)
            self._add_review(
                TargetType.TRANSACTION,
                transaction.transaction_id,
                actor_id,
                ReviewAction.VOID,
                str(TransactionStatus.EFFECTIVE),
                str(transaction.status),
                reason=request.reason,
                version_no=transaction.current_version_no,
            )
            write_log(
                self.repos,
                actor_id,
                transaction.ledger_id,
                "VOID",
                "TRANSACTION",
                transaction.transaction_id,
                before=before,
                reason=request.reason,
            )
            self._publish(
                "TransactionCorrected",
                transaction_id=transaction.transaction_id,
                ledger_id=transaction.ledger_id,
                request_id=request.request_id,
                actor_id=actor_id,
            )
            return

        after = json.loads(request.after_draft or "{}")
        payload, paired_shares = self._prepare_transaction_after(
            transaction, after, request.type
        )
        old_version_no = transaction.current_version_no
        apply_payload = payload or {"amount_cents": transaction.amount_cents}
        transaction.apply_correction(apply_payload, actor_id, request.reason)
        self.repos.transactions.add_version(
            TransactionVersion(
                version_id=new_id(),
                transaction_id=transaction.transaction_id,
                version_no=old_version_no,
                snapshot=json.dumps(before, ensure_ascii=False),
                changed_by=actor_id,
                reason=request.reason,
            )
        )
        self.repos.transactions.update(transaction, current_version)
        if paired_shares is not None:
            transaction.splits = replace_splits(
                self.repos,
                transaction.transaction_id,
                transaction.amount_cents,
                paired_shares,
            )
        self._add_review(
            TargetType.TRANSACTION,
            transaction.transaction_id,
            actor_id,
            ReviewAction.CORRECT,
            str(TransactionStatus.EFFECTIVE),
            str(transaction.status),
            reason=request.reason,
            version_no=transaction.current_version_no,
        )
        write_log(
            self.repos,
            actor_id,
            transaction.ledger_id,
            "CORRECT",
            "TRANSACTION",
            transaction.transaction_id,
            before=before,
            after=transaction_snapshot(transaction),
            reason=request.reason,
        )
        self._publish(
            "TransactionCorrected",
            transaction_id=transaction.transaction_id,
            ledger_id=transaction.ledger_id,
            request_id=request.request_id,
            actor_id=actor_id,
        )

    def _apply_refund_request(
        self,
        actor_id: str,
        request: CorrectionRequest,
        expected_version: int | None = None,
    ) -> None:
        """把已批准的退款更正或作废写回聚合。"""
        refund = self._load_refund(request.target_id)
        transaction = self._load_transaction(refund.original_transaction_id)
        if refund.status is not RefundStatus.EFFECTIVE:
            raise BusinessError(
                ErrorCode.E_STATE, "只有已生效退款可以更正或作废", "status"
            )
        current_version = refund.version
        if expected_version is not None:
            check_version(expected_version, current_version)
        if transaction_is_locked(self.repos, transaction):
            raise _lock_error("已锁定退款不能直接修改，请走关联调整")
        before = {
            "refund_id": refund.refund_id,
            "amount_cents": refund.amount_cents,
            "received_at": refund.received_at.isoformat(),
            "status": str(refund.status),
            "version": refund.version,
            "allocations": [
                [allocation.member_id, allocation.amount_cents]
                for allocation in refund.allocations
            ],
        }

        if request.type is CorrectionType.VOID:
            refund.void(request.reason)
            self.repos.refunds.update(refund, current_version)
            self._add_review(
                TargetType.REFUND,
                refund.refund_id,
                actor_id,
                ReviewAction.VOID,
                str(RefundStatus.EFFECTIVE),
                str(refund.status),
                reason=request.reason,
            )
            write_log(
                self.repos,
                actor_id,
                refund.ledger_id,
                "VOID",
                "REFUND",
                refund.refund_id,
                before=before,
                reason=request.reason,
            )
            self._publish(
                "RefundEffective",
                refund_id=refund.refund_id,
                transaction_id=refund.original_transaction_id,
                ledger_id=refund.ledger_id,
                amount_cents=0,
                actor_id=actor_id,
            )
            return

        after = json.loads(request.after_draft or "{}")
        payload, rows = self._prepare_refund_after(refund, transaction, after)
        refund.apply_correction(payload, actor_id, request.reason)
        self.repos.refunds.update(refund, current_version)
        replace_refund_allocations(self.repos, refund.refund_id, rows)
        self._add_review(
            TargetType.REFUND,
            refund.refund_id,
            actor_id,
            ReviewAction.CORRECT,
            str(RefundStatus.EFFECTIVE),
            str(refund.status),
            reason=request.reason,
        )
        write_log(
            self.repos,
            actor_id,
            refund.ledger_id,
            "CORRECT",
            "REFUND",
            refund.refund_id,
            before=before,
            after={
                "refund_id": refund.refund_id,
                "amount_cents": refund.amount_cents,
                "received_at": refund.received_at.isoformat(),
                "status": str(refund.status),
                "version": refund.version,
                "allocations": [[member_id, amount_cents] for member_id, amount_cents, _ in rows],
            },
            reason=request.reason,
        )
        self._publish(
            "RefundEffective",
            refund_id=refund.refund_id,
            transaction_id=refund.original_transaction_id,
            ledger_id=refund.ledger_id,
            amount_cents=refund.amount_cents,
            actor_id=actor_id,
        )

    def _apply_request(
        self,
        actor_id: str,
        request: CorrectionRequest,
        expected_version: int | None = None,
    ) -> None:
        """按目标类型应用已批准的申请。"""
        if request.target_type is TargetType.TRANSACTION:
            self._apply_transaction_request(actor_id, request, expected_version)
        else:
            self._apply_refund_request(actor_id, request, expected_version)

    # ------------------------------------------------------------------ 申请
    def request_correction(
        self,
        actor_id: str,
        target_type: TargetType | str,
        target_id: str,
        correction_type: CorrectionType | str,
        reason: str,
        after: dict[str, object],
    ) -> CorrectionRequest:
        """仅已生效记录可申请更正或作废，个人账自动批准（REQ-010）。"""
        target = TargetType(str(target_type))
        action = CorrectionType(str(correction_type))
        reason_text = ensure_reason(reason)
        if not isinstance(after, dict):
            raise BusinessError(ErrorCode.E_VALIDATION, "更正内容必须是字典", "after")

        with self._db.transaction():
            if target is TargetType.TRANSACTION:
                transaction = self._load_transaction(target_id)
                self.guard.require(
                    actor_id, transaction.ledger_id, PermissionAction.RECORD
                )
                if transaction.status is not TransactionStatus.EFFECTIVE:
                    raise BusinessError(
                        ErrorCode.E_STATE, "只有已生效记录可以申请更正或作废", "status"
                    )
                if action is CorrectionType.VOID:
                    if self.repos.refunds.list_by_original(
                        transaction.transaction_id, RefundStatus.EFFECTIVE
                    ):
                        raise BusinessError(
                            ErrorCode.E_STATE, "存在生效退款，不能作废原支出", "status"
                        )
                    if transaction_is_locked(self.repos, transaction):
                        raise _lock_error("已锁定记录不能作废，请走关联调整")
                    payload, shares = {}, None
                else:
                    if transaction_is_locked(self.repos, transaction):
                        raise _lock_error("已锁定记录不能直接更正，请走关联调整")
                    payload, shares = self._prepare_transaction_after(
                        transaction, after, action
                    )
                before = transaction_snapshot(transaction)
                draft = {
                    "type": str(action),
                    "amount_cents": payload.get("amount_cents", transaction.amount_cents),
                    "category_id": payload.get("category_id", transaction.category_id),
                    "note": payload.get("note", transaction.note),
                    "occurred_at": (
                        payload.get("occurred_at") or transaction.occurred_at
                    ).isoformat(),
                    "shares": [[member_id, share] for member_id, share in (shares or [])],
                }
                ledger_id = transaction.ledger_id
            else:
                refund = self._load_refund(target_id)
                transaction = self._load_transaction(refund.original_transaction_id)
                self.guard.require(actor_id, refund.ledger_id, PermissionAction.RECORD)
                if refund.status is not RefundStatus.EFFECTIVE:
                    raise BusinessError(
                        ErrorCode.E_STATE, "只有已生效退款可以申请更正或作废", "status"
                    )
                if transaction_is_locked(self.repos, transaction):
                    raise _lock_error("已锁定退款不能直接修改，请走关联调整")
                if action is CorrectionType.VOID:
                    rows: list[tuple[str, int, int]] | None = None
                    payload = {}
                else:
                    payload, rows = self._prepare_refund_after(refund, transaction, after)
                before = {
                    "refund_id": refund.refund_id,
                    "amount_cents": refund.amount_cents,
                    "received_at": refund.received_at.isoformat(),
                    "status": str(refund.status),
                    "version": refund.version,
                    "allocations": [
                        [allocation.member_id, allocation.amount_cents]
                        for allocation in refund.allocations
                    ],
                }
                draft = {
                    "type": str(action),
                    "amount_cents": payload.get("amount_cents", refund.amount_cents),
                    "received_at": (
                        payload.get("received_at") or refund.received_at
                    ).isoformat(),
                    "allocations": [[m, a] for m, a, _ in (rows or [])],
                }
                ledger_id = refund.ledger_id

            request = CorrectionRequest(
                request_id=new_id(),
                ledger_id=ledger_id,
                target_type=target,
                target_id=target_id,
                applicant_id=actor_id,
                type=action,
                reason=reason_text,
                before_snapshot=json.dumps(before, ensure_ascii=False),
                after_draft=json.dumps(draft, ensure_ascii=False),
            )
            self.repos.corrections.add(request)
            write_log(
                self.repos,
                actor_id,
                ledger_id,
                "CORRECTION_REQUEST",
                target.value,
                target_id,
                before=before,
                after=draft,
                reason=reason_text,
            )

            if self._ledger(ledger_id).is_personal():
                self._apply_request(actor_id, request)
                request.approve(actor_id, "本人确认")
                self.repos.corrections.update(request)
                write_log(
                    self.repos,
                    actor_id,
                    ledger_id,
                    "CORRECTION_APPROVE",
                    target.value,
                    target_id,
                    reason=reason_text,
                )
            return request

    # ------------------------------------------------------------------ 决定与撤回
    def _target_version(self, target: TargetType, target_id: str) -> int:
        """取目标聚合当前版本，供更正申请做乐观锁校验。"""
        if target is TargetType.TRANSACTION:
            return self._load_transaction(target_id).version
        return self._load_refund(target_id).version

    def decide_correction(
        self,
        actor_id: str,
        request_id: str,
        approve: bool,
        reason: str | None = None,
        expected_version: int | None = None,
    ) -> CorrectionRequest:
        """账主或管理员决定共享账的更正申请（REQ-010）。"""
        request = self.repos.corrections.by_id(request_id)
        if request is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "更正申请不存在", "request_id")
        self.guard.require(actor_id, request.ledger_id, PermissionAction.REVIEW)
        if request.status is not RequestStatus.PENDING:
            raise BusinessError(ErrorCode.E_STATE, "该申请已处理", "status")

        target_version = self._target_version(request.target_type, request.target_id)
        if expected_version is not None:
            check_version(expected_version, target_version)

        with self._db.transaction():
            if approve:
                self._apply_request(actor_id, request, target_version)
                request.approve(actor_id, reason)
                action = "CORRECTION_APPROVE"
            else:
                reason_text = ensure_reason(reason)
                request.reject(actor_id, reason_text)
                action = "CORRECTION_REJECT"
            self.repos.corrections.update(request)
            write_log(
                self.repos,
                actor_id,
                request.ledger_id,
                action,
                request.target_type.value,
                request.target_id,
                reason=reason or "",
            )
        return request

    def withdraw_correction(
        self, actor_id: str, request_id: str, expected_version: int | None = None
    ) -> CorrectionRequest:
        """申请人撤回待处理的更正申请（REQ-009）。"""
        request = self.repos.corrections.by_id(request_id)
        if request is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "更正申请不存在", "request_id")
        self.guard.member(actor_id, request.ledger_id)
        if request.status is not RequestStatus.PENDING:
            raise BusinessError(ErrorCode.E_STATE, "该申请已处理", "status")
        if expected_version is not None:
            check_version(
                expected_version,
                self._target_version(request.target_type, request.target_id),
            )
        with self._db.transaction():
            request.withdraw(actor_id)
            self.repos.corrections.update(request)
            write_log(
                self.repos,
                actor_id,
                request.ledger_id,
                "CORRECTION_WITHDRAW",
                request.target_type.value,
                request.target_id,
            )
        return request


__all__ = ["ReviewService"]
