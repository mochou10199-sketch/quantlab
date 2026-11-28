import json
import subprocess
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'app'))
sys.path.insert(0, str(ROOT / 'ai_model'))
sys.path.insert(0, str(ROOT / 'tests'))

import test_potential as helpers
from auto_trader import compute_market_regime, rank_sector_leaders
from futures_engine import compute_btc_macro_gate, evaluate_futures_bars


class RegimeSqueezeTwapAlertsTests(unittest.TestCase):
    setUp = helpers.PotentialAPITests.setUp
    tearDown = helpers.PotentialAPITests.tearDown
    request = helpers.PotentialAPITests.request
    user = helpers.PotentialAPITests.user

    def test_four_stage_market_regime_and_sector_leader_hunter(self):
        venv_py = ROOT / '.venv-ai' / 'bin' / 'python'
        if venv_py.exists():
            chk = subprocess.run(
                [
                    str(venv_py), '-c',
                    'import sys, json; sys.path.insert(0, "ai_model"); '
                    'from features import FEATURE_NAMES, leader_resonance_factors; '
                    'bars = [{"date": f"2026-01-{i+1:02d}", "open": 100+i, "high": 102+i, "low": 99+i, "close": 101+i, "volume": 1000*(2.2 if i>=20 else 1.0)} for i in range(25)]; '
                    'r = leader_resonance_factors(bars, 3.2, 0.8); '
                    'assert len(FEATURE_NAMES) == 158 and r["volSurge5"] > 1.5 and r["sectorAlpha"] > 0, r',
                ],
                cwd=str(ROOT), capture_output=True, text=True, check=False,
            )
            self.assertEqual(chk.returncode, 0, chk.stderr)

        # Super-bull vs Defensive regime
        bull_bench = [{'close': 3000 + i * 22} for i in range(30)]
        reg_super = compute_market_regime(bull_bench, [2.5, 4.8, 1.2, 5.5, 0.8, -0.3, 3.1])
        self.assertEqual(reg_super['regime'], 'super_bull')
        self.assertGreater(reg_super['turboPosBoost'], 1.05)

        bear_bench = [{'close': 3500 - i * 30} for i in range(30)]
        reg_def = compute_market_regime(bear_bench, [-3.2, -4.1, -1.8, -2.5, 0.2, -5.0])
        self.assertEqual(reg_def['regime'], 'defensive')
        self.assertLessEqual(reg_def['exposureCap'], 0.45)

        # Seed sector quotes and verify Sector Leader Hunter + Command Overview
        stamp = datetime.now(timezone.utc).isoformat()
        with self.server.store.db() as db:
            stocks = [
                ('CN', 'sh688256', '寒武纪', 'SSE', 'CNY', '半导体', 12.8, 8e8),
                ('CN', 'sh688981', '中芯国际', 'SSE', 'CNY', '半导体', 6.4, 9e8),
                ('CN', 'sz002371', '北方华创', 'SZSE', 'CNY', '半导体', 5.2, 6e8),
                ('CN', 'sh601088', '中国神华', 'SSE', 'CNY', '煤炭', -1.8, 3e8),
                ('CN', 'sh601225', '陕西煤业', 'SSE', 'CNY', '煤炭', -2.1, 2e8),
                ('CN', 'sh601398', '工商银行', 'SSE', 'CNY', '银行', 0.2, 4e8),
            ]
            for mkt, sym, nm, ex, cur, sec, chg, amt in stocks:
                db.execute('INSERT OR REPLACE INTO market_stocks VALUES(?,?,?,?,?,?,?,?)', (mkt, sym, nm, ex, cur, sec, 'test', stamp))
                q_json = json.dumps({'price': 100.0, 'changePct': chg, 'amount': amt, 'asOf': stamp})
                db.execute('INSERT OR REPLACE INTO market_quotes(market,symbol,quote,attempted_at,error) VALUES(?,?,?,?,NULL)', (mkt, sym, q_json, stamp))

            leaders = rank_sector_leaders(db, 'CN', top_n=3)
        self.assertGreaterEqual(len(leaders), 2)
        self.assertEqual(leaders[0]['sector'], '半导体')
        self.assertEqual(leaders[0]['leader']['symbol'], 'sh688256')
        self.assertGreater(leaders[0]['heatScore'], 70.0)

        code, ov = self.request('/api/command/overview', user=self.a)
        self.assertEqual(code, 200)
        self.assertEqual(ov['sectorLeaders']['CN'][0]['sector'], '半导体')
        self.assertIn('activeTwapPlans', ov)
        self.assertIn('enabledWebhooks', ov)

    def test_futures_squeeze_hunter_btc_macro_gate_and_8h_funding(self):
        # 1. Short squeeze setup: rising breakout + negative funding + surging OI
        up_bars = [
            {'date': f'2026-02-01T{i//4:02d}:{(i%4)*15:02d}:00Z', 'open': 100 + i * 0.4, 'high': 100.6 + i * 0.4, 'low': 99.8 + i * 0.4, 'close': 100.4 + i * 0.4, 'volume': 1000 if i < 38 else 2200}
            for i in range(40)
        ]
        sq_long = evaluate_futures_bars(
            'SOLUSDT', up_bars,
            funding_rate=-0.0006,
            flow={'oiChangePct': 2.8, 'takerBuySellRatio': 1.25, 'topPositionRatio': 1.3},
        )
        self.assertEqual(sq_long['direction'], 'LONG')
        self.assertEqual(sq_long['squeezeType'], 'SHORT_SQUEEZE')
        self.assertIn('负费率轧空狙击', sq_long['reason'])

        # 2. Long squeeze setup: breakdown + euphoric positive funding + crowded longs
        dn_bars = [
            {'date': f'2026-02-01T{i//4:02d}:{(i%4)*15:02d}:00Z', 'open': 120 - i * 0.45, 'high': 120.3 - i * 0.45, 'low': 119.4 - i * 0.45, 'close': 119.5 - i * 0.45, 'volume': 1000 if i < 38 else 2400}
            for i in range(40)
        ]
        sq_short = evaluate_futures_bars(
            'DOGEUSDT', dn_bars,
            funding_rate=0.0007,
            flow={'oiChangePct': 2.1, 'takerBuySellRatio': 0.80, 'topPositionRatio': 1.55},
        )
        self.assertEqual(sq_short['direction'], 'SHORT')
        self.assertEqual(sq_short['squeezeType'], 'LONG_SQUEEZE')

        # 3. BTC Lead-Lag Macro Gate blocks altcoin longs on BTC dump
        btc_dump = {'markPrice': 58000.0, 'signal': {'direction': 'SHORT', 'score': 76.0, 'ret3Pct': -2.1, 'htfTrend': 'BEAR', 'flow': {'takerBuySellRatio': 0.82}}}
        gate = compute_btc_macro_gate(btc_dump)
        self.assertEqual(gate['regime'], 'BTC_DUMP_ALERT')
        self.assertFalse(gate['allowAltLong'])
        self.assertGreater(gate['shortBoost'], 0.0)

        # 4. 8h Funding Rate Settlement (LONG receives rebate on negative funding, pays on positive funding)
        fake_mkt = {
            'BTCUSDT': {'symbol': 'BTCUSDT', 'name': 'Bitcoin 永续', 'price': 60000.0, 'markPrice': 60000.0, 'changePct': 1.0, 'fundingRate': -0.0010},
        }
        with patch.object(self.server.futures.client, 'public_market_map', return_value=fake_mkt):
            _, acc = self.request('/api/futures/accounts', 'POST', {'name': 'Funding Acc', 'mode': 'paper', 'leverage': 5, 'initialBalance': 10000}, self.a)
            fid = acc['id']
            self.request(f'/api/futures/accounts/{fid}/order', 'POST', {'symbol': 'BTCUSDT', 'action': 'OPEN_LONG', 'marginUsdt': 2000, 'leverage': 5}, self.a)
            snap_before = self.request(f'/api/futures/accounts/{fid}', user=self.a)[1]
            wb_before = snap_before['wallet_balance']

            next_slot_dt = datetime.now(timezone.utc) + timedelta(hours=8, minutes=5)
            with self.server.store.db() as db:
                f_row = db.execute('SELECT * FROM futures_accounts WHERE id=?', (fid,)).fetchone()
                delta = self.server.futures.settle_account_funding(db, f_row, fake_mkt, now_dt=next_slot_dt)
            self.assertGreater(delta, 8.0)  # ~10,000 notional * 0.10% = +10 USDT rebate to LONG!

            snap_after = self.request(f'/api/futures/accounts/{fid}', user=self.a)[1]
            self.assertAlmostEqual(snap_after['wallet_balance'], wb_before + delta, places=2)
            self.assertAlmostEqual(snap_after['totalFundingAccrued'], delta, places=2)

    def test_twap_smart_execution_and_slippage_chase_guard(self):
        fake_mkt = {
            'BTCUSDT': {'symbol': 'BTCUSDT', 'name': 'Bitcoin 永续', 'price': 50000.0, 'markPrice': 50000.0, 'changePct': 0.5, 'fundingRate': 0.0001},
        }
        with patch.object(self.server.futures.client, 'public_market_map', return_value=fake_mkt):
            _, acc = self.request('/api/futures/accounts', 'POST', {'name': 'TWAP Perp', 'mode': 'paper', 'leverage': 5, 'initialBalance': 10000}, self.a)
            fid = acc['id']

            code, plan = self.request('/api/execution/twap', 'POST', {
                'venue': 'futures',
                'accountId': fid,
                'symbol': 'BTCUSDT',
                'action': 'OPEN_LONG',
                'totalQuantity': 1500.0,
                'slices': 3,
                'intervalSeconds': 5,
                'maxSlippageBps': 20.0,
            }, self.a)
            self.assertEqual(code, 201)
            pid = plan['id']

            # Tenant isolation: user B cannot see or cancel user A's TWAP plan
            _, b_list = self.request('/api/execution/twap', user=self.b)
            self.assertEqual(len(b_list['plans']), 0)

            # Step 1 executes slice 1/3 (500 USDT margin)
            self.assertEqual(self.server.risk_ops.step_due_plans(force=True), 1)
            p1 = self.request('/api/execution/twap', user=self.a)[1]['plans'][0]
            self.assertEqual(p1['slices_done'], 1)
            self.assertAlmostEqual(p1['filled_quantity'], 500.0, places=2)

            # Price spikes +0.50% (+50 bps > 20 bps maxSlippageBps) -> Slippage Chase Guard pauses execution!
            fake_mkt['BTCUSDT']['markPrice'] = 50250.0
            self.assertEqual(self.server.risk_ops.step_due_plans(force=True), 0)
            p_paused = self.request('/api/execution/twap', user=self.a)[1]['plans'][0]
            self.assertEqual(p_paused['status'], 'paused_slippage')
            self.assertEqual(p_paused['slices_done'], 1)

            # Price pulls back to 50,050 (+10 bps <= 20 bps) -> resumes and finishes slices 2 & 3!
            fake_mkt['BTCUSDT']['markPrice'] = 50050.0
            self.assertEqual(self.server.risk_ops.step_due_plans(force=True), 1)
            self.assertEqual(self.server.risk_ops.step_due_plans(force=True), 1)
            p_done = self.request('/api/execution/twap', user=self.a)[1]['plans'][0]
            self.assertEqual(p_done['status'], 'completed')
            self.assertEqual(p_done['slices_done'], 3)
            self.assertAlmostEqual(p_done['filled_quantity'], 1500.0, places=2)

    def test_qmt_and_futures_bidirectional_reconciliation_auto_heal(self):
        # 1. MiniQMT reconciliation & 1-click diff order healing
        _, p_acc = self.request('/api/paper/accounts', 'POST', {'name': 'CN Mirror', 'currency': 'CNY', 'initialCash': 500000}, self.a)
        paid = p_acc['id']
        _, q_cred = self.request('/api/qmt/credentials', 'POST', {
            'name': 'Sim QMT', 'mode': 'sim', 'bridgeUrl': 'http://127.0.0.1:58888', 'accountId': '88888888', 'authToken': 'secret123',
        }, self.a)
        qcid = q_cred['id']
        self.request('/api/qmt/bindings', 'POST', {'accountId': paid, 'credentialId': qcid, 'enabled': True, 'scaleRatio': 1.0, 'priceMode': 'latest'}, self.a)

        with self.server.store.db() as db:
            db.execute('INSERT INTO paper_positions VALUES(?,?,?,?)', (paid, 'CN:sh600519', 600, 900000.0))

        sent_orders = []
        def fake_bridge(cfg, method, path, body=None, timeout=5.0):
            if path == '/status':
                return {'connected': True, 'positions': [{'stockCode': '600519.SH', 'volume': 200, 'canUseVolume': 200, 'openPrice': 1500.0}]}
            if path == '/order':
                sent_orders.append(body)
                return {'orderId': 'QMT9001'}
            return {}

        with patch.object(self.server.qmt, '_bridge_call', side_effect=fake_bridge):
            c_chk, chk = self.request(f'/api/qmt/reconcile?accountId={paid}&credentialId={qcid}', user=self.a)
            self.assertEqual(c_chk, 200)
            self.assertFalse(chk['inSync'])
            self.assertEqual(chk['items'][0]['deltaQty'], 400)

            c_heal, heal = self.request('/api/qmt/reconcile', 'POST', {'accountId': paid, 'credentialId': qcid, 'autoHeal': True}, self.a)
            self.assertEqual(c_heal, 200)
            self.assertEqual(len(heal['healedOrders']), 1)
            self.assertEqual(sent_orders[0]['side'], 'BUY')
            self.assertEqual(sent_orders[0]['quantity'], 400)

        # 2. Binance Testnet reconciliation & 1-click sync
        _, b_cred = self.request('/api/futures/credentials', 'POST', {
            'name': 'BN Test', 'mode': 'testnet', 'apiKey': 'AbCdEf1234567890XyZ', 'secretKey': 'SecRetKey9876543210AbC',
        }, self.a)
        def fake_signed(method, path, params, api_key, secret_key, testnet=True):
            if path == '/fapi/v2/balance':
                return [{'asset': 'USDT', 'balance': '12500.00'}]
            if path == '/fapi/v2/positionRisk':
                return [{'symbol': 'ETHUSDT', 'positionAmt': '-2.5', 'entryPrice': '3200.0', 'leverage': '5', 'markPrice': '3150.0'}]
            return {}

        with patch.object(self.server.futures.client, 'signed_request', side_effect=fake_signed), \
             patch.object(self.server.futures.client, 'public_market_map', return_value={'ETHUSDT': {'symbol': 'ETHUSDT', 'name': 'ETH', 'price': 3150.0, 'markPrice': 3150.0, 'changePct': -1.2, 'fundingRate': 0.0001}}):
            _, f_acc = self.request('/api/futures/accounts', 'POST', {
                'name': 'BN Test Acc', 'mode': 'testnet', 'leverage': 5, 'initialBalance': 10000, 'credentialId': b_cred['id'],
            }, self.a)
            fid = f_acc['id']
            _, r_chk = self.request(f'/api/futures/accounts/{fid}/reconcile', user=self.a)
            self.assertFalse(r_chk['inSync'])
            self.assertEqual(r_chk['driftCount'], 1)

            _, r_heal = self.request(f'/api/futures/accounts/{fid}/reconcile', 'POST', {'autoHeal': True}, self.a)
            self.assertTrue(r_heal['inSync'])
            snap_synced = self.request(f'/api/futures/accounts/{fid}', user=self.a)[1]
            self.assertEqual(len(snap_synced['positions']), 1)
            self.assertEqual(snap_synced['positions'][0]['symbol'], 'ETHUSDT')
            self.assertEqual(snap_synced['positions'][0]['side'], 'SHORT')
            self.assertAlmostEqual(snap_synced['positions'][0]['quantity'], 2.5)

    def test_webhook_alerts_and_extreme_portfolio_stress_test(self):
        received = []

        class HookHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                ln = int(self.headers.get('Content-Length') or 0)
                received.append(json.loads(self.rfile.read(ln).decode('utf-8')))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
            def log_message(self, *args):
                pass

        hook_srv = ThreadingHTTPServer(('127.0.0.1', 0), HookHandler)
        t = threading.Thread(target=hook_srv.serve_forever, daemon=True)
        t.start()
        try:
            # SSRF metadata IP blocked
            self.assertEqual(self.request('/api/alerts/webhooks', 'POST', {
                'name': 'Bad SSRF', 'channel': 'webhook', 'url': 'http://169.254.169.254/latest/meta-data',
            }, self.a)[0], 400)

            hook_url = f'http://127.0.0.1:{hook_srv.server_port}/feishu-secret-token-9988'
            c_wh, wh = self.request('/api/alerts/webhooks', 'POST', {
                'name': '实盘飞书群', 'channel': 'feishu', 'url': hook_url,
            }, self.a)
            self.assertEqual(c_wh, 201)
            self.assertNotIn('feishu-secret-token', wh['urlMasked'])
            self.assertTrue(wh['urlMasked'].endswith('9988'))

            c_test, t_res = self.request('/api/alerts/test', 'POST', {}, self.a)
            self.assertEqual(c_test, 200)
            self.assertEqual(t_res['results'][0]['status'], 'sent')
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0]['msg_type'], 'text')
            self.assertIn('QuantLab', received[0]['content']['text'])
        finally:
            hook_srv.shutdown()
            hook_srv.server_close()

        # Stress test detects 10x LONG liquidation risk under -12% crypto flash crash
        fake_mkt = {
            'BTCUSDT': {'symbol': 'BTCUSDT', 'name': 'Bitcoin 永续', 'price': 60000.0, 'markPrice': 60000.0, 'changePct': 0.0, 'fundingRate': 0.0001},
        }
        with patch.object(self.server.futures.client, 'public_market_map', return_value=fake_mkt):
            _, f_acc = self.request('/api/futures/accounts', 'POST', {'name': 'HighLev 12x', 'mode': 'paper', 'leverage': 12, 'initialBalance': 5000}, self.a)
            self.request(f'/api/futures/accounts/{f_acc["id"]}/order', 'POST', {'symbol': 'BTCUSDT', 'action': 'OPEN_LONG', 'marginUsdt': 2000, 'leverage': 12}, self.a)

            c_st, st_res = self.request('/api/risk/stress-test', 'POST', {'scenario': 'flash_crash_10'}, self.a)
            self.assertEqual(c_st, 200)
            risks = st_res['futuresSummary']['atRiskPositions']
            self.assertEqual(len(risks), 1)
            self.assertTrue(risks[0]['wouldLiquidate'])
            self.assertLess(st_res['futuresSummary']['pnlImpact'], -1500.0)


if __name__ == '__main__':
    unittest.main()
