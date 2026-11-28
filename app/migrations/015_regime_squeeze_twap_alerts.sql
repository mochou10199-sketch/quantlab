BEGIN IMMEDIATE;

ALTER TABLE futures_positions ADD COLUMN funding_accrued REAL NOT NULL DEFAULT 0.0;
ALTER TABLE futures_positions ADD COLUMN last_funding_slot TEXT;

CREATE TABLE IF NOT EXISTS alert_webhooks (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    channel TEXT NOT NULL,
    url_encrypted TEXT NOT NULL,
    events_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alert_webhooks_tenant ON alert_webhooks(tenant_id, enabled);

CREATE TABLE IF NOT EXISTS alert_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    webhook_id TEXT,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alert_deliveries_tenant ON alert_deliveries(tenant_id, id DESC);

CREATE TABLE IF NOT EXISTS twap_plans (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    venue TEXT NOT NULL,
    account_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    action TEXT NOT NULL,
    total_quantity REAL NOT NULL,
    filled_quantity REAL NOT NULL DEFAULT 0.0,
    slices_total INTEGER NOT NULL,
    slices_done INTEGER NOT NULL DEFAULT 0,
    interval_seconds INTEGER NOT NULL DEFAULT 15,
    max_slippage_bps REAL NOT NULL DEFAULT 25.0,
    reference_price REAL NOT NULL DEFAULT 0.0,
    leverage INTEGER,
    status TEXT NOT NULL DEFAULT 'active',
    next_run_at REAL NOT NULL DEFAULT 0.0,
    last_note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_twap_plans_tenant_status ON twap_plans(tenant_id, status, created_at DESC);

CREATE TRIGGER IF NOT EXISTS immutable_alert_webhooks_workspace BEFORE UPDATE OF tenant_id ON alert_webhooks WHEN NEW.tenant_id<>OLD.tenant_id BEGIN SELECT RAISE(ABORT,'workspace ownership is immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_alert_deliveries_workspace BEFORE UPDATE OF tenant_id ON alert_deliveries WHEN NEW.tenant_id<>OLD.tenant_id BEGIN SELECT RAISE(ABORT,'workspace ownership is immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_twap_plans_workspace BEFORE UPDATE OF tenant_id ON twap_plans WHEN NEW.tenant_id<>OLD.tenant_id BEGIN SELECT RAISE(ABORT,'workspace ownership is immutable'); END;

CREATE TRIGGER IF NOT EXISTS isolate_twap_paper_insert BEFORE INSERT ON twap_plans WHEN NEW.venue='paper' AND NOT EXISTS(SELECT 1 FROM paper_accounts WHERE id=NEW.account_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;
CREATE TRIGGER IF NOT EXISTS isolate_twap_futures_insert BEFORE INSERT ON twap_plans WHEN NEW.venue='futures' AND NOT EXISTS(SELECT 1 FROM futures_accounts WHERE id=NEW.account_id AND tenant_id=NEW.tenant_id) BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;
CREATE TRIGGER IF NOT EXISTS isolate_twap_qmt_insert BEFORE INSERT ON twap_plans WHEN NEW.venue='qmt' AND NOT EXISTS(SELECT 1 FROM broker_credentials WHERE id=NEW.account_id AND tenant_id=NEW.tenant_id AND provider='miniqmt') BEGIN SELECT RAISE(ABORT,'cross-workspace relationship rejected'); END;

PRAGMA user_version=15;
COMMIT;
