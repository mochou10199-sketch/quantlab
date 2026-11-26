import json
import unittest
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
import test_auto_trader as helpers
import trading_rules as trading
from hk_instruments import SOURCE

class PaperTerminalTests(unittest.TestCase):
    setUp=helpers.AutoTraderTests.setUp
    tearDown=helpers.AutoTraderTests.tearDown
    request=helpers.AutoTraderTests.request
    user=helpers.AutoTraderTests.user
    quote=helpers.AutoTraderTests.quote

    def metadata(self,**changes):
        return dict(dict(symbol='00700',category='Equity',currency='HKD',boardLot=100,spreadTable='1',stampDuty='Y',asOf=trading.local_time('HK').date().isoformat(),sourceUrl=SOURCE,fetchedAt=self.now.isoformat()),**changes)

    def test_actual_snapshots_initial_baseline_sampling_and_isolation(self):
        path='/api/paper/accounts/'+self.account
        code,a=self.request(path,user=self.a);self.assertEqual(code,200)
        self.assertEqual(a['terminal']['history'][0]['equity'],100000)
        self.assertEqual(a['terminal']['market'],'CN');self.assertEqual(a['terminal']['snapshotCount'],1)
        self.request(path,user=self.a)
        with self.server.store.db()as db:
            self.assertEqual(db.execute('SELECT count(*) FROM paper_equity_snapshots WHERE account_id=?',(self.account,)).fetchone()[0],1)
            db.execute('UPDATE paper_accounts SET cash=90000 WHERE id=?',(self.account,))
        a=self.request(path,user=self.a)[1]
        self.assertEqual(a['terminal']['snapshotCount'],2);self.assertAlmostEqual(a['terminal']['maxRecordedDrawdown'],.1)
        self.assertEqual(a['terminal']['history'][-1]['equity'],90000)
        self.assertEqual(self.request(path,user=self.b)[0],404)

    def test_hk_lots_tick_fees_and_metadata_rejection(self):
        metadata=self.metadata();rule=trading.profile('HK','00700',metadata=metadata)
        self.assertIsNone(rule['blockedReason']);trading.validate_quantity(rule,'buy',100)
        with self.assertRaises(ValueError):trading.validate_quantity(rule,'buy',101)
        with self.assertRaises(ValueError):trading.validate_quantity(rule,'sell',50,50)
        self.assertEqual(trading.fill_price(rule,'buy',8.123,0),8.125)
        self.assertEqual(trading.fill_price(rule,'buy',20.019,0),20.02)
        self.assertEqual(trading.fees(rule,'buy',10000,3,'2026-10-07')['total'],13.86)
        for bad in [dict(boardLot=0),dict(currency='USD'),dict(category='Exchange Traded Products'),dict(sourceUrl='https://example.org'),dict(asOf=(trading.local_time('HK').date()+timedelta(days=1)).isoformat()),dict(fetchedAt=(self.now-timedelta(days=2)).isoformat())]:
            self.assertTrue(trading.profile('HK','00700',metadata={**metadata,**bad})['blockedReason'])

    def test_three_markets_orders_and_currency_isolation(self):
        for market,currency,symbol,quantity in [('CN','CNY','sh600519',100),('HK','HKD','00700',100),('US','USD','AAPL',1)]:
            identity=self.request('/api/paper/accounts','POST',dict(name=market,currency=currency,initialCash=100000),self.a)[1]['id']
            data_id='auto-data' if market=='CN' else 'test-'+market
            with self.server.store.db()as db:
                if market!='CN':
                    bars=json.loads(db.execute("SELECT bars FROM datasets WHERE id='auto-data'").fetchone()[0])
                    db.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?,?)',(data_id,self.tenant,market+':'+symbol,market,currency,'isolated test',self.now.isoformat(),json.dumps(bars)))
                    db.execute('INSERT INTO dataset_sources VALUES(?,?,?,?,?,?,?,?)',(data_id,market,symbol,'https://example.org',self.now.isoformat(),'test',None,self.now.isoformat()))
                q=dict(price=10,previousClose=10,currency=currency,asOf=self.now.isoformat(),fetchedAt=datetime.now(timezone.utc).isoformat(),source='isolated test',sourceUrl='https://example.org')
                db.execute('INSERT OR REPLACE INTO market_quotes VALUES(?,?,?,?,?)',(market,symbol,json.dumps(q),self.now.isoformat(),None))
                if market=='HK':db.execute('INSERT INTO hk_instruments VALUES(?,?,?)',(symbol,json.dumps(self.metadata()),self.now.isoformat()))
            day=trading.local_time(market).date().isoformat()
            with patch('trading_rules.session',return_value=dict(canFill=True,phase='isolated test',tradeDate=day)):
                code,result=self.request('/api/paper/orders','POST',dict(accountId=identity,datasetId=data_id,side='buy',quantity=quantity,slippageBps=0,feeBps=3,idempotencyKey='terminal-'+market),self.a)
            self.assertEqual(code,201,result)
            a=self.request('/api/paper/accounts/'+identity,user=self.a)[1]
            self.assertEqual(a['terminal']['market'],market);self.assertEqual(a['positions'][0]['symbol'],market+':'+symbol)
            self.assertEqual(a['positions'][0]['availableQuantity'],0 if market=='CN' else quantity)
            if market!='CN':self.assertEqual(self.request('/api/paper/orders','POST',dict(accountId=self.account,datasetId=data_id,side='buy',quantity=quantity,idempotencyKey='cross-'+market),self.a)[0],400)

if __name__=='__main__':unittest.main()
