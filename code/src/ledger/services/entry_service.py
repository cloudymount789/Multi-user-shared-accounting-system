"""记账服务：收支录入、分摊预览、列表详情、撤回与修改重提。

业务规则见 REQ-005 至 REQ-009、REQ-020、REQ-022，接口契约见架构文档第 6 节。
所有金额使用整数分；写操作在事务内完成，权限统一走 AccessGuard。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal

from ledger.core.allocate import split_evenly, validate_shares
from ledger.core.clock import now
from ledger.core.enums import (
    Direction,
    MemberStatus,
    ReviewAction,
    SettlementStatus,
    TargetType,
    TransactionStatus,
)
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.events import DomainEvent, EventBus
from ledger.core.ids import new_id
from ledger.core.money import MAX_CENTS
from ledger.core.policy import PermissionAction
from ledger.core.states import Action, require_transition
from ledger.domain.identity import LedgerMember
from ledger.domain.readmodel import QueryCondition
from ledger.domain.refund import MemberRefundBalance, RefundAllocation
from ledger.domain.transaction import (
    Category,
    ReviewRecord,
    Split,
    Transaction,
    TransactionVersion,
)
from ledger.infra.repositories import RepositorySet
from ledger.services.common import (
    AccessGuard,
    check_version,
    ensure_idempotent,
    remember_idempotent,
    write_log,
)
from ledger.services.views import (
    RefundRow,
    SplitLine,
    TransactionDetail,
    TransactionRow,
)

_SCOPE_CREATE = "transaction.create"
_RESUBMIT_FIELDS = frozenset(
    {"amount_cents", "category_id", "note", "occurred_at", "shares", "splits", "participant_member_ids"}
)
_LOCKED_SETTLEMENT_STATUSES = (
    SettlementStatus.LOCKED,
    SettlementStatus.PARTIALLY_PAID,
    SettlementStatus.CLOSED,
)


def ensure_amount(amount_cents: object) -> int:
    """金额必须是 0.01 到 999999.99 元之间的整数分（REQ-006）。"""
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise BusinessError(ErrorCode.E_VALIDATION, "金额必须使用整数分表示", "amount_cents")
    if amount_cents <= 0 or amount_cents > MAX_CENTS:
        raise BusinessError(
            ErrorCode.E_VALIDATION,
            f"金额需在 0.01 到 999999.99 元之间，当前为 {amount_cents} 分",
            "amount_cents",
        )
    return amount_cents


def ensure_reason(reason: object, field_name: str = "reason") -> str:
    """原因必填校验，返回去掉首尾空白的文本。"""
    if not isinstance(reason, str) or not reason.strip():
        raise BusinessError(ErrorCode.E_VALIDATION, "必须填写原因", field_name)
    return reason.strip()


def request_digest(**parts: object) -> str:
    """计算请求摘要，供幂等记录识别同键不同请求。"""
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _create_scope(ledger_id: str) -> str:
    """幂等范围带上账本，同一个键在不同账本互不命中（REQ-020）。"""
    return f"{_SCOPE_CREATE}:{ledger_id}"


def _create_request_digest(
    ledger_id: str,
    direction: Direction,
    amount_cents: int,
    category_id: str | None,
    payer_member_id: str,
    participant_member_ids: list[str] | None,
    shares: list[tuple[str, int]] | None,
    occurred_at: datetime | None,
    note: str,
) -> str:
    """按录入请求的原始内容计算摘要，供幂等命中时比对（REQ-020）。"""
    share_pairs: list[object] | None = None
    if shares is not None:
        share_pairs = []
        for item in shares:
            if isinstance(item, Split):
                share_pairs.append([item.member_id, item.share_cents])
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                share_pairs.append([item[0], item[1]])
            else:
                share_pairs.append(item)
    return request_digest(
        ledger_id=ledger_id,
        direction=str(direction),
        amount_cents=amount_cents,
        category_id=category_id,
        payer_member_id=payer_member_id,
        participant_member_ids=list(participant_member_ids or []),
        shares=share_pairs,
        occurred_at=occurred_at,
        note=note.strip(),
    )


def ensure_direction(direction: object) -> Direction:
    """把入参转换为收支方向枚举。"""
    if isinstance(direction, Direction):
        return direction
    try:
        return Direction(str(direction))
    except ValueError as exc:
        raise BusinessError(ErrorCode.E_VALIDATION, "收支方向不合法", "direction") from exc


def ratio_text(share_cents: int, total_cents: int) -> str:
    """把份额换算成四位小数的占比文本，仅用于展示与留痕。"""
    if total_cents <= 0:
        return "0"
    value = Decimal(share_cents) / Decimal(total_cents)
    return str(value.quantize(Decimal("0.0001")))


def validate_category(
    repos: RepositorySet,
    ledger_id: str,
    category_id: str | None,
    direction: Direction,
) -> Category:
    """类别必须属于本账本，未归档且方向与记录一致（REQ-005）。"""
    if not category_id:
        raise BusinessError(ErrorCode.E_VALIDATION, "请选择类别", "category_id")
    category = repos.categories.by_id(category_id)
    if category is None:
        raise BusinessError(ErrorCode.E_NOT_FOUND, "类别不存在", "category_id")
    if category.ledger_id not in (None, ledger_id):
        raise BusinessError(ErrorCode.E_VALIDATION, "类别不属于当前账本", "category_id")
    if category.archived:
        raise BusinessError(ErrorCode.E_VALIDATION, "类别已归档", "category_id")
    if category.direction is not direction:
        raise BusinessError(
            ErrorCode.E_VALIDATION, "类别方向与记录方向不一致", "category_id"
        )
    return category


def member_display_name(repos: RepositorySet, member_id: str | None) -> str:
    """取成员展示名，优先用账本内昵称。"""
    if not member_id:
        return "未知成员"
    member = repos.members.by_id(member_id)
    if member is None:
        return "未知成员"
    if member.display_name:
        return member.display_name
    user = repos.users.by_id(member.user_id)
    return user.nickname if user else "未知成员"


def user_display_name(repos: RepositorySet, user_id: str) -> str:
    """取用户昵称。"""
    user = repos.users.by_id(user_id)
    return user.nickname if user else "未知用户"


def split_lines(repos: RepositorySet, splits: list[Split]) -> list[SplitLine]:
    """转换分摊列表，补齐成员展示名。"""
    return [
        SplitLine(
            member_id=split.member_id,
            display_name=member_display_name(repos, split.member_id),
            share_cents=split.share_cents,
        )
        for split in splits
    ]


def allocation_lines(
    repos: RepositorySet, allocations: list[RefundAllocation]
) -> list[SplitLine]:
    """转换退款分配列表，补齐成员展示名。"""
    return [
        SplitLine(
            member_id=allocation.member_id,
            display_name=member_display_name(repos, allocation.member_id),
            share_cents=allocation.amount_cents,
        )
        for allocation in allocations
    ]


def replace_splits(
    repos: RepositorySet,
    transaction_id: str,
    amount_cents: int,
    shares: list[tuple[str, int]],
) -> list[Split]:
    """整体替换一条收支的分摊。

    业务规则仍在 validate_shares 与 Split 构造中完成，
    删除与重建交给仓储的 replace_splits，保证写路径集中。
    """
    validate_shares(amount_cents, shares)
    objects = [
        Split(
            split_id=new_id(),
            transaction_id=transaction_id,
            member_id=member_id,
            share_cents=share_cents,
            ratio=ratio_text(share_cents, amount_cents),
        )
        for member_id, share_cents in shares
    ]
    repos.transactions.replace_splits(transaction_id, objects)
    return objects


def transaction_is_locked(repos: RepositorySet, transaction: Transaction) -> bool:
    """判断收支是否已被结算快照锁定（REQ-010、REQ-017）。"""
    for settlement in repos.settlements.list_by_ledger(transaction.ledger_id):
        if settlement.status not in _LOCKED_SETTLEMENT_STATUSES:
            continue
        snapshot = repos.settlements.snapshot(settlement.settlement_id)
        if snapshot is None:
            continue
        if transaction.transaction_id in snapshot.transaction_id_list():
            return True
    return False


def refundable_balances(
    repos: RepositorySet, transaction: Transaction
) -> list[MemberRefundBalance]:
    """按当前份额减累计生效退款分配，计算逐人剩余可退额（REQ-011）。"""
    splits = transaction.splits or repos.transactions.splits(transaction.transaction_id)
    refunded: dict[str, int] = {}
    for allocation in repos.refunds.effective_allocations(transaction.transaction_id):
        refunded[allocation.member_id] = (
            refunded.get(allocation.member_id, 0) + allocation.amount_cents
        )
    balances: list[MemberRefundBalance] = []
    for split in splits:
        used = refunded.get(split.member_id, 0)
        balances.append(
            MemberRefundBalance(
                member_id=split.member_id,
                current_share_cents=split.share_cents,
                refunded_total_cents=used,
                refundable_cents=max(split.share_cents - used, 0),
            )
        )
    return balances


def replace_refund_allocations(
    repos: RepositorySet, refund_id: str, rows: list[tuple[str, int, int]]
) -> None:
    """整体替换一笔退款的分配行，删除与重建交给仓储完成。"""
    allocations = [
        RefundAllocation(
            allocation_id=new_id(),
            refund_id=refund_id,
            member_id=member_id,
            amount_cents=amount_cents,
            refundable_before=refundable_before,
        )
        for member_id, amount_cents, refundable_before in rows
    ]
    repos.refunds.replace_allocations(refund_id, allocations)


def is_related_to_member(transaction: Transaction, member_id: str) -> bool:
    """判断记录是否与某成员有关：本人录入、本人付款或本人有份额。"""
    if transaction.payer_member_id == member_id:
        return True
    return any(split.member_id == member_id for split in transaction.splits)


def transaction_snapshot(transaction: Transaction) -> dict[str, object]:
    """导出收支快照，附带分摊，供版本表与日志追溯旧份额。"""
    snapshot = transaction.snapshot()
    snapshot["splits"] = [
        [split.member_id, split.share_cents] for split in transaction.splits
    ]
    return snapshot


class EntryService:
    """记账用例编排（REQ-005、REQ-006、REQ-007、REQ-009）。"""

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

    def _active_member(
        self, ledger_id: str, member_id: str, field_name: str
    ) -> LedgerMember:
        """取账本内有效成员，不是成员或已退出都拒绝。"""
        member = self.repos.members.by_id(member_id)
        if member is None or member.ledger_id != ledger_id:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "成员不存在", field_name)
        if member.status is not MemberStatus.ACTIVE:
            raise BusinessError(ErrorCode.E_VALIDATION, "必须是本账本的有效成员", field_name)
        return member

    def _ordered_members(
        self, ledger_id: str, member_ids: list[str], field_name: str
    ) -> list[LedgerMember]:
        """校验成员并统一按 join_seq 排序，保证分摊尾分顺序稳定。"""
        if isinstance(member_ids, str) or not isinstance(member_ids, (list, tuple)):
            raise BusinessError(ErrorCode.E_VALIDATION, "参与成员必须是列表", field_name)
        seen: set[str] = set()
        members: list[LedgerMember] = []
        for member_id in member_ids:
            if not isinstance(member_id, str) or not member_id:
                raise BusinessError(ErrorCode.E_VALIDATION, "成员标识不能为空", field_name)
            if member_id in seen:
                raise BusinessError(
                    ErrorCode.E_VALIDATION, f"参与成员重复：{member_id}", field_name
                )
            seen.add(member_id)
            members.append(self._active_member(ledger_id, member_id, field_name))
        if not members:
            raise BusinessError(ErrorCode.E_VALIDATION, "参与成员不能为空", field_name)
        return sorted(members, key=lambda item: (item.join_seq, item.member_id))

    def _category(
        self, ledger_id: str, category_id: str | None, direction: Direction
    ) -> Category | None:
        """类别必须属于本账本，方向与记录一致。"""
        return validate_category(self.repos, ledger_id, category_id, direction)

    def _shares_from_input(
        self,
        ledger_id: str,
        amount_cents: int,
        participant_member_ids: list[str] | None,
        shares: list[tuple[str, int]] | None,
    ) -> list[tuple[str, int]]:
        """按均分或自定义份额得到按 join_seq 排列的分摊。"""
        if shares is not None:
            if isinstance(shares, (str, bytes)) or not isinstance(shares, list):
                raise BusinessError(
                    ErrorCode.E_VALIDATION, "分摊明细必须是列表", "shares"
                )
            if not shares:
                raise BusinessError(ErrorCode.E_VALIDATION, "分摊明细不能为空", "shares")
            pairs = []
            seen: set[str] = set()
            for item in shares:
                if isinstance(item, Split):
                    member_id, share_cents = item.member_id, item.share_cents
                elif isinstance(item, (list, tuple)) and len(item) == 2:
                    member_id, share_cents = item
                else:
                    raise BusinessError(
                        ErrorCode.E_VALIDATION,
                        "分摊明细的每一项必须是（成员，份额）二元组",
                        "shares",
                    )
                if not isinstance(member_id, str) or not member_id:
                    raise BusinessError(
                        ErrorCode.E_VALIDATION, "成员标识必须是非空文本", "shares"
                    )
                if isinstance(share_cents, bool) or not isinstance(share_cents, int):
                    raise BusinessError(
                        ErrorCode.E_VALIDATION, "份额必须是非负整数分", "shares"
                    )
                if member_id in seen:
                    raise BusinessError(
                        ErrorCode.E_VALIDATION, f"参与成员重复：{member_id}", "shares"
                    )
                seen.add(member_id)
                member = self._active_member(ledger_id, member_id, "shares")
                pairs.append((member, share_cents))
            if participant_member_ids:
                requested = {
                    self._active_member(ledger_id, member_id, "participant_member_ids").member_id
                    for member_id in participant_member_ids
                }
                if requested != {member.member_id for member, _ in pairs}:
                    raise BusinessError(
                        ErrorCode.E_VALIDATION,
                        "参与成员与分摊明细不一致",
                        "participant_member_ids",
                    )
            pairs.sort(key=lambda row: (row[0].join_seq, row[0].member_id))
            plain = [(member.member_id, share_cents) for member, share_cents in pairs]
            validate_shares(amount_cents, plain)
            return plain

        if not participant_member_ids:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "参与成员不能为空", "participant_member_ids"
            )
        members = self._ordered_members(
            ledger_id, participant_member_ids, "participant_member_ids"
        )
        return split_evenly(amount_cents, [member.member_id for member in members])

    def _transaction_row(
        self, transaction: Transaction, splits: list[Split] | None = None
    ) -> TransactionRow:
        """拼装列表行，补齐类别、付款人、录入者与参与者名称。"""
        current = splits if splits is not None else transaction.splits
        category_name = ""
        if transaction.category_id:
            category = self.repos.categories.by_id(transaction.category_id)
            category_name = category.name if category else ""
        payer_name = (
            member_display_name(self.repos, transaction.payer_member_id)
            if transaction.payer_member_id
            else user_display_name(self.repos, transaction.payer_id)
        )
        return TransactionRow(
            transaction=transaction,
            category_name=category_name,
            payer_name=payer_name,
            recorder_name=user_display_name(self.repos, transaction.recorder_id),
            participant_names=[
                member_display_name(self.repos, split.member_id) for split in current
            ],
        )

    def _refund_rows(self, transaction: Transaction) -> list[RefundRow]:
        """拼装该收支关联的退款行。"""
        rows: list[RefundRow] = []
        for refund in self.repos.refunds.list_by_original(transaction.transaction_id):
            allocations = self.repos.refunds.allocations(refund.refund_id)
            rows.append(
                RefundRow(
                    refund=refund,
                    recorder_name=user_display_name(self.repos, refund.recorder_id),
                    allocations=allocation_lines(self.repos, allocations),
                )
            )
        return rows

    # ------------------------------------------------------------------ 预览
    def preview_even(
        self,
        actor_id: str,
        ledger_id: str,
        total_cents: int,
        participant_member_ids: list[str],
    ) -> list[SplitLine]:
        """均分预览，成员按 join_seq 升序分尾分（REQ-007）。"""
        self.guard.require(actor_id, ledger_id, PermissionAction.RECORD)
        ensure_amount(total_cents)
        members = self._ordered_members(
            ledger_id, participant_member_ids, "participant_member_ids"
        )
        shares = split_evenly(total_cents, [member.member_id for member in members])
        return [
            SplitLine(
                member_id=member.member_id,
                display_name=member_display_name(self.repos, member.member_id),
                share_cents=share_cents,
            )
            for member, (_, share_cents) in zip(members, shares)
        ]

    def preview_custom(
        self,
        actor_id: str,
        ledger_id: str,
        total_cents: int,
        shares: list[tuple[str, int]],
    ) -> list[SplitLine]:
        """自定义分摊预览，校验每份非负且合计等于总额（REQ-006、REQ-007）。"""
        self.guard.require(actor_id, ledger_id, PermissionAction.RECORD)
        ensure_amount(total_cents)
        plain = self._shares_from_input(ledger_id, total_cents, None, shares)
        return [
            SplitLine(
                member_id=member_id,
                display_name=member_display_name(self.repos, member_id),
                share_cents=share_cents,
            )
            for member_id, share_cents in plain
        ]

    def suggest_categories(
        self, actor_id: str, ledger_id: str, direction: Direction | str
    ) -> list[Category]:
        """按方向返回本账本可用类别（REQ-005、REQ-024）。"""
        self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        return self.repos.categories.list_by_ledger(ledger_id, ensure_direction(direction))

    # ------------------------------------------------------------------ 录入
    def create(
        self,
        actor_id: str,
        ledger_id: str,
        direction: Direction,
        amount_cents: int,
        category_id: str | None,
        payer_member_id: str,
        participant_member_ids: list[str] | None = None,
        shares: list[tuple[str, int]] | None = None,
        occurred_at: datetime | None = None,
        note: str = "",
        idempotency_key: str | None = None,
    ) -> Transaction:
        """录入一条收支，个人账直接生效，共享账进入待审核（REQ-005、REQ-008）。"""
        direction_value = ensure_direction(direction)
        ensure_amount(amount_cents)
        if occurred_at is not None and not isinstance(occurred_at, datetime):
            raise BusinessError(ErrorCode.E_VALIDATION, "发生时间必须是 datetime", "occurred_at")
        if not isinstance(note, str):
            raise BusinessError(ErrorCode.E_VALIDATION, "备注必须是文本", "note")

        with self._db.transaction():
            self.guard.require(actor_id, ledger_id, PermissionAction.RECORD)
            ledger = self.guard.ledger(ledger_id)
            scope = _create_scope(ledger_id)
            digest = _create_request_digest(
                ledger_id=ledger_id,
                direction=direction_value,
                amount_cents=amount_cents,
                category_id=category_id,
                payer_member_id=payer_member_id,
                participant_member_ids=participant_member_ids,
                shares=shares,
                occurred_at=occurred_at,
                note=note,
            )
            if idempotency_key:
                existing_ref = ensure_idempotent(
                    self.repos, scope, idempotency_key, "", digest
                )
                if existing_ref:
                    existing = self.repos.transactions.by_id(existing_ref, with_splits=True)
                    if existing is not None:
                        if existing.ledger_id != ledger_id:
                            raise BusinessError(
                                ErrorCode.E_FORBIDDEN,
                                "幂等记录不属于当前账本",
                                "ledger_id",
                            )
                        return existing

            self._category(ledger_id, category_id, direction_value)
            payer = self._active_member(ledger_id, payer_member_id, "payer_member_id")
            plain_shares = self._shares_from_input(
                ledger_id, amount_cents, participant_member_ids, shares
            )

            status = (
                TransactionStatus.EFFECTIVE
                if ledger.is_personal()
                else TransactionStatus.PENDING_REVIEW
            )
            transaction = Transaction(
                transaction_id=new_id(),
                ledger_id=ledger_id,
                recorder_id=actor_id,
                payer_id=payer.user_id,
                payer_member_id=payer.member_id,
                category_id=category_id,
                direction=direction_value,
                amount_cents=amount_cents,
                occurred_at=occurred_at or now(),
                note=note.strip(),
                status=status,
                idempotency_key=idempotency_key,
            )
            self.repos.transactions.add(transaction)
            transaction.splits = replace_splits(
                self.repos, transaction.transaction_id, amount_cents, plain_shares
            )
            self.repos.reviews.add(
                ReviewRecord(
                    review_id=new_id(),
                    target_type=TargetType.TRANSACTION,
                    target_id=transaction.transaction_id,
                    reviewer_id=actor_id,
                    action=ReviewAction.SUBMIT,
                    from_status="",
                    to_status=str(status),
                    version_no=transaction.current_version_no,
                )
            )
            write_log(
                self.repos,
                actor_id,
                ledger_id,
                "CREATE",
                "TRANSACTION",
                transaction.transaction_id,
                after=transaction.snapshot(),
            )
            remember_idempotent(
                self.repos,
                scope,
                idempotency_key,
                transaction.transaction_id,
                digest,
            )
            return transaction

    # ------------------------------------------------------------------ 查询
    def list(
        self, actor_id: str, ledger_id: str, condition: QueryCondition | None = None
    ) -> list[TransactionRow]:
        """按账本列出收支；退出成员只看与本人相关的记录（REQ-024）。"""
        member = self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        exited = member.status in (MemberStatus.EXITED, MemberStatus.REMOVED)
        rows: list[TransactionRow] = []
        for transaction in self.repos.transactions.list(ledger_id, condition=condition):
            splits = self.repos.transactions.splits(transaction.transaction_id)
            transaction.splits = splits
            if exited and transaction.recorder_id != actor_id:
                if not is_related_to_member(transaction, member.member_id):
                    continue
            rows.append(self._transaction_row(transaction, splits))
        return rows

    def detail(self, actor_id: str, transaction_id: str) -> TransactionDetail:
        """返回详情：份额、版本、审核记录、退款、可退余额与锁定状态。"""
        transaction = self.repos.transactions.by_id(transaction_id, with_splits=True)
        if transaction is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "收支记录不存在", "transaction_id")
        member = self.guard.require(
            actor_id, transaction.ledger_id, PermissionAction.VIEW
        )
        if member.status in (MemberStatus.EXITED, MemberStatus.REMOVED):
            if transaction.recorder_id != actor_id and not is_related_to_member(
                transaction, member.member_id
            ):
                raise BusinessError(ErrorCode.E_FORBIDDEN, "只能查看与本人相关的记录", "transaction_id")

        return TransactionDetail(
            row=self._transaction_row(transaction),
            splits=split_lines(self.repos, transaction.splits),
            versions=self.repos.transactions.versions(transaction_id),
            reviews=self.repos.reviews.list_by_target(TargetType.TRANSACTION, transaction_id),
            refunds=self._refund_rows(transaction),
            refundable=refundable_balances(self.repos, transaction),
            is_locked=transaction_is_locked(self.repos, transaction),
        )

    # ------------------------------------------------------------------ 撤回与重提
    def withdraw(
        self, actor_id: str, transaction_id: str, expected_version: int
    ) -> Transaction:
        """提交者撤回待审核记录，写审核记录与日志（REQ-009）。"""
        transaction = self.repos.transactions.by_id(transaction_id, with_splits=True)
        if transaction is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "收支记录不存在", "transaction_id")
        self.guard.member(actor_id, transaction.ledger_id)
        check_version(expected_version, transaction.version)

        with self._db.transaction():
            old_status = str(transaction.status)
            transaction.withdraw(actor_id)
            self.repos.transactions.update(transaction, expected_version)
            self.repos.reviews.add(
                ReviewRecord(
                    review_id=new_id(),
                    target_type=TargetType.TRANSACTION,
                    target_id=transaction_id,
                    reviewer_id=actor_id,
                    action=ReviewAction.WITHDRAW,
                    from_status=old_status,
                    to_status=str(transaction.status),
                    version_no=transaction.current_version_no,
                )
            )
            write_log(
                self.repos,
                actor_id,
                transaction.ledger_id,
                "WITHDRAW",
                "TRANSACTION",
                transaction_id,
                reason="提交者撤回",
            )
        return transaction

    def resubmit(
        self,
        actor_id: str,
        transaction_id: str,
        payload: dict[str, object],
        expected_version: int,
    ) -> Transaction:
        """驳回或撤回后修改金额、类别与份额并重新提交（REQ-009）。"""
        transaction = self.repos.transactions.by_id(transaction_id, with_splits=True)
        if transaction is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "收支记录不存在", "transaction_id")
        self.guard.member(actor_id, transaction.ledger_id)
        if actor_id != transaction.recorder_id:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "只有提交者可以修改并重提", "actor_id")
        check_version(expected_version, transaction.version)

        if not isinstance(payload, dict):
            raise BusinessError(ErrorCode.E_VALIDATION, "修改内容必须是字典", "payload")
        unknown = set(payload) - _RESUBMIT_FIELDS
        if unknown:
            raise BusinessError(
                ErrorCode.E_VALIDATION,
                f"不支持修改的字段：{'、'.join(sorted(unknown))}",
                "payload",
            )
        require_transition(transaction.status, Action.RESUBMIT)

        actor_member = self.guard.member(actor_id, transaction.ledger_id)
        if actor_member.status is not MemberStatus.ACTIVE:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "已退出成员不能修改旧记录", "actor_id")

        amount_cents = payload.get("amount_cents", transaction.amount_cents)
        ensure_amount(amount_cents)
        direction = ensure_direction(transaction.direction)
        category_id = payload.get("category_id", transaction.category_id)
        self._category(transaction.ledger_id, category_id, direction)
        occurred_at = payload.get("occurred_at", transaction.occurred_at)
        if not isinstance(occurred_at, datetime):
            raise BusinessError(ErrorCode.E_VALIDATION, "发生时间必须是 datetime", "occurred_at")
        note = payload.get("note", transaction.note)
        if not isinstance(note, str):
            raise BusinessError(ErrorCode.E_VALIDATION, "备注必须是文本", "note")

        shares_input = payload.get("shares") or payload.get("splits")
        participant_ids = payload.get("participant_member_ids")
        if shares_input:
            plain_shares = self._shares_from_input(
                transaction.ledger_id, amount_cents, participant_ids, shares_input
            )
        elif participant_ids:
            members = self._ordered_members(
                transaction.ledger_id, participant_ids, "participant_member_ids"
            )
            plain_shares = split_evenly(amount_cents, [member.member_id for member in members])
        else:
            existing_ids = [split.member_id for split in transaction.splits]
            if amount_cents == transaction.amount_cents:
                plain_shares = [
                    (split.member_id, split.share_cents) for split in transaction.splits
                ]
            else:
                plain_shares = split_evenly(amount_cents, existing_ids)

        old_status = str(transaction.status)
        old_version_no = transaction.current_version_no
        old_snapshot = transaction_snapshot(transaction)

        with self._db.transaction():
            self.repos.transactions.add_version(
                TransactionVersion(
                    version_id=new_id(),
                    transaction_id=transaction_id,
                    version_no=old_version_no,
                    snapshot=json.dumps(old_snapshot, ensure_ascii=False),
                    changed_by=actor_id,
                    reason="修改后重新提交",
                )
            )
            transaction.amount_cents = amount_cents
            transaction.category_id = category_id
            transaction.occurred_at = occurred_at
            transaction.note = note.strip()
            transaction.resubmit()
            self.repos.transactions.update(transaction, expected_version)
            transaction.splits = replace_splits(
                self.repos, transaction_id, amount_cents, plain_shares
            )
            self.repos.reviews.add(
                ReviewRecord(
                    review_id=new_id(),
                    target_type=TargetType.TRANSACTION,
                    target_id=transaction_id,
                    reviewer_id=actor_id,
                    action=ReviewAction.RESUBMIT,
                    from_status=old_status,
                    to_status=str(transaction.status),
                    reason="修改后重新提交",
                    version_no=transaction.current_version_no,
                )
            )
            write_log(
                self.repos,
                actor_id,
                transaction.ledger_id,
                "RESUBMIT",
                "TRANSACTION",
                transaction_id,
                before=old_snapshot,
                after=transaction_snapshot(transaction),
            )
        return transaction


__all__ = [
    "EntryService",
    "allocation_lines",
    "ensure_amount",
    "ensure_direction",
    "ensure_reason",
    "is_related_to_member",
    "member_display_name",
    "ratio_text",
    "refundable_balances",
    "replace_refund_allocations",
    "replace_splits",
    "request_digest",
    "split_lines",
    "transaction_is_locked",
    "transaction_snapshot",
    "user_display_name",
    "validate_category",
]
