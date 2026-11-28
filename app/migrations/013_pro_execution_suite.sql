BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS paper_conditional_orders (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    market TEXT NOT NULL,
    symbol TEXT NOT NULL,
    order_type TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    trigger_price REAL NOT NULL,
    secondary_price REAL,
    oco_group TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    note TEXT,
    triggered_order_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_paper_cond_account ON paper_conditional_orders(account_id, status);
CREATE INDEX IF NOT EXISTS idx_paper_cond_market ON paper_conditional_orders(market, status);

CREATE TABLE IF NOT EXISTS paper_scale_outs (
    account_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    stage INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (account_id, symbol)
);

ALTER TABLE futures_positions ADD COLUMN scale_out_stage INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS futures_conditional_orders (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    order_type TEXT NOT NULL,
    action TEXT NOT NULL,
    trigger_price REAL NOT NULL,
    margin_usdt REAL,
    leverage INTEGER,
    oco_group TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_futures_cond_account ON futures_conditional_orders(account_id, status);

CREATE TRIGGER IF NOT EXISTS immutable_paper_cond_workspace BEFORE UPDATE OF tenant_id ON paper_conditional_orders WHEN NEW.tenant_id<>OLD.tenant_id BEGIN SELECT RAISE(ABORT,'workspace ownership is immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_futures_cond_workspace BEFORE UPDATE OF tenant_id ON futures_conditional_orders WHEN NEW.tenant_id<>OLD.tenant_id BEGIN SELECT RAISE(ABORT,'workspace ownership is immutable'); END;

CREATE TRIGGER IF NOT EXISTS isolate_paper_cond_insert BEFORE INSERT ON paper_conditional_orders WHEN NOT EXISTS(SELECT 1 FROM paper_accounts WHERE id=NEW.account_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;
CREATE TRIGGER IF NOT EXISTS isolate_paper_cond_update BEFORE UPDATE ON paper_conditional_orders WHEN NOT EXISTS(SELECT 1 FROM paper_accounts WHERE id=NEW.account_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;
CREATE TRIGGER IF NOT EXISTS isolate_futures_cond_insert BEFORE INSERT ON futures_conditional_orders WHEN NOT EXISTS(SELECT 1 FROM futures_accounts WHERE id=NEW.account_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;
CREATE TRIGGER IF NOT EXISTS isolate_futures_cond_update BEFORE UPDATE ON futures_conditional_orders WHEN NOT EXISTS(SELECT 1 FROM futures_accounts WHERE id=NEW.account_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;

PRAGMA user_version=13;
COMMIT;
