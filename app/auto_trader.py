"""Persistent paper-only trading controller; all fills use the shared exchange validator."""
import json
import hashlib
import math
import re
import threading
import time
import uuid
from datetime import datetime,timezone
from potential import directional_outlook
from public_data import iso_now
import trading_rules as trading

DEFAULTS=dict(buyScore=65,maxPositionPct=20,reservePct=20,maxPositions=5,stopLossPct=8,takeProfitPct=20,trailingPct=10,maxDrawdownPct=15,dailyLossPct=5,maxDailyTrades=8,intervalSeconds=60,feeBps=3,slippageBps=5,aiMode='potential',aiBuyScore=55,aiSellScore=45)
LIMITS=dict(buyScore=(60,95),maxPositionPct=(1,40),reservePct=(10,80),maxPositions=(1,10),stopLossPct=(1,30),takeProfitPct=(2,100),trailingPct=(1,30),maxDrawdownPct=(2,40),dailyLossPct=(1,20),maxDailyTrades=(1,20),intervalSeconds=(60,3600),feeBps=(0,100),slippageBps=(0,100),aiBuyScore=(50,90),aiSellScore=(10,50))
AI_MODES={'potential','ai_fusion','hybrid','topk_rotation'}
INTEGER_FIELDS={'maxPositions','maxDailyTrades','intervalSeconds'}
MARKET={'CNY':'CN','HKD':'HK','USD':'US'}

