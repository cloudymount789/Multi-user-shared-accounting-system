"""测试构造助手：传入 Database 或 RepositorySet 均可，返回领域 dataclass。

后续服务测试可直接复用 add_user、add_ledger、add_member、add_category、
add_transaction、add_refund、add_settlement 等助手，主键与子对象自动补齐。
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Iterable

from ledger.core.allocate import split_evenly
from ledger.core.clock import now, today
from ledger.core.enums import (
    CorrectionType, Direction, LedgerType, MemberStatus, PeriodType, RefundStatus,
    RequestStatus, ReviewAction, Role, SettlementStatus, TargetType, TransactionStatus,
)
from ledger.core.errors import BusinessError
from ledger.core.ids import new_id
from ledger.domain.budget import Budget, BudgetAlert, BudgetPeriod
from ledger.domain.identity import Ledger, LedgerMember, User
from ledger.domain.readmodel import OperationLog
from ledger.domain.refund import CorrectionRequest, Refund, RefundAllocation
from ledger.domain.settlement import Settlement, SettlementItem, SettlementSnapshot
from ledger.domain.transaction import Attachment, Category, ReviewRecord, Split, Transaction
from ledger.infra.db import Database
from ledger.infra.repositories import RepositorySet

PASSWORD = "Passw0rd!"

def make_db() -> Database:
    database = Database(":memory:")
    database.migrate()
    return database

def make_repos(db: Database) -> RepositorySet:
    return RepositorySet.build(db)

def _repos(target: Database | RepositorySet) -> RepositorySet:
    return target if isinstance(target, RepositorySet) else RepositorySet.build(target)

def _ident(value: object, attribute: str) -> str:
    if isinstance(value, str):
        return value
    identifier = getattr(value, attribute, None)
    if not isinstance(identifier, str):
        raise TypeError(f"无法从 {value!r} 取出 {attribute}")
    return identifier

def expect_error(code: str, func, *args, **kwargs) -> BusinessError:
    try:
        func(*args, **kwargs)
    except BusinessError as exc:
        assert exc.code == code, f"期望 {code}，实际 {exc.code}：{exc}"
        return exc
    raise AssertionError(f"应当抛出 {code}")

def add_user(
    target: Database | RepositorySet,
    *,
    phone: str | None = None,
    nickname: str = "测试用户",
    password: str = PASSWORD,
    status: str = "ACTIVE",
) -> User:
    repos = _repos(target)
    if phone is None:
        count = repos.users.db.fetchone("SELECT COUNT(*) AS c FROM users")["c"]
        phone = f"139{count + 1:08d}"
    user = User(user_id=new_id(), phone=phone, nickname=nickname, status=status)
    user.set_password(password)
    repos.users.add(user)
    return user

def add_ledger(
    target: Database | RepositorySet,
    owner: User | str,
    *,
    name: str = "测试账本",
    ledger_type: LedgerType = LedgerType.SHARED,
    currency: str = "CNY",
) -> Ledger:
    repos = _repos(target)
    ledger = Ledger(
        ledger_id=new_id(), name=name, type=ledger_type,
        owner_id=_ident(owner, "user_id"), currency=currency,
    )
    repos.ledgers.add(ledger)
    return ledger

def add_member(
    target: Database | RepositorySet,
    ledger: Ledger | str,
    user: User | str,
    *,
    role: Role = Role.MEMBER,
    status: MemberStatus = MemberStatus.ACTIVE,
    display_name: str = "",
    join_seq: int | None = None,
) -> LedgerMember:
    repos = _repos(target)
    ledger_id = _ident(ledger, "ledger_id")
    if join_seq is None:
        join_seq = len(repos.members.list_by_ledger(ledger_id))
    member = LedgerMember(
        member_id=new_id(), ledger_id=ledger_id, user_id=_ident(user, "user_id"),
        role=role, status=status, display_name=display_name, join_seq=join_seq,
    )
    repos.members.add(member)
    return member

def add_category(
    target: Database | RepositorySet,
    ledger: Ledger | str,
    *,
    name: str,
    direction: Direction = Direction.EXPENSE,
    icon: str = "",
    sort_order: int = 0,
) -> Category:
    repos = _repos(target)
    category = Category(
        category_id=new_id(), name=name, direction=direction,
        ledger_id=_ident(ledger, "ledger_id"), icon=icon, sort_order=sort_order,
    )
    repos.categories.add(category)
    return category

def add_transaction(
    target: Database | RepositorySet,
    ledger: Ledger | str,
    recorder: User | str,
    payer_member: LedgerMember | str,
    *,
    amount_cents: int = 10000, category: Category | str | None = None,
    direction: Direction = Direction.EXPENSE, occurred_at: datetime | None = None,
    note: str = "", status: TransactionStatus = TransactionStatus.PENDING_REVIEW,
    participant_ids: Iterable[str] | None = None,
    splits: Iterable[Split | tuple[str, int]] | None = None,
    idempotency_key: str | None = None,
) -> Transaction:
    repos = _repos(target)
    ledger_id = _ident(ledger, "ledger_id")
    payer_member_id = _ident(payer_member, "member_id")
    payer = repos.members.by_id(payer_member_id)
    if participant_ids is None:
        participant_ids = [
            member.member_id
            for member in repos.members.list_by_ledger(ledger_id, MemberStatus.ACTIVE)
        ]
    transaction = Transaction(
        transaction_id=new_id(), ledger_id=ledger_id,
        recorder_id=_ident(recorder, "user_id"),
        payer_id=payer.user_id if payer else _ident(recorder, "user_id"),
        payer_member_id=payer_member_id,
        category_id=_ident(category, "category_id") if category else None,
        direction=direction, amount_cents=amount_cents,
        occurred_at=occurred_at or now(), note=note, status=status,
        idempotency_key=idempotency_key,
    )
    repos.transactions.add(transaction)
    if splits is None:
        shares = split_evenly(amount_cents, list(participant_ids))
    else:
        shares = [
            (item.member_id, item.share_cents) if isinstance(item, Split) else item
            for item in splits
        ]
    split_objects = [
        Split(
            split_id=new_id(), transaction_id=transaction.transaction_id,
            member_id=member_id, share_cents=share_cents,
            ratio=f"{share_cents / amount_cents:.4f}",
        )
        for member_id, share_cents in shares
    ]
    repos.transactions.add_splits(transaction.transaction_id, split_objects)
    transaction.splits = split_objects
    return transaction

def add_refund(
    target: Database | RepositorySet,
    original: Transaction,
    recorder: User | str,
    *,
    amount_cents: int | None = None, received_at: date | None = None,
    status: RefundStatus = RefundStatus.PENDING_REVIEW,
    allocations: Iterable[tuple[str, int]] | None = None,
    refund_no: int | None = None, idempotency_key: str | None = None,
) -> Refund:
    repos = _repos(target)
    amount = original.amount_cents if amount_cents is None else amount_cents
    if allocations is None:
        allocations = [(original.payer_member_id or "", amount)]
    refund = Refund(
        refund_id=new_id(), ledger_id=original.ledger_id,
        original_transaction_id=original.transaction_id, payer_id=original.payer_id,
        payer_member_id=original.payer_member_id, recorder_id=_ident(recorder, "user_id"),
        amount_cents=amount, received_at=received_at or today(),
        refund_no=refund_no or repos.refunds.next_refund_no(original.transaction_id),
        status=status, idempotency_key=idempotency_key,
    )
    repos.refunds.add(refund)
    existing = original.splits or repos.transactions.splits(original.transaction_id)
    share_by_member = {split.member_id: split.share_cents for split in existing}
    allocation_objects = [
        RefundAllocation(
            allocation_id=new_id(), refund_id=refund.refund_id, member_id=member_id,
            amount_cents=allocation_amount,
            refundable_before=share_by_member.get(member_id, allocation_amount),
        )
        for member_id, allocation_amount in allocations
    ]
    repos.refunds.add_allocations(refund.refund_id, allocation_objects)
    refund.allocations = allocation_objects
    return refund

def add_settlement(
    target: Database | RepositorySet,
    ledger: Ledger | str,
    created_by: User | str,
    *,
    items: Iterable[tuple[str, str, int]] | None = None,
    status: SettlementStatus = SettlementStatus.DRAFT,
    balances: Iterable[dict[str, object]] | None = None,
    transaction_ids: Iterable[str] | None = None,
    ledger_version: int = 1,
) -> Settlement:
    repos = _repos(target)
    settlement = Settlement(
        settlement_id=new_id(), ledger_id=_ident(ledger, "ledger_id"),
        created_by=_ident(created_by, "user_id"),
    )
    item_objects = [
        SettlementItem(
            item_id=new_id(), settlement_id=settlement.settlement_id,
            from_member_id=from_id, to_member_id=to_id, amount_cents=amount_cents,
            basis=json.dumps({"source": "test"}, ensure_ascii=False),
        )
        for from_id, to_id, amount_cents in (items or [])
    ]
    snapshot = None
    if item_objects:
        snapshot = SettlementSnapshot(
            snapshot_id=new_id(), settlement_id=settlement.settlement_id,
            ledger_version=ledger_version,
            member_balances=json.dumps(list(balances or []), ensure_ascii=False),
            transaction_ids=json.dumps(list(transaction_ids or []), ensure_ascii=False),
        )
        settlement.generate(item_objects, snapshot)
    repos.settlements.add(settlement)
    for item in item_objects:
        repos.settlements.add_item(item)
    if snapshot is not None:
        repos.settlements.add_snapshot(snapshot)
    if status is SettlementStatus.LOCKED:
        settlement.lock()
        repos.settlements.update(settlement, 1)
    elif status is SettlementStatus.CANCELLED:
        settlement.cancel("测试取消")
        repos.settlements.update(settlement, 1)
    return settlement

def add_budget(
    target: Database | RepositorySet,
    ledger: Ledger | str,
    *,
    amount_cents: int = 100000, scope: str = "SHARED",
    period_type: PeriodType = PeriodType.MONTH,
    start_date: date | None = None, end_date: date | None = None,
    category: Category | None = None, owner: User | None = None,
) -> Budget:
    repos = _repos(target)
    current = today()
    budget = Budget(
        budget_id=new_id(), scope=scope, period_type=period_type,
        amount_cents=amount_cents,
        start_date=start_date or date(current.year, 1, 1),
        end_date=end_date or date(current.year, 12, 31),
        owner_id=owner.user_id if owner else None,
        ledger_id=_ident(ledger, "ledger_id"),
        category_id=category.category_id if category else None,
    )
    repos.budgets.add(budget)
    return budget

def add_budget_period(
    target: Database | RepositorySet,
    budget: Budget,
    start_date: date,
    end_date: date,
    *,
    used_cents: int = 0,
) -> BudgetPeriod:
    repos = _repos(target)
    period = BudgetPeriod(
        period_id=new_id(), budget_id=budget.budget_id, start_date=start_date,
        end_date=end_date, used_cents=used_cents,
    )
    repos.budgets.add_period(period)
    return period

def add_budget_alert(
    target: Database | RepositorySet,
    period: BudgetPeriod,
    threshold: int,
    *,
    consumed_cents: int = 0,
) -> BudgetAlert:
    repos = _repos(target)
    alert = BudgetAlert(
        alert_id=new_id(), period_id=period.period_id,
        threshold=threshold, consumed_cents=consumed_cents,
    )
    repos.budgets.add_alert(alert)
    return alert

def add_review(
    target: Database | RepositorySet,
    target_type: TargetType,
    target_id: str,
    reviewer: User | str,
    action: ReviewAction,
    from_status: str,
    to_status: str,
    *,
    reason: str = "",
) -> ReviewRecord:
    repos = _repos(target)
    record = ReviewRecord(
        review_id=new_id(), target_type=target_type, target_id=target_id,
        reviewer_id=_ident(reviewer, "user_id"), action=action,
        from_status=from_status, to_status=to_status, reason=reason,
    )
    repos.reviews.add(record)
    return record

def add_correction(
    target: Database | RepositorySet,
    ledger: Ledger | str,
    target_type: TargetType,
    target_id: str,
    applicant: User | str,
    *,
    correction_type: CorrectionType = CorrectionType.CORRECT,
    reason: str = "录入有误",
    after_draft: dict[str, object] | None = None,
    status: RequestStatus = RequestStatus.PENDING,
) -> CorrectionRequest:
    repos = _repos(target)
    request = CorrectionRequest(
        request_id=new_id(), ledger_id=_ident(ledger, "ledger_id"),
        target_type=target_type, target_id=target_id,
        applicant_id=_ident(applicant, "user_id"), type=correction_type,
        reason=reason, before_snapshot="{}",
        after_draft=json.dumps(after_draft or {}, ensure_ascii=False), status=status,
    )
    repos.corrections.add(request)
    return request

def add_log(
    target: Database | RepositorySet,
    actor: User | str,
    action: str,
    *,
    ledger: Ledger | str | None = None,
    target_type: str = "",
    target_id: str = "",
    result: str = "SUCCESS",
    created_at: datetime | None = None,
) -> OperationLog:
    repos = _repos(target)
    log = OperationLog(
        log_id=new_id(), actor_id=_ident(actor, "user_id"), action=action,
        target_type=target_type, target_id=target_id, result=result,
        ledger_id=_ident(ledger, "ledger_id") if ledger else None,
        created_at=created_at or now(),
    )
    repos.logs.add(log)
    return log

def add_attachment(
    target: Database | RepositorySet,
    owner_type: str,
    owner_id: str,
    uploaded_by: User | str,
    *,
    object_key: str = "a" * 64,
    size: int = 128,
) -> Attachment:
    repos = _repos(target)
    attachment = Attachment(
        attachment_id=new_id(), owner_type=owner_type, owner_id=owner_id,
        object_key=object_key, mime_type="image/jpeg", size=size,
        uploaded_by=_ident(uploaded_by, "user_id"),
    )
    repos.attachments.add(attachment)
    return attachment
