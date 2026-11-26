"""交易域仓储：类别、收支（含版本与分摊）、审核记录、更正申请。"""

from __future__ import annotations

from datetime import date, timedelta

from ..core.enums import (
    CorrectionType, Direction, RequestStatus, ReviewAction, TargetType, TransactionStatus,
)
from ..core.errors import BusinessError, ErrorCode
from ..domain.readmodel import QueryCondition
from ..domain.refund import CorrectionRequest
from ..domain.transaction import Category, ReviewRecord, Split, Transaction, TransactionVersion
from .db import from_iso, to_iso
from .repositories_base import Repository, as_bool, as_int, as_text

_ORDER_COLUMNS = {
    "occurred_at": "t.occurred_at",
    "amount_cents": "t.amount_cents",
    "created_at": "t.created_at",
    "updated_at": "t.updated_at",
}

def _category_from_row(row: object) -> Category:
    return Category(
        category_id=row["id"], ledger_id=row["ledger_id"], name=row["name"],
        direction=Direction(row["direction"]), icon=as_text(row["icon"]),
        sort_order=as_int(row["sort_order"]), archived=as_bool(row["archived"]),
    )

def _transaction_from_row(row: object) -> Transaction:
    return Transaction(
        transaction_id=row["id"], ledger_id=row["ledger_id"],
        recorder_id=row["recorder_id"], payer_id=row["payer_id"],
        payer_member_id=row["payer_member_id"], category_id=row["category_id"],
        direction=Direction(row["direction"]), amount_cents=as_int(row["amount_cents"]),
        occurred_at=from_iso(row["occurred_at"]), note=as_text(row["note"]),
        status=TransactionStatus(row["status"]),
        current_version_no=as_int(row["current_version_no"], 1),
        idempotency_key=row["idempotency_key"], version=as_int(row["version"], 1),
        created_at=from_iso(row["created_at"]), updated_at=from_iso(row["updated_at"]),
    )

def _version_from_row(row: object) -> TransactionVersion:
    return TransactionVersion(
        version_id=row["id"], transaction_id=row["transaction_id"],
        version_no=as_int(row["version_no"]), snapshot=row["snapshot"],
        changed_by=row["changed_by"], reason=as_text(row["reason"]),
        created_at=from_iso(row["created_at"]),
    )

def _split_from_row(row: object) -> Split:
    return Split(
        split_id=row["id"],
        transaction_id=row["transaction_id"],
        member_id=row["member_id"],
        share_cents=as_int(row["share_cents"]),
        ratio=as_text(row["ratio"], "1"),
    )

def _review_from_row(row: object) -> ReviewRecord:
    return ReviewRecord(
        review_id=row["id"],
        target_type=TargetType(row["target_type"]),
        target_id=row["target_id"],
        reviewer_id=row["reviewer_id"],
        action=ReviewAction(row["action"]),
        reason=as_text(row["reason"]),
        from_status=row["from_status"],
        to_status=row["to_status"],
        version_no=as_int(row["version_no"], 1),
        created_at=from_iso(row["created_at"]),
    )

def _correction_from_row(row: object) -> CorrectionRequest:
    return CorrectionRequest(
        request_id=row["id"],
        ledger_id=row["ledger_id"],
        target_type=TargetType(row["target_type"]),
        target_id=row["target_id"],
        applicant_id=row["applicant_id"],
        type=CorrectionType(row["type"]),
        reason=row["reason"],
        before_snapshot=as_text(row["before_snapshot"], "{}"),
        after_draft=as_text(row["after_draft"], "{}"),
        status=RequestStatus(row["status"]),
        reviewer_id=row["reviewer_id"],
        reviewed_at=from_iso(row["reviewed_at"]),
        created_at=from_iso(row["created_at"]),
    )

class CategoryRepository(Repository):
    """类别仓储，(ledger_id, name, direction) 唯一。"""

    def add(self, category: Category) -> None:
        with self.guard("同账本同方向下类别名称重复", "name"):
            self.insert(
                "categories",
                {
                    "id": category.category_id,
                    "ledger_id": category.ledger_id,
                    "name": category.name,
                    "direction": str(category.direction),
                    "icon": category.icon,
                    "sort_order": category.sort_order,
                    "archived": int(category.archived),
                },
            )

    def by_id(self, category_id: str) -> Category | None:
        row = self.db.fetchone("SELECT * FROM categories WHERE id = ?", (category_id,))
        return _category_from_row(row) if row else None

    def list_by_ledger(
        self,
        ledger_id: str,
        direction: Direction | str | None = None,
        include_archived: bool = False,
    ) -> list[Category]:
        sql = "SELECT * FROM categories WHERE ledger_id = ?"
        params: list[object] = [ledger_id]
        if direction is not None:
            sql += " AND direction = ?"
            params.append(str(direction))
        if not include_archived:
            sql += " AND archived = 0"
        sql += " ORDER BY sort_order, name, id"
        return [_category_from_row(row) for row in self.db.fetchall(sql, params)]