class AutoTrader:
    def __init__(self,server,execute,error):
        self.server=server;self.store=server.store;self.execute=execute;self.error=error
        self.wakeup=threading.Event();self.dirty_lock=threading.Lock();self.dirty_markets={}
    def quote_committed(self,market):
        with self.dirty_lock:self.dirty_markets.setdefault(market,time.perf_counter_ns())
        self.wakeup.set()
    def event(self,db,account,kind,message,detail=None):
        db.execute('INSERT INTO paper_auto_events(account_id,created_at,kind,message,detail) VALUES(?,?,?,?,?)',(account,iso_now(),kind,message,json.dumps(detail or{},ensure_ascii=False)))
    def api(self,handler,db,user,path,body):
        match=re.fullmatch(r'/api/paper/accounts/([^/]+)/autopilot',path)
        if not match:raise self.error(404,'自动交易接口不存在')
        identity=match[1];account=db.execute('SELECT * FROM paper_accounts WHERE id=? AND tenant_id=?',(identity,user['tenant_id'])).fetchone()
        if not account:raise self.error(404,'模拟账户不存在')
        if handler.command=='POST':
            if not isinstance(body.get('enabled'),bool):raise self.error(400,'必须明确指定开启或停止')
            supplied=body.get('config',{})
            if not isinstance(supplied,dict)or set(supplied)-set(DEFAULTS):raise self.error(400,'自动交易参数非法')
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT * FROM paper_autopilot WHERE account_id=?',(identity,)).fetchone()
            config={**DEFAULTS,**(json.loads(old['config'])if old else{}),**supplied}
            for key,value in config.items():
                if key=='aiMode':
                    if value not in AI_MODES:raise self.error(400,'信号源必须为 potential、ai_fusion、hybrid 或 topk_rotation')
                    continue
                lo,hi=LIMITS[key]
                if isinstance(value,bool)or not isinstance(value,(int,float))or not math.isfinite(value)or not lo<=value<=hi or (key in INTEGER_FIELDS and int(value)!=value):raise self.error(400,'参数超出范围：'+key)
            enabled=body['enabled']
            if enabled and (not self.server.strict_data or account['currency']not in MARKET):raise self.error(409,'自动交易仅支持真实行情模式下的 CNY、HKD、USD 模拟账户')
            if enabled and supplied and old and old['enabled']:raise self.error(409,'请先停止，再修改风险参数')
            has_workspace_data = db.execute('SELECT 1 FROM datasets WHERE tenant_id=? AND currency=? UNION SELECT 1 FROM potential_results r JOIN market_stocks s ON s.market=r.market AND s.symbol=r.symbol WHERE r.tenant_id=? AND s.currency=? LIMIT 1',(user['tenant_id'],account['currency'],user['tenant_id'],account['currency'])).fetchone()
            has_market_directory = db.execute('SELECT 1 FROM market_stocks WHERE market=? AND currency=? LIMIT 1',(MARKET.get(account['currency']),account['currency'])).fetchone()
            if enabled and not has_workspace_data and not has_market_directory:raise self.error(409,'请先同步该市场股票目录或导入至少一只真实股票')
            db.execute('INSERT INTO paper_autopilot(account_id,tenant_id,enabled,config,status,updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(account_id) DO UPDATE SET enabled=excluded.enabled,config=excluded.config,status=excluded.status,updated_at=excluded.updated_at',(identity,user['tenant_id'],int(enabled),json.dumps(config),'waiting'if enabled else'stopped',iso_now()))
            if enabled and old and old['status']=='risk_paused':db.execute('UPDATE paper_autopilot SET high_water=NULL,day=NULL,day_equity=NULL,last_run=0 WHERE account_id=?',(identity,))
            self.event(db,identity,'control','已开启自动模拟交易'if enabled else'已停止自动模拟交易',{'config':config})
            if enabled and not has_workspace_data and has_market_directory:
                self.event(db,identity,'wait','当前工作区暂无已分析股票，后台将自动排队扫描该市场真实资料后再开始评估',{'market':MARKET.get(account['currency'])})
        elif handler.command!='GET':raise self.error(405,'不支持的操作')
        row=db.execute('SELECT * FROM paper_autopilot WHERE account_id=?',(identity,)).fetchone()
        value=dict(row)if row else dict(account_id=identity,enabled=False,config=DEFAULTS,status='stopped',high_water=None,last_run=0)
        value.pop('tenant_id',None);value['enabled']=bool(value['enabled']);value['config']=json.loads(value['config'])if isinstance(value['config'],str)else value['config']
        value['events']=[{**dict(r),'detail':json.loads(r['detail'])}for r in db.execute('SELECT created_at,kind,message,detail FROM paper_auto_events WHERE account_id=? ORDER BY id DESC LIMIT 50',(identity,))]
        value['triggerMode']='committed_quote_event';value['fallbackIntervalSeconds']=value['config']['intervalSeconds']
        scan=db.execute("SELECT status,progress,total,failed_count,current_symbol,updated_at FROM potential_jobs WHERE tenant_id=? AND market=? AND kind='auto_scan' ORDER BY created_at DESC LIMIT 1",(user['tenant_id'],MARKET.get(account['currency']))).fetchone()
        value['marketScan']=dict(scan)if scan else None
        market=MARKET.get(account['currency'])
        value['scanCoverage']={'directory':db.execute('SELECT count(*) FROM market_stocks WHERE market=?',(market,)).fetchone()[0],'analyzed':db.execute('SELECT count(*) FROM potential_results WHERE tenant_id=? AND market=?',(user['tenant_id'],market)).fetchone()[0]}
        result=handler.response(200,value)
        if handler.command=='POST':
            self.wakeup.set();self.server.paper_events.publish(user['tenant_id'],identity)
        return result
    def ai_signal(self,db,tenant,market,symbol):
        ai=getattr(self.server,'ai',None)
        if not ai:return None
        row=db.execute('SELECT bars FROM datasets WHERE tenant_id=? AND symbol=? ORDER BY imported_at DESC LIMIT 1',(tenant,market+':'+symbol)).fetchone()
        if not row:return None
        try:
            bars=json.loads(row['bars'])
            if len(bars)<20:return None
            return ai.predict(market,symbol,bars,horizon=5,use_kronos=True,cache_ttl=180)
        except Exception:
            return None
    def topk_rankings(self,market):
        ai=getattr(self.server,'ai',None)
        if not ai:return None
        try:return ai.portfolio_rankings(market,cache_ttl=120)
        except Exception:return None
    def candidates(self,db,tenant,currency,threshold,ai_mode='potential'):
        values=[]
        seen=set()
        if ai_mode=='topk_rotation':
            snap=self.topk_rankings(MARKET[currency])
            if snap and snap.get('rankings'):
                for item in snap['rankings'][:20]:
                    row=db.execute('SELECT * FROM market_stocks WHERE market=? AND symbol=?',(MARKET[currency],item['symbol'])).fetchone()
                    if row:
                        stock=dict(row);stock['_rank']=item['rank'];stock['_targetWeight']=item.get('targetWeight',0.0);stock['_ensembleScore']=item.get('ensembleScore',0.0)
                        values.append(stock);seen.add((stock['market'],stock['symbol']))
                if values:return values
        for row in db.execute('SELECT s.*,r.result FROM potential_results r JOIN market_stocks s ON s.market=r.market AND s.symbol=r.symbol WHERE r.tenant_id=? AND r.market=? AND s.currency=? AND r.score>=? ORDER BY r.score DESC LIMIT 100',(tenant,MARKET[currency],currency,threshold if ai_mode!='ai_fusion' else 0)):
            stock=dict(row);result=json.loads(stock.pop('result'));momentum=next((f['score']for f in result.get('factors',[])if f['key']=='momentum'),None)
            if ai_mode=='ai_fusion' or (result.get('sufficient')and momentum is not None and momentum>=55):
                values.append(stock);seen.add((stock['market'],stock['symbol']))
            if len(values)>=20:break
        if ai_mode=='ai_fusion' and len(values)<20:
            for row in db.execute('SELECT s.* FROM datasets d JOIN dataset_sources ds ON ds.dataset_id=d.id JOIN market_stocks s ON s.market=ds.market AND s.symbol=ds.symbol WHERE d.tenant_id=? AND d.currency=? ORDER BY d.imported_at DESC LIMIT 20',(tenant,currency)):
                stock=dict(row)
                if (stock['market'],stock['symbol']) not in seen:
                    values.append(stock);seen.add((stock['market'],stock['symbol']))
                if len(values)>=20:break
        return values
    def queue_scan(self,account):
        """Bounded, persistent market sweep; network work stays outside execution."""
        market=MARKET.get(account['currency'])
        if not market:return
        tenant=account['tenant_id']
        with self.store.db()as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM paper_autopilot p JOIN paper_accounts a ON a.id=p.account_id WHERE p.tenant_id=? AND a.currency=? AND p.enabled=1',(tenant,account['currency'])).fetchone():return
            if db.execute("SELECT 1 FROM potential_jobs WHERE tenant_id=? AND market=? AND status IN ('queued','running') AND kind!='sync'",(tenant,market)).fetchone():return
            cutoff=datetime.fromtimestamp(time.time()-6*3600,timezone.utc).isoformat()
            attempted=set()
            for row in db.execute("SELECT symbols FROM potential_jobs WHERE tenant_id=? AND market=? AND kind='auto_scan' AND created_at>?",(tenant,market,cutoff)):
                attempted.update(json.loads(row['symbols']))
            stocks=db.execute('SELECT s.symbol FROM market_stocks s LEFT JOIN potential_results r ON r.tenant_id=? AND r.market=s.market AND r.symbol=s.symbol WHERE s.market=? AND (r.analyzed_at IS NULL OR r.analyzed_at<?) ORDER BY COALESCE(r.analyzed_at,\'\'),s.symbol',(tenant,market,cutoff))
            symbols=[]
            for row in stocks:
                if row['symbol'] not in attempted:symbols.append(row['symbol'])
                if len(symbols)>=25:break
            if not symbols:return
            stamp=iso_now()
            db.execute('INSERT INTO potential_jobs(id,tenant_id,market,kind,status,symbols,total,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',('autoscan_'+uuid.uuid4().hex,tenant,market,'auto_scan','queued',json.dumps(symbols),len(symbols),stamp,stamp))
    def watches(self):
        values={}
        with self.store.db()as db:
            for account in db.execute('SELECT a.*,p.config FROM paper_accounts a JOIN paper_autopilot p ON p.account_id=a.id WHERE p.enabled=1'):
                cfg=json.loads(account['config'])
                for s in self.candidates(db,account['tenant_id'],account['currency'],cfg['buyScore'],ai_mode=cfg.get('aiMode','potential')):values[(s['market'],s['symbol'])]=s
                for row in db.execute('SELECT s.* FROM paper_positions p JOIN market_stocks s ON p.symbol=s.market||\':\'||s.symbol WHERE p.account_id=? AND p.quantity>0',(account['id'],)):
                    s=dict(row);values[(s['market'],s['symbol'])]=s
        return list(values.values())
    def rotation(self,db,account,candidates,marks,equity,config,day):
        """One conservative replacement, never a claim of expected profit."""
        positions=db.execute('SELECT * FROM paper_positions WHERE account_id=? AND quantity>0',(account['id'],)).fetchall()
        if len(positions)<config['maxPositions']:return None
        held={p['symbol'] for p in positions};market=MARKET[account['currency']]
        weak=[]
        for position in positions:
            symbol=position['symbol'];parts=symbol.split(':',1)
            report=db.execute('SELECT result FROM potential_results WHERE tenant_id=? AND market=? AND symbol=?',(account['tenant_id'],*parts)).fetchone()
            if not report or symbol not in marks:continue
            result=json.loads(report['result']);outlook=directional_outlook(result,marks[symbol])
            if outlook['direction']!='mixed' or result['score']>=config['buyScore']:continue
            if trading.locked_quantity(db,account['id'],symbol,market,day)>0:continue
            weak.append((result['score'],position))
        if not weak:return None
        score,position=min(weak,key=lambda item:item[0])
        cash=db.execute('SELECT cash FROM paper_accounts WHERE id=?',(account['id'],)).fetchone()[0]
        for stock in candidates:
            symbol=market+':'+stock['symbol']
            if symbol in held:continue
            quote=self.server.live.fresh_quote(db,market,stock['symbol'])
            report=db.execute('SELECT result FROM potential_results WHERE tenant_id=? AND market=? AND symbol=?',(account['tenant_id'],market,stock['symbol'])).fetchone()
            if not quote or not quote.get('fresh') or not report:continue
            result=json.loads(report['result'])
            if result['score']-score<15 or directional_outlook(result,quote)['direction']!='up':continue
            if not db.execute('SELECT 1 FROM datasets WHERE tenant_id=? AND symbol=? AND currency=?',(account['tenant_id'],symbol,account['currency'])).fetchone():continue
            rule=trading.instrument_profile(db,market,stock['symbol'],stock['name'])
            if rule['blockedReason']:continue
            # Replacement must be affordable before sale; unsettled proceeds never fund it.
            estimated_price=trading.fill_price(rule,'buy',quote['price'],config['slippageBps'],quote.get('previousClose'))
            minimum_value=rule['buyMinimum']*estimated_price
            minimum_cost=minimum_value+trading.fees(rule,'buy',minimum_value,config['feeBps'],trading.session(market)['tradeDate'],rule['buyMinimum'])['total']
            if min(equity*config['maxPositionPct']/100,cash-equity*config['reservePct']/100)<minimum_cost:continue
            return(position['symbol'],'sell',position['quantity'],'候选比较换仓：现有评分 %.1f，候选 %s 评分 %.1f，差值至少 15；预留可用资金，不依赖待交收款'%(score,symbol,result['score']))
        return None
    def prepare(self,account,candidates):
        market=MARKET.get(account['currency'])
        if not market or not trading.session(market)['canFill']:return
        for stock in candidates:
            with self.store.db()as db:
                existing=db.execute('SELECT 1 FROM datasets WHERE tenant_id=? AND symbol=?',(account['tenant_id'],stock['market']+':'+stock['symbol'])).fetchone()
                q=self.server.live.fresh_quote(db,stock['market'],stock['symbol'])
            if existing or not q or not q.get('fresh'):continue
            try:
                try:history=self.server.live.provider.yahoo(stock)
                except Exception:
                    if stock['market']!='CN':continue
                    history=self.server.live.provider.sina_history(stock)
                with self.store.db()as db:self.server.live.save_dataset(db,account['tenant_id'],stock,history)
            except Exception:continue
    def cycle(self,identity,force=False):
        started=time.perf_counter_ns()
        try:
            result=self._cycle(identity,force)
        except Exception:
            with self.store.db()as db:account=db.execute('SELECT tenant_id FROM paper_accounts WHERE id=?',(identity,)).fetchone()
            if account:self.server.timings.record(account['tenant_id'],'automatic_decision',500,(time.perf_counter_ns()-started)/1000000)
            raise
        if result:
            elapsed=(time.perf_counter_ns()-started)/1000000
            with self.store.db()as db:account=db.execute('SELECT tenant_id FROM paper_accounts WHERE id=?',(identity,)).fetchone()
            self.server.timings.record(account['tenant_id'],'automatic_decision',200,elapsed)
            self.server.paper_events.publish(account['tenant_id'],identity)
        return result
    def _cycle(self,identity,force=False):
        with self.store.db()as db:
            account=db.execute('SELECT * FROM paper_accounts WHERE id=?',(identity,)).fetchone();control=db.execute('SELECT * FROM paper_autopilot WHERE account_id=?',(identity,)).fetchone()
            if not control or not control['enabled']:return
            config=json.loads(control['config'])
            if not force and time.time()-control['last_run']<config['intervalSeconds']:return
        with self.store.db()as db:
            db.execute('PRAGMA busy_timeout=50')
            db.execute('BEGIN IMMEDIATE');control=db.execute('SELECT * FROM paper_autopilot WHERE account_id=?',(identity,)).fetchone()
            if not control['enabled']:return
            config=json.loads(control['config']);stamp=time.time()
            if not force and stamp-control['last_run']<config['intervalSeconds']:return
            db.execute('UPDATE paper_autopilot SET last_run=?,updated_at=? WHERE account_id=?',(stamp,iso_now(),identity))
            market=MARKET[account['currency']];session=trading.session(market)
            if not session['canFill']:
                db.execute("UPDATE paper_autopilot SET status='waiting' WHERE account_id=?",(identity,));self.event(db,identity,'wait','等待常规连续交易时段',{'phase':session['phase']});return True
            pending=trading.settle_cash(db,identity);account=db.execute('SELECT * FROM paper_accounts WHERE id=?',(identity,)).fetchone()
            positions=db.execute('SELECT * FROM paper_positions WHERE account_id=? AND quantity>0',(identity,)).fetchall();equity=account['cash']+pending;marks={};stale=[]
            for p in positions:
                parts=p['symbol'].split(':',1)
                q=self.server.live.fresh_quote(db,*parts)if len(parts)==2 else None
                if not q or not q.get('fresh'):
                    stale.append(p['symbol']);continue
                marks[p['symbol']]=q;equity+=q['price']*p['quantity']
            high=max(control['high_water']or equity,equity);day=session['tradeDate'];baseline=control['day_equity']if control['day']==day else equity
            if not stale:db.execute('UPDATE paper_autopilot SET high_water=?,day=?,day_equity=? WHERE account_id=?',(high,day,baseline,identity))
            if not stale and ((high and 1-equity/high>=config['maxDrawdownPct']/100)or(baseline and 1-equity/baseline>=config['dailyLossPct']/100)):
                db.execute("UPDATE paper_autopilot SET enabled=0,status='risk_paused' WHERE account_id=?",(identity,));self.event(db,identity,'risk','账户亏损达到风险阈值，自动停止；持仓未强制清仓',{'equity':equity,'highWater':high,'dayEquity':baseline});return True
            count=sum(trading.local_time(market,datetime.fromisoformat(r['created_at'])).date().isoformat()==day for r in db.execute("SELECT created_at FROM paper_auto_events WHERE account_id=? AND kind='filled'",(identity,)))
            decisions=[]
            for p in positions:
                if p['symbol'] not in marks:continue
                q=marks[p['symbol']];average=p['cost']/p['quantity'];peakrow=db.execute('SELECT peak FROM paper_auto_peaks WHERE account_id=? AND symbol=?',(identity,p['symbol'])).fetchone();peak=max(q['price'],peakrow['peak']if peakrow else average)
                db.execute('INSERT INTO paper_auto_peaks VALUES(?,?,?) ON CONFLICT(account_id,symbol) DO UPDATE SET peak=excluded.peak',(identity,p['symbol'],peak))
                gain=q['price']/average-1;reason=None
                if gain<=-config['stopLossPct']/100:reason='触发单股止损'
                elif gain>=config['takeProfitPct']/100:reason='触发单股止盈'
                elif q['price']/peak-1<=-config['trailingPct']/100:reason='触发移动止盈 / 止损'
                parts=p['symbol'].split(':',1);report=db.execute('SELECT result FROM potential_results WHERE tenant_id=? AND market=? AND symbol=?',(account['tenant_id'],*parts)).fetchone()
                ai_mode=config.get('aiMode','potential')
                if ai_mode not in ('ai_fusion','topk_rotation') and report and directional_outlook(json.loads(report['result']),q)['direction']=='down':reason=reason or'综合与趋势转弱'
                if not reason and ai_mode in ('ai_fusion','hybrid') and len(parts)==2:
                    ai_pred=self.ai_signal(db,account['tenant_id'],parts[0],parts[1])
                    if ai_pred and (ai_pred.get('direction')=='down' or ai_pred.get('score',50)<=config.get('aiSellScore',45)):
                        reason='AI 模型信号转弱（评分 %.1f）'%ai_pred.get('score',0)
                if not reason and ai_mode=='topk_rotation' and len(parts)==2:
                    snap=self.topk_rankings(parts[0])
                    if snap and snap.get('rankings'):
                        rank_map={item['symbol']:item['rank'] for item in snap['rankings']}
                        rk=rank_map.get(parts[1])
                        buffer_cut=config['maxPositions']+4
                        if rk is not None and rk>buffer_cut:
                            reason='横截面 Top-K 轮动卖出（当前第 %d 名，跌出前 %d 缓冲带）'%(rk,buffer_cut)
                if reason:
                    qty=max(0,p['quantity']-trading.locked_quantity(db,identity,p['symbol'],market,day))
                    if qty:decisions.append((p['symbol'],'sell',qty,reason))
                    else:self.event(db,identity,'skip','卖出信号已触发，但持仓处于次日可卖锁定',{'symbol':p['symbol'],'reason':reason})
            for symbol,side,quantity,reason in decisions:
                if count>=config['maxDailyTrades']:break
                if self.fill(db,account,symbol,side,quantity,reason,config,stamp):count+=1
            ai_mode=config.get('aiMode','potential')
            candidates=self.candidates(db,account['tenant_id'],account['currency'],config['buyScore'],ai_mode=ai_mode)
            if stale:
                self.event(db,identity,'wait','部分持仓报价过期：继续选股与有效持仓卖出，暂停新增买入及账户回撤更新',{'symbols':stale,'candidates':len(candidates),'equity':None})
                db.execute("UPDATE paper_autopilot SET status='waiting' WHERE account_id=?",(identity,))
                return True
            if not decisions and count+2<=config['maxDailyTrades']:
                replacement=self.rotation(db,account,candidates,marks,equity,config,day)
                if replacement and self.fill(db,account,*replacement,config,stamp):
                    count+=1;decisions.append(replacement)
            for stock in candidates:
                if count>=config['maxDailyTrades']:break
                symbol=stock['market']+':'+stock['symbol'];held=db.execute('SELECT quantity FROM paper_positions WHERE account_id=? AND symbol=?',(identity,symbol)).fetchone()
                if held and held['quantity']>0 or any(x[0]==symbol for x in decisions):continue
                if db.execute('SELECT count(*) FROM paper_positions WHERE account_id=? AND quantity>0',(identity,)).fetchone()[0]>=config['maxPositions']:break
                q=self.server.live.fresh_quote(db,stock['market'],stock['symbol']);report=db.execute('SELECT result FROM potential_results WHERE tenant_id=? AND market=? AND symbol=?',(account['tenant_id'],stock['market'],stock['symbol'])).fetchone()
                if not q or not q.get('fresh'):continue
                buy_reason='综合评分与趋势同时偏强，按当前权益分配仓位'
                if ai_mode in ('potential','hybrid'):
                    if not report or directional_outlook(json.loads(report['result']),q)['direction']!='up':continue
                if ai_mode in ('ai_fusion','hybrid'):
                    ai_pred=self.ai_signal(db,account['tenant_id'],stock['market'],stock['symbol'])
                    if not ai_pred or ai_pred.get('direction')!='up' or ai_pred.get('score',0)<config.get('aiBuyScore',55):continue
                    buy_reason=('双确认买入（八维 + AI %.1f 分）'if ai_mode=='hybrid' else 'AI 融合模型买入信号（%.1f 分，预测 %+.2f%%）')%(ai_pred.get('score',0),*([] if ai_mode=='hybrid' else [ai_pred.get('fusedReturn',0)*100]))
                cash=db.execute('SELECT cash FROM paper_accounts WHERE id=?',(identity,)).fetchone()[0];budget=min(equity*config['maxPositionPct']/100,cash-equity*config['reservePct']/100)
                if ai_mode=='topk_rotation':
                    rk=stock.get('_rank');tw=stock.get('_targetWeight',0.0)
                    if rk is None or rk>config['maxPositions']:continue
                    investable=equity*(1-config['reservePct']/100)
                    if tw>0:budget=min(budget,investable*tw)
                    buy_reason='横截面 Top-K 轮动买入（第 %d 名，集成评分 %.1f，目标权重 %.1f%%）'%(rk,stock.get('_ensembleScore',0),tw*100)
                rule=trading.instrument_profile(db,stock['market'],stock['symbol'],stock['name'])
                if rule['blockedReason']:continue
                try:estimated_price=trading.fill_price(rule,'buy',q['price'],config['slippageBps'],q.get('previousClose'))
                except ValueError:continue
                step=rule['quantityStep'];minimum=rule['buyMinimum'];lo=0;hi=max(0,(rule['maxQuantity']-minimum)//step+1)
                while lo<hi:
                    mid=(lo+hi+1)//2;candidate=minimum+(mid-1)*step;value=candidate*estimated_price
                    cost=value+trading.fees(rule,'buy',value,config['feeBps'],session['tradeDate'],candidate)['total']
                    if cost<=budget:lo=mid
                    else:hi=mid-1
                quantity=minimum+(lo-1)*step if lo else 0
                if quantity and self.fill(db,account,symbol,'buy',quantity,buy_reason,config,stamp):count+=1
            db.execute("UPDATE paper_autopilot SET status='running' WHERE account_id=?",(identity,));self.event(db,identity,'cycle','已完成本轮风控与选股检查',{'equity':equity,'cash':db.execute('SELECT cash FROM paper_accounts WHERE id=?',(identity,)).fetchone()[0],'candidates':len(candidates),'dailyTrades':count})
        return True
    def fill(self,db,account,symbol,side,quantity,reason,config,stamp):
        dataset=db.execute('SELECT id FROM datasets WHERE tenant_id=? AND symbol=? AND currency=? ORDER BY imported_at DESC LIMIT 1',(account['tenant_id'],symbol,account['currency'])).fetchone()
        if not dataset:self.event(db,account['id'],'skip','尚未取得完整真实行情资料，跳过下单',{'symbol':symbol});return False
        market,code=symbol.split(':',1);quote=self.server.live.fresh_quote(db,market,code)or{}
        revision=hashlib.sha256(json.dumps([symbol,side,quote.get('asOf'),quote.get('price')]).encode()).hexdigest()
        body={'accountId':account['id'],'datasetId':dataset['id'],'side':side,'quantity':quantity,'feeBps':config['feeBps'],'slippageBps':config['slippageBps'],'idempotencyKey':'auto:'+account['id']+':'+revision}
        db.execute('SAVEPOINT auto_order')
        try:
            status,value=self.execute(db,self.server,{'tenant_id':account['tenant_id']},body,begin=False)
            if value.get('reused'):
                db.execute('RELEASE auto_order');return False
            self.event(db,account['id'],'filled',reason,{'symbol':symbol,'side':side,'quantity':quantity,'order':value});db.execute('RELEASE auto_order');return True
        except Exception as exc:
            db.execute('ROLLBACK TO auto_order');db.execute('RELEASE auto_order');self.event(db,account['id'],'skip','订单未通过交易校验',{'symbol':symbol,'reason':getattr(exc,'message',str(exc))});return False
    def start(self,stop):
        def work():
            while not stop.is_set():
                self.wakeup.wait(1);self.wakeup.clear()
                with self.dirty_lock:dirty=self.dirty_markets.copy();self.dirty_markets.clear()
                try:
                    with self.store.db()as db:accounts=[dict(r)for r in db.execute('SELECT p.account_id,a.currency FROM paper_autopilot p JOIN paper_accounts a ON a.id=p.account_id WHERE p.enabled=1')]
                    for account in accounts:
                        if stop.is_set():break
                        identity=account['account_id']
                        try:
                            triggered=dirty.get(MARKET.get(account['currency']))
                            if self.cycle(identity,force=triggered is not None) and triggered is not None:
                                with self.store.db()as db:tenant=db.execute('SELECT tenant_id FROM paper_accounts WHERE id=?',(identity,)).fetchone()[0]
                                self.server.timings.record(tenant,'quote_to_decision',200,(time.perf_counter_ns()-triggered)/1000000)
                        except Exception as exc:
                            if triggered is not None:
                                with self.store.db()as db:tenant=db.execute('SELECT tenant_id FROM paper_accounts WHERE id=?',(identity,)).fetchone()[0]
                                self.server.timings.record(tenant,'quote_to_decision',500,(time.perf_counter_ns()-triggered)/1000000)
                            with self.store.db()as db:self.event(db,identity,'error','自动检查异常，本轮未完成',{'reason':str(exc)})
                except Exception:pass
        def prepare_work():
            while not stop.is_set():
                try:
                    with self.store.db()as db:accounts=[dict(r)for r in db.execute('SELECT a.*,p.config FROM paper_accounts a JOIN paper_autopilot p ON p.account_id=a.id WHERE p.enabled=1')]
                    for account in accounts:
                        if stop.is_set():break
                        self.queue_scan(account)
                        with self.store.db()as db:candidates=self.candidates(db,account['tenant_id'],account['currency'],json.loads(account['config'])['buyScore'])
                        self.prepare(account,candidates)
                except Exception:pass
                stop.wait(5)
        threading.Thread(target=work,daemon=True).start()
        threading.Thread(target=prepare_work,daemon=True).start()
