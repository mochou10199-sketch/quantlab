CREATE INDEX IF NOT EXISTS potential_execution_candidates ON potential_results(tenant_id,market,score DESC);
CREATE INDEX IF NOT EXISTS datasets_execution_symbol ON datasets(tenant_id,symbol,currency,imported_at DESC);
PRAGMA user_version=7;
