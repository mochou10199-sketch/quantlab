CREATE TABLE IF NOT EXISTS paper_autopilot(account_id TEXT PRIMARY KEY REFERENCES paper_accounts(id),tenant_id TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 0,config TEXT NOT NULL,high_water REAL,day TEXT,day_equity REAL,last_run REAL NOT NULL DEFAULT 0,status TEXT NOT NULL DEFAULT 'stopped',updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS paper_auto_events(id INTEGER PRIMARY KEY AUTOINCREMENT,account_id TEXT NOT NULL REFERENCES paper_accounts(id),created_at TEXT NOT NULL,kind TEXT NOT NULL,message TEXT NOT NULL,detail TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS paper_auto_events_account ON paper_auto_events(account_id,id DESC);
CREATE TABLE IF NOT EXISTS paper_auto_peaks(account_id TEXT NOT NULL REFERENCES paper_accounts(id),symbol TEXT NOT NULL,peak REAL NOT NULL,PRIMARY KEY(account_id,symbol));
PRAGMA user_version=6;
