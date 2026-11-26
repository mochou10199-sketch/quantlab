"""Provider-only datasets and server-side polling. Source timestamps are never rewritten."""
import hashlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import parse_qs,urlparse
from public_data import DataUnavailable, iso_now
from potential import analyze,date_time
from potential_service import identifier
from quant import parse_csv
from settings import QUOTE_HTTP_WORKERS,QUOTE_INTERVAL_SECONDS
import hk_instruments

class LiveData:
    def __init__(self,potential):
        self.potential=potential;self.store=potential.store;self.provider=potential.provider
        self.last_quotes={};self.last_deep={};self.last_history={};self.last_directories={}
        self.feed_lock=threading.Lock();self.feed_metrics={'attempts':0,'successes':0,'failures':0,'lastAttemptAt':None,'lastSuccessAt':None,'lastSource':'公开行情组合','lastRoundTripMs':None,'lastError':None}
        self.quote_executor=ThreadPoolExecutor(max_workers=QUOTE_HTTP_WORKERS,thread_name_prefix='quote-us')
    def fail(self,status,message):self.potential.fail(status,message)
    def fresh_quote(self,db,market,symbol,require_fresh=False):
        row=db.execute('SELECT * FROM market_quotes WHERE market=? AND symbol=?',(market,symbol)).fetchone()
        if not row or not row['quote']:
            if require_fresh:self.fail(409,'未取得真实报价，请先打开该股票等待自动更新')
            return None
        quote=json.loads(row['quote']);stamp=date_time(quote.get('asOf'));fetched=date_time(quote.get('fetchedAt'));now=datetime.now(timezone.utc)
        fresh=bool(stamp and fetched and 0<=(now-stamp).total_seconds()<=90 and 0<=(now-fetched).total_seconds()<=30 and not row['error'])
        quote.update(attemptedAt=row['attempted_at'],error=row['error'],fresh=fresh,realtimeCertified=False)
        if require_fresh and not fresh:self.fail(409,'报价延迟、休市、断连或超过新鲜度阈值，禁止以旧报价模拟即时成交')
        return quote
    def save_dataset(self,db,tenant,stock,history):
        bars=history.get('ohlcv')or[]
        if len(bars)<2:raise DataUnavailable('数据源未提供完整的真实 OHLCV，不能构造或补齐')
        columns=['date','open','high','low','close','volume']
        raw=','.join(columns)+'\n'+'\n'.join(','.join(str(b[k])for k in columns)for b in bars)
        try:bars=parse_csv(raw)
        except (ValueError,KeyError):raise DataUnavailable('真实 OHLCV 格式非法，未入库')from None
        if bars[-1]['date']>datetime.now(timezone.utc).date().isoformat():raise DataUnavailable('数据源返回未来日线，未入库')
        encoded=json.dumps(bars);digest=hashlib.sha256(encoded.encode()).hexdigest();stamp=iso_now()
        old=db.execute('SELECT d.id FROM datasets d JOIN dataset_sources s ON s.dataset_id=d.id WHERE d.tenant_id=? AND s.market=? AND s.symbol=?',(tenant,stock['market'],stock['symbol'])).fetchone()
        identity=old['id']if old else identifier('data');canonical=stock['market']+':'+stock['symbol'];source=history.get('source')or'Yahoo Finance 公开 OHLCV（未复权；企业行动可能影响回测）'
        if old:db.execute('UPDATE datasets SET bars=?,imported_at=?,source=? WHERE id=?',(encoded,stamp,source,identity))
        else:db.execute('INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?)',(identity,tenant,canonical,stock['market'],stock['currency'],source,stamp,encoded))
        db.execute('INSERT INTO dataset_sources VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(dataset_id) DO UPDATE SET fetched_at=excluded.fetched_at,content_hash=excluded.content_hash,error=NULL,checked_at=excluded.checked_at',(identity,stock['market'],stock['symbol'],history['sourceUrl'],stamp,digest,None,stamp))
        return {'id':identity,'barCount':len(bars),'symbol':canonical,'sourceUrl':history['sourceUrl'],'fetchedAt':stamp}
    def trading_history(self,stock):
        try:return self.provider.yahoo(stock)
        except DataUnavailable:
            if stock['market']=='CN':return self.provider.sina_history(stock)
            raise
    def api(self,handler,db,user,path,body):
        tenant=user['tenant_id'];query=parse_qs(urlparse(handler.path).query)
        if path=='/api/live/status'and handler.command=='GET':
            with self.feed_lock:metrics=dict(self.feed_metrics)
            with self.store.db()as status_db:
                rows=status_db.execute('SELECT market,COUNT(*) AS total,MAX(attempted_at) AS last_attempt,SUM(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END) AS errors FROM market_quotes GROUP BY market').fetchall()
                coverage={r['market']:{'symbols':r['total'],'lastAttemptAt':r['last_attempt'],'errorSymbols':r['errors'] or 0}for r in rows}
            return handler.response(200,dict(mode='public_snapshot',provider='Yahoo Finance / Tencent / Sina public endpoints',connection='internet_http_polling',quoteIntervalSeconds=QUOTE_INTERVAL_SECONDS,quoteTimeoutSeconds=2,usQuoteConcurrency=8,quoteIntervalIsExchangeLatency=False,exchangeDirect=False,exchangeTimestampLatencyMs=None,deepIntervalSeconds=60,financialCheckSeconds=300,guaranteedRealtime=False,feedMetrics=metrics,marketCoverage=coverage,targets=[{'market':'CN','required':'经授权的沪深交易所Level-1/Level-2行情服务及合规线路'},{'market':'HK','required':'HKEX OMD-C Premium/FullTick或获许可的实时行情服务'},{'market':'US','required':'交易所/CTA/UTP授权实时feed或获许可的低延迟供应商'}],note='当前仅为公开互联网快照轮询，不是交易所直连逐笔feed；没有交易所事件时间、序号及端到端时延数据，因此交易所延迟显示为未知。报价HTTP请求设置2秒超时、单次尝试；美股最多8路并发采集。抓取周期不是行情延迟保证。'))
        if path=='/api/live/subscribe'and handler.command=='POST':
            market=self.potential.validate_market(body.get('market'));symbols=body.get('symbols');selected=body.get('selected')
            if not isinstance(symbols,list)or len(symbols)>100 or not all(isinstance(s,str)for s in symbols):self.fail(400,'订阅至多 100 只有效股票')
            symbols=list(dict.fromkeys(symbols+([selected]if isinstance(selected,str)else[])))
            for symbol in symbols:self.potential.stock(db,market,symbol)
            # Each workspace has one current view; renewal extends its lease, navigation stops old work.
            db.execute('DELETE FROM live_subscriptions WHERE tenant_id=?',(tenant,))
            for symbol in symbols:db.execute('INSERT INTO live_subscriptions VALUES (?,?,?,?,?)',(tenant,market,symbol,int(symbol==selected),time.time()+90))
            return handler.response(200,{'ok':True,'symbols':symbols,'quoteIntervalSeconds':QUOTE_INTERVAL_SECONDS})
        if path=='/api/live/datasets'and handler.command=='POST':
            self.store.throttle('live-import:'+user['id'],10)
            stock=self.potential.stock(db,self.potential.validate_market(body.get('market')),body.get('symbol'))
            try:
                history=self.trading_history(stock)
                value=self.save_dataset(db,tenant,stock,history)
            except DataUnavailable as exc:self.fail(503,str(exc))
            return handler.response(201,value)
        self.fail(404,'自动数据接口不存在')
    def refresh_quote(self,stock,supplied=None,batch_attempted=False,attempt_started=None):
        attempt_started=time.monotonic()if attempt_started is None else attempt_started
        key=(stock['market'],stock['symbol']);error=None;quote=None
        try:
            quote=supplied if batch_attempted else self.provider.quote(stock)
            if not quote:raise DataUnavailable('批量报价缺失')
            stamp=date_time(quote.get('asOf'));price=quote.get('price')
            if quote.get('currency')!=stock['currency']or not stamp or stamp>datetime.now(timezone.utc)or not price or price<=0:raise DataUnavailable('源报价时间或价格无效')
        except Exception:
            quote=None
            error='公开行情源暂不可用；保留原报价时间，不标为实时'
        finished=time.monotonic();attempt_iso=iso_now()
        with self.feed_lock:
            self.feed_metrics['attempts']+=1;self.feed_metrics['lastAttemptAt']=attempt_iso
            # attempt_started is captured before the provider call (and before an Asian batch request).
            self.feed_metrics['lastRoundTripMs']=round((finished-attempt_started)*1000,3)
            if quote:
                self.feed_metrics['successes']+=1;self.feed_metrics['lastSuccessAt']=attempt_iso
                self.feed_metrics['lastSource']=quote.get('source')or'公开行情组合';self.feed_metrics['lastError']=None
            else:
                self.feed_metrics['failures']+=1;self.feed_metrics['lastError']=error
        with self.store.db()as db:
            old=db.execute('SELECT quote FROM market_quotes WHERE market=? AND symbol=?',key).fetchone()
            db.execute('INSERT INTO market_quotes VALUES (?,?,?,?,?) ON CONFLICT(market,symbol) DO UPDATE SET quote=excluded.quote,attempted_at=excluded.attempted_at,error=excluded.error',(*key,json.dumps(quote,ensure_ascii=False)if quote else old['quote']if old else None,iso_now(),error))
        # Publish only after the quote transaction commits. Repeated snapshots do not
        # produce duplicate decision events; original source times stay untouched.
        previous=json.loads(old['quote'])if old and old['quote']else{}
        if quote and (quote.get('asOf'),quote.get('price'))!=(previous.get('asOf'),previous.get('price')):
            automatic=getattr(self,'autopilot',None)
            if automatic:automatic.quote_committed(stock['market'])
        if quote:
            with self.store.db()as db:
                row=db.execute('SELECT data FROM potential_cache WHERE market=? AND symbol=?',key).fetchone()
                if row:
                    snapshot=json.loads(row['data']);snapshot['quote']=quote
                    db.execute('UPDATE potential_cache SET data=? WHERE market=? AND symbol=?',(json.dumps(snapshot,ensure_ascii=False),*key))
                    tenants=db.execute('SELECT tenant_id FROM potential_results WHERE market=? AND symbol=?',key).fetchall()
                    for tenant in tenants:self.potential.save_result(db,tenant['tenant_id'],*key,analyze(snapshot,self.potential.events(db,tenant['tenant_id'],key[0])))
        self.last_quotes[key]=attempt_started
    def refresh_directories(self,monotonic):
        # Directories change less often than quotes; hourly refresh is automatic and transactional.
        with self.store.db()as db:
            for market in ('CN','HK','US'):
                if monotonic-self.last_directories.get(market,-10000)<3600:continue
                universe=db.execute('SELECT synced_at FROM market_universes WHERE market=?',(market,)).fetchone()
                synced=date_time(universe['synced_at'])if universe else None
                if synced and time.time()-synced.timestamp()<3600:continue
                active=db.execute("SELECT 1 FROM potential_jobs WHERE market=? AND kind='sync' AND status IN ('running','queued')",(market,)).fetchone()
                if not active:db.execute('INSERT INTO potential_jobs (id,tenant_id,market,kind,status,symbols,total,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)',(identifier('scan'),'system',market,'sync','queued','[]',0,iso_now(),iso_now()))
                self.last_directories[market]=monotonic
    def process_cycle(self,quotes_only=False,maintenance_only=False):
        now=time.time();monotonic=time.monotonic()
        if not quotes_only:self.refresh_directories(monotonic)
        with self.store.db()as db:
            subscriptions=[dict(r)for r in db.execute('SELECT l.*,s.name,s.exchange,s.currency,s.sector,s.source FROM live_subscriptions l JOIN market_stocks s ON s.market=l.market AND s.symbol=l.symbol WHERE l.expires_at>?',(now,))]
            datasets=[dict(r)for r in db.execute('SELECT ds.*,d.tenant_id,s.name,s.exchange,s.currency,s.sector,s.source FROM dataset_sources ds JOIN datasets d ON d.id=ds.dataset_id JOIN market_stocks s ON s.market=ds.market AND s.symbol=ds.symbol')]
        automatic=getattr(self,'autopilot',None)
        auto_targets=automatic.watches()if automatic and not maintenance_only else []
        targets={ (s['market'],s['symbol']):s for s in subscriptions+datasets+auto_targets }
        # One refresh per source symbol, shared across workspaces. No fake replacement on failure.
        due=[]if maintenance_only else[s for key,s in targets.items()if monotonic-self.last_quotes.get(key,-1000)>=QUOTE_INTERVAL_SECONDS]
        asian=[s for s in due if s['market']in ('CN','HK')]
        for start in range(0,len(asian),100):
            chunk=asian[start:start+100]
            try:quotes=self.provider.batch_quotes(chunk)
            except Exception:quotes={}
            for stock in chunk:self.refresh_quote(stock,quotes.get((stock['market'],stock['symbol'])),True,attempt_started=monotonic)
        us_due=[stock for stock in due if stock['market']=='US']
        if us_due:list(self.quote_executor.map(self.refresh_quote,us_due))
        if quotes_only:return
        for sub in subscriptions:
            key=(sub['market'],sub['symbol'])
            if not sub['deep']or monotonic-self.last_deep.get(key,-1000)<60:continue
            with self.store.db()as db:row=db.execute('SELECT data FROM potential_cache WHERE market=? AND symbol=?',key).fetchone()
            try:
                snapshot=self.provider.snapshot(sub,json.loads(row['data'])if row else None)
                snapshot['stock']={k:sub[k]for k in ('market','symbol','name','exchange','currency','sector','source')}
                with self.store.db()as db:
                    db.execute('INSERT INTO potential_cache VALUES (?,?,?,?) ON CONFLICT(market,symbol) DO UPDATE SET data=excluded.data,fetched_at=excluded.fetched_at',(*key,json.dumps(snapshot,ensure_ascii=False),time.time()))
                    for tenant in {s['tenant_id']for s in subscriptions if s['deep']and(s['market'],s['symbol'])==key}:self.potential.save_result(db,tenant,*key,analyze(snapshot,self.potential.events(db,tenant,key[0])))
            except Exception:pass
            self.last_deep[key]=time.monotonic()
        histories={}
        for dataset in datasets:
            identity=dataset['dataset_id'];key=(dataset['market'],dataset['symbol'])
            if monotonic-self.last_history.get(identity,-1000)<60:continue
            try:
                if key not in histories:histories[key]=self.trading_history(dataset)
                with self.store.db()as db:self.save_dataset(db,dataset['tenant_id'],dataset,histories[key])
            except Exception:
                with self.store.db()as db:db.execute('UPDATE dataset_sources SET error=?,checked_at=? WHERE dataset_id=?',('真实日线更新失败，旧日线时间保留',iso_now(),identity))
            self.last_history[identity]=time.monotonic()
    def start(self,stop):
        hk_instruments.start(self.store,stop)
        def work():
            while not stop.is_set():
                started=time.monotonic()
                try:self.process_cycle(quotes_only=True)
                except Exception:pass
                stop.wait(max(.05,QUOTE_INTERVAL_SECONDS-(time.monotonic()-started)))
        def maintenance():
            while not stop.is_set():
                try:self.process_cycle(maintenance_only=True)
                except Exception:pass
                stop.wait(1)
        threading.Thread(target=work,daemon=True).start()
        threading.Thread(target=maintenance,daemon=True).start()
