"""应用装配：数据库、仓储、服务与事件总线。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ledger.core.events import DomainEvent, EventBus
from ledger.infra.db import Database
from ledger.infra.repositories import RepositorySet
from ledger.infra.seed import SeedResult, seed_demo
from ledger.services.audit_service import AuditService
from ledger.services.budget_service import BudgetService
from ledger.services.common import AccessGuard
from ledger.services.entry_service import EntryService
from ledger.services.export_service import ExportService
from ledger.services.identity_service import IdentityService
from ledger.services.ledger_service import LedgerService
from ledger.services.query_service import QueryService
from ledger.services.refund_service import RefundService
from ledger.services.review_service import ReviewService
from ledger.services.settlement_service import SettlementService


def default_db_path() -> Path:
    """默认数据库位置，可用环境变量 LEDGER_DB 覆盖。"""
    return Path(os.environ.get("LEDGER_DB", "data/ledger.db"))


@dataclass
class AppContext:
    """一次应用会话的全部依赖。"""

    db: Database
    repos: RepositorySet
    events: EventBus
    guard: AccessGuard
    identity: IdentityService
    ledger: LedgerService
    entry: EntryService
    review: ReviewService
    refund: RefundService
    settlement: SettlementService
    budget: BudgetService
    query: QueryService
    audit: AuditService
    export: ExportService

    def seed(self) -> SeedResult:
        """写入演示数据，重复调用不会重复插入。"""
        return seed_demo(self.db)

    def close(self) -> None:
        self.db.close()


def create_context(db_path: str | Path | None = None, migrate: bool = True) -> AppContext:
    """建库并装配服务；路径为 :memory: 时用于测试与截图。"""
    path = ":memory:" if db_path == ":memory:" else Path(db_path or default_db_path())
    if path != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    db = Database(path)
    if migrate:
        db.migrate()
    repos = RepositorySet.build(db)
    events = EventBus()
    guard = AccessGuard(repos)
    context = AppContext(
        db=db,
        repos=repos,
        events=events,
        guard=guard,
        identity=IdentityService(repos, guard, events),
        ledger=LedgerService(repos, guard, events),
        entry=EntryService(repos, guard, events),
        review=ReviewService(repos, guard, events),
        refund=RefundService(repos, guard, events),
        settlement=SettlementService(repos, guard, events),
        budget=BudgetService(repos, guard, events),
        query=QueryService(repos, guard),
        audit=AuditService(repos, guard),
        export=ExportService(repos, guard, events),
    )

    def refresh_budget(event: DomainEvent) -> None:
        """账目生效或更正后重算预算提醒（M8 订阅 M4/M5 事件）。"""
        ledger_id = event.payload.get("ledger_id")
        if isinstance(ledger_id, str) and ledger_id:
            context.budget.evaluate_system(ledger_id, date.today())

    for event_type in ("TransactionApproved", "TransactionCorrected", "RefundEffective"):
        events.subscribe(event_type, refresh_budget)
    return context
