-- 共享账本 SQLite 建库脚本（架构文档第 5 节）
-- 金额列一律 INTEGER 分；日期与时间列存 ISO 文本；状态列用 CHECK 约束限制取值。

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    phone TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    nickname TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'LOCKED')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token TEXT NOT NULL UNIQUE,
    issued_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    client_info TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS ledgers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('PERSONAL', 'SHARED')),
    owner_id TEXT NOT NULL REFERENCES users(id),
    currency TEXT NOT NULL DEFAULT 'CNY',
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'ARCHIVED')),
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ledgers_owner ON ledgers(owner_id);

CREATE TABLE IF NOT EXISTS ledger_members (
    id TEXT PRIMARY KEY,
    ledger_id TEXT NOT NULL REFERENCES ledgers(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(id),
    role TEXT NOT NULL CHECK (role IN ('OWNER', 'ADMIN', 'MEMBER')),
    status TEXT NOT NULL CHECK (status IN ('INVITED', 'ACTIVE', 'EXITED', 'REMOVED')),
    display_name TEXT NOT NULL DEFAULT '',
    join_seq INTEGER NOT NULL DEFAULT 0,
    joined_at TEXT,
    exited_at TEXT,
    UNIQUE (ledger_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_members_ledger ON ledger_members(ledger_id, join_seq);
CREATE INDEX IF NOT EXISTS idx_members_user ON ledger_members(user_id);

CREATE TABLE IF NOT EXISTS invitations (
    id TEXT PRIMARY KEY,
    ledger_id TEXT NOT NULL REFERENCES ledgers(id) ON DELETE CASCADE,
    inviter_id TEXT NOT NULL REFERENCES users(id),
    invitee_id TEXT REFERENCES users(id),
    phone TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT 'PHONE',
    token TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'ACCEPTED', 'EXPIRED', 'CANCELLED')),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_invitations_ledger ON invitations(ledger_id);

CREATE TABLE IF NOT EXISTS ownership_transfers (
    id TEXT PRIMARY KEY,
    ledger_id TEXT NOT NULL REFERENCES ledgers(id) ON DELETE CASCADE,
    from_user_id TEXT NOT NULL REFERENCES users(id),
    to_user_id TEXT NOT NULL REFERENCES users(id),
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'ACCEPTED', 'REJECTED', 'CANCELLED')),
    requested_at TEXT NOT NULL,
    accepted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_transfers_to ON ownership_transfers(to_user_id, status);

CREATE TABLE IF NOT EXISTS categories (
    id TEXT PRIMARY KEY,
    ledger_id TEXT REFERENCES ledgers(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('EXPENSE', 'INCOME')),
    icon TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
    UNIQUE (ledger_id, name, direction)
);

CREATE TABLE IF NOT EXISTS transactions (
    id TEXT PRIMARY KEY,
    ledger_id TEXT NOT NULL REFERENCES ledgers(id) ON DELETE CASCADE,
    recorder_id TEXT NOT NULL REFERENCES users(id),
    payer_id TEXT NOT NULL REFERENCES users(id),
    payer_member_id TEXT REFERENCES ledger_members(id),
    category_id TEXT REFERENCES categories(id),
    direction TEXT NOT NULL CHECK (direction IN ('EXPENSE', 'INCOME')),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    occurred_at TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (
        status IN ('PENDING_REVIEW', 'EFFECTIVE', 'REJECTED', 'WITHDRAWN', 'VOIDED')
    ),
    current_version_no INTEGER NOT NULL DEFAULT 1,
    idempotency_key TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (ledger_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_transactions_ledger_time ON transactions(ledger_id, occurred_at);
CREATE INDEX IF NOT EXISTS idx_transactions_status ON transactions(status);

CREATE TABLE IF NOT EXISTS transaction_versions (
    id TEXT PRIMARY KEY,
    transaction_id TEXT NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    version_no INTEGER NOT NULL,
    snapshot TEXT NOT NULL,
    changed_by TEXT NOT NULL REFERENCES users(id),
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (transaction_id, version_no)
);

CREATE TABLE IF NOT EXISTS splits (
    id TEXT PRIMARY KEY,
    transaction_id TEXT NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    member_id TEXT NOT NULL REFERENCES ledger_members(id),
    share_cents INTEGER NOT NULL CHECK (share_cents >= 0),
    ratio TEXT NOT NULL DEFAULT '1',
    UNIQUE (transaction_id, member_id)
);
CREATE INDEX IF NOT EXISTS idx_splits_member ON splits(member_id);

CREATE TABLE IF NOT EXISTS review_records (
    id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL CHECK (target_type IN ('TRANSACTION', 'REFUND')),
    target_id TEXT NOT NULL,
    reviewer_id TEXT NOT NULL REFERENCES users(id),
    action TEXT NOT NULL CHECK (
        action IN ('SUBMIT', 'APPROVE', 'REJECT', 'WITHDRAW', 'RESUBMIT', 'CORRECT', 'VOID')
    ),
    reason TEXT NOT NULL DEFAULT '',
    from_status TEXT NOT NULL,
    to_status TEXT NOT NULL,
    version_no INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reviews_target ON review_records(target_type, target_id);

CREATE TABLE IF NOT EXISTS corrections (
    id TEXT PRIMARY KEY,
    ledger_id TEXT NOT NULL REFERENCES ledgers(id) ON DELETE CASCADE,
    target_type TEXT NOT NULL CHECK (target_type IN ('TRANSACTION', 'REFUND')),
    target_id TEXT NOT NULL,
    applicant_id TEXT NOT NULL REFERENCES users(id),
    type TEXT NOT NULL CHECK (type IN ('CORRECT', 'VOID')),
    reason TEXT NOT NULL,
    before_snapshot TEXT NOT NULL DEFAULT '{}',
    after_draft TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'WITHDRAWN')),
    reviewer_id TEXT REFERENCES users(id),
    reviewed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_corrections_status ON corrections(status);
CREATE INDEX IF NOT EXISTS idx_corrections_target ON corrections(target_type, target_id);

CREATE TABLE IF NOT EXISTS refunds (
    id TEXT PRIMARY KEY,
    ledger_id TEXT NOT NULL REFERENCES ledgers(id) ON DELETE CASCADE,
    original_transaction_id TEXT NOT NULL REFERENCES transactions(id),
    payer_id TEXT NOT NULL REFERENCES users(id),
    payer_member_id TEXT REFERENCES ledger_members(id),
    recorder_id TEXT NOT NULL REFERENCES users(id),
    refund_no INTEGER NOT NULL DEFAULT 1 CHECK (refund_no >= 1),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    received_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('PENDING_REVIEW', 'EFFECTIVE', 'REJECTED', 'WITHDRAWN', 'VOIDED')
    ),
    idempotency_key TEXT UNIQUE,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE (original_transaction_id, refund_no)
);
CREATE INDEX IF NOT EXISTS idx_refunds_original ON refunds(original_transaction_id);

CREATE TABLE IF NOT EXISTS refund_allocations (
    id TEXT PRIMARY KEY,
    refund_id TEXT NOT NULL REFERENCES refunds(id) ON DELETE CASCADE,
    member_id TEXT NOT NULL REFERENCES ledger_members(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    refundable_before INTEGER NOT NULL CHECK (refundable_before >= 0),
    UNIQUE (refund_id, member_id)
);

CREATE TABLE IF NOT EXISTS settlements (
    id TEXT PRIMARY KEY,
    ledger_id TEXT NOT NULL REFERENCES ledgers(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (
        status IN ('DRAFT', 'LOCKED', 'PARTIALLY_PAID', 'CLOSED', 'CANCELLED')
    ),
    created_by TEXT NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    locked_at TEXT,
    closed_at TEXT,
    cancel_reason TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_settlements_open
    ON settlements(ledger_id)
    WHERE status IN ('DRAFT', 'LOCKED', 'PARTIALLY_PAID');
CREATE INDEX IF NOT EXISTS idx_settlements_ledger ON settlements(ledger_id, created_at);

CREATE TABLE IF NOT EXISTS settlement_items (
    id TEXT PRIMARY KEY,
    settlement_id TEXT NOT NULL REFERENCES settlements(id) ON DELETE CASCADE,
    from_member_id TEXT NOT NULL REFERENCES ledger_members(id),
    to_member_id TEXT NOT NULL REFERENCES ledger_members(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    basis TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_settlement_items ON settlement_items(settlement_id);

CREATE TABLE IF NOT EXISTS settlement_snapshots (
    id TEXT PRIMARY KEY,
    settlement_id TEXT NOT NULL UNIQUE REFERENCES settlements(id) ON DELETE CASCADE,
    ledger_version INTEGER NOT NULL,
    member_balances TEXT NOT NULL DEFAULT '[]',
    transaction_ids TEXT NOT NULL DEFAULT '[]',
    captured_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS repayments (
    id TEXT PRIMARY KEY,
    settlement_id TEXT NOT NULL REFERENCES settlements(id) ON DELETE CASCADE,
    item_id TEXT NOT NULL REFERENCES settlement_items(id),
    payer_id TEXT NOT NULL REFERENCES ledger_members(id),
    payee_id TEXT NOT NULL REFERENCES ledger_members(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'CONFIRMED', 'WITHDRAWN', 'REJECTED')),
    registered_at TEXT NOT NULL,
    confirmed_at TEXT,
    reject_reason TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT UNIQUE,
    version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_repayments_settlement ON repayments(settlement_id, status);

CREATE TABLE IF NOT EXISTS receipt_confirmations (
    id TEXT PRIMARY KEY,
    repayment_id TEXT NOT NULL UNIQUE REFERENCES repayments(id) ON DELETE CASCADE,
    confirmed_by TEXT NOT NULL REFERENCES users(id),
    confirmed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS balance_adjustments (
    id TEXT PRIMARY KEY,
    ledger_id TEXT NOT NULL REFERENCES ledgers(id) ON DELETE CASCADE,
    type TEXT NOT NULL CHECK (type IN ('REFUND', 'CORRECTION', 'REPAYMENT_FIX')),
    original_ref_type TEXT NOT NULL DEFAULT '',
    original_ref_id TEXT NOT NULL DEFAULT '',
    from_member_id TEXT NOT NULL REFERENCES ledger_members(id),
    to_member_id TEXT NOT NULL REFERENCES ledger_members(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'CONFIRMED', 'REJECTED', 'SETTLED')),
    requested_by TEXT REFERENCES users(id),
    confirmed_by TEXT REFERENCES users(id),
    confirmed_at TEXT,
    reject_reason TEXT NOT NULL DEFAULT '',
    settlement_id TEXT REFERENCES settlements(id),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_adjustments_ledger ON balance_adjustments(ledger_id, status);

CREATE TABLE IF NOT EXISTS budgets (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL CHECK (scope IN ('PERSONAL', 'SHARED', 'CATEGORY', 'ACTIVITY')),
    owner_id TEXT REFERENCES users(id),
    ledger_id TEXT REFERENCES ledgers(id) ON DELETE CASCADE,
    category_id TEXT REFERENCES categories(id),
    period_type TEXT NOT NULL CHECK (period_type IN ('MONTH', 'DATE_RANGE')),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_budgets_ledger ON budgets(ledger_id, enabled);

CREATE TABLE IF NOT EXISTS budget_periods (
    id TEXT PRIMARY KEY,
    budget_id TEXT NOT NULL REFERENCES budgets(id) ON DELETE CASCADE,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    used_cents INTEGER NOT NULL DEFAULT 0 CHECK (used_cents >= 0),
    alert80_at TEXT,
    alert100_at TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE (budget_id, start_date, end_date)
);

CREATE TABLE IF NOT EXISTS budget_alerts (
    id TEXT PRIMARY KEY,
    period_id TEXT NOT NULL REFERENCES budget_periods(id) ON DELETE CASCADE,
    threshold INTEGER NOT NULL CHECK (threshold IN (80, 100)),
    triggered_at TEXT NOT NULL,
    consumed_cents INTEGER NOT NULL CHECK (consumed_cents >= 0),
    UNIQUE (period_id, threshold)
);

CREATE TABLE IF NOT EXISTS operation_logs (
    id TEXT PRIMARY KEY,
    actor_id TEXT NOT NULL REFERENCES users(id),
    ledger_id TEXT REFERENCES ledgers(id) ON DELETE CASCADE,
    action TEXT NOT NULL,
    target_type TEXT NOT NULL DEFAULT '',
    target_id TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL DEFAULT 'SUCCESS',
    before TEXT,
    after TEXT,
    reason TEXT NOT NULL DEFAULT '',
    trace_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logs_ledger_time ON operation_logs(ledger_id, created_at);
CREATE INDEX IF NOT EXISTS idx_logs_actor ON operation_logs(actor_id);

CREATE TABLE IF NOT EXISTS idempotency_records (
    scope TEXT NOT NULL,
    request_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    result_ref TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (scope, request_key)
);

CREATE TABLE IF NOT EXISTS attachments (
    id TEXT PRIMARY KEY,
    owner_type TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    object_key TEXT NOT NULL,
    mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
    size INTEGER NOT NULL CHECK (size >= 0),
    uploaded_by TEXT NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attachments_owner ON attachments(owner_type, owner_id);
