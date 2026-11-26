CREATE TABLE IF NOT EXISTS paper_cash_pending (
 order_id TEXT PRIMARY KEY REFERENCES paper_orders(id),
 account_id TEXT NOT NULL REFERENCES paper_accounts(id),
 market TEXT NOT NULL, amount REAL NOT NULL CHECK(amount>=0),
 settlement_date TEXT NOT NULL, released_at TEXT
);
CREATE INDEX IF NOT EXISTS paper_cash_pending_account ON paper_cash_pending(account_id, released_at);
PRAGMA user_version = 5;
