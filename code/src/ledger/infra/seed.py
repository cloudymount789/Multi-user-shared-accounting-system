"""演示数据播种。

创建三名演示用户（甲、乙、丙，密码统一为 ``Passw0rd!``）、一个旅行共享账、
默认类别与三笔示例消费。全部按自然键判重，重复执行不会重复插入。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP

from ..core.allocate import split_evenly
from ..core.clock import now, today
from ..core.enums import Direction, LedgerType, MemberStatus, Role, TransactionStatus
from ..core.ids import new_id
from ..domain.identity import Ledger, LedgerMember, User
from ..domain.transaction import Category, Split, Transaction
from .db import Database
from .repositories import RepositorySet

DEMO_PASSWORD = "Passw0rd!"
DEMO_USERS: tuple[tuple[str, str], ...] = (
    ("13800000001", "甲"),
    ("13800000002", "乙"),
    ("13800000003", "丙"),
)
DEMO_LEDGER_NAME = "云南旅行账"
DEFAULT_CATEGORIES: tuple[tuple[str, Direction], ...] = (
    ("餐饮", Direction.EXPENSE),
    ("交通", Direction.EXPENSE),
    ("住宿", Direction.EXPENSE),
    ("门票", Direction.EXPENSE),
    ("购物", Direction.EXPENSE),
    ("工资", Direction.INCOME),
    ("报销", Direction.INCOME),
)


@dataclass
class SeedResult:
    """演示数据播种结果，便于脚本与测试复用。"""

    users: list[User]
    ledger: Ledger
    members: list[LedgerMember]
    categories: list[Category]
    transactions: list[Transaction]


def _ratio_text(share_cents: int, amount_cents: int) -> str:
    """把份额占比写成四位小数文本，不用浮点数参与金额计算。"""
    ratio = Decimal(share_cents) / Decimal(amount_cents)
    return str(ratio.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def _ensure_users(repos: RepositorySet) -> list[User]:
    """按手机号确保三名演示用户存在。"""
    users: list[User] = []
    for phone, nickname in DEMO_USERS:
        existing = repos.users.by_phone(phone)
        if existing is None:
            user = User(user_id=new_id(), phone=phone, nickname=nickname)
            user.set_password(DEMO_PASSWORD)
            repos.users.add(user)
            existing = user
        users.append(existing)
    return users


def _ensure_members(repos: RepositorySet, ledger: Ledger, users: list[User]) -> list[LedgerMember]:
    """确保账本成员存在，账主为第一个用户。"""
    members: list[LedgerMember] = []
    for index, user in enumerate(users):
        member = repos.members.by_ledger_user(ledger.ledger_id, user.user_id)
        if member is None:
            member = LedgerMember(
                member_id=new_id(),
                ledger_id=ledger.ledger_id,
                user_id=user.user_id,
                role=Role.OWNER if index == 0 else Role.MEMBER,
                status=MemberStatus.ACTIVE,
                display_name=user.nickname,
                join_seq=index,
                joined_at=now(),
            )
            repos.members.add(member)
        members.append(member)
    return members


def _ensure_categories(repos: RepositorySet, ledger: Ledger) -> list[Category]:
    """确保默认类别存在，按名称与方向判重。"""
    existing = repos.categories.list_by_ledger(ledger.ledger_id, include_archived=True)
    by_key = {(category.name, category.direction): category for category in existing}
    categories: list[Category] = []
    for index, (name, direction) in enumerate(DEFAULT_CATEGORIES):
        category = by_key.get((name, direction))
        if category is None:
            category = Category(
                category_id=new_id(),
                name=name,
                direction=direction,
                ledger_id=ledger.ledger_id,
                sort_order=index,
            )
            repos.categories.add(category)
        categories.append(category)
    return categories


def _find_transaction(db: Database, repos: RepositorySet, idempotency_key: str) -> Transaction | None:
    row = db.fetchone(
        "SELECT id FROM transactions WHERE idempotency_key = ?", (idempotency_key,)
    )
    if row is None:
        return None
    return repos.transactions.by_id(row["id"], with_splits=True)


def _create_transaction(
    repos: RepositorySet,
    ledger: Ledger,
    members: list[LedgerMember],
    categories: list[Category],
    *,
    idempotency_key: str,
    payer_member: LedgerMember,
    amount_cents: int,
    category_name: str,
    occurred_at: datetime,
    note: str,
    status: TransactionStatus,
    participant_ids: list[str],
) -> Transaction:
    """创建单笔示例消费，按参与成员均分尾分。"""
    transaction = Transaction(
        transaction_id=new_id(),
        ledger_id=ledger.ledger_id,
        recorder_id=members[0].user_id,
        payer_id=payer_member.user_id,
        payer_member_id=payer_member.member_id,
        category_id=next(
            category.category_id for category in categories if category.name == category_name
        ),
        direction=Direction.EXPENSE,
        amount_cents=amount_cents,
        occurred_at=occurred_at,
        note=note,
        status=status,
        idempotency_key=idempotency_key,
    )
    repos.transactions.add(transaction)
    shares = split_evenly(amount_cents, participant_ids)
    splits = [
        Split(
            split_id=new_id(),
            transaction_id=transaction.transaction_id,
            member_id=member_id,
            share_cents=share_cents,
            ratio=_ratio_text(share_cents, amount_cents),
        )
        for member_id, share_cents in shares
    ]
    repos.transactions.add_splits(transaction.transaction_id, splits)
    transaction.splits = splits
    return transaction


def seed_demo(db: Database) -> SeedResult:
    """播种演示数据，可重复调用；每次返回同一批对象。"""
    repos = RepositorySet.build(db)
    with db.transaction():
        users = _ensure_users(repos)
        owner = users[0]
        ledger = next(
            (
                item
                for item in repos.ledgers.list_for_user(owner.user_id)
                if item.name == DEMO_LEDGER_NAME and item.type is LedgerType.SHARED
            ),
            None,
        )
        if ledger is None:
            ledger = Ledger(
                ledger_id=new_id(),
                name=DEMO_LEDGER_NAME,
                type=LedgerType.SHARED,
                owner_id=owner.user_id,
            )
            repos.ledgers.add(ledger)
        members = _ensure_members(repos, ledger, users)
        categories = _ensure_categories(repos, ledger)

        specs = (
            (
                "seed-travel-food",
                members[0],
                36000,
                "餐饮",
                "古城晚饭",
                TransactionStatus.EFFECTIVE,
            ),
            (
                "seed-travel-traffic",
                members[1],
                12800,
                "交通",
                "机场大巴",
                TransactionStatus.EFFECTIVE,
            ),
            (
                "seed-travel-hotel",
                members[2],
                45000,
                "住宿",
                "洱海边民宿",
                TransactionStatus.PENDING_REVIEW,
            ),
        )
        base_day = today() - timedelta(days=2)
        transactions: list[Transaction] = []
        for index, (key, payer, amount, category_name, note, status) in enumerate(specs):
            existing = _find_transaction(db, repos, key)
            if existing is not None:
                transactions.append(existing)
                continue
            occurred = datetime.combine(base_day + timedelta(days=index), time(12, 0))
            transactions.append(
                _create_transaction(
                    repos,
                    ledger,
                    members,
                    categories,
                    idempotency_key=key,
                    payer_member=payer,
                    amount_cents=amount,
                    category_name=category_name,
                    occurred_at=occurred,
                    note=note,
                    status=status,
                    participant_ids=[member.member_id for member in members],
                )
            )

    return SeedResult(
        users=users,
        ledger=ledger,
        members=members,
        categories=categories,
        transactions=transactions,
    )