class TransactionRepository(Repository):
    """收支仓储，带分页、排序、条件过滤与版本冲突检测。"""

    def add(self, transaction: Transaction) -> None:
        with self.guard("收支标识或幂等键重复", "idempotency_key"):
            self.insert(
                "transactions",
                {
                    "id": transaction.transaction_id,
                    "ledger_id": transaction.ledger_id,
                    "recorder_id": transaction.recorder_id,
                    "payer_id": transaction.payer_id,
                    "payer_member_id": transaction.payer_member_id,
                    "category_id": transaction.category_id,
                    "direction": str(transaction.direction),
                    "amount_cents": transaction.amount_cents,
                    "occurred_at": to_iso(transaction.occurred_at),
                    "note": transaction.note,
                    "status": str(transaction.status),
                    "current_version_no": transaction.current_version_no,
                    "idempotency_key": transaction.idempotency_key,
                    "version": transaction.version,
                    "created_at": to_iso(transaction.created_at),
                    "updated_at": to_iso(transaction.updated_at),
                },
            )

    def by_id(self, transaction_id: str, with_splits: bool = False) -> Transaction | None:
        row = self.db.fetchone("SELECT * FROM transactions WHERE id = ?", (transaction_id,))
        if not row:
            return None
        transaction = _transaction_from_row(row)
        if with_splits:
            transaction.splits = self.splits(transaction_id)
        return transaction

    def update(self, transaction: Transaction, expected_version: int) -> None:
        new_version = self.update_versioned(
            "transactions",
            transaction.transaction_id,
            expected_version,
            {
                "payer_id": transaction.payer_id,
                "payer_member_id": transaction.payer_member_id,
                "category_id": transaction.category_id,
                "direction": str(transaction.direction),
                "amount_cents": transaction.amount_cents,
                "occurred_at": to_iso(transaction.occurred_at),
                "note": transaction.note,
                "status": str(transaction.status),
                "current_version_no": transaction.current_version_no,
                "updated_at": to_iso(transaction.updated_at),
            },
        )
        transaction.version = new_version

    def list(
        self,
        ledger_id: str,
        condition: QueryCondition | None = None,
        status: TransactionStatus | str | None = None,
        limit: int | None = None,
        offset: int = 0,
        order_by: str = "occurred_at",
        descending: bool = True,
    ) -> list[Transaction]:
        """按账本查询收支，支持状态、时间区间、成员、类别、金额与关键字过滤。"""
        if order_by not in _ORDER_COLUMNS:
            raise BusinessError(ErrorCode.E_VALIDATION, "不支持的排序字段", "order_by")
        if offset < 0:
            raise BusinessError(ErrorCode.E_VALIDATION, "偏移量不能为负", "offset")
        if limit is not None and limit <= 0:
            raise BusinessError(ErrorCode.E_VALIDATION, "分页大小必须为正", "limit")

        clauses = ["t.ledger_id = :ledger_id"]
        params: dict[str, object] = {"ledger_id": ledger_id}
        if status is not None:
            clauses.append("t.status = :status")
            params["status"] = str(status)

        if condition is not None:
            if condition.direction is not None:
                clauses.append("t.direction = :direction")
                params["direction"] = str(condition.direction)
            if condition.category_ids:
                keys = []
                for index, category_id in enumerate(condition.category_ids):
                    key = f"category_{index}"
                    keys.append(f":{key}")
                    params[key] = category_id
                clauses.append(f"t.category_id IN ({', '.join(keys)})")
            if condition.member_ids:
                keys = []
                for index, member_id in enumerate(condition.member_ids):
                    key = f"member_{index}"
                    keys.append(f":{key}")
                    params[key] = member_id
                clauses.append(
                    "EXISTS (SELECT 1 FROM splits s WHERE s.transaction_id = t.id "
                    f"AND s.member_id IN ({', '.join(keys)}))"
                )
            if condition.date_from:
                clauses.append("t.occurred_at >= :occurred_from")
                params["occurred_from"] = f"{condition.date_from.isoformat()}T00:00:00"
            if condition.date_to:
                next_day = condition.date_to + timedelta(days=1)
                clauses.append("t.occurred_at < :occurred_to")
                params["occurred_to"] = f"{next_day.isoformat()}T00:00:00"
            if condition.amount_min_cents is not None:
                clauses.append("t.amount_cents >= :amount_min")
                params["amount_min"] = condition.amount_min_cents
            if condition.amount_max_cents is not None:
                clauses.append("t.amount_cents <= :amount_max")
                params["amount_max"] = condition.amount_max_cents
            if condition.keyword:
                clauses.append("t.note LIKE :keyword")
                params["keyword"] = f"%{condition.keyword}%"

        direction_sql = "DESC" if descending else "ASC"
        sql = (
            "SELECT t.* FROM transactions t WHERE "
            + " AND ".join(clauses)
            + f" ORDER BY {_ORDER_COLUMNS[order_by]} {direction_sql}, t.id {direction_sql}"
        )
        if limit is not None:
            sql += " LIMIT :limit OFFSET :offset"
            params["limit"] = limit
            params["offset"] = offset
        elif offset:
            sql += " LIMIT -1 OFFSET :offset"
            params["offset"] = offset
        return [_transaction_from_row(row) for row in self.db.fetchall(sql, params)]

    def add_version(self, version: TransactionVersion) -> None:
        with self.guard("同一版本号不能重复写入", "version_no"):
            self.insert(
                "transaction_versions",
                {
                    "id": version.version_id,
                    "transaction_id": version.transaction_id,
                    "version_no": version.version_no,
                    "snapshot": version.snapshot,
                    "changed_by": version.changed_by,
                    "reason": version.reason,
                    "created_at": to_iso(version.created_at),
                },
            )

    def versions(self, transaction_id: str) -> list[TransactionVersion]:
        rows = self.db.fetchall(
            "SELECT * FROM transaction_versions WHERE transaction_id = ? "
            "ORDER BY version_no, id",
            (transaction_id,),
        )
        return [_version_from_row(row) for row in rows]

    def replace_splits(self, transaction_id: str, splits: list[Split]) -> None:
        """整体替换一条收支的分摊行，供更正与重提使用。"""
        with self.db.transaction():
            self.db.execute("DELETE FROM splits WHERE transaction_id = ?", (transaction_id,))
            self.add_splits(transaction_id, splits)

    def splits(self, transaction_id: str) -> list[Split]:
        rows = self.db.fetchall(
            "SELECT s.* FROM splits s JOIN ledger_members m ON m.id = s.member_id "
            "WHERE s.transaction_id = ? ORDER BY m.join_seq, s.id",
            (transaction_id,),
        )
        return [_split_from_row(row) for row in rows]

    def add_splits(self, transaction_id: str, splits: list[Split]) -> None:
        if not splits:
            return
        for split in splits:
            if split.transaction_id != transaction_id:
                raise BusinessError(
                    ErrorCode.E_VALIDATION, "分摊归属与收支不一致", "transaction_id"
                )
        rows = [
            {
                "id": split.split_id,
                "transaction_id": transaction_id,
                "member_id": split.member_id,
                "share_cents": split.share_cents,
                "ratio": split.ratio,
            }
            for split in splits
        ]
        with self.guard("同一成员不能重复分摊", "member_id"):
            self.db.executemany(
                "INSERT INTO splits (id, transaction_id, member_id, share_cents, ratio) "
                "VALUES (:id, :transaction_id, :member_id, :share_cents, :ratio)",
                rows,
            )

