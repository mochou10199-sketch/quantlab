import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'app'))
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'tests'))

import server
import test_potential as helpers
import trading_rules as trading
from futures_engine import evaluate_futures_bars, make_client_order_id, mask_api_key, mask_secret
from miniqmt_bridge import DryRunAdapter, make_bridge_server, to_qmt_code
from storage_security import sqlite3


def make_trend_bars(n=60, start=100.0, step=0.8, vol=1000.0, surge_last=True):
    d0 = datetime(2026, 6, 1, tzinfo=timezone.utc)
    bars = []
    p = start
    for i in range(n):
        p = max(1.0, p + step)
        v = vol * (2.5 if (surge_last and i == n - 1) else 1.0)
        bars.append({
            'date': (d0 + timedelta(minutes=15 * i)).strftime('%Y-%m-%d'),
            'open': round(p - step * 0.4, 4),
            'high': round(p + abs(step) * 0.6, 4),
            'low': round(p - abs(step) * 0.6, 4),
            'close': round(p, 4),
            'volume': v,
        })
    return bars


class TurboFuturesAndQMTTests(unittest.TestCase):
    setUp = helpers.PotentialAPITests.setUp
    tearDown = helpers.PotentialAPITests.tearDown
    request = helpers.PotentialAPITests.request
    user = helpers.PotentialAPITests.user

    def test_futures_signal_and_skill_compliance_helpers(self):
        cid = make_client_order_id()
        self.assertTrue(cid.startswith('agent-'))
        self.assertEqual(len(cid), 24)
        self.assertEqual(mask_api_key('su1Qc999999998akf'), 'su1Qc...8akf')
        self.assertEqual(mask_secret('mysupersecretaws1'), '***...taws1')

        up_sig = evaluate_futures_bars('BTCUSDT', make_trend_bars(50, 90000.0, 250.0), funding_rate=-0.0003)
        self.assertEqual(up_sig['direction'], 'LONG')
        self.assertGreaterEqual(up_sig['score'], 70.0)

        down_sig = evaluate_futures_bars('SOLUSDT', make_trend_bars(50, 200.0, -1.8), funding_rate=0.0005)
        self.assertEqual(down_sig['direction'], 'SHORT')
        self.assertGreaterEqual(down_sig['score'], 70.0)

    def test_futures_credentials_masking_encryption_and_user_isolation(self):
        raw_key = 'su1QcSuperSecretApiKey8akf'
        raw_sec = ' topSecretHmacKey99aws1'.strip()
        code, created = self.request('/api/futures/credentials', 'POST', {
            'name': 'main-perp',
            'mode': 'mainnet',
            'apiKey': raw_key,
            'secretKey': raw_sec,
        }, self.a)
        self.assertEqual(code, 201)
        self.assertEqual(created['apiKeyMasked'], 'su1Qc...8akf')
        self.assertEqual(created['secretMasked'], '***...9aws1')
        self.assertNotIn(raw_sec, json.dumps(created))

        # Encrypted on disk (not plaintext in SQLCipher file)
        self.assertNotIn(raw_sec.encode(), Path(self.server.store.path).read_bytes())

        # User B cannot see User A's credentials
        self.assertEqual(self.request('/api/futures/credentials', user=self.b)[1]['credentials'], [])

        # Mainnet account requires CONFIRM before manual order or autopilot start
        with patch.object(self.server.futures.client, 'signed_request', return_value=[{'asset': 'USDT', 'balance': '5000.0'}]):
            c_acc, main_acc = self.request('/api/futures/accounts', 'POST', {
                'name': '实盘主账号',
                'mode': 'mainnet',
                'leverage': 5,
                'initialBalance': 5000,
                'credentialId': created['id'],
            }, self.a)
        self.assertEqual(c_acc, 201)

        # Missing CONFIRM -> 409 blocked
        code_blk, _ = self.request(f'/api/futures/accounts/{main_acc["id"]}/autopilot', 'POST', {'enabled': True}, self.a)
        self.assertEqual(code_blk, 409)
        code_ord_blk, _ = self.request(f'/api/futures/accounts/{main_acc["id"]}/order', 'POST', {'symbol': 'BTCUSDT', 'action': 'OPEN_LONG'}, self.a)
        self.assertEqual(code_ord_blk, 409)

        # User B gets 404 on User A's futures account & DB trigger blocks cross-tenant tampering
        self.assertEqual(self.request(f'/api/futures/accounts/{main_acc["id"]}', user=self.b)[0], 404)
        with self.server.store.db() as db:
            b_tenant = db.execute("SELECT tenant_id FROM users WHERE username='bob'").fetchone()[0]
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('UPDATE futures_accounts SET tenant_id=? WHERE id=?', (b_tenant, main_acc['id']))

    def test_futures_paper_long_short_pyramiding_and_cold_blooded_stop(self):
        fake_market = {
            'BTCUSDT': {'symbol': 'BTCUSDT', 'name': 'Bitcoin 永续', 'price': 100000.0, 'markPrice': 100000.0, 'changePct': 4.2, 'fundingRate': -0.0003},
            'SOLUSDT': {'symbol': 'SOLUSDT', 'name': 'Solana 永续', 'price': 200.0, 'markPrice': 200.0, 'changePct': -5.5, 'fundingRate': 0.0004},
        }
        with patch.object(self.server.futures.client, 'public_market_map', return_value=fake_market):
            code, acc = self.request('/api/futures/accounts', 'POST', {
                'name': '仿真狂暴滚仓',
                'mode': 'paper',
                'leverage': 10,
                'initialBalance': 10000,
            }, self.a)
            self.assertEqual(code, 201)
            aid = acc['id']

            # Open SHORT on SOLUSDT at 200
            c1, o1 = self.request(f'/api/futures/accounts/{aid}/order', 'POST', {
                'symbol': 'SOLUSDT', 'action': 'OPEN_SHORT', 'marginUsdt': 2000, 'leverage': 10,
            }, self.a)
            self.assertEqual(c1, 201)
            self.assertTrue(o1['clientOrderId'].startswith('agent-'))

            # SOL crashes to 180 (+10% short move = ~+100% ROE at 10x!) -> close for big profit
            fake_market['SOLUSDT']['markPrice'] = 180.0
            snap = self.request(f'/api/futures/accounts/{aid}', user=self.a)[1]
            self.assertGreater(snap['unrealizedPnl'], 1800.0)

            c2, o2 = self.request(f'/api/futures/accounts/{aid}/order', 'POST', {'symbol': 'SOLUSDT', 'action': 'CLOSE'}, self.a)
            self.assertEqual(c2, 201)
            self.assertGreater(o2['realizedPnl'], 1800.0)

            # Enable Autopilot -> test Pyramid on winner and Cold-Blooded stop on loser
            self.request(f'/api/futures/accounts/{aid}/autopilot', 'POST', {
                'enabled': True, 'leverage': 5,
                'config': {'entryScore': 65, 'marginPct': 30, 'maxPositions': 1, 'stopLossRoePct': 6.0, 'pyramidEnabled': True},
            }, self.a)

        fake_radar = [{
            **fake_market['BTCUSDT'],
            'signal': {'direction': 'LONG', 'score': 86.0, 'atrPct': 0.012, 'stopDistPct': 0.019, 'pyramidTriggerPct': 0.018, 'reason': '突破点火'},
        }]
        with patch.object(self.server.futures, 'market_radar', return_value=fake_radar), \
             patch.object(self.server.futures.client, 'public_market_map', return_value=fake_market):
            self.server.futures.cycle_account(aid, force=True)
            snap1 = self.request(f'/api/futures/accounts/{aid}', user=self.a)[1]
            self.assertEqual(len(snap1['positions']), 1)
            self.assertEqual(snap1['positions'][0]['pyramid_count'], 0)

            # Price surges +2.5% (> 1.5 * 1.2% ATR) -> triggers automatic floating-profit pyramid!
            fake_market['BTCUSDT']['markPrice'] = 102500.0
            fake_radar[0]['markPrice'] = 102500.0
            self.server.futures.cycle_account(aid, force=True)
            snap2 = self.request(f'/api/futures/accounts/{aid}', user=self.a)[1]
            self.assertEqual(snap2['positions'][0]['pyramid_count'], 1)

            # Sudden flash crash to 97,000 -> exceeds 6% ROE hard stop -> cold-blooded auto close!
            fake_market['BTCUSDT']['markPrice'] = 97000.0
            fake_radar[0]['markPrice'] = 97000.0
            self.server.futures.cycle_account(aid, force=True)
            snap3 = self.request(f'/api/futures/accounts/{aid}', user=self.a)[1]
            self.assertEqual(len(snap3['positions']), 0)

    def test_miniqmt_bridge_gateway_and_turbo_offense_mirror(self):
        self.assertEqual(to_qmt_code('sh600519'), '600519.SH')
        self.assertEqual(to_qmt_code('CN:sz300750'), '300750.SZ')
        self.assertEqual(to_qmt_code('bj920058'), '920058.BJ')

        adapter = DryRunAdapter('888001')
        bridge = make_bridge_server(adapter, token='qmt_secret_9876', host='127.0.0.1', port=0)
        b_port = bridge.server_port
        t = threading.Thread(target=bridge.serve_forever, daemon=True)
        t.start()
        self.addCleanup(bridge.server_close)
        self.addCleanup(bridge.shutdown)

        # Register MiniQMT live credential
        c_code, cred = self.request('/api/qmt/credentials', 'POST', {
            'name': 'QMT 实盘网关',
            'mode': 'live',
            'bridgeUrl': f'http://127.0.0.1:{b_port}',
            'accountId': '888001',
            'authToken': 'qmt_secret_9876',
        }, self.a)
        self.assertEqual(c_code, 201)
        self.assertEqual(cred['tokenMasked'], '***...9876')

        # Status check succeeds
        s_code, st = self.request(f'/api/qmt/status?credentialId={cred["id"]}', user=self.a)
        self.assertEqual(s_code, 200)
        self.assertTrue(st['broker']['connected'])
        self.assertEqual(st['broker']['cash'], 500000.0)

        # Live manual order without CONFIRM -> 409; odd lot 150 -> 400; valid 200 shares STAR board with CONFIRM -> 201
        self.assertEqual(self.request('/api/qmt/order', 'POST', {
            'credentialId': cred['id'], 'symbol': 'sh688041', 'side': 'BUY', 'quantity': 200, 'price': 120.0,
        }, self.a)[0], 409)
        self.assertEqual(self.request('/api/qmt/order', 'POST', {
            'credentialId': cred['id'], 'symbol': 'sz300750', 'side': 'BUY', 'quantity': 150, 'price': 200.0, 'confirm': 'CONFIRM',
        }, self.a)[0], 400)
        o_code, o_res = self.request('/api/qmt/order', 'POST', {
            'credentialId': cred['id'], 'symbol': 'sh688041', 'side': 'BUY', 'quantity': 200, 'price': 120.0, 'confirm': 'CONFIRM',
        }, self.a)
        self.assertEqual(o_code, 201)
        self.assertEqual(o_res['stockCode'], '688041.SH')

        # Create CNY Paper account, bind QMT mirror, and run `turbo_offense` Autopilot cycle!
        os.environ['QUANTLAB_AI_DISABLE'] = '1'
        self.server.strict_data = True
        _, p_acc = self.request('/api/paper/accounts', 'POST', {'name': 'A股狂暴主升浪', 'currency': 'CNY', 'initialCash': 200000}, self.a)
        aid = p_acc['id']
        b_code, _ = self.request('/api/qmt/bindings', 'POST', {
            'accountId': aid, 'credentialId': cred['id'], 'enabled': True, 'scaleRatio': 1.0, 'priceMode': 'latest', 'confirm': 'CONFIRM',
        }, self.a)
        self.assertEqual(b_code, 200)

        now_dt = datetime.now(timezone.utc)
        day = trading.local_time('CN', now_dt).date().isoformat()
        bars = make_trend_bars(40, start=180.0, step=1.2)
        with self.server.store.db() as db:
            tenant = db.execute("SELECT tenant_id FROM users WHERE username='alice'").fetchone()[0]
            db.execute('INSERT OR REPLACE INTO market_stocks VALUES(?,?,?,?,?,?,?,?)', ('CN', 'sz300750', '宁德时代', 'SZSE', 'CNY', '新能源', 'test', now_dt.isoformat()))
            db.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?,?)', ('ds-catl', tenant, 'CN:sz300750', 'CN', 'CNY', 'test', now_dt.isoformat(), json.dumps(bars)))
            db.execute('INSERT INTO dataset_sources VALUES(?,?,?,?,?,?,?,?)', ('ds-catl', 'CN', 'sz300750', 'https://example.org', now_dt.isoformat(), 'h', None, now_dt.isoformat()))
            q = {'price': 230.0, 'open': 226.0, 'high': 231.0, 'low': 225.5, 'previousClose': 225.0, 'volume': 50000, 'changePct': 2.22, 'currency': 'CNY', 'asOf': now_dt.isoformat(), 'fetchedAt': now_dt.isoformat(), 'source': 'test'}
            db.execute('INSERT OR REPLACE INTO market_quotes VALUES(?,?,?,?,?)', ('CN', 'sz300750', json.dumps(q), now_dt.isoformat(), None))

        # Save turbo_offense with maxPositionPct=50, reservePct=5, takeProfitPct=200
        auto_code, _ = self.request(f'/api/paper/accounts/{aid}/autopilot', 'POST', {
            'enabled': True,
            'config': {'aiMode': 'turbo_offense', 'aiBuyScore': 58, 'maxPositionPct': 50, 'reservePct': 5, 'maxPositions': 2, 'stopLossPct': 6, 'takeProfitPct': 200, 'trailingPct': 8, 'maxDailyTrades': 18},
        }, self.a)
        self.assertEqual(auto_code, 200)

        with patch.object(self.server.ai, 'predict', return_value={'direction': 'up', 'score': 84.0, 'fusedReturn': 0.045}), \
             patch('trading_rules.session', return_value={'canFill': True, 'phase': 'continuous', 'tradeDate': day}):
            self.server.autopilot.cycle(aid, force=True)

        # Wait briefly for async QMT mirror thread
        for _ in range(20):
            if any(o['stockCode'] == '300750.SZ' for o in adapter.orders):
                break
            time.sleep(0.05)
        self.assertTrue(any(o['stockCode'] == '300750.SZ' and o['side'] == 'BUY' for o in adapter.orders))


if __name__ == '__main__':
    unittest.main()
