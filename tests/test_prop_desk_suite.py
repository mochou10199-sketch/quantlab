import json
import math
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'app'))
sys.path.insert(0, str(ROOT / 'ai_model'))
sys.path.insert(0, str(ROOT / 'tests'))

import test_potential as helpers
import trading_rules as trading
from futures_engine import (
    compute_vol_targeted_leverage,
    evaluate_futures_bars,
    evaluate_pair_cointegration,
    scan_funding_carry,
)
from trade_analytics import compute_kelly_sizing, diagnose_excursions


class PropDeskSuiteTests(unittest.TestCase):
    setUp = helpers.PotentialAPITests.setUp
    tearDown = helpers.PotentialAPITests.tearDown
    request = helpers.PotentialAPITests.request
    user = helpers.PotentialAPITests.user

    def test_half_kelly_sizing_vol_target_leverage_and_mfe_mae_doctor(self):
        # 1. Strong edge (75% win rate, 2.5 payoff ratio) -> Half-Kelly scales > 1.15x
        k_pos = compute_kelly_sizing(wins_count=15, total_count=20, payoff_ratio=2.5, aggressive=True)
        self.assertGreater(k_pos['halfKellyPct'], 18.0)
        self.assertGreater(k_pos['kellyMultiplier'], 1.15)

        # Negative expectancy (20% win rate, 0.8 payoff ratio) -> Half-Kelly shrinks to 0.50x
        k_neg = compute_kelly_sizing(wins_count=4, total_count=20, payoff_ratio=0.8, aggressive=True)
        self.assertLessEqual(k_neg['kellyMultiplier'], 0.55)

        # 2. ATR Volatility-Targeted Dynamic Leverage: calm BTC gets higher leverage than hyper-volatile meme
        lev_btc = compute_vol_targeted_leverage(8, atr_pct=0.006, target_atr=0.012)
        lev_meme = compute_vol_targeted_leverage(8, atr_pct=0.036, target_atr=0.012)
        self.assertGreater(lev_btc, lev_meme)
        self.assertLessEqual(lev_meme, 3)

        # 3. MFE / MAE Trade Doctor flags rollercoaster profit giveback
        doc = diagnose_excursions([
            {'symbol': 'BTCUSDT', 'side': 'LONG', 'mfe_pct': 6.8, 'mae_pct': -0.8, 'realized_pct': 0.2, 'closed_at': '2026-03-01T00:00:00Z'},
            {'symbol': 'ETHUSDT', 'side': 'LONG', 'mfe_pct': 5.4, 'mae_pct': -1.1, 'realized_pct': -0.3, 'closed_at': '2026-03-02T00:00:00Z'},
        ])
        self.assertEqual(doc['regretGivebackCount'], 2)
        self.assertIn('利润回吐偏高', doc['diagnosis'])

    def test_l2_obi_maker_fee_savings_and_delta_neutral_arbitrage(self):
        # 1. L2 Order Book OBI boosts LONG on strong bid wall
        bars = [
            {'date': f'2026-03-01T{i//4:02d}:{(i%4)*15:02d}:00Z', 'open': 100 + i * 0.2, 'high': 100.4 + i * 0.2, 'low': 99.8 + i * 0.2, 'close': 100.3 + i * 0.2, 'volume': 1000}
            for i in range(40)
        ]
        s_base = evaluate_futures_bars('BTCUSDT', bars)
        s_obi = evaluate_futures_bars('BTCUSDT', bars, obi_info={'obi': 0.38, 'spreadBps': 1.2})
        self.assertGreater(s_obi['score'], s_base['score'])
        self.assertIn('L2买墙托底', s_obi['reason'])

        # 2. Funding Carry & Cointegrated Pairs Scanner
        fake_map = {
            'BTCUSDT': {'symbol': 'BTCUSDT', 'name': 'BTC', 'price': 60000.0, 'markPrice': 60000.0, 'fundingRate': 0.00005},
            'DOGEUSDT': {'symbol': 'DOGEUSDT', 'name': 'DOGE', 'price': 0.20, 'markPrice': 0.20, 'fundingRate': 0.00065},
            'ETHUSDT': {'symbol': 'ETHUSDT', 'name': 'ETH', 'price': 3000.0, 'markPrice': 3000.0, 'fundingRate': 0.00008},
        }
        carry = scan_funding_carry(fake_map)
        self.assertGreaterEqual(len(carry), 1)
        self.assertEqual(carry[0]['legASymbol'], 'DOGEUSDT')
        self.assertEqual(carry[0]['legASide'], 'SHORT')
        self.assertGreater(carry[0]['annualizedYieldPct'], 50.0)

        # Cointegrated pair where A diverges +3 sigma on last bar
        bars_b = [{'date': f'2026-03-01T{i:02d}:00:00Z' if i < 24 else f'2026-03-02T{i-24:02d}:00:00Z', 'close': 100.0 + i * 0.8 + math.sin(i) * 0.6} for i in range(45)]
        bars_a = [{'date': b['date'], 'close': b['close'] * 2.0 * (1.06 if idx == 44 else (1.0 + 0.003 * math.cos(idx)))} for idx, b in enumerate(bars_b)]
        pair_ev = evaluate_pair_cointegration('BTCUSDT', bars_a, 'ETHUSDT', bars_b)
        self.assertIsNotNone(pair_ev)
        self.assertEqual(pair_ev['signal'], 'SHORT_A_LONG_B')
        self.assertGreater(pair_ev['zScore'], 2.0)

        # 3. Execute atomic 2-leg arbitrage & verify Maker fee savings + MFE/MAE log on unwind
        with patch.object(self.server.futures.client, 'public_market_map', return_value=fake_map):
            _, acc_t = self.request('/api/futures/accounts', 'POST', {'name': 'Taker Acc', 'mode': 'paper', 'leverage': 5, 'initialBalance': 10000}, self.a)
            _, acc_m = self.request('/api/futures/accounts', 'POST', {'name': 'Maker Arb', 'mode': 'paper', 'leverage': 5, 'initialBalance': 10000}, self.a)

            self.request(f'/api/futures/accounts/{acc_t["id"]}/order', 'POST', {'symbol': 'BTCUSDT', 'action': 'OPEN_LONG', 'marginUsdt': 1000, 'leverage': 5, 'executionStyle': 'taker_instant'}, self.a)
            self.request(f'/api/futures/accounts/{acc_m["id"]}/order', 'POST', {'symbol': 'BTCUSDT', 'action': 'OPEN_LONG', 'marginUsdt': 1000, 'leverage': 5, 'executionStyle': 'maker_priority'}, self.a)

            wb_taker = self.request(f'/api/futures/accounts/{acc_t["id"]}', user=self.a)[1]['wallet_balance']
            wb_maker = self.request(f'/api/futures/accounts/{acc_m["id"]}', user=self.a)[1]['wallet_balance']
            self.assertGreater(wb_maker, wb_taker)  # Maker saved >60% entry fee!

            # Open & close 2-leg arbitrage on acc_t
            self.request(f'/api/futures/accounts/{acc_t["id"]}/order', 'POST', {'symbol': 'BTCUSDT', 'action': 'CLOSE'}, self.a)
            c_arb, arb_res = self.request(f'/api/futures/accounts/{acc_t["id"]}/arbitrage', 'POST', {
                'strategyType': 'funding_carry',
                'legASymbol': 'DOGEUSDT', 'legASide': 'SHORT',
                'legBSymbol': 'ETHUSDT', 'legBSide': 'LONG',
                'marginUsdt': 2000, 'leverage': 3,
            }, self.a)
            self.assertEqual(c_arb, 201)
            snap_arb = self.request(f'/api/futures/accounts/{acc_t["id"]}', user=self.a)[1]
            self.assertEqual(len(snap_arb['positions']), 2)
            self.assertEqual(len(snap_arb['arbPairs']), 1)

            c_cl, cl_res = self.request(f'/api/futures/accounts/{acc_t["id"]}/arbitrage/{arb_res["id"]}/close', 'POST', {}, self.a)
            self.assertEqual(c_cl, 200)
            self.assertEqual(len(cl_res['closedLegs']), 2)
            snap_after = self.request(f'/api/futures/accounts/{acc_t["id"]}', user=self.a)[1]
            self.assertEqual(len(snap_after['positions']), 0)
            self.assertGreaterEqual(snap_after['analytics']['tradeDoctor']['sampleCount'], 3)

    def test_walk_forward_optimizer_and_apply(self):
        # Generate 150 bars with clear trend regimes for 70/30 Walk-Forward test
        bars = []
        px = 100.0
        for i in range(150):
            wave = 1.2 if (i // 25) % 2 == 0 else -0.7
            px = max(20.0, px + wave)
            bars.append({
                'date': (datetime(2025, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)).strftime('%Y-%m-%d'),
                'open': round(px - 0.3, 2),
                'high': round(px + 1.1, 2),
                'low': round(px - 1.0, 2),
                'close': round(px, 2),
                'volume': 15000,
            })

        c_wf, wf = self.request('/api/optimize/walk-forward', 'POST', {
            'venue': 'futures', 'symbol': 'BTCUSDT', 'interval': '1h', 'leverage': 3, 'bars': bars,
        }, self.a)
        self.assertEqual(c_wf, 200)
        self.assertIn('recommended', wf)
        self.assertEqual(len(wf['leaderboard']), 5)

        fake_map = {'BTCUSDT': {'symbol': 'BTCUSDT', 'name': 'BTC', 'price': 60000.0, 'markPrice': 60000.0, 'fundingRate': 0.0}}
        with patch.object(self.server.futures.client, 'public_market_map', return_value=fake_map):
            _, f_acc = self.request('/api/futures/accounts', 'POST', {'name': 'WF Target', 'mode': 'paper', 'leverage': 3, 'initialBalance': 5000}, self.a)
            c_ap, ap = self.request('/api/optimize/apply', 'POST', {
                'venue': 'futures', 'accountId': f_acc['id'], 'params': wf['recommended']['params'],
            }, self.a)
            self.assertEqual(c_ap, 200)
            self.assertEqual(ap['config']['entryScore'], wf['recommended']['params']['entryScore'])

    def test_macro_blackout_shield_and_catalyst_emergency_exit(self):
        # 1. Create active Macro Blackout Shield
        c_sh, sh = self.request('/api/risk/macro-shield', 'POST', {
            'title': 'US CPI Release', 'marketScope': 'ALL', 'durationMinutes': 120, 'maxLeverageCap': 2, 'autoBreakeven': True,
        }, self.a)
        self.assertEqual(c_sh, 201)
        self.assertTrue(sh['active'])

        # Tenant isolation check
        self.assertEqual(len(self.request('/api/risk/macro-shield', user=self.b)[1]['windows']), 0)

        # 2. Stock Governance Black-Swan Event (-2 impact) triggers immediate emergency exit in Autopilot!
        os.environ['QUANTLAB_AI_DISABLE'] = '1'
        self.server.strict_data = True
        now_dt = datetime.now(timezone.utc)
        day = trading.local_time('US', now_dt).date().isoformat()
        _, p_acc = self.request('/api/paper/accounts', 'POST', {'name': 'Catalyst Guard', 'currency': 'USD', 'initialCash': 50000}, self.a)
        aid = p_acc['id']
        bars = [
            {'date': (now_dt - timedelta(days=30 - i)).strftime('%Y-%m-%d'), 'open': 100.0, 'high': 102.0, 'low': 99.0, 'close': 101.0, 'volume': 500000}
            for i in range(28)
        ]
        with self.server.store.db() as db:
            tenant_a = db.execute('SELECT tenant_id FROM paper_accounts WHERE id=?', (aid,)).fetchone()[0]
            db.execute('INSERT OR REPLACE INTO market_stocks VALUES(?,?,?,?,?,?,?,?)', ('US', 'NVDA', 'NVIDIA', 'NASDAQ', 'USD', 'Semis', 'test', now_dt.isoformat()))
            db.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?,?)', ('ds_nvda_cat', tenant_a, 'US:NVDA', 'US', 'USD', 'yahoo', now_dt.isoformat(), json.dumps(bars)))
            db.execute('INSERT INTO dataset_sources VALUES(?,?,?,?,?,?,NULL,?)', ('ds_nvda_cat', 'US', 'NVDA', 'https://finance.yahoo.com', now_dt.isoformat(), 'h123', now_dt.isoformat()))
            db.execute('INSERT INTO paper_positions VALUES(?,?,?,?)', (aid, 'US:NVDA', 100, 10000.0))
            db.execute('UPDATE paper_accounts SET cash=40000 WHERE id=?', (aid,))
            q_json = json.dumps({'price': 103.0, 'open': 101.0, 'high': 104.0, 'low': 100.5, 'previousClose': 101.0, 'volume': 600000, 'asOf': now_dt.isoformat(), 'source': 'test'})
            db.execute('INSERT OR REPLACE INTO market_quotes VALUES(?,?,?,? ,NULL)', ('US', 'NVDA', q_json, now_dt.isoformat()))
            # Severe governance black-swan (-2 impact)
            db.execute(
                'INSERT INTO potential_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                ('ev_bad_1', tenant_a, 'US', 'NVDA', 'governance', '突发重大财务审计暴雷风险', 'https://sec.gov/example', (now_dt - timedelta(hours=1)).isoformat(), (now_dt + timedelta(days=2)).isoformat(), -2, 'Audit risk', now_dt.isoformat()),
            )

        self.request(f'/api/paper/accounts/{aid}/autopilot', 'POST', {'enabled': True}, self.a)
        with patch('trading_rules.session', return_value={'canFill': True, 'phase': 'continuous', 'tradeDate': day}), \
             patch.object(self.server.live, 'fresh_quote', return_value={'price': 103.0, 'previousClose': 101.0, 'fresh': True, 'asOf': now_dt.isoformat(), 'source': 'test'}):
            self.server.autopilot.cycle(aid, force=True)

        snap_p = self.request(f'/api/paper/accounts/{aid}', user=self.a)[1]
        self.assertEqual(len(snap_p['positions']), 0)  # Immediately liquidated on -2 black-swan catalyst!
        ana_p = self.request(f'/api/paper/accounts/{aid}/analytics', user=self.a)[1]
        self.assertEqual(ana_p['tradeDoctor']['sampleCount'], 1)


if __name__ == '__main__':
    unittest.main()
