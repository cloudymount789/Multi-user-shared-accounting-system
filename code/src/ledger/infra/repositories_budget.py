"""预算仓储：预算、周期与阈值提醒。"""

from __future__ import annotations

from datetime import date

from ..core.enums import BudgetScope, PeriodType
from ..domain.budget import Budget, BudgetAlert, BudgetPeriod
from .db import from_date_iso, from_iso, to_date_iso, to_iso
from .repositories_base import Repository, as_bool, as_int


def _budget_from_row(row: object) -> Budget:
    return Budget(
        budget_id=row["id"],
        scope=BudgetScope(row["scope"]),
        period_type=PeriodType(row["period_type"]),
        amount_cents=as_int(row["amount_cents"]),
        start_date=from_date_iso(row["start_date"]),
        end_date=from_date_iso(row["end_date"]),
        owner_id=row["owner_id"],
        ledger_id=row["ledger_id"],
        category_id=row["category_id"],
        enabled=as_bool(row["enabled"]),
        version=as_int(row["version"], 1),
        created_at=from_iso(row["created_at"]),
    )


def _period_from_row(row: object) -> BudgetPeriod:
    return BudgetPeriod(
        period_id=row["id"],
        budget_id=row["budget_id"],
        start_date=from_date_iso(row["start_date"]),
        end_date=from_date_iso(row["end_date"]),
        used_cents=as_int(row["used_cents"]),
        alert80_at=from_iso(row["alert80_at"]),
        alert100_at=from_iso(row["alert100_at"]),
        version=as_int(row["version"], 1),
    )


def _alert_from_row(row: object) -> BudgetAlert:
    return BudgetAlert(
        alert_id=row["id"],
        period_id=row["period_id"],
        threshold=as_int(row["threshold"]),
        triggered_at=from_iso(row["triggered_at"]),
        consumed_cents=as_int(row["consumed_cents"]),
    )


class BudgetRepository(Repository):
    """预算仓储，周期 (budget_id, start_date, end_date) 唯一。"""

    def add(self, budget: Budget) -> None:
        with self.guard("预算标识重复", "budget_id"):
            self.insert(
                "budgets",
                {
                    "id": budget.budget_id,
                    "scope": str(budget.scope),
                    "owner_id": budget.owner_id,
                    "ledger_id": budget.ledger_id,
                    "category_id": budget.category_id,
                    "period_type": str(budget.period_type),
                    "amount_cents": budget.amount_cents,
                    "start_date": to_date_iso(budget.start_date),
                    "end_date": to_date_iso(budget.end_date),
                    "enabled": int(budget.enabled),
                    "version": budget.version,
                    "created_at": to_iso(budget.created_at),
                },
            )

    def by_id(self, budget_id: str) -> Budget | None:
        row = self.db.fetchone("SELECT * FROM budgets WHERE id = ?", (budget_id,))
        return _budget_from_row(row) if row else None

    def update(self, budget: Budget, expected_version: int) -> None:
        new_version = self.update_versioned(
            "budgets",
            budget.budget_id,
            expected_version,
            {
                "amount_cents": budget.amount_cents,
                "start_date": to_date_iso(budget.start_date),
                "end_date": to_date_iso(budget.end_date),
                "enabled": int(budget.enabled),
            },
        )
        budget.version = new_version

    def list_by_ledger(self, ledger_id: str, enabled_only: bool = False) -> list[Budget]:
        sql = "SELECT * FROM budgets WHERE ledger_id = ?"
        params: list[object] = [ledger_id]
        if enabled_only:
            sql += " AND enabled = 1"
        sql += " ORDER BY created_at DESC, id"
        return [_budget_from_row(row) for row in self.db.fetchall(sql, params)]

    def period_for(self, budget_id: str, start_date: date) -> BudgetPeriod | None:
        """返回包含指定日期的预算周期。"""
        row = self.db.fetchone(
            "SELECT * FROM budget_periods WHERE budget_id = ? "
            "AND start_date <= ? AND end_date >= ? ORDER BY start_date DESC LIMIT 1",
            (budget_id, start_date.isoformat(), start_date.isoformat()),
        )
        return _period_from_row(row) if row else None

    def periods(self, budget_id: str) -> list[BudgetPeriod]:
        rows = self.db.fetchall(
            "SELECT * FROM budget_periods WHERE budget_id = ? ORDER BY start_date, id",
            (budget_id,),
        )
        return [_period_from_row(row) for row in rows]

    def add_period(self, period: BudgetPeriod) -> None:
        with self.guard("同一预算周期已存在", "start_date"):
            self.insert(
                "budget_periods",
                {
                    "id": period.period_id,
                    "budget_id": period.budget_id,
                    "start_date": to_date_iso(period.start_date),
                    "end_date": to_date_iso(period.end_date),
                    "used_cents": period.used_cents,
                    "alert80_at": to_iso(period.alert80_at),
                    "alert100_at": to_iso(period.alert100_at),
                    "version": period.version,
                },
            )

    def update_period(self, period: BudgetPeriod, expected_version: int) -> None:
        new_version = self.update_versioned(
            "budget_periods",
            period.period_id,
            expected_version,
            {
                "used_cents": period.used_cents,
                "alert80_at": to_iso(period.alert80_at),
                "alert100_at": to_iso(period.alert100_at),
            },
        )
        period.version = new_version

    def add_alert(self, alert: BudgetAlert) -> None:
        with self.guard("同周期同阈值已提醒", "threshold"):
            self.insert(
                "budget_alerts",
                {
                    "id": alert.alert_id,
                    "period_id": alert.period_id,
                    "threshold": alert.threshold,
                    "triggered_at": to_iso(alert.triggered_at),
                    "consumed_cents": alert.consumed_cents,
                },
            )

    def alerts(self, period_id: str) -> list[BudgetAlert]:
        rows = self.db.fetchall(
            "SELECT * FROM budget_alerts WHERE period_id = ? ORDER BY threshold",
            (period_id,),
        )
        return [_alert_from_row(row) for row in rows]
