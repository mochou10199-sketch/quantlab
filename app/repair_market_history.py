"""Repair missing cached public history without inventing or padding observations."""
import argparse
import concurrent.futures
import json
import time
from pathlib import Path
from server import Store, APIError
from potential_service import PotentialService
from potential import analyze
from public_data import PublicData, DataUnavailable


def repair(database,report,news_only=False):
    store=Store(database);service=PotentialService(store,APIError);provider=PublicData()
    with store.db()as db:
        targets=[]
        for row in db.execute("SELECT market,symbol,data FROM potential_cache WHERE market='CN'"):
            value=json.loads(row['data'])
            if (not news_only and len((value.get('history')or{}).get('bars')or[])<21) or not value.get('news'):
                targets.append((row['market'],row['symbol'],value['stock'],not bool(value.get('news'))))
    def fetch(target):
        market,symbol,stock,need_news=target;data={};errors=[]
        if not news_only:
            try:data['history']=provider.sina_history(stock)
            except DataUnavailable as exc:errors.append('history: '+str(exc))
        if need_news:
            try:data['news']=provider.eastmoney_news(stock)
            except DataUnavailable as exc:errors.append('news: '+str(exc))
        return market,symbol,data,errors
    results=[]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4)as executor:
        futures=[executor.submit(fetch,target)for target in targets]
        for future in concurrent.futures.as_completed(futures):
            market,symbol,updates,errors=future.result()
            with store.db()as db:
                db.execute('BEGIN IMMEDIATE')
                row=db.execute('SELECT data FROM potential_cache WHERE market=? AND symbol=?',(market,symbol)).fetchone();snapshot=json.loads(row['data'])
                old=(snapshot.get('history')or{}).get('bars')or[];new=(updates.get('history')or{}).get('bars')or[]
                # Never replace a longer history with a truncated fallback, or touch financials.
                if new and (len(new)>len(old) or (len(new)>=len(old)and new[-1]['date']>old[-1]['date'])):snapshot['history']=updates['history']
                if updates.get('news')and not snapshot.get('news'):snapshot['news']=updates['news']
                db.execute('UPDATE potential_cache SET data=?,fetched_at=? WHERE market=? AND symbol=?',(json.dumps(snapshot,ensure_ascii=False),time.time(),market,symbol))
                for tenant in db.execute('SELECT tenant_id FROM potential_results WHERE market=? AND symbol=?',(market,symbol)).fetchall():
                    result=analyze(snapshot,service.events(db,tenant['tenant_id'],market));service.save_result(db,tenant['tenant_id'],market,symbol,result)
                bars=(snapshot.get('history')or{}).get('bars')or[]
                results.append(dict(market=market,symbol=symbol,before=len(old),after=len(bars),lastDate=bars[-1]['date']if bars else None,newsCount=len(snapshot.get('news')or[]),errors=errors))
            if len(results)%20==0:print('Processed %d / %d'%(len(results),len(targets)),flush=True)
    value={'targets':len(targets),'restoredTrend':sum(r['before']<21 and r['after']>=21 for r in results),'remainingShortHistory':sum(r['after']<21 for r in results),'records':sorted(results,key=lambda r:r['symbol'])}
    Path(report).write_text(json.dumps(value,ensure_ascii=False,indent=2));print(json.dumps({k:v for k,v in value.items()if k!='records'}),flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--database',required=True);parser.add_argument('--report',required=True);parser.add_argument('--news-only',action='store_true');args=parser.parse_args();repair(args.database,args.report,args.news_only)
