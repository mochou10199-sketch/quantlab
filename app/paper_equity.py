"""Observed simulator equity only; historical price paths are never reconstructed."""
from datetime import datetime, timezone
import trading_rules as trading

MARKETS={'CNY':'CN','HKD':'HK','USD':'US'}

def observe(db,account):
    identity=account['id'];stamp=datetime.now(timezone.utc);iso=stamp.isoformat()
    previous=db.execute('SELECT * FROM paper_equity_snapshots WHERE account_id=? ORDER BY observed_at DESC LIMIT 1',(identity,)).fetchone()
    peak=max(account['equity'],previous['peak_equity']if previous else account['initial_cash'])
    drawdown=max(0,1-account['equity']/peak)if peak else 0
    if not previous or (stamp-datetime.fromisoformat(previous['observed_at'])).total_seconds()>=60 or previous['cash']!=account['cash']:
        db.execute('INSERT INTO paper_equity_snapshots VALUES(?,?,?,?,?,?,?)',(identity,iso,account['equity'],account['cash'],sum(p['marketValue']for p in account['positions']),peak,drawdown))
    market=MARKETS.get(account['currency']);local_day=trading.local_time(market,stamp).date()if market else stamp.date()
    rows=[dict(r)for r in db.execute('SELECT observed_at,equity,cash,market_value,drawdown FROM paper_equity_snapshots WHERE account_id=? ORDER BY observed_at DESC LIMIT 3000',(identity,))][::-1]
    today=[r for r in rows if (trading.local_time(market,datetime.fromisoformat(r['observed_at'])).date()if market else datetime.fromisoformat(r['observed_at']).date())==local_day]
    aggregate=db.execute('SELECT count(*) AS count,max(drawdown) AS maximum FROM paper_equity_snapshots WHERE account_id=?',(identity,)).fetchone()
    return dict(market=market,marketValue=sum(p['marketValue']for p in account['positions']),capitalUsage=sum(p['marketValue']for p in account['positions'])/account['equity']if account['equity']else 0,
                currentDrawdown=drawdown,maxRecordedDrawdown=max(drawdown,aggregate['maximum']or 0),
                daySnapshotPnl=account['equity']-today[0]['equity']if today else None,dayBaselineAt=today[0]['observed_at']if today else None,
                history=rows,snapshotCount=aggregate['count'],currentObservedAt=iso,
                historyNote='仅记录实际账户估值：读取账户时，间隔满一分钟或现金变化便留存。历史不补造。曲线连接采样点，缺少采样不能还原期间波动。当日盈亏从当天首个采样起算，非完整日收益。')
