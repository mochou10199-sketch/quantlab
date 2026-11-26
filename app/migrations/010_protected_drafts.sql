CREATE TABLE IF NOT EXISTS protected_drafts(tenant_id TEXT NOT NULL,key TEXT NOT NULL,value TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(tenant_id,key));
PRAGMA user_version=10;
