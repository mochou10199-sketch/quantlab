import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from server import make_server
from public_data import DataUnavailable
import trading_rules as trading
STOCK=dict(market='CN',symbol='sh600519',name='offline fixture',exchange='SH',currency='CNY',sector=None,source='offline fixture')
def history():return dict(ohlcv=[dict(date='2026-09-29',open=100,high=102,low=99,close=101,volume=1000),dict(date='2026-09-30',open=101,high=103,low=100,close=102,volume=1000)],sourceUrl='https://finance.yahoo.com/quote/600519.SS')
def quote():return dict(price=105,previousClose=102,asOf=datetime.now(timezone.utc).isoformat(),fetchedAt=datetime.now(timezone.utc).isoformat(),currency='CNY',source='offline fixture',sourceUrl='https://example.com')
class LiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.server=make_server(Path(self.tmp.name)/'test.db',0,worker=False);self.port=self.server.server_port
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.a=self.user('alice');self.b=self.user('bob')
        with self.server.store.db()as db:db.execute('INSERT INTO market_stocks VALUES (?,?,?,?,?,?,?,?)',(*[STOCK[k]for k in ('market','symbol','name','exchange','currency','sector','source')],datetime.now(timezone.utc).isoformat()))
    def tearDown(self):self.server.shutdown();self.server.server_close();self.tmp.cleanup()
    def request(self,path,method='GET',body=None,user=None):
        c=http.client.HTTPConnection('127.0.0.1',self.port);headers={'Content-Type':'application/json'}
        if user:headers.update(Cookie=user['cookie'],**{'X-CSRF-Token':user['csrfToken']})
        c.request(method,path,json.dumps(body)if body is not None else None,headers);r=c.getresponse();v=json.loads(r.read());code=r.status;cookie=r.getheader('Set-Cookie');c.close()
        if cookie:v['cookie']=cookie.split(';')[0]
        return code,v
    def user(self,name):return self.request('/api/auth/register','POST',dict(username=name,password='StrongPassword123'))[1]
    def dataset(self):
        with patch.object(self.server.live.provider,'yahoo',return_value=history()):code,value=self.request('/api/live/datasets','POST',dict(market='CN',symbol='sh600519'),self.a)
        self.assertEqual(code,201);return value['id']
    def test_unverified_csv_disabled_and_existing_unverified_hidden(self):
        self.assertEqual(self.request('/api/datasets','POST',dict(csv='fake'),self.a)[0],403)
        with self.server.store.db()as db:
            tenant=db.execute("SELECT tenant_id FROM users WHERE username='alice'").fetchone()[0]
            db.execute('INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?)',('fake',tenant,'FAKE','CN','CNY','user claims verified','2026-09-30',json.dumps(history()['ohlcv'])))
        self.assertEqual(self.request('/api/datasets',user=self.a)[1]['datasets'],[])
        self.assertEqual(self.request('/api/backtests','POST',dict(datasetId='fake',parameters={}),self.a)[0],409)
    def test_real_source_provenance_and_no_cross_tenant_access(self):
        identity=self.dataset();row=self.request('/api/datasets',user=self.a)[1]['datasets'][0]
        self.assertEqual(row['symbol'],'CN:sh600519');self.assertEqual(len(row['content_hash']),64)
        self.assertEqual(self.request('/api/datasets/'+identity,user=self.b)[0],404)
        self.assertEqual(self.request('/api/datasets',user=self.b)[1]['datasets'],[])
    def test_no_constructed_ohlcv_or_future_bars(self):
        for h in [dict(bars=[dict(close=1),dict(close=2)]),{**history(),'ohlcv':[{**b,'date':'2099-01-0'+str(i+1)}for i,b in enumerate(history()['ohlcv'])]}]:
            with patch.object(self.server.live.provider,'yahoo',return_value=h):self.assertEqual(self.request('/api/live/datasets','POST',dict(market='CN',symbol='sh600519'),self.a)[0],503)
        self.assertEqual(self.request('/api/datasets',user=self.a)[1]['datasets'],[])
    def test_repeat_updates_one_dataset_and_report_keeps_input_hash(self):
        identity=self.dataset();_,r=self.request('/api/backtests','POST',dict(datasetId=identity,parameters={'strategy':'buy_hold'}),self.a)
        old=r['report']['dataProvenance']['content_hash'];changed=history();changed['ohlcv'][-1].update(close=102.5)
        with patch.object(self.server.live.provider,'yahoo',return_value=changed):code,value=self.request('/api/live/datasets','POST',dict(market='CN',symbol='sh600519'),self.a)
        self.assertEqual(value['id'],identity)
        self.assertNotEqual(self.request('/api/datasets',user=self.a)[1]['datasets'][0]['content_hash'],old)
        self.assertEqual(self.request('/api/backtests/'+r['id'],user=self.a)[1]['report']['dataProvenance']['content_hash'],old)
    def test_outage_keeps_source_quote_time_and_flags_failure(self):
        q=quote()
        with patch.object(self.server.live.provider,'quote',return_value=q):self.server.live.refresh_quote(STOCK)
        with patch.object(self.server.live.provider,'quote',side_effect=DataUnavailable('outage')):self.server.live.refresh_quote(STOCK)
        with self.server.store.db()as db:
            stored=self.server.live.fresh_quote(db,'CN','sh600519');self.assertEqual(stored['asOf'],q['asOf']);self.assertTrue(stored['error']);self.assertFalse(stored['fresh'])
    def test_event_only_after_commit_and_changed_source_quote(self):
        q=quote();seen=[]
        def notified(market):
            with self.server.store.db()as db:
                self.assertEqual(json.loads(db.execute('SELECT quote FROM market_quotes WHERE market=? AND symbol=?',(market,STOCK['symbol'])).fetchone()[0])['price'],q['price'])
            seen.append(market)
        with patch.object(self.server.autopilot,'quote_committed',side_effect=notified):
            self.server.live.refresh_quote(STOCK,q,True)
            self.server.live.refresh_quote(STOCK,q,True)
            self.server.live.refresh_quote(STOCK,None,True)
        self.assertEqual(seen,['CN'])
    def test_one_second_interval_and_quote_worker_skips_slow_maintenance(self):
        with self.server.store.db()as db:
            db.execute('INSERT INTO live_subscriptions VALUES(?,?,?,?,?)',(self.a['tenantId']if 'tenantId'in self.a else db.execute("SELECT tenant_id FROM users WHERE username='alice'").fetchone()[0],'CN',STOCK['symbol'],1,time.time()+90))
        q=quote()
        with patch.object(self.server.live,'refresh_directories',side_effect=AssertionError('Slow directory work in quote worker')),patch.object(self.server.live.provider,'snapshot',side_effect=AssertionError('Deep snapshot in quote worker')),patch.object(self.server.live.provider,'batch_quotes',return_value={('CN',STOCK['symbol']):q})as batch,patch.object(self.server.autopilot,'watches',return_value=[]):
            for stamp in (100,100.99,101):
                with patch('live_data.time.monotonic',return_value=stamp):self.server.live.process_cycle(quotes_only=True)
            self.assertEqual(batch.call_count,2)
        with self.server.store.db()as db:self.assertEqual(self.server.live.fresh_quote(db,'CN',STOCK['symbol'])['asOf'],q['asOf'])
    def test_maintenance_worker_does_not_duplicate_quote_fetching(self):
        with patch.object(self.server.live,'refresh_directories'),patch.object(self.server.live.provider,'batch_quotes')as batch,patch.object(self.server.live.provider,'quote')as get_quote:
            self.server.live.process_cycle(maintenance_only=True)
            batch.assert_not_called();get_quote.assert_not_called()
    def test_asian_batch_missing_quotes_use_individual_fallback(self):
        hk={**STOCK,'market':'HK','symbol':'00700','exchange':'HKEX','currency':'HKD'}
        with self.server.store.db() as db:
            db.execute('INSERT INTO market_stocks VALUES (?,?,?,?,?,?,?,?)',(*[hk[k] for k in ('market','symbol','name','exchange','currency','sector','source')],datetime.now(timezone.utc).isoformat()))
            tenant=db.execute("SELECT tenant_id FROM users WHERE username='alice'").fetchone()[0]
            for stock in (STOCK,hk):db.execute('INSERT INTO live_subscriptions VALUES(?,?,?,?,?)',(tenant,stock['market'],stock['symbol'],0,time.time()+90))
        def fallback(stock):return {**quote(),'currency':stock['currency']}
        with patch.object(self.server.live.provider,'batch_quotes',return_value={}),patch.object(self.server.live.provider,'quote',side_effect=fallback) as get_quote,patch.object(self.server.autopilot,'watches',return_value=[]):
            self.server.live.process_cycle(quotes_only=True)
        self.assertEqual(get_quote.call_count,2)
        with self.server.store.db() as db:
            self.assertIsNotNone(self.server.live.fresh_quote(db,'CN',STOCK['symbol']))
            self.assertIsNotNone(self.server.live.fresh_quote(db,'HK',hk['symbol']))
    def test_status_subscription_and_performance_agree_on_interval(self):
        self.assertEqual(self.request('/api/live/status',user=self.a)[1]['quoteIntervalSeconds'],1)
        self.assertEqual(self.request('/api/live/subscribe','POST',dict(market='CN',symbols=[STOCK['symbol']]),self.a)[1]['quoteIntervalSeconds'],1)
        self.assertEqual(self.request('/api/performance',user=self.a)[1]['quoteIntervalSeconds'],1)
    def test_paper_reads_have_separate_budget_from_order_writes(self):
        with patch.object(self.server.store,'throttle',wraps=self.server.store.throttle)as throttle:
            self.assertEqual(self.request('/api/paper/accounts',user=self.a)[0],200)
            self.assertTrue(throttle.call_args.args[0].startswith('paper-read:'))
            self.assertEqual(throttle.call_args.args[1],300)
            self.request('/api/paper/orders','POST',{},self.a)
            self.assertFalse(throttle.call_args.args[0].startswith('paper-read:'))
    def test_future_quote_never_stored_and_delay_never_certified(self):
        q={**quote(),'asOf':'2099-01-01T00:00:00+00:00'}
        with patch.object(self.server.live.provider,'quote',return_value=q):self.server.live.refresh_quote(STOCK)
        with self.server.store.db()as db:self.assertIsNone(self.server.live.fresh_quote(db,'CN','sh600519'))
    @patch('trading_rules.session',side_effect=lambda market:dict(canFill=True,phase='连续竞价',tradeDate=trading.local_time(market).date().isoformat()))
    def test_paper_freshness_and_idempotency(self, mocked_session):
        identity=self.dataset();_,account=self.request('/api/paper/accounts','POST',dict(name='test',currency='CNY',initialCash=10000),self.a)
        body=dict(accountId=account['id'],datasetId=identity,side='buy',quantity=100,feeBps=0,slippageBps=0,idempotencyKey='same')
        with self.server.store.db()as db:
            db.execute('UPDATE paper_accounts SET cash=20000,initial_cash=20000 WHERE id=?',(account['id'],))
            db.execute('UPDATE datasets SET bars=? WHERE id=?',(json.dumps([dict(date=d,open=100,high=106,low=99,close=102,volume=1000)for d in ['2026-09-22','2026-09-23','2026-09-24','2026-09-28','2026-09-29','2026-09-30']]),identity))
        self.assertEqual(self.request('/api/paper/orders','POST',body,self.a)[0],409)
        with patch.object(self.server.live.provider,'quote',return_value=quote()):self.server.live.refresh_quote(STOCK)
        code,r=self.request('/api/paper/orders','POST',body,self.a);self.assertEqual((code,r['price'],r['mode']),(201,105,'public_quote_simulation'))
        with self.server.store.db()as db:db.execute("UPDATE market_quotes SET error='outage'")
        self.assertEqual(self.request('/api/paper/orders','POST',body,self.a)[0],200)
        self.assertEqual(self.request('/api/paper/orders','POST',{**body,'idempotencyKey':'new'},self.a)[0],409)
    @patch('trading_rules.session',side_effect=lambda market:dict(canFill=True,phase='连续竞价',tradeDate=trading.local_time(market).date().isoformat()))
    def test_exchange_quantity_t1_and_atomic_rejection(self, mocked_session):
        identity=self.dataset()
        _,account=self.request('/api/paper/accounts','POST',dict(name='rules',currency='CNY',initialCash=30000),self.a)
        with self.server.store.db()as db:
            db.execute('UPDATE datasets SET bars=? WHERE id=?',(json.dumps([dict(date=d,open=100,high=106,low=99,close=102,volume=1000)for d in ['2026-09-22','2026-09-23','2026-09-24','2026-09-28','2026-09-29','2026-09-30']]),identity))
        with patch.object(self.server.live.provider,'quote',return_value=quote()):self.server.live.refresh_quote(STOCK)
        body=dict(accountId=account['id'],datasetId=identity,side='buy',quantity=10,feeBps=0,slippageBps=0,idempotencyKey='bad-lot')
        self.assertEqual(self.request('/api/paper/orders','POST',body,self.a)[0],409)
        self.assertEqual(self.request('/api/paper/accounts/'+account['id'],user=self.a)[1]['cash'],30000)
        body.update(quantity=100,idempotencyKey='buy-valid');self.assertEqual(self.request('/api/paper/orders','POST',body,self.a)[0],201)
        a=self.request('/api/paper/accounts/'+account['id'],user=self.a)[1]
        self.assertEqual((a['positions'][0]['availableQuantity'],a['positions'][0]['lockedQuantity']),(0,100))
        body.update(side='sell',idempotencyKey='same-day');self.assertEqual(self.request('/api/paper/orders','POST',body,self.a)[0],409)
        with self.server.store.db()as db:
            db.execute("UPDATE paper_orders SET filled_at='2026-01-02T02:00:00+00:00' WHERE account_id=?",(account['id'],))
        body['idempotencyKey']='next-day';code,fill=self.request('/api/paper/orders','POST',body,self.a)
        self.assertEqual(code,201);self.assertEqual(fill['fee'],5.93)
        a=self.request('/api/paper/accounts/'+account['id'],user=self.a)[1]
        self.assertEqual(a['positions'],[]);self.assertEqual(round(a['cash'],2),29993.39)
        mocked_session.side_effect=None;mocked_session.return_value=dict(canFill=False,phase='集合竞价')
        body.update(side='buy',idempotencyKey='auction');self.assertEqual(self.request('/api/paper/orders','POST',body,self.a)[0],409)

    @patch('trading_rules.session',side_effect=lambda market:dict(canFill=True,phase='正常交易',tradeDate=trading.local_time(market).date().isoformat()))
    def test_us_cash_settlement_preserves_equity_and_releases_once(self, mocked_session):
        stock={**STOCK,'market':'US','symbol':'AAPL','exchange':'NASDAQ','currency':'USD'}
        with self.server.store.db()as db:db.execute('INSERT INTO market_stocks VALUES (?,?,?,?,?,?,?,?)',(*[stock[k]for k in ('market','symbol','name','exchange','currency','sector','source')],datetime.now(timezone.utc).isoformat()))
        with patch.object(self.server.live.provider,'yahoo',return_value=history()):code,d=self.request('/api/live/datasets','POST',dict(market='US',symbol='AAPL'),self.a)
        self.assertEqual(code,201)
        _,a=self.request('/api/paper/accounts','POST',dict(name='US cash',currency='USD',initialCash=1000),self.a)
        with patch.object(self.server.live.provider,'quote',return_value={**quote(),'price':100,'currency':'USD'}):self.server.live.refresh_quote(stock)
        body=dict(accountId=a['id'],datasetId=d['id'],side='buy',quantity=5,feeBps=0,slippageBps=0,idempotencyKey='buy')
        self.assertEqual(self.request('/api/paper/orders','POST',body,self.a)[0],201)
        body.update(side='sell',idempotencyKey='sell');self.assertEqual(self.request('/api/paper/orders','POST',body,self.a)[0],201)
        account=self.request('/api/paper/accounts/'+a['id'],user=self.a)[1]
        self.assertEqual((account['cash'],account['unsettledCash'],account['equity']),(500.0,499.99,999.99))
        body.update(side='buy',quantity=6,idempotencyKey='unsettled');self.assertEqual(self.request('/api/paper/orders','POST',body,self.a)[0],409)
        maturity=date.fromisoformat(account['pendingSettlements'][0]['settlement_date'])
        with patch('trading_rules.local_time',return_value=datetime.combine(maturity,datetime.min.time(),tzinfo=timezone.utc).replace(hour=16)):
            before=self.request('/api/paper/accounts/'+a['id'],user=self.a)[1]
        self.assertEqual((before['cash'],before['unsettledCash']),(500.0,499.99))
        with patch('trading_rules.local_time',return_value=datetime.combine(maturity,datetime.min.time(),tzinfo=timezone.utc).replace(hour=18)):
            account=self.request('/api/paper/accounts/'+a['id'],user=self.a)[1]
            again=self.request('/api/paper/accounts/'+a['id'],user=self.a)[1]
        self.assertEqual((account['cash'],account['unsettledCash'],again['cash']),(999.99,0,999.99))

    def test_directory_refresh_is_queued_once_without_network(self):
        self.server.live.process_cycle();self.server.live.process_cycle()
        with self.server.store.db()as db:self.assertEqual(db.execute("SELECT count(*) FROM potential_jobs WHERE tenant_id='system' AND kind='sync'").fetchone()[0],3)
    def test_subscriptions_are_private_and_limited(self):
        self.assertEqual(self.request('/api/live/subscribe','POST',dict(market='CN',symbols=['fake']),self.a)[0],404)
        self.assertEqual(self.request('/api/live/subscribe','POST',dict(market='CN',symbols=['sh600519'],selected='sh600519'),self.a)[0],200)
        with self.server.store.db()as db:self.assertEqual(db.execute('SELECT count(*) FROM live_subscriptions').fetchone()[0],1)
        self.assertEqual(self.request('/api/live/subscribe','POST',dict(market='CN',symbols=[]),self.b)[0],200)
        with self.server.store.db()as db:self.assertEqual(db.execute('SELECT count(*) FROM live_subscriptions').fetchone()[0],1)
if __name__=='__main__':unittest.main()
