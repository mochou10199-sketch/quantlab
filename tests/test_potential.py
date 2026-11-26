import copy
import http.client
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from public_data import PublicData, DataUnavailable, normalize_statements
from potential import analyze, directional_outlook
from server import make_server

NOW=datetime(2026,10,3,tzinfo=timezone.utc)
STOCK=dict(market='CN',symbol='sh600519',name='测试公司',exchange='SH',currency='CNY',sector=None,source='offline test fixture')
def fixture(as_of=None):
    ref=as_of or NOW
    bars=[dict(date=(ref-timedelta(days=100-i)).date().isoformat(),close=100+i*.2,volume=1000)for i in range(100)]
    return dict(stock=STOCK,quote=dict(price=120,pe=20,pb=2,asOf=ref.isoformat(),currency='CNY'),history=dict(bars=bars),benchmark=dict(bars=bars),news=[],fundamentals=dict(metrics=dict(revenue=1000,netIncome=100,operatingCashFlow=180,freeCashFlow=150,equity=300,debtRatio=.4,netMargin=.1,cashMargin=.18,revenueGrowth=.1,profitGrowth=-.1,reportDate='2026-06-30',cashflowDate='2026-06-30',balanceDate='2026-06-30',disclosedAt='2026-08-01')))
def factor(result,key):return next(f for f in result['factors']if f['key']==key)
class EngineTests(unittest.TestCase):
    def test_beijing_history_uses_real_sina_bars(self):
        stock={**STOCK,'symbol':'bj920000'};p=PublicData()
        rows=[dict(day='2026-09-30',close='14.33',volume='830600'),dict(day='invalid',close='15'),dict(day='2026-09-29',close=None)]
        with patch.object(p,'request',return_value=rows)as request:history=p.history(stock)
        self.assertEqual(len(history['bars']),1);self.assertEqual(history['bars'][0]['close'],14.33)
        self.assertIn('symbol=bj920000',request.call_args[0][0]);self.assertIn('未复权',history['source'])
    def test_tencent_history_prefers_adjusted_closes(self):
        p=PublicData();value={'data':{'sh600519':{'qfqday':[['2026-09-30','1','2','3','1','100']],'day':[['2026-09-30','1','99','100','1','100']]}}}
        with patch.object(p,'request',return_value=value):history=p.tencent_history('sh600519')
        self.assertEqual(history['bars'][0]['close'],2);self.assertIn('前复权',history['source'])
    def test_news_evidence_never_becomes_automatic_policy_impact(self):
        snapshot=fixture();snapshot['news']=[dict(title='公司关税政策公告',publishedAt='2026-10-02',url='https://example.org',publisher='test'),dict(title='公司营业收入公告',publishedAt='2026-10-02',url='https://example.org',publisher='test')]
        r=analyze(snapshot,as_of=NOW)
        self.assertIsNone(factor(r,'policy')['score']);self.assertEqual(factor(r,'policy')['evidenceCount'],1)
        self.assertEqual(factor(r,'governance')['evidenceCount'],2);self.assertIsNone(factor(r,'governance')['score'])
        self.assertEqual(factor(r,'policy')['status'],'evidence_pending')
    def test_eastmoney_news_rejects_unrelated_hits(self):
        p=PublicData();stock={**STOCK,'name':'测试公司'}
        value={'result':{'cmsArticleWebOld':[dict(title='<em>测试公司</em>公告',content='',date='2026-10-02 10:00:00',url='https://example.org',mediaName='test'),dict(title='无关公司公告',content='',date='2026-10-02 10:00:00',url='https://example.org')]}}
        with patch.object(p,'request',return_value='stocknews('+json.dumps(value)+')'):news=p.eastmoney_news(stock)
        self.assertEqual(len(news),1);self.assertNotIn('<em>',news[0]['title']);self.assertTrue(news[0]['publishedAt'].endswith('+08:00'))
    def test_direction_requires_complete_current_evidence(self):
        self.assertEqual(directional_outlook(None,as_of=NOW)['direction'],'unknown')
        result=analyze(fixture(),as_of=NOW)
        result['score']=70
        factor(result,'momentum')['score']=65
        outlook=directional_outlook(result,as_of=NOW)
        self.assertEqual(outlook['direction'],'up');self.assertFalse(outlook['validated'])
        self.assertNotIn('probability',outlook)
        result['score']=35;factor(result,'momentum')['score']=30
        self.assertEqual(directional_outlook(result,as_of=NOW)['direction'],'down')
        factor(result,'momentum')['score']=70
        self.assertEqual(directional_outlook(result,as_of=NOW)['direction'],'mixed')
        result['sufficient']=False
        self.assertEqual(directional_outlook(result,as_of=NOW)['direction'],'unknown')
    def test_stale_or_failed_quotes_cannot_produce_direction(self):
        result=analyze(fixture(),as_of=NOW)
        for quote in [dict(asOf='2026-01-01'),dict(asOf='2027-01-01'),dict(asOf=NOW.isoformat(),error='outage')]:
            self.assertEqual(directional_outlook(result,quote,as_of=NOW)['direction'],'unknown')
        result['analyzedAt']=(NOW-timedelta(days=2)).isoformat()
        self.assertEqual(directional_outlook(result,as_of=NOW)['direction'],'unknown')
    def test_tencent_trade_fields_preserve_native_units_and_missing_levels(self):
        fields=['']*47
        for key,value in {3:'120',4:'115',5:'116',9:'119.9',10:'14',19:'120.1',20:'0',30:'20261003150000',31:'5',32:'4.35',33:'121',34:'114',36:'38331',37:'479725',38:'.31',39:'20',43:'2.59',45:'15733.78',46:'6.26'}.items():fields[key]=value
        provider=PublicData();quote=provider.parse_tencent(STOCK,'v_test="'+'~'.join(fields)+'";')
        self.assertEqual(quote['volume'],38331);self.assertEqual(quote['volumeUnit'],'手')
        self.assertEqual(quote['amountUnit'],'万元');self.assertEqual(quote['high'],121)
        self.assertEqual(len(quote['orderBook']['bids']),1);self.assertEqual(quote['orderBook']['asks'],[])
        fields[30]='2026/10/03 16:00:00'
        quote=provider.parse_tencent({**STOCK,'market':'HK','currency':'HKD'},'v_test="'+'~'.join(fields)+'";')
        self.assertEqual(quote['volumeUnit'],'股');self.assertEqual(quote['amountUnit'],'HKD')
        self.assertIsNone(quote['turnoverPct']);self.assertEqual(quote['orderBook']['bids'],[])
    def test_missing_is_not_neutral(self):
        r=analyze(dict(stock=STOCK),as_of=NOW)
        self.assertIsNone(r['score']);self.assertEqual(r['coverage'],0);self.assertFalse(r['sufficient']);self.assertEqual(r['forecast']['scenarios'],[])
        self.assertIsNone(factor(r,'policy')['score'])
    def test_explained_weights_and_scenarios(self):
        r=analyze(fixture(),as_of=NOW)
        self.assertAlmostEqual(r['coverage'],.84);self.assertTrue(r['sufficient'])
        available=[f for f in r['factors']if f['score']is not None]
        self.assertAlmostEqual(r['score'],round(sum(f['score']*f['weight']for f in available)/84,1))
        self.assertEqual(len(r['forecast']['scenarios']),3);self.assertFalse(r['forecast']['validated'])
        changed=fixture();changed['fundamentals']['metrics']['cashMargin']=-1
        self.assertEqual(r['forecast'],analyze(changed,as_of=NOW)['forecast'])
    def test_future_and_stale_data_excluded(self):
        s=fixture();s['quote']['asOf']='2027-01-01';s['fundamentals']['metrics']['disclosedAt']='2027-01-01';s['history']['bars'].append(dict(date='2027-01-01',close=10000))
        r=analyze(s,as_of=NOW);self.assertEqual(r['financials'],{});self.assertEqual(r['quote'],{});self.assertEqual(len(r['history']),100);self.assertEqual(r['forecast']['scenarios'],[])
        s=fixture();s['fundamentals']['metrics']['reportDate']='2020-01-01';self.assertEqual(analyze(s,as_of=NOW)['financials'],{})
    def test_future_balance_cash_excluded_independently(self):
        s=fixture();s['fundamentals']['metrics'].update(balanceDate='2027-01-01',cashflowDate='2027-01-01')
        r=analyze(s,as_of=NOW);self.assertIsNone(r['financials']['debtRatio']);self.assertIsNone(factor(r,'cashflow')['score'])
    def test_bank_debt_not_ordinary_company_score(self):
        s=fixture();s['stock']={**STOCK,'name':'测试银行'}
        r=analyze(s,as_of=NOW);self.assertNotIn('资产负债率',[m['label']for m in factor(r,'financial')['metrics']])
    def test_events_scope_expiry_and_news_not_policy_claim(self):
        event=dict(market='CN',symbol='*',category='policy',impact=2,published_at='2026-09-01',expires_at='2026-11-01')
        r=analyze(fixture(),[event],as_of=NOW);self.assertEqual(factor(r,'policy')['score'],80)
        for change in [dict(market='US'),dict(symbol='sh000000'),dict(expires_at='2026-10-01'),dict(published_at='2026-10-04')]:
            self.assertIsNone(factor(analyze(fixture(),[{**event,**change}],as_of=NOW),'policy')['score'])
        s=fixture();s['news']=[dict(title='政策利好',publishedAt='2026-10-02')];self.assertIsNone(factor(analyze(s,as_of=NOW),'policy')['score'])
    def test_statement_duration_alignment(self):
        def row(name,amount,start='2025-10-01',end='2026-06-30'):return dict(ITEM_NAME=name,AMOUNT=amount,START_DATE=start,REPORT_DATE=end)
        raw=dict(income=[row('营业收入',10,'2026-04-01'),row('营业收入',100),row('净利润',20)],cashflow=[row('经营活动产生的现金流量净额',4,'2026-04-01'),row('经营活动产生的现金流量净额',30),row('购买固定资产',-5)],balance=[row('总资产',200),row('总负债',100)])
        f=normalize_statements('US',raw);self.assertEqual((f['revenue'],f['operatingCashFlow'],f['freeCashFlow']),(100,30,25));self.assertIsNone(f['revenueGrowth'])
        raw['cashflow']=raw['cashflow'][:1];self.assertIsNone(normalize_statements('US',raw)['operatingCashFlow'])
    def test_hk_directory_uses_actual_page_size(self):
        p=PublicData();pages=[[dict(symbol=str(i+1),name='test')for i in range(60)],[dict(symbol='00700',name='Tencent')]]
        with patch.object(p,'request',side_effect=pages)as request:
            stocks,source=p.universe('HK')
        self.assertEqual(len(stocks),61);self.assertIn('num=60',request.call_args_list[0][0][0]);self.assertEqual(stocks[-1]['symbol'],'00700')
    def test_negative_growth_preserved(self):
        f=normalize_statements('CN',dict(income=[dict(REPORT_DATE='2026-06-30',TOTAL_OPERATE_INCOME=100,TOI_RATIO=-10,PARENT_NETPROFIT_RATIO=-20)]))
        self.assertEqual(f['revenueGrowth'],-.1);self.assertEqual(f['profitGrowth'],-.2);self.assertIsNone(f['freeCashFlow'])
    def test_quote_previous_close_not_year_ago(self):
        p=PublicData();payload=dict(chart=dict(result=[dict(meta=dict(currency='USD',regularMarketTime=1790971201,regularMarketPrice=120,chartPreviousClose=50),indicators=dict(quote=[dict(close=[110,115,120])]))]))
        with patch.object(p,'request',return_value=payload):q=p.yahoo(dict(market='US',symbol='TEST',currency='USD'),True)['quote']
        self.assertEqual(q['previousClose'],115);self.assertAlmostEqual(q['changePct'],(120/115-1)*100)
    def test_failed_provider_preserves_existing_snapshot(self):
        p=PublicData()
        with patch.object(p,'request',side_effect=DataUnavailable('test outage')):
            s=p.snapshot(STOCK,fixture())
        self.assertEqual(s['quote']['price'],120);self.assertTrue(s['warnings'])

class PotentialAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.server=make_server(Path(self.tmp.name)/'test.db',0,worker=False,strict_data=False)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start();self.port=self.server.server_port
        self.a=self.user('alice');self.b=self.user('bob')
        self.provider=self.server.potential.provider
    def tearDown(self):self.server.shutdown();self.server.server_close();self.tmp.cleanup()
    def request(self,path,method='GET',body=None,user=None):
        conn=http.client.HTTPConnection('127.0.0.1',self.port);headers={'Content-Type':'application/json'}
        if user:headers.update(Cookie=user['cookie'],**{'X-CSRF-Token':user['csrfToken']})
        conn.request(method,path,json.dumps(body)if body is not None else None,headers);r=conn.getresponse();value=json.loads(r.read());status=r.status
        cookie=r.getheader('Set-Cookie');conn.close()
        if cookie:value['cookie']=cookie.split(';')[0]
        return status,value
    def user(self,name):
        code,value=self.request('/api/auth/register','POST',dict(username=name,password='StrongPassword123'));self.assertEqual(code,200);return value
    def queue(self,kind='sync',user=None,**values):return self.request('/api/potential/jobs','POST',dict(market='CN',kind=kind,**values),user or self.a)
    def sync(self):
        self.assertEqual(self.queue()[0],202)
        with patch.object(self.provider,'universe',return_value=([STOCK],'test fixture')):self.server.potential.process_one()
    def scan(self):
        self.assertEqual(self.queue('analyze',symbols=[STOCK['symbol']])[0],202)
        with patch.object(self.provider,'snapshot',return_value=fixture()):self.server.potential.process_one()
    def test_complete_sync_and_duplicate_job_and_cancel_isolation(self):
        self.assertEqual(self.queue('analyze',scope='all')[0],409)
        code,job=self.queue();self.assertEqual(code,202);self.assertEqual(self.queue()[0],409)
        self.assertEqual(self.request('/api/potential/jobs/'+job['id']+'/cancel','POST',{},self.b)[0],404)
        self.assertEqual(self.request('/api/potential/jobs/'+job['id']+'/cancel','POST',{},self.a)[0],200)
        self.sync();code,r=self.request('/api/potential/stocks?market=CN',user=self.a);self.assertEqual(r['total'],1)
    def test_failed_sync_keeps_directory(self):
        self.sync();self.queue()
        with patch.object(self.provider,'universe',side_effect=DataUnavailable('outage')):self.server.potential.process_one()
        self.assertEqual(self.request('/api/potential/stocks?market=CN',user=self.a)[1]['total'],1)
        self.assertEqual(self.request('/api/potential/jobs',user=self.a)[1]['jobs'][0]['status'],'failed')
    def test_analysis_public_cache_private_ranking(self):
        self.sync();self.scan()
        a=self.request('/api/potential/stocks?market=CN',user=self.a)[1];b=self.request('/api/potential/stocks?market=CN',user=self.b)[1]
        self.assertEqual(a['analyzedCount'],1);self.assertEqual(b['analyzedCount'],0);self.assertIsNone(b['stocks'][0]['score'])
        self.assertEqual(self.request('/api/potential/jobs',user=self.b)[1]['jobs'],[])
        self.assertEqual(self.request('/api/potential/stocks/CN/sh600519?horizon=1',user=self.a)[0],400)
    def test_event_validation_and_tenant_scope(self):
        self.sync();self.scan();body=dict(market='CN',symbol='*',category='policy',impact=2,title='offline fixture',sourceUrl='https://example.com/policy',publishedAt='2026-09-01',expiresAt='2030-01-01',rationale='offline test only')
        self.assertEqual(self.request('/api/potential/events','POST',{**body,'sourceUrl':'javascript:alert(1)'},self.a)[0],400)
        self.assertEqual(self.request('/api/potential/events','POST',body,self.a)[0],201)
        path='/api/potential/stocks/CN/sh600519'
        self.assertEqual(factor(self.request(path,user=self.a)[1]['analysis'],'policy')['score'],80)
        self.assertIsNone(factor(self.request(path,user=self.b)[1]['analysis'],'policy')['score'])
    def test_all_stocks_market_filter_and_complete_pagination(self):
        with self.server.store.db()as db:
            for market,count in [('CN',101),('HK',2),('US',2)]:
                for index in range(count):
                    symbol=('sh%06d'%index)if market=='CN'else('%05d'%index)if market=='HK'else 'STOCK'+str(index)
                    db.execute('INSERT INTO market_stocks VALUES (?,?,?,?,?,?,?,?)',(market,symbol,market+' company '+str(index),market,'CNY'if market=='CN'else'HKD'if market=='HK'else'USD',None,'offline fixture','2026-10-03'))
        symbols=[]
        for page in range(1,6):
            code,r=self.request('/api/potential/stocks?market=CN&sort=name&limit=25&page='+str(page),user=self.a)
            self.assertEqual(code,200);self.assertEqual(r['total'],101)
            self.assertTrue(all(stock['market']=='CN'for stock in r['stocks']))
            symbols.extend(stock['symbol']for stock in r['stocks'])
        self.assertEqual(len(symbols),101);self.assertEqual(len(set(symbols)),101)
        for market in ['HK','US']:
            code,r=self.request('/api/potential/stocks?market='+market,user=self.a)
            self.assertEqual(r['total'],2);self.assertTrue(all(stock['market']==market for stock in r['stocks']))
        self.assertEqual(self.request('/api/potential/stocks?market=HK&search=CN',user=self.a)[1]['total'],0)
        self.assertEqual(self.request('/api/potential/stocks?market=CN&search=%25',user=self.a)[1]['total'],0)
    def test_resume_from_checkpoint_and_partial_failure(self):
        self.sync();self.queue('analyze',symbols=['sh600519'])
        with self.server.store.db()as db:db.execute("UPDATE potential_jobs SET status='running' WHERE kind='analyze'")
        with patch.object(self.provider,'snapshot',side_effect=DataUnavailable('outage')):self.server.potential.process_one()
        job=self.request('/api/potential/jobs',user=self.a)[1]['jobs'][0]
        self.assertEqual((job['status'],job['progress'],job['failed_count']),('completed',1,1))
if __name__=='__main__':unittest.main()
