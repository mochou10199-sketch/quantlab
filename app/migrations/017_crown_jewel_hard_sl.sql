BEGIN IMMEDIATE;

ALTER TABLE futures_positions ADD COLUMN hard_stop_price REAL;
ALTER TABLE futures_positions ADD COLUMN exchange_sl_order_id TEXT;

PRAGMA user_version=17;
COMMIT;
