CREATE TABLE IF NOT EXISTS datasets (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, symbol TEXT NOT NULL, market TEXT NOT NULL, currency TEXT NOT NULL, source TEXT NOT NULL, imported_at TEXT NOT NULL, bars TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS datasets_tenant ON datasets(tenant_id,imported_at);
CREATE TABLE IF NOT EXISTS backtests (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, dataset_id TEXT NOT NULL REFERENCES datasets(id), parameters TEXT NOT NULL, report TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS paper_accounts (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT NOT NULL, currency TEXT NOT NULL, initial_cash REAL NOT NULL, cash REAL NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS paper_positions (account_id TEXT NOT NULL REFERENCES paper_accounts(id), symbol TEXT NOT NULL, quantity INTEGER NOT NULL, cost REAL NOT NULL, PRIMARY KEY(account_id,symbol));
CREATE TABLE IF NOT EXISTS paper_orders (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, account_id TEXT NOT NULL REFERENCES paper_accounts(id), dataset_id TEXT NOT NULL REFERENCES datasets(id), idempotency_key TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL, quantity INTEGER NOT NULL, price REAL NOT NULL, fee REAL NOT NULL, filled_at TEXT NOT NULL, price_date TEXT NOT NULL, note TEXT NOT NULL, UNIQUE(tenant_id,account_id,idempotency_key));
PRAGMA user_version = 2;
