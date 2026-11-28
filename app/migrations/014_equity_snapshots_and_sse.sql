BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS futures_equity_snapshots (
    account_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    equity REAL NOT NULL,
    wallet_balance REAL NOT NULL,
    unrealized_pnl REAL NOT NULL,
    peak_equity REAL NOT NULL,
    drawdown REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_futures_equity_acc_obs ON futures_equity_snapshots(account_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS idx_paper_equity_acc_obs ON paper_equity_snapshots(account_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS idx_paper_orders_acc_sym ON paper_orders(account_id, symbol);

PRAGMA user_version=14;
COMMIT;