class ReviewRepository(Repository):
    """审核记录仓储。"""

    def add(self, record: ReviewRecord) -> None:
        with self.guard("审核记录标识重复", "review_id"):
            self.insert(
                "review_records",
                {
                    "id": record.review_id,
                    "target_type": str(record.target_type),
                    "target_id": record.target_id,
                    "reviewer_id": record.reviewer_id,
                    "action": str(record.action),
                    "reason": record.reason,
                    "from_status": record.from_status,
                    "to_status": record.to_status,
                    "version_no": record.version_no,
                    "created_at": to_iso(record.created_at),
                },
            )

    def list_by_target(self, target_type: TargetType | str, target_id: str) -> list[ReviewRecord]:
        rows = self.db.fetchall(
            "SELECT * FROM review_records WHERE target_type = ? AND target_id = ? "
            "ORDER BY created_at, id",
            (str(target_type), target_id),
        )
        return [_review_from_row(row) for row in rows]

class CorrectionRepository(Repository):
    """更正申请仓储。"""

    def add(self, request: CorrectionRequest) -> None:
        with self.guard("更正申请标识重复", "request_id"):
            self.insert(
                "corrections",
                {
                    "id": request.request_id,
                    "ledger_id": request.ledger_id,
                    "target_type": str(request.target_type),
                    "target_id": request.target_id,
                    "applicant_id": request.applicant_id,
                    "type": str(request.type),
                    "reason": request.reason,
                    "before_snapshot": request.before_snapshot,
                    "after_draft": request.after_draft,
                    "status": str(request.status),
                    "reviewer_id": request.reviewer_id,
                    "reviewed_at": to_iso(request.reviewed_at),
                    "created_at": to_iso(request.created_at),
                },
            )

    def by_id(self, request_id: str) -> CorrectionRequest | None:
        row = self.db.fetchone("SELECT * FROM corrections WHERE id = ?", (request_id,))
        return _correction_from_row(row) if row else None

    def update(self, request: CorrectionRequest) -> None:
        self.update_plain(
            "corrections",
            request.request_id,
            {
                "reason": request.reason,
                "before_snapshot": request.before_snapshot,
                "after_draft": request.after_draft,
                "status": str(request.status),
                "reviewer_id": request.reviewer_id,
                "reviewed_at": to_iso(request.reviewed_at),
            },
        )

    def list_pending(self, ledger_id: str | None = None) -> list[CorrectionRequest]:
        sql = "SELECT * FROM corrections WHERE status = 'PENDING'"
        params: list[object] = []
        if ledger_id:
            sql += " AND ledger_id = ?"
            params.append(ledger_id)
        sql += " ORDER BY created_at, id"
        return [_correction_from_row(row) for row in self.db.fetchall(sql, params)]
