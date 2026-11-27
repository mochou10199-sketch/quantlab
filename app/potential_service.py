import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from public_data import PublicData, MARKETS, DataUnavailable, iso_now
from potential import directional_outlook, technical_observation, analyze, date_time


def identifier(prefix):return prefix+'_'+uuid.uuid4().hex

class PotentialService:
    def __init__(self,store,error_type):
        self.store,self.error_type=store,error_type
        self.provider=PublicData()
        self.wakeup=threading.Event()
        self.scan_executor=ThreadPoolExecutor(max_workers=6,thread_name_prefix='potential-scan')
        self._ai_rank_cache={}

    def ai_rankings_map(self,market):
        rk_file=Path(__file__).resolve().parent.parent/'runtime'/'ai_models'/f'rankings_{market.upper()}.json'
        if not rk_file.exists():
            return {},0,None
        try:
            mtime=rk_file.stat().st_mtime
            cached=self._ai_rank_cache.get(market)
            if cached and cached[0]==mtime:
                return cached[1],cached[2],cached[3]
            payload=json.loads(rk_file.read_text(encoding='utf-8'))
            items=payload.get('rankings') or []
            total=int(payload.get('totalRanked') or len(items))
            as_of=payload.get('asOfDate')
            mapping={it['symbol']:{'rank':it['rank'],'total':total,'score':it.get('ensembleScore'),'lgbmPred':it.get('lgbmPred'),'asOfDate':as_of} for it in items if it.get('symbol')}
            self._ai_rank_cache[market]=(mtime,mapping,total,as_of)
            return mapping,total,as_of
        except Exception:
            return {},0,None

    def fail(self,status,message):raise self.error_type(status,message)

    def validate_market(self,value):
        if value not in MARKETS:self.fail(400,'请选择有效的股票市场')
        return value

    def stock(self,db,market,symbol):
        row=db.execute('SELECT * FROM market_stocks WHERE market=? AND symbol=?',(market,symbol)).fetchone()
        if not row:self.fail(404,'股票不在当前已同步的市场目录中')
        return dict(row)

    def events(self,db,tenant,market):
        return [dict(row)for row in db.execute('SELECT * FROM potential_events WHERE tenant_id=? AND market=? ORDER BY published_at DESC',(tenant,market))]

    def save_result(self,db,tenant,market,symbol,result):
        db.execute('INSERT INTO potential_results VALUES (?,?,?,?,?,?,?) ON CONFLICT(tenant_id,market,symbol) DO UPDATE SET result=excluded.result,score=excluded.score,coverage=excluded.coverage,analyzed_at=excluded.analyzed_at', (tenant,market,symbol,json.dumps(result,ensure_ascii=False),result['score'],result['coverage'],result['analyzedAt']))

    def api(self,handler,db,user,path,body):
        tenant=user['tenant_id'];query=parse_qs(urlparse(handler.path).query);method=handler.command
        if path=='/api/potential/markets' and method=='GET':
            universes={r['market']:dict(r)for r in db.execute('SELECT * FROM market_universes')}
            return handler.response(200,{'markets':[{'id':m,**info,'universe':universes.get(m)}for m,info in MARKETS.items()], 'provider':{'name':'公开数据组合：新浪 / 腾讯 / 东方财富 / Yahoo / NASDAQ Trader','keyRequired':False,'mode':'public','note':'公共页面接口可能延迟、休市、断连或限流；更新时间与报价时间分别标注。'}})
        if path=='/api/potential/stocks' and method=='GET':
            market=self.validate_market(query.get('market',['CN'])[0]);search=query.get('search',[''])[0][:100]
            try:page=max(1,int(query.get('page',['1'])[0]));limit=min(100,max(1,int(query.get('limit',['30'])[0])))
            except ValueError:self.fail(400,'分页参数非法')
            if page>1000:self.fail(400,'分页超出范围')
            sort=query.get('sort',['name'])[0]
            if sort not in ('name','score','coverage','ai'):self.fail(400,'排序字段非法')
            ai_map,ai_total,ai_as_of=self.ai_rankings_map(market)
            # Search wildcards are escaped: text is never SQL syntax.
            search=search.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
            where="s.market=? AND (s.symbol LIKE ? ESCAPE '\\' OR s.name LIKE ? ESCAPE '\\')"
            params=(market,'%'+search+'%','%'+search+'%')
            total=db.execute('SELECT count(*) FROM market_stocks s WHERE '+where,params).fetchone()[0]
            if sort=='ai' and ai_map:
                sym_rows=[r[0] for r in db.execute('SELECT s.symbol FROM market_stocks s WHERE '+where,params).fetchall()]
                sym_rows.sort(key=lambda sym:(0 if sym in ai_map else 1, ai_map[sym]['rank'] if sym in ai_map else 999999, sym))
                page_syms=sym_rows[(page-1)*limit:page*limit]
                if page_syms:
                    placeholders=','.join('?' for _ in page_syms)
                    fetched=db.execute('SELECT s.*,r.result,r.score,r.coverage,r.analyzed_at,q.quote AS live_quote,q.attempted_at,q.error AS quote_error FROM market_stocks s LEFT JOIN market_quotes q ON q.market=s.market AND q.symbol=s.symbol LEFT JOIN potential_results r ON r.market=s.market AND r.symbol=s.symbol AND r.tenant_id=? WHERE s.market=? AND s.symbol IN ('+placeholders+')',(tenant,market,*page_syms)).fetchall()
                    by_sym={r['symbol']:r for r in fetched}
                    rows=[by_sym[sym] for sym in page_syms if sym in by_sym]
                else:
                    rows=[]
            else:
                eff_sort='score' if sort=='ai' else sort
                order={'name':'s.symbol','score':'r.score IS NULL,r.score DESC,s.symbol','coverage':'r.coverage DESC,s.symbol'}[eff_sort]
                rows=db.execute('SELECT s.*,r.result,r.score,r.coverage,r.analyzed_at,q.quote AS live_quote,q.attempted_at,q.error AS quote_error FROM market_stocks s LEFT JOIN market_quotes q ON q.market=s.market AND q.symbol=s.symbol LEFT JOIN potential_results r ON r.market=s.market AND r.symbol=s.symbol AND r.tenant_id=? WHERE '+where+' ORDER BY '+order+' LIMIT ? OFFSET ?',(tenant,*params,limit,(page-1)*limit)).fetchall()
            values=[]
            for row in rows:
                value=dict(row);result=json.loads(value.pop('result'))if row['result']else None
                live_quote=json.loads(value.pop('live_quote'))if row['live_quote']else None
                value.update(label=result['label']if result else '待分析',quote=live_quote or(result.get('quote')if result else None), riskFlags=result.get('riskFlags',[])if result else [],sufficient=result.get('sufficient',False)if result else False)
                q=value.get('quote') or {}
                if value.get('quote_error'):q={**q,'error':value['quote_error']}
                value['outlook']=directional_outlook(result,q)
                value['observation']=technical_observation(result,q)
                value['historyMini']=(result.get('history',[]) if result else [])[-24:]
                value['factorSummary']=[{'key':f['key'],'name':f['name'],'score':f['score']} for f in result.get('factors',[])] if result else []
                value['financialSummary']={k:result.get('financials',{}).get(k) for k in ('reportDate','currency','operatingCashFlow','netIncome','revenue')} if result else {}
                value['aiRank']=ai_map.get(value['symbol'])
                values.append(value)
            return handler.response(200,{'stocks':values,'total':total,'page':page,'limit':limit,'analyzedCount':db.execute('SELECT count(*) FROM potential_results WHERE tenant_id=? AND market=?',(tenant,market)).fetchone()[0],'aiRankedTotal':ai_total,'aiAsOfDate':ai_as_of})
        match=re.fullmatch(r'/api/potential/stocks/([^/]+)/([^/]+)',path)
        if match and method=='GET':
            market=self.validate_market(match[1]);symbol=match[2];stock=self.stock(db,market,symbol)
            try:horizon=int(query.get('horizon',['20'])[0])
            except ValueError:self.fail(400,'预测期限非法')
            cached=db.execute('SELECT data,fetched_at FROM potential_cache WHERE market=? AND symbol=?',(market,symbol)).fetchone()
            if not cached:
                quote_row=db.execute('SELECT quote,error FROM market_quotes WHERE market=? AND symbol=?',(market,symbol)).fetchone()
                quote=json.loads(quote_row['quote']) if quote_row and quote_row['quote'] else None
                if quote:quote['error']=quote_row['error']
                return handler.response(200,{'stock':stock,'analysis':None,'quote':quote,'outlook':directional_outlook(None,quote),'observation':technical_observation(None,quote),'message':'尚未抓取该股真实行情与财报，请开始分析。'})
            snapshot=json.loads(cached['data'])
            q=db.execute('SELECT quote,error FROM market_quotes WHERE market=? AND symbol=?',(market,symbol)).fetchone()
            if q and q['quote']:snapshot['quote']={**json.loads(q['quote']),'error':q['error']}
            if q and q['error']:snapshot.setdefault('warnings',[]).append(q['error'])
            result=analyze(snapshot,self.events(db,tenant,market),horizon=horizon)
            # GET never mutates persisted reports. Ranking represents the last completed scan.
            return handler.response(200,{'stock':stock,'analysis':result,'quote':snapshot.get('quote'),'outlook':directional_outlook(result,snapshot.get('quote')),'observation':technical_observation(result,snapshot.get('quote')),'cachedAt':cached['fetched_at']})
        if path=='/api/potential/jobs':
            if method=='GET':
                rows=[dict(r)for r in db.execute('SELECT * FROM potential_jobs WHERE tenant_id=? ORDER BY created_at DESC LIMIT 12',(tenant,))]
                for row in rows:row.pop('symbols');row.pop('tenant_id')
                return handler.response(200,{'jobs':rows})
            if method=='POST':
                self.store.throttle('potential:'+user['id'],12)
                market=self.validate_market(body.get('market'));kind=body.get('kind','analyze')
                if kind not in ('sync','analyze'):self.fail(400,'任务类型非法')
                db.execute('BEGIN IMMEDIATE')
                replace_page=bool(body.get('replacePage'))and kind=='analyze'and body.get('scope')!='all'
                active=db.execute("SELECT * FROM potential_jobs WHERE tenant_id=? AND market=? AND kind=? AND status IN ('queued','running') ORDER BY created_at LIMIT 1",(tenant,market,kind)).fetchone()
                if active:
                    if replace_page and active['total']<=100:
                        db.execute("UPDATE potential_jobs SET status='cancelled',updated_at=? WHERE id=?",(iso_now(),active['id']))
                    else:
                        self.fail(409,'该市场已有同类任务，请等待完成或停止任务')
                if kind=='sync':symbols=[]
                elif body.get('scope')=='all':
                    universe=db.execute('SELECT * FROM market_universes WHERE market=?',(market,)).fetchone()
                    if not universe or not universe['complete']:self.fail(409,'请先完整同步市场目录，再扫描全部股票')
                    symbols=[r['symbol']for r in db.execute('SELECT symbol FROM market_stocks WHERE market=? ORDER BY symbol',(market,))]
                else:
                    symbols=body.get('symbols')
                    if not isinstance(symbols,list) or not 1<=len(symbols)<=100 or not all(isinstance(s,str)for s in symbols):self.fail(400,'请选择 1–100 只股票或全部市场')
                    symbols=list(dict.fromkeys(symbols))
                    for symbol in symbols:self.stock(db,market,symbol)
                if kind=='analyze'and not symbols:self.fail(409,'市场目录为空')
                identity=identifier('scan');stamp=iso_now()
                db.execute('INSERT INTO potential_jobs (id,tenant_id,market,kind,status,symbols,total,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)',(identity,tenant,market,kind,'queued',json.dumps(symbols),len(symbols),stamp,stamp))
                self.wakeup.set()
                return handler.response(202,{'id':identity,'status':'queued','total':len(symbols)})
        match=re.fullmatch(r'/api/potential/jobs/([^/]+)/cancel',path)
        if match and method=='POST':
            changed=db.execute("UPDATE potential_jobs SET status='cancelled',updated_at=? WHERE id=? AND tenant_id=? AND status IN ('queued','running')",(iso_now(),match[1],tenant)).rowcount
            if not changed:self.fail(404,'不存在可停止的任务')
            return handler.response(200,{'ok':True})
        if path=='/api/potential/events':
            if method=='GET':
                market=self.validate_market(query.get('market',['CN'])[0]);return handler.response(200,{'events':self.events(db,tenant,market)})
            if method=='POST':
                market=self.validate_market(body.get('market'));category=body.get('category','policy');symbol=body.get('symbol','*')
                if category not in ('policy','governance'):self.fail(400,'事件类别非法')
                if symbol!='*':self.stock(db,market,symbol)
                for field,limit in [('title',200),('rationale',2000),('sourceUrl',1500),('publishedAt',50),('expiresAt',50)]:
                    if not isinstance(body.get(field),str)or not body[field].strip()or len(body[field])>limit:self.fail(400,'请填写有效的 '+field)
                parsed=urlparse(body['sourceUrl'])
                if parsed.scheme not in ('https','http')or not parsed.netloc or parsed.username or parsed.password:self.fail(400,'来源链接需为不含凭证的 HTTP(S) 地址')
                published,expires=date_time(body['publishedAt']),date_time(body['expiresAt'])
                if not published or not expires or expires<=published or published>datetime.now(timezone.utc):self.fail(400,'事件发布时间或有效期非法')
                impact=body.get('impact')
                if type(impact)is not int or not -2<=impact<=2:self.fail(400,'影响值必须为 -2…+2 的整数')
                identity=identifier('event')
                db.execute('INSERT INTO potential_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',(identity,tenant,market,symbol,category,body['title'],body['sourceUrl'],published.isoformat(),expires.isoformat(),impact,body['rationale'],iso_now()))
                # Re-evaluate cached reports with private assessments, without re-requesting providers.
                rows=db.execute('SELECT c.symbol,c.data FROM potential_cache c JOIN potential_results r ON r.market=c.market AND r.symbol=c.symbol AND r.tenant_id=? WHERE c.market=?',(tenant,market)).fetchall()
                events=self.events(db,tenant,market)
                for row in rows:
                    if symbol in ('*',row['symbol']):self.save_result(db,tenant,market,row['symbol'],analyze(json.loads(row['data']),events))
                return handler.response(201,{'id':identity})
        self.fail(404,'潜力分析接口不存在')

    def process_one(self):
        with self.store.db()as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT * FROM potential_jobs WHERE status IN ('queued','running') ORDER BY CASE WHEN kind='sync' THEN 0 WHEN kind='analyze' THEN 1 ELSE 2 END, CASE WHEN kind='analyze' THEN '' ELSE created_at END ASC, created_at DESC LIMIT 1").fetchone()
            if not row:return False
            job=dict(row)
            db.execute("UPDATE potential_jobs SET status='running',updated_at=? WHERE id=?",(iso_now(),job['id']))
        def cancelled():
            with self.store.db()as db:
                current=db.execute('SELECT status FROM potential_jobs WHERE id=?',(job['id'],)).fetchone()
                return not current or current['status']=='cancelled'
        def higher_priority_waiting():
            if job['kind']!='auto_scan':return False
            with self.store.db()as db:
                return bool(db.execute("SELECT 1 FROM potential_jobs WHERE status='queued' AND kind IN ('sync','analyze') LIMIT 1").fetchone())
        try:
            if job['kind']=='sync':
                def progress(count,total):
                    with self.store.db()as db:db.execute("UPDATE potential_jobs SET progress=?,total=?,updated_at=? WHERE id=? AND status='running'",(count,total or 0,iso_now(),job['id']))
                stocks,source=self.provider.universe(job['market'],progress,cancelled)
                if cancelled():return True
                with self.store.db()as db:
                    db.execute('BEGIN IMMEDIATE')
                    db.execute('DELETE FROM market_stocks WHERE market=?',(job['market'],))
                    for stock in stocks:db.execute('INSERT INTO market_stocks VALUES (?,?,?,?,?,?,?,?)',(stock['market'],stock['symbol'],stock['name'],stock['exchange'],stock['currency'],stock.get('sector'),stock['source'],iso_now()))
                    db.execute('INSERT INTO market_universes VALUES (?,?,?,?,?) ON CONFLICT(market) DO UPDATE SET total=excluded.total,source=excluded.source,synced_at=excluded.synced_at,complete=1',(job['market'],len(stocks),source,iso_now(),1))
                    db.execute("UPDATE potential_jobs SET status='completed',progress=?,total=?,updated_at=? WHERE id=? AND status='running'",(len(stocks),len(stocks),iso_now(),job['id']))
                return True
            symbols=json.loads(job['symbols'])
            remaining=len(symbols)-job['progress']
            chunk_size=1 if remaining<=1 else 6
            for start in range(job['progress'],len(symbols),chunk_size):
                if cancelled():return True
                if higher_priority_waiting():
                    with self.store.db()as db:db.execute("UPDATE potential_jobs SET status='queued',current_symbol=NULL,updated_at=? WHERE id=? AND status='running'",(iso_now(),job['id']))
                    return True
                batch=symbols[start:start+chunk_size]
                inputs=[]
                with self.store.db()as db:
                    db.execute('UPDATE potential_jobs SET current_symbol=?,updated_at=? WHERE id=?',(batch[0],iso_now(),job['id']))
                    for symbol in batch:
                        try:
                            stock=self.stock(db,job['market'],symbol)
                            cached=db.execute('SELECT data FROM potential_cache WHERE market=? AND symbol=?',(job['market'],symbol)).fetchone()
                            inputs.append((symbol,stock,json.loads(cached['data'])if cached else None,None))
                        except Exception as exc:
                            inputs.append((symbol,None,None,exc))
                def _fetch_one(item):
                    sym,st,prev,err=item
                    if err is not None:return (sym,None,err)
                    try:return (sym,self.provider.snapshot(st,prev),None)
                    except Exception as exc:return (sym,None,exc)
                fetched=[_fetch_one(inputs[0])] if len(inputs)==1 else list(self.scan_executor.map(_fetch_one,inputs))
                if cancelled():return True
                with self.store.db()as db:
                    events=self.events(db,job['tenant_id'],job['market'])
                    for offset,(symbol,snapshot,err) in enumerate(fetched):
                        idx=start+offset+1
                        if err is None and snapshot is not None:
                            try:
                                result=analyze(snapshot,events)
                                db.execute('INSERT INTO potential_cache VALUES (?,?,?,?) ON CONFLICT(market,symbol) DO UPDATE SET data=excluded.data,fetched_at=excluded.fetched_at',(job['market'],symbol,json.dumps(snapshot,ensure_ascii=False),time.time()))
                                self.save_result(db,job['tenant_id'],job['market'],symbol,result)
                                failed=not bool(snapshot.get('quote'))
                                db.execute("UPDATE potential_jobs SET progress=?,failed_count=failed_count+?,updated_at=? WHERE id=? AND status='running'",(idx,int(failed),iso_now(),job['id']))
                                continue
                            except Exception:
                                pass
                        db.execute("UPDATE potential_jobs SET progress=?,failed_count=failed_count+1,error=?,updated_at=? WHERE id=? AND status='running'",(idx,'部分股票数据暂不可用；可单股重试。',iso_now(),job['id']))
            with self.store.db()as db:db.execute("UPDATE potential_jobs SET status='completed',current_symbol=NULL,updated_at=? WHERE id=? AND status='running'",(iso_now(),job['id']))
        except Exception:
            with self.store.db()as db:db.execute("UPDATE potential_jobs SET status='failed',error=?,updated_at=? WHERE id=? AND status='running'",('公开接口暂不可用，已保存检查点和旧数据，请稍后重试。',iso_now(),job['id']))
        return True

    def start(self,stop):
        def work():
            while not stop.is_set():
                self.wakeup.clear()
                try:
                    if self.process_one():continue
                except Exception:pass
                self.wakeup.wait(1)
        threading.Thread(target=work,daemon=True).start()
