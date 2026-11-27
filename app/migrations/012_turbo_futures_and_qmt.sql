BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS broker_credentials (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    name TEXT NOT NULL,
    mode TEXT NOT NULL,
    config_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_broker_credentials_tenant ON broker_credentials(tenant_id, provider);

CREATE TABLE IF NOT EXISTS futures_accounts (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    mode TEXT NOT NULL,
    credential_id TEXT,
    initial_balance REAL NOT NULL,
    wallet_balance REAL NOT NULL,
    leverage INTEGER NOT NULL DEFAULT 5,
    autopilot_enabled INTEGER NOT NULL DEFAULT 0,
    config_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'stopped',
    high_water REAL,
    day TEXT,
    day_equity REAL,
    last_run REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_futures_accounts_tenant ON futures_accounts(tenant_id);

CREATE TABLE IF NOT EXISTS futures_positions (
    account_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity REAL NOT NULL,
    entry_price REAL NOT NULL,
    leverage INTEGER NOT NULL,
    margin REAL NOT NULL,
    peak_price REAL NOT NULL,
    pyramid_count INTEGER NOT NULL DEFAULT 0,
    opened_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (account_id, symbol)
);

CREATE TABLE IF NOT EXISTS futures_orders (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    client_order_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    position_side TEXT NOT NULL,
    reduce_only INTEGER NOT NULL DEFAULT 0,
    quantity REAL NOT NULL,
    price REAL NOT NULL,
    leverage INTEGER NOT NULL,
    fee REAL NOT NULL,
    realized_pnl REAL NOT NULL DEFAULT 0,
    mode TEXT NOT NULL,
    reason TEXT NOT NULL,
    exchange_order_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_futures_orders_account ON futures_orders(account_id, created_at DESC);

CREATE TABLE IF NOT EXISTS futures_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_futures_events_account ON futures_events(account_id, id DESC);

CREATE TABLE IF NOT EXISTS qmt_mirror_bindings (
    account_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    credential_id TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    scale_ratio REAL NOT NULL DEFAULT 1.0,
    price_mode TEXT NOT NULL DEFAULT 'latest',
    updated_at TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS immutable_broker_credentials_workspace BEFORE UPDATE OF tenant_id ON broker_credentials WHEN NEW.tenant_id<>OLD.tenant_id BEGIN SELECT RAISE(ABORT,'workspace ownership is immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_futures_accounts_workspace BEFORE UPDATE OF tenant_id ON futures_accounts WHEN NEW.tenant_id<>OLD.tenant_id BEGIN SELECT RAISE(ABORT,'workspace ownership is immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_futures_orders_workspace BEFORE UPDATE OF tenant_id ON futures_orders WHEN NEW.tenant_id<>OLD.tenant_id BEGIN SELECT RAISE(ABORT,'workspace ownership is immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_qmt_bindings_workspace BEFORE UPDATE OF tenant_id ON qmt_mirror_bindings WHEN NEW.tenant_id<>OLD.tenant_id BEGIN SELECT RAISE(ABORT,'workspace ownership is immutable'); END;

CREATE TRIGGER IF NOT EXISTS isolate_futures_accounts_cred_insert BEFORE INSERT ON futures_accounts WHEN NEW.credential_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM broker_credentials WHERE id=NEW.credential_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;
CREATE TRIGGER IF NOT EXISTS isolate_futures_accounts_cred_update BEFORE UPDATE ON futures_accounts WHEN NEW.credential_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM broker_credentials WHERE id=NEW.credential_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;
CREATE TRIGGER IF NOT EXISTS isolate_futures_orders_insert BEFORE INSERT ON futures_orders WHEN NOT EXISTS(SELECT 1 FROM futures_accounts WHERE id=NEW.account_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;
CREATE TRIGGER IF NOT EXISTS isolate_futures_orders_update BEFORE UPDATE ON futures_orders WHEN NOT EXISTS(SELECT 1 FROM futures_accounts WHERE id=NEW.account_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;
CREATE TRIGGER IF NOT EXISTS isolate_qmt_bindings_insert BEFORE INSERT ON qmt_mirror_bindings WHEN NOT EXISTS(SELECT 1 FROM paper_accounts WHERE id=NEW.account_id AND tenant_id=NEW.tenant_id) OR NOT EXISTS(SELECT 1 FROM broker_credentials WHERE id=NEW.credential_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;
CREATE TRIGGER IF NOT EXISTS isolate_qmt_bindings_update BEFORE UPDATE ON qmt_mirror_bindings WHEN NOT EXISTS(SELECT 1 FROM paper_accounts WHERE id=NEW.account_id AND tenant_id=NEW.tenant_id) OR NOT EXISTS(SELECT 1 FROM broker_credentials WHERE id=NEW.credential_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;

PRAGMA user_version=12;
COMMIT;
