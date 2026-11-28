BEGIN IMMEDIATE;

ALTER TABLE futures_positions ADD COLUMN worst_price REAL;

CREATE TABLE IF NOT EXISTS paper_position_excursions (
    account_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    entry_price REAL NOT NULL,
    best_price REAL NOT NULL,
    worst_price REAL NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (account_id, symbol)
);

CREATE TABLE IF NOT EXISTS trade_excursions_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    venue TEXT NOT NULL,
    account_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    entry_price REAL NOT NULL,
    exit_price REAL NOT NULL,
    mfe_pct REAL NOT NULL,
    mae_pct REAL NOT NULL,
    realized_pct REAL NOT NULL,
    closed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_excursions_log_acc ON trade_excursions_log(tenant_id, account_id, id DESC);

CREATE TABLE IF NOT EXISTS futures_arb_pairs (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    strategy_type TEXT NOT NULL,
    leg_a_symbol TEXT NOT NULL,
    leg_a_side TEXT NOT NULL,
    leg_b_symbol TEXT NOT NULL,
    leg_b_side TEXT NOT NULL,
    margin_usdt REAL NOT NULL,
    leverage INTEGER NOT NULL,
    entry_zscore REAL,
    entry_spread REAL,
    target_zscore REAL NOT NULL DEFAULT 0.35,
    stop_zscore REAL NOT NULL DEFAULT 3.6,
    status TEXT NOT NULL DEFAULT 'open',
    note TEXT,
    opened_at TEXT NOT NULL,
    closed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_futures_arb_pairs_acc ON futures_arb_pairs(account_id, status);

CREATE TABLE IF NOT EXISTS macro_blackout_windows (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    title TEXT NOT NULL,
    market_scope TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'high',
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    auto_breakeven INTEGER NOT NULL DEFAULT 1,
    max_leverage_cap INTEGER NOT NULL DEFAULT 3,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_macro_blackout_tenant ON macro_blackout_windows(tenant_id, ends_at DESC);

CREATE TRIGGER IF NOT EXISTS immutable_excursions_workspace BEFORE UPDATE OF tenant_id ON trade_excursions_log WHEN NEW.tenant_id<>OLD.tenant_id BEGIN SELECT RAISE(ABORT,'workspace ownership is immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_arb_pairs_workspace BEFORE UPDATE OF tenant_id ON futures_arb_pairs WHEN NEW.tenant_id<>OLD.tenant_id BEGIN SELECT RAISE(ABORT,'workspace ownership is immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_macro_blackout_workspace BEFORE UPDATE OF tenant_id ON macro_blackout_windows WHEN NEW.tenant_id<>OLD.tenant_id BEGIN SELECT RAISE(ABORT,'workspace ownership is immutable'); END;

CREATE TRIGGER IF NOT EXISTS isolate_arb_pairs_insert BEFORE INSERT ON futures_arb_pairs WHEN NOT EXISTS(SELECT 1 FROM futures_accounts WHERE id=NEW.account_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;

PRAGMA user_version=16;
COMMIT;
