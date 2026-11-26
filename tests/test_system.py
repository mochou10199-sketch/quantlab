import concurrent.futures
import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from server import make_server, Store
from generator import generate, validate_output
from quant import parse_csv, backtest

CSV = 'date,open,high,low,close,volume\n2025-01-01,100,102,99,101,10000\n2025-01-02,110,112,108,111,10000\n2025-01-03,120,122,118,121,10000\n2025-01-04,130,132,128,131,10000\n'

class QuantTests(unittest.TestCase):
    def test_next_open_and_accounting(self):
        r = backtest(parse_csv(CSV), {'strategy':'buy_hold','initialCash':10000,'maxPositionPct':100,'feeBps':0,'slippageBps':0,'stopLossPct':100,'maxDrawdownPct':100})
        trade = r['trades'][0]
        self.assertEqual((trade['signalDate'],trade['date'],trade['price']),('2025-01-01','2025-01-02',110))
        self.assertEqual(trade['quantity'],90)
        self.assertEqual(r['metrics']['finalEquity'],100+90*131)
        self.assertEqual(r['metrics']['openQuantity'],90)

    def test_fees_slippage_position_limit(self):
        r=backtest(parse_csv(CSV),{'strategy':'buy_hold','initialCash':10000,'maxPositionPct':50,'feeBps':10,'slippageBps':10})
        t=r['trades'][0]
        self.assertAlmostEqual(t['price'],110.11)
        self.assertLessEqual(t['quantity']*t['price']+t['fee'],5000)
        self.assertAlmostEqual(r['curve'][1]['equity'],10000-t['quantity']*t['price']-t['fee']+t['quantity']*111)

    def test_csv_rejects_bad_data(self):
        for raw in [CSV.replace('2025-01-02','2025-01-01'),CSV.replace('100,102,99','100,90,99'),CSV.replace('100,102','NaN,102'),CSV.replace('10000','-1'),CSV.replace('2025-01-04','2025-1-4')]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):parse_csv(raw)

    def test_no_lookahead_in_sma(self):
        values=[10,11,12,13,14,12,10,9,8,11,13,15]
        bars=[dict(date='2025-01-%02d'%(i+1),open=p+.5,high=p+1,low=p-1,close=p,volume=1000) for i,p in enumerate(values)]
        parameters={'fast':2,'slow':3,'feeBps':0,'slippageBps':0,'stopLossPct':100,'maxDrawdownPct':100}
        full=backtest(bars,parameters)
        short=backtest(bars[:8],parameters)
        self.assertEqual(short['curve'],full['curve'][:8])
        self.assertEqual(short['trades'],[x for x in full['trades'] if x['date']<=bars[7]['date']])
        self.assertTrue(all(x['signalDate']<x['date'] for x in full['trades']))

    def test_risk_halt_and_zero_volume(self):
        bars=[dict(date='2025-01-%02d'%(i+1),open=p,high=p+1,low=p-1,close=p,volume=1000) for i,p in enumerate([100,100,50,50,150,160])]
        r=backtest(bars,{'strategy':'buy_hold','maxPositionPct':100,'maxDrawdownPct':10,'feeBps':0,'slippageBps':0})
        self.assertTrue(r['metrics']['riskHalted'])
        self.assertEqual([t['side'] for t in r['trades']],['buy','sell'])
        bars[1]['volume']=0
        r=backtest(bars,{'strategy':'buy_hold','maxPositionPct':100,'maxDrawdownPct':100,'stopLossPct':100,'feeBps':0,'slippageBps':0})
        self.assertEqual(r['trades'][0]['date'],'2025-01-03')

    def test_close_stop_executes_on_next_open(self):
        bars=[dict(date='2025-01-%02d'%(i+1),open=p,high=p+1,low=p-1,close=p,volume=1000) for i,p in enumerate([100,100,80,70])]
        r=backtest(bars,{'strategy':'buy_hold','maxPositionPct':100,'stopLossPct':10,'maxDrawdownPct':100,'feeBps':0,'slippageBps':0,'settlementDays':1})
        sell=r['trades'][1]
        self.assertEqual((sell['signalDate'],sell['date'],sell['price']),('2025-01-03','2025-01-04',70))
        self.assertEqual(sell['reason'],'收盘止损信号')
        self.assertEqual(r['metrics']['finalEquity'],70000)

    def test_lot_and_parameters(self):
        r=backtest(parse_csv(CSV),{'strategy':'buy_hold','lotSize':100,'initialCash':10000})
        self.assertEqual(r['trades'],[])
        for p in [{'fast':20,'slow':5},{'initialCash':'nan'},{'lotSize':1.5},{'strategy':'unknown'}]:
            with self.assertRaises(ValueError):backtest(parse_csv(CSV),p)

class APITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.path=Path(cls.tmp.name)/'test.db'
        cls.server=make_server(cls.path,0,worker=False,strict_data=False)
        cls.port=cls.server.server_port
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.tmp.cleanup()

    def setUp(self):
        while self.server.store.process_one():
            pass

    def request(self,path,method='GET',body=None,session=None,extra=None):
        connection=http.client.HTTPConnection('127.0.0.1',self.port,timeout=10)
        headers={'Content-Type':'application/json'}
        if session:headers.update(Cookie=session['cookie'],**{'X-CSRF-Token':session['csrfToken']})
        if extra:headers.update(extra)
        connection.request(method,path,json.dumps(body).encode() if body is not None else None,headers)
        response=connection.getresponse();raw=response.read();status=response.status
        data=json.loads(raw) if response.getheader('Content-Type','').startswith('application/json') else raw
        cookie=response.getheader('Set-Cookie')
        connection.close()
        if cookie and isinstance(data,dict):data['cookie']=cookie.split(';')[0]
        return status,data

    def user(self):
        import uuid
        code,data=self.request('/api/auth/register','POST',{'username':'u'+uuid.uuid4().hex,'password':'StrongPassword123'})
        self.assertEqual(code,200);return data

    def project(self,user):
        import uuid
        payload={'idea':'我想研究量化策略并进行模拟交易','sourceVersion':'0.1.0','idempotencyKey':uuid.uuid4().hex}
        code,value=self.request('/api/projects','POST',payload,user);self.assertEqual(code,202)
        return value['projectId'],payload

    def dataset(self,user):
        code,value=self.request('/api/datasets','POST',{'symbol':'TEST','market':'test-market','currency':'CNY','source':'test fixture','csv':CSV},user)
        self.assertEqual(code,201);return value['id']

    def account(self,user):
        code,value=self.request('/api/paper/accounts','POST',{'name':'test','currency':'CNY','initialCash':10000},user)
        self.assertEqual(code,201);return value['id']

    def test_contracts_idempotency_and_validation(self):
        user=self.user();project,payload=self.project(user)
        code,value=self.request('/api/projects','POST',payload,user);self.assertEqual((code,value['projectId']),(202,project))
        self.assertTrue(value['reused'])
        payload['idea']='different';self.assertEqual(self.request('/api/projects','POST',payload,user)[0],409)
        payload['sourceVersion']='wrong';code,value=self.request('/api/projects','POST',payload,user)
        self.assertEqual(code,400);self.assertEqual(value['error']['fields'][0]['path'],'sourceVersion')
        self.assertEqual(self.request('/api/projects/'+project+'/checklist?direction=invalid',session=user)[0],400)
        self.server.store.process_one()
        code,value=self.request('/api/projects/'+project,session=user)
        self.assertEqual(value['status'],'waiting_confirmation');self.assertIsNotNone(value['currentVersionId'])
        code,value=self.request('/api/projects/'+project+'/checklist',session=user)
        self.assertEqual(len(value['items'])+len(value['outOfScopeItems']),18)
        for item in value['items']+value['outOfScopeItems']:
            self.assertEqual(item['status'],'pending');self.assertTrue(item['sourceScenarioId']);self.assertTrue(item['reason'])

    def test_confirm_gate_deferred_and_revision(self):
        user=self.user();project,_=self.project(user);self.server.store.process_one()
        self.assertEqual(self.request('/api/projects/'+project+'/confirm','POST',{},user)[0],409)
        _,value=self.request('/api/projects/'+project+'/checklist',session=user);items=value['items']+value['outOfScopeItems']
        first=items[0];endpoint='/api/projects/'+project+'/checklist/'+first['id']
        self.assertEqual(self.request(endpoint,'PATCH',{'status':'confirmed','note':'','revision':0},user)[0],400)
        self.assertEqual(self.request(endpoint,'PATCH',{'status':'deferred','note':'待补充','revision':0},user)[0],200)
        self.assertEqual(self.request(endpoint,'PATCH',{'status':'confirmed','note':'已核对','revision':0},user)[0],409)
        for item in items[1:]:
            rev=0
            self.assertEqual(self.request('/api/projects/'+project+'/checklist/'+item['id'],'PATCH',{'status':'confirmed','note':'测试评审决定','revision':rev},user)[0],200)
        self.assertEqual(self.request('/api/projects/'+project+'/confirm','POST',{},user)[0],409)
        self.assertEqual(self.request(endpoint,'PATCH',{'status':'confirmed','note':'已明确决定','revision':1},user)[0],200)
        self.assertEqual(self.request('/api/projects/'+project+'/confirm','POST',{},user)[0],200)
        self.assertEqual(self.request('/api/projects/'+project+'/confirm','POST',{},user)[0],409)
        _,audit=self.request('/api/projects/'+project+'/audit',session=user)
        self.assertNotIn('测试评审决定',json.dumps(audit));self.assertEqual(audit['events'][-1]['event_type'],'status_changed')

    def test_auth_isolation_csrf_origin(self):
        a,b=self.user(),self.user();project,_=self.project(a);dataset=self.dataset(a);account=self.account(a)
        self.assertEqual(self.request('/api/projects')[0],401)
        for path in ['/api/projects/'+project,'/api/datasets/'+dataset,'/api/paper/accounts/'+account]:
            code,value=self.request(path,session=b);self.assertEqual(code,404);self.assertEqual(value['error']['message'],'资源不存在')
        self.assertEqual(self.request('/api/paper/accounts','POST',{},a,{'X-CSRF-Token':'wrong'})[0],403)
        self.assertEqual(self.request('/api/paper/accounts','POST',{},a,{'Origin':'https://evil.example'})[0],403)
        self.assertEqual(self.request('/api/projects',session=a,extra={'Host':'evil.example'})[0],403)
        self.assertEqual(self.request('/api/auth/logout','POST',{},a)[0],200)
        self.assertEqual(self.request('/api/auth/me',session=a)[0],401)

    def test_failure_checkpoint_and_restart(self):
        user=self.user();project,_=self.project(user)
        self.server.store.process_one(generator=lambda *args:[{'title':'invalid'}])
        _,value=self.request('/api/projects/'+project,session=user)
        self.assertEqual(value['status'],'failed');self.assertIsNone(value['currentVersionId']);self.assertTrue(value['idea'])
        _,checklist=self.request('/api/projects/'+project+'/checklist',session=user);self.assertEqual(checklist['items'],[])
        reopened=Store(self.path)
        with reopened.db() as db:self.assertEqual(db.execute('SELECT status FROM projects WHERE id=?',(project,)).fetchone()[0],'failed')

    def test_quant_end_to_end_and_order_idempotency(self):
        user=self.user();dataset=self.dataset(user);account=self.account(user)
        code,result=self.request('/api/backtests','POST',{'datasetId':dataset,'parameters':{'strategy':'buy_hold'}},user);self.assertEqual(code,201)
        self.assertEqual(self.request('/api/backtests/'+result['id'],session=user)[1]['report'],result['report'])
        order={'accountId':account,'datasetId':dataset,'side':'buy','quantity':10,'feeBps':0,'slippageBps':0,'idempotencyKey':'same-order'}
        code,value=self.request('/api/paper/orders','POST',order,user);self.assertEqual(code,201)
        code,value2=self.request('/api/paper/orders','POST',order,user);self.assertEqual(value['id'],value2['id']);self.assertTrue(value2['reused'])
        _,balance=self.request('/api/paper/accounts/'+account,session=user)
        self.assertEqual(balance['cash'],10000-10*131);self.assertEqual(balance['equity'],10000);self.assertEqual(len(balance['orders']),1)
        self.assertEqual(balance['orders'][0]['price_date'],'2025-01-04')
        order['quantity']=11;self.assertEqual(self.request('/api/paper/orders','POST',order,user)[0],409)
        order.update(quantity=100000,idempotencyKey='too-big');self.assertEqual(self.request('/api/paper/orders','POST',order,user)[0],409)
        order.update(side='sell',quantity=11,idempotencyKey='sell-big');self.assertEqual(self.request('/api/paper/orders','POST',order,user)[0],409)
        order.update(quantity=10,idempotencyKey='sell-all');self.assertEqual(self.request('/api/paper/orders','POST',order,user)[0],201)
        _,balance=self.request('/api/paper/accounts/'+account,session=user);self.assertEqual(balance['cash'],10000);self.assertEqual(balance['positions'],[])

    def test_concurrent_duplicate_orders(self):
        user=self.user();dataset=self.dataset(user);account=self.account(user)
        order={'accountId':account,'datasetId':dataset,'side':'buy','quantity':10,'feeBps':0,'slippageBps':0,'idempotencyKey':'parallel'}
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            results=list(pool.map(lambda _:self.request('/api/paper/orders','POST',order,user),range(5)))
        self.assertEqual(sorted(code for code,_ in results),[200,200,200,200,201])
        self.assertEqual(len({value['id'] for _,value in results}),1)

    def test_database_process_lock(self):
        with self.assertRaises(RuntimeError):
            make_server(self.path,0,worker=False,strict_data=False)

    def test_gateway_schema_rejects_confirmed_status_and_extra_fields(self):
        items=generate('待确认')
        items[0]['status']='confirmed'
        with self.assertRaises(ValueError):validate_output({'items':items})
        items=generate('待确认');items[0]['profit']='编造字段'
        with self.assertRaises(ValueError):validate_output({'items':items})

    def test_rate_limit(self):
        user=self.user();key=user['username']
        self.server.store.throttle(key,1)
        from server import APIError
        with self.assertRaises(APIError) as exc:self.server.store.throttle(key,1)
        self.assertEqual(exc.exception.status,429)

    def test_running_task_recovery(self):
        user=self.user();project,_=self.project(user)
        with self.server.store.db() as db:
            self.server.store.transition(db,project,'worker_started')
        reopened=Store(self.path)
        self.assertTrue(reopened.process_one())
        _,value=self.request('/api/projects/'+project,session=user)
        self.assertEqual(value['status'],'waiting_confirmation')

    def test_live_contract_responses(self):
        from schema_checks import check
        contract=json.loads((Path(__file__).resolve().parents[1]/'app'/'openapi.json').read_text())
        user=self.user();project,payload=self.project(user);self.server.store.process_one()
        dataset=self.dataset(user);account=self.account(user)
        paths=[('/api/auth/me','SessionInfo'),('/api/projects/'+project,'API-002.response'),('/api/projects/'+project+'/checklist','API-003.response'),('/api/datasets/'+dataset,'Dataset'),('/api/paper/accounts/'+account,'PaperAccountGet')]
        for path,schema in paths:
            status,value=self.request(path,session=user);self.assertEqual(status,200)
            if schema=='PaperAccountGet':shape=contract['paths']['/api/paper/accounts/{accountId}']['get']['responses']['200']['content']['application/json']['schema']
            else:shape=contract['components']['schemas'][schema]
            check(self,contract,shape,value)
        _,result=self.request('/api/backtests','POST',{'datasetId':dataset,'parameters':{'strategy':'buy_hold'}},user)
        check(self,contract,contract['components']['schemas']['BacktestResult'],result)
        check(self,contract,contract['components']['schemas']['ModelOutput'],{'items':generate('想法')})

    def test_http_rate_limit(self):
        user=self.user()
        with self.server.store.db() as db:
            identity=db.execute('SELECT id FROM users WHERE username=?',(user['username'],)).fetchone()[0]
        for _ in range(120):self.server.store.throttle(identity)
        code,value=self.request('/api/auth/me',session=user)
        self.assertEqual(code,429);self.assertTrue(value['error']['retryable'])
        connection=http.client.HTTPConnection('127.0.0.1',self.port)
        connection.request('GET','/api/auth/me',headers={'Cookie':user['cookie']})
        response=connection.getresponse();self.assertEqual(response.getheader('Retry-After'),'60');response.read();connection.close()

    def test_static_shell(self):
        code,value=self.request('/backtest');self.assertEqual(code,200);self.assertIn(b'QuantLab',value)

if __name__=='__main__':unittest.main(verbosity=2)
