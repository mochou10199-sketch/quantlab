CREATE TABLE IF NOT EXISTS paper_equity_snapshots(account_id TEXT NOT NULL REFERENCES paper_accounts(id),observed_at TEXT NOT NULL,equity REAL NOT NULL,cash REAL NOT NULL,market_value REAL NOT NULL,peak_equity REAL NOT NULL,drawdown REAL NOT NULL,PRIMARY KEY(account_id,observed_at));
INSERT OR IGNORE INTO paper_equity_snapshots SELECT id,created_at,initial_cash,initial_cash,0,initial_cash,0 FROM paper_accounts;
PRAGMA user_version=8;
