CREATE TABLE IF NOT EXISTS hk_instruments(symbol TEXT PRIMARY KEY,data TEXT NOT NULL,fetched_at TEXT NOT NULL);
PRAGMA user_version=9;
