"""仓储层汇总入口：按聚合导出 SQLite 实现，并提供 RepositorySet。

服务层只依赖 RepositorySet 的字段，不直接构造仓储或拼 SQL。
"""

from __future__ import annotations

from dataclasses import dataclass

from .db import Database
from .repositories_base import Repository
from .repositories_budget import BudgetRepository
from .repositories_identity import (
    InvitationRepository,
    LedgerRepository,
    MemberRepository,
    SessionRepository,
    TransferRepository,
    UserRepository,
)
from .repositories_refund import RefundRepository
from .repositories_settlement import SettlementRepository
from .repositories_support import (
    AttachmentRepository,
    IdempotencyRepository,
    OperationLogRepository,
)
from .repositories_transaction import (
    CategoryRepository,
    CorrectionRepository,
    ReviewRepository,
    TransactionRepository,
)


@dataclass(frozen=True)
class RepositorySet:
    """仓储集合，供 AppContext 一次装配后按字段取用。"""

    users: UserRepository
    sessions: SessionRepository
    ledgers: LedgerRepository
    members: MemberRepository
    invitations: InvitationRepository
    transfers: TransferRepository
    categories: CategoryRepository
    transactions: TransactionRepository
    reviews: ReviewRepository
    corrections: CorrectionRepository
    refunds: RefundRepository
    settlements: SettlementRepository
    budgets: BudgetRepository
    logs: OperationLogRepository
    idempotency: IdempotencyRepository
    attachments: AttachmentRepository

    @classmethod
    def build(cls, db: Database) -> "RepositorySet":
        """按同一个数据库连接构造全部仓储。"""
        return cls(
            users=UserRepository(db),
            sessions=SessionRepository(db),
            ledgers=LedgerRepository(db),
            members=MemberRepository(db),
            invitations=InvitationRepository(db),
            transfers=TransferRepository(db),
            categories=CategoryRepository(db),
            transactions=TransactionRepository(db),
            reviews=ReviewRepository(db),
            corrections=CorrectionRepository(db),
            refunds=RefundRepository(db),
            settlements=SettlementRepository(db),
            budgets=BudgetRepository(db),
            logs=OperationLogRepository(db),
            idempotency=IdempotencyRepository(db),
            attachments=AttachmentRepository(db),
        )


__all__ = [
    "AttachmentRepository",
    "BudgetRepository",
    "CategoryRepository",
    "CorrectionRepository",
    "InvitationRepository",
    "IdempotencyRepository",
    "LedgerRepository",
    "MemberRepository",
    "OperationLogRepository",
    "RefundRepository",
    "Repository",
    "RepositorySet",
    "ReviewRepository",
    "SessionRepository",
    "SettlementRepository",
    "TransactionRepository",
    "TransferRepository",
    "UserRepository",
]
