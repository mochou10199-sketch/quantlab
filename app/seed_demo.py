"""Create an empty local login only. Synthetic business data is prohibited."""
import sys
from pathlib import Path
from server import Store, now, uid, password_hash
if __name__=='__main__':
    database=sys.argv[1]if len(sys.argv)>1 else str(Path(__file__).resolve().parents[1]/'runtime'/'quant.db')
    store=Store(database)
    with store.db()as db:
        if not db.execute("SELECT 1 FROM users WHERE username='demo'").fetchone():
            db.execute('INSERT INTO users VALUES (?,?,?,?,?)',(uid('usr'),'demo',password_hash('DemoWorkspace2026!'),uid('tenant'),now()))
    print('本地账户 demo 已可用；不生成行情、回测、模拟订单或演示项目。')
