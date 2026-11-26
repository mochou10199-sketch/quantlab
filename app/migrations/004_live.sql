CREATE TABLE IF NOT EXISTS dataset_sources (dataset_id TEXT PRIMARY KEY REFERENCES datasets(id),market TEXT NOT NULL,symbol TEXT NOT NULL,source_url TEXT NOT NULL,fetched_at TEXT NOT NULL,content_hash TEXT NOT NULL,error TEXT,checked_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS market_quotes (market TEXT NOT NULL,symbol TEXT NOT NULL,quote TEXT,attempted_at TEXT NOT NULL,error TEXT,PRIMARY KEY(market,symbol));
CREATE TABLE IF NOT EXISTS live_subscriptions (tenant_id TEXT NOT NULL,market TEXT NOT NULL,symbol TEXT NOT NULL,deep INTEGER NOT NULL DEFAULT 0,expires_at REAL NOT NULL,PRIMARY KEY(tenant_id,market,symbol));
PRAGMA user_version=4;
