import json
import time
import threading
import unittest
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
import test_potential as helpers
from potential import analyze
import trading_rules as trading

class AutoTraderTests(unittest.TestCase):
    request=helpers.PotentialAPITests.request
    user=helpers.PotentialAPITests.user
    tearDown=helpers.PotentialAPITests.tearDown
    def setUp(self):
        helpers.PotentialAPITests.setUp(self)
        self.server.strict_data=True
        # Trading behavior tests use a known regime; unknown-data behavior is tested separately.
        regime=patch.object(self.server.autopilot,'market_regime',return_value={'regime':'bull','exposureCap':1.0,'scoreBonus':0.0,'turboPosBoost':1.0})
        regime.start();self.addCleanup(regime.stop)
        code,value=self.request('/api/paper/accounts','POST',dict(name='isolated test',currency='CNY',initialCash=100000),self.a)
        self.assertEqual(code,201);self.account=value['id'];self.path='/api/paper/accounts/'+self.account+'/autopilot'
        self.now=datetime.now(timezone.utc);self.day=trading.local_time('CN',self.now).date().isoformat()
        with self.server.store.db()as db:
            tenant=db.execute("SELECT tenant_id FROM users WHERE username='alice'").fetchone()[0];self.tenant=tenant
            s=helpers.STOCK
            db.execute('INSERT INTO market_stocks(market,symbol,name,exchange,currency,sector,source,synced_at) VALUES(?,?,?,?,?,?,?,?)',(s['market'],s['symbol'],s['name'],s['exchange'],s['currency'],None,'isolated fixture',self.now.isoformat()))
            bars=[dict(date=(self.now-timedelta(days=10-i)).date().isoformat(),open=10,high=11,low=9,close=10,volume=1000)for i in range(10)]
            db.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?,?)',('auto-data',tenant,'CN:sh600519','CN','CNY','isolated fixture',self.now.isoformat(),json.dumps(bars)))
            db.execute('INSERT INTO dataset_sources VALUES(?,?,?,?,?,?,?,?)',('auto-data','CN','sh600519','https://example.org',self.now.isoformat(),'test',None,self.now.isoformat()))
            r=analyze(helpers.fixture(self.now),as_of=self.now);r['score']=80;next(f for f in r['factors']if f['key']=='momentum')['score']=70
            self.server.potential.save_result(db,tenant,'CN','sh600519',r)
        self.quote(10)
    def quote(self,price,fresh=True):
        q=dict(price=price,previousClose=price,currency='CNY',asOf=self.now.isoformat()if fresh else'2020-01-01T00:00:00+00:00',fetchedAt=datetime.now(timezone.utc).isoformat(),source='isolated fixture')
        with self.server.store.db()as db:db.execute('INSERT INTO market_quotes VALUES(?,?,?,?,?) ON CONFLICT(market,symbol) DO UPDATE SET quote=excluded.quote,error=NULL',('CN','sh600519',json.dumps(q),self.now.isoformat(),None))
    def start(self,**config):
        code,_=self.request(self.path,'POST',dict(enabled=True,config=config),self.a);self.assertEqual(code,200)
    def cycle(self):
        with patch('trading_rules.session',return_value=dict(canFill=True,phase='continuous',tradeDate=self.day)),patch.object(self.server.autopilot,'prepare'):
            self.server.autopilot.cycle(self.account)
    def reset_cycle(self):
        with self.server.store.db()as db:db.execute('UPDATE paper_autopilot SET last_run=0 WHERE account_id=?',(self.account,))
    def test_unknown_regime_blocks_new_buys(self):
        self.start()
        with patch.object(self.server.autopilot,'market_regime',return_value={'regime':'unknown','exposureCap':0.0,'scoreBonus':0.0,'turboPosBoost':0.0}):
            self.cycle()
        with self.server.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM paper_orders WHERE account_id=?',(self.account,)).fetchone()[0],0)
            event=db.execute('SELECT message FROM paper_auto_events WHERE account_id=? ORDER BY id DESC LIMIT 1',(self.account,)).fetchone()
            self.assertIn('市场基准数据不足',event['message'])
    def test_unknown_regime_still_checks_stop_loss(self):
        self.start();self.cycle();self.quote(9.1)
        with self.server.store.db() as db:
            db.execute('UPDATE paper_orders SET filled_at=?',((self.now-timedelta(days=1)).isoformat(),))
        self.reset_cycle()
        with patch.object(self.server.autopilot,'market_regime',return_value={'regime':'unknown','exposureCap':0.0,'scoreBonus':0.0,'turboPosBoost':0.0}):
            self.cycle()
        with self.server.store.db() as db:
            sides=[r['side'] for r in db.execute('SELECT side FROM paper_orders WHERE account_id=? ORDER BY rowid',(self.account,))]
            self.assertEqual(sides,['buy','sell'])
    def test_default_stopped_and_account_isolation_and_validation(self):
        self.assertFalse(self.request(self.path,user=self.a)[1]['enabled'])
        self.assertEqual(self.request(self.path,user=self.b)[0],404)
        self.assertEqual(self.request(self.path,'POST',dict(enabled=True,config={'maxPositionPct':90}),self.a)[0],400)
        self.assertFalse(self.request(self.path,user=self.a)[1]['enabled'])
    def test_auto_buy_reinvest_position_cap_and_duplicate_cycle(self):
        self.start();self.cycle();self.cycle()
        with self.server.store.db()as db:
            orders=db.execute('SELECT * FROM paper_orders WHERE account_id=?',(self.account,)).fetchall();account=db.execute('SELECT cash FROM paper_accounts WHERE id=?',(self.account,)).fetchone()
        self.assertEqual(len(orders),1);self.assertEqual(orders[0]['side'],'buy')
        self.assertLessEqual(orders[0]['quantity']*orders[0]['price']+orders[0]['fee'],20000)
        self.assertGreaterEqual(account['cash'],20000)
    def test_stale_quote_and_closed_market_never_fill(self):
        self.start();self.quote(10,False);self.cycle()
        with self.server.store.db()as db:self.assertEqual(db.execute('SELECT count(*) FROM paper_orders').fetchone()[0],0)
        self.reset_cycle();self.quote(10)
        with patch('trading_rules.session',return_value=dict(canFill=False,phase='closed',tradeDate=self.day)),patch.object(self.server.autopilot,'prepare'):self.server.autopilot.cycle(self.account)
        with self.server.store.db()as db:self.assertEqual(db.execute('SELECT count(*) FROM paper_orders').fetchone()[0],0)
    def test_stop_loss_respects_same_day_lock_then_sells(self):
        self.start();self.cycle();self.quote(9.1);self.reset_cycle();self.cycle()
        with self.server.store.db()as db:
            self.assertEqual(db.execute('SELECT count(*) FROM paper_orders').fetchone()[0],1)
            db.execute('UPDATE paper_orders SET filled_at=?',((self.now-timedelta(days=1)).isoformat(),))
        self.reset_cycle();self.cycle()
        with self.server.store.db()as db:
            orders=db.execute('SELECT side FROM paper_orders ORDER BY rowid').fetchall();self.assertEqual([r['side']for r in orders],['buy','sell'])
    def test_daily_limit_and_risk_pause_are_persistent(self):
        self.start(maxDailyTrades=1);self.cycle();self.quote(9.1)
        with self.server.store.db()as db:
            db.execute('UPDATE paper_orders SET filled_at=?',((self.now-timedelta(days=1)).isoformat(),))
            db.execute('UPDATE paper_autopilot SET last_run=0,high_water=200000')
        self.cycle();value=self.request(self.path,user=self.a)[1]
        self.assertFalse(value['enabled']);self.assertEqual(value['status'],'risk_paused')
        self.assertTrue(any(e['kind']=='risk'for e in value['events']))
    def test_stop_prevents_future_orders(self):
        self.start();self.request(self.path,'POST',dict(enabled=False),self.a);self.cycle()
        with self.server.store.db()as db:self.assertEqual(db.execute('SELECT count(*) FROM paper_orders').fetchone()[0],0)
    def test_quote_event_bypasses_fallback_without_network_and_respects_lock(self):
        self.start();self.cycle();self.quote(9.1)
        with patch('trading_rules.session',return_value=dict(canFill=True,phase='continuous',tradeDate=self.day)),patch.object(self.server.autopilot,'prepare',side_effect=AssertionError('Network on critical path')):
            self.assertIsNone(self.server.autopilot.cycle(self.account))
            self.assertTrue(self.server.autopilot.cycle(self.account,force=True))
        with self.server.store.db()as db:
            self.assertEqual(db.execute('SELECT count(*) FROM paper_orders').fetchone()[0],1)
            self.assertTrue(db.execute("SELECT 1 FROM paper_auto_events WHERE kind='skip'").fetchone())
    def test_force_cannot_bypass_stop_or_stale_quote(self):
        self.start();self.quote(10,False)
        with patch('trading_rules.session',return_value=dict(canFill=True,phase='continuous',tradeDate=self.day)):
            self.server.autopilot.cycle(self.account,force=True)
            self.request(self.path,'POST',dict(enabled=False),self.a)
            self.quote(10);self.server.autopilot.cycle(self.account,force=True)
        with self.server.store.db()as db:self.assertEqual(db.execute('SELECT count(*) FROM paper_orders').fetchone()[0],0)
    def test_latency_statistics_are_real_and_tenant_isolated(self):
        self.start();self.cycle()
        value=self.request('/api/performance',user=self.a)[1]
        rows=[x for x in value['measurements']if x['operation']=='automatic_decision']
        self.assertEqual(len(rows),1);self.assertGreater(rows[0]['lastMs'],0)
        self.assertEqual(self.request('/api/performance',user=self.b)[1]['measurements'],[])
    def test_busy_writer_rejects_retryably_without_changing_cash(self):
        with self.server.store.db()as db:
            db.execute('BEGIN IMMEDIATE')
            code,value=self.request('/api/paper/orders','POST',dict(accountId=self.account,datasetId='auto-data',side='buy',quantity=100,idempotencyKey='busy-key'),self.a)
            self.assertEqual(code,503);self.assertTrue(value['error']['retryable'])
            self.assertEqual(db.execute('SELECT cash FROM paper_accounts WHERE id=?',(self.account,)).fetchone()[0],100000)
        with patch('trading_rules.session',return_value=dict(canFill=True,phase='continuous',tradeDate=self.day)):
            code,_=self.request('/api/paper/orders','POST',dict(accountId=self.account,datasetId='auto-data',side='buy',quantity=100,idempotencyKey='busy-key'),self.a)
            self.assertEqual(code,201)
    def test_quote_wakes_worker_before_sixty_second_fallback(self):
        self.start();self.cycle()
        original=self.server.autopilot.cycle;done=threading.Event()
        def observed(identity,force=False):
            result=original(identity,force)
            if force:done.set()
            return result
        with patch('trading_rules.session',return_value=dict(canFill=True,phase='continuous',tradeDate=self.day)),patch.object(self.server.autopilot,'prepare'),patch.object(self.server.autopilot,'cycle',side_effect=observed):
            self.server.autopilot.start(self.server.stop_worker)
            try:
                self.server.autopilot.quote_committed('CN')
                self.assertTrue(done.wait(2),'Quote notification must wake worker without waiting for timer')
            finally:
                self.server.stop_worker.set();self.server.autopilot.wakeup.set()
                time.sleep(.05)
    def test_account_events_do_not_cross_tenant_or_account(self):
        events=self.server.paper_events
        events.publish(self.tenant,self.account)
        self.assertEqual(events.wait(self.tenant,self.account,0,timeout=0),1)
        self.assertEqual(events.wait('other-tenant',self.account,0,timeout=0),0)
        self.assertEqual(events.wait(self.tenant,'other-account',0,timeout=0),0)
        self.assertEqual(self.request('/api/paper/accounts/'+self.account+'/events',user=self.b)[0],404)
    def second_stock(self):
        with self.server.store.db()as db:
            db.execute("INSERT INTO market_stocks SELECT market,'sh600001','isolated second',exchange,currency,sector,source,synced_at FROM market_stocks WHERE symbol='sh600519'")
            db.execute("INSERT INTO datasets SELECT 'second-data',tenant_id,'CN:sh600001',market,currency,source,imported_at,bars FROM datasets WHERE id='auto-data'")
            db.execute("INSERT INTO dataset_sources SELECT 'second-data',market,'sh600001',source_url,fetched_at,content_hash,error,checked_at FROM dataset_sources WHERE dataset_id='auto-data'")
            db.execute("INSERT INTO market_quotes SELECT market,'sh600001',quote,attempted_at,error FROM market_quotes WHERE symbol='sh600519'")
            row=db.execute("SELECT result FROM potential_results WHERE tenant_id=? AND symbol='sh600519'",(self.tenant,)).fetchone()
            result=json.loads(row['result']);result['analyzedAt']=self.now.isoformat()
            self.server.potential.save_result(db,self.tenant,'CN','sh600001',result)
    def test_stale_holding_allows_other_sell_blocks_buys_and_preserves_risk_baseline(self):
        self.second_stock();self.start()
        with self.server.store.db()as db:
            db.execute('INSERT INTO paper_positions VALUES(?,?,?,?)',(self.account,'CN:sh600519',100,1000))
            db.execute('INSERT INTO paper_positions VALUES(?,?,?,?)',(self.account,'CN:sh600001',100,1200))
            db.execute('UPDATE paper_autopilot SET high_water=200000,day=?,day_equity=150000 WHERE account_id=?',(self.day,self.account))
        self.quote(10,False);self.cycle()
        with self.server.store.db()as db:
            orders=db.execute('SELECT symbol,side FROM paper_orders WHERE account_id=?',(self.account,)).fetchall()
            self.assertEqual([(r['symbol'],r['side'])for r in orders],[('CN:sh600001','sell')])
            control=db.execute('SELECT * FROM paper_autopilot WHERE account_id=?',(self.account,)).fetchone()
            self.assertEqual(control['high_water'],200000);self.assertEqual(control['day_equity'],150000);self.assertTrue(control['enabled'])
        self.assertTrue(any(e['detail'].get('equity','absent') is None for e in self.request(self.path,user=self.a)[1]['events']))
    def test_market_scan_is_bounded_deduplicated_and_advances_past_failed_batch(self):
        self.start()
        with self.server.store.db()as db:
            for i in range(30):db.execute("INSERT INTO market_stocks SELECT market,?,name,exchange,currency,sector,source,synced_at FROM market_stocks WHERE symbol='sh600519'",('scan%03d'%i,))
            account=dict(db.execute('SELECT * FROM paper_accounts WHERE id=?',(self.account,)).fetchone())
        self.server.autopilot.queue_scan(account);self.server.autopilot.queue_scan(account)
        with self.server.store.db()as db:
            jobs=db.execute("SELECT * FROM potential_jobs WHERE kind='auto_scan'").fetchall();self.assertEqual(len(jobs),1)
            first=set(json.loads(jobs[0]['symbols']));self.assertEqual(len(first),25)
            self.assertEqual(jobs[0]['tenant_id'],self.tenant)
            db.execute("UPDATE potential_jobs SET status='failed' WHERE kind='auto_scan'")
        self.server.autopilot.queue_scan(account)
        with self.server.store.db()as db:
            second=db.execute("SELECT symbols FROM potential_jobs WHERE status='queued'").fetchone()
            self.assertFalse(first.intersection(json.loads(second['symbols'])))
        self.assertIsNotNone(self.request(self.path,user=self.a)[1]['marketScan'])
    def test_rotation_requires_fresh_comparison_and_settled_budget(self):
        self.second_stock();self.start(maxPositions=1)
        with self.server.store.db()as db:
            row=db.execute("SELECT result FROM potential_results WHERE tenant_id=? AND symbol='sh600519'",(self.tenant,)).fetchone();r=json.loads(row['result']);r['score']=50;r['analyzedAt']=self.now.isoformat()
            next(f for f in r['factors']if f['key']=='momentum')['score']=50
            self.server.potential.save_result(db,self.tenant,'CN','sh600519',r)
            db.execute('INSERT INTO paper_positions VALUES(?,?,?,?)',(self.account,'CN:sh600519',100,1000))
        self.cycle()
        with self.server.store.db()as db:
            orders=db.execute('SELECT symbol,side FROM paper_orders ORDER BY rowid').fetchall()
            self.assertEqual([(r['symbol'],r['side'])for r in orders],[('CN:sh600519','sell'),('CN:sh600001','buy')])
    def test_rotation_rejects_locked_stale_and_underfunded_candidates(self):
        self.second_stock();self.start(maxPositions=1)
        with self.server.store.db()as db:
            result=json.loads(db.execute("SELECT result FROM potential_results WHERE tenant_id=? AND symbol='sh600519'",(self.tenant,)).fetchone()[0]);result['score']=50;result['analyzedAt']=self.now.isoformat()
            next(f for f in result['factors']if f['key']=='momentum')['score']=50
            self.server.potential.save_result(db,self.tenant,'CN','sh600519',result)
            db.execute('INSERT INTO paper_positions VALUES(?,?,?,?)',(self.account,'CN:sh600519',100,1000))
            account=dict(db.execute('SELECT * FROM paper_accounts WHERE id=?',(self.account,)).fetchone());config=json.loads(db.execute('SELECT config FROM paper_autopilot WHERE account_id=?',(self.account,)).fetchone()[0])
            candidates=self.server.autopilot.candidates(db,self.tenant,'CNY',65);marks={'CN:sh600519':self.server.live.fresh_quote(db,'CN','sh600519')}
            self.assertIsNotNone(self.server.autopilot.rotation(db,account,candidates,marks,101000,config,self.day))
            with patch('trading_rules.locked_quantity',return_value=100):self.assertIsNone(self.server.autopilot.rotation(db,account,candidates,marks,101000,config,self.day))
            with patch.object(self.server.live,'fresh_quote',return_value={'fresh':False}):self.assertIsNone(self.server.autopilot.rotation(db,account,candidates,marks,101000,config,self.day))
            db.execute('UPDATE paper_accounts SET cash=100 WHERE id=?',(self.account,))
            self.assertIsNone(self.server.autopilot.rotation(db,account,candidates,marks,101000,config,self.day))
