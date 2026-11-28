import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'app'))
sys.path.insert(0, str(ROOT / 'tests'))

import test_potential as helpers
from auto_trader import _liquidity_cap_budget
from futures_engine import evaluate_futures_bars, simulate_futures_backtest
from quant import backtest


class CommandAndTurboBacktestTests(unittest.TestCase):
    setUp = helpers.PotentialAPITests.setUp
    tearDown = helpers.PotentialAPITests.tearDown
    request = helpers.PotentialAPITests.request
    user = helpers.PotentialAPITests.user

    def test_single_stock_turbo_offense_backtest_pyramids_scales_and_exits(self):
        # Construct 30 daily bars: steady uptrend (+18%) then sharp MA10 breakdown
        d0 = datetime(2026, 3, 1, tzinfo=timezone.utc)
        bars = []
        signals = []
        p = 100.0
        for i in range(30):
            if i < 20:
                p = round(100.0 + i * 1.1, 2)
                sig = 'buy' if i in (5, 6, 7) else 'hold'
            else:
                p = round(121.0 - (i - 19) * 3.2, 2)
                sig = 'sell' if i >= 24 else 'hold'
            bars.append({
                'date': (d0 + timedelta(days=i)).strftime('%Y-%m-%d'),
                'open': p,
                'high': round(p + 0.8, 2),
                'low': round(p - 0.8, 2),
                'close': p,
                'volume': 100000,
            })
            signals.append(sig)

        rep = backtest(
            bars,
            {'strategy': 'turbo_offense', 'initialCash': 100000, 'maxPositionPct': 50, 'stopLossPct': 6, 'lotSize': 100},
            ai_signals={'signals': signals, 'model': 'test'},
        )
        reasons = [t['reason'] for t in rep['trades']]
        self.assertTrue(any('点火' in r for r in reasons))
        self.assertTrue(any('金字塔加仓' in r for r in reasons))
        self.assertTrue(any('分批止盈' in r for r in reasons))
        self.assertGreater(rep['metrics']['finalEquity'], 103000.0)

    def test_liquidity_participation_cap_guards_large_orders(self):
        # 25 bars with close=20, volume=500,000 -> ADV = 10,000,000 -> 2% cap = 200,000
        bars = [{'date': f'2026-05-{i+1:02d}', 'close': 20.0, 'volume': 500000} for i in range(25)]
        self.assertAlmostEqual(_liquidity_cap_budget(bars), 200000.0)
        # Micro turnover -> respects 150,000 retail floor
        tiny_bars = [{'date': f'2026-05-{i+1:02d}', 'close': 5.0, 'volume': 10000} for i in range(25)]
        self.assertEqual(_liquidity_cap_budget(tiny_bars), 150000.0)

    def test_htf_alignment_and_futures_leveraged_backtester(self):
        d0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
        bars = []
        p = 60000.0
        for i in range(120):
            # Wave up for 55 bars, then wave down for 45 bars, then up
            if i < 65:
                p += 220.0
            elif i < 105:
                p -= 280.0
            else:
                p += 180.0
            bars.append({
                'date': (d0 + timedelta(hours=i)).isoformat(),
                'open': round(p - 50.0, 2),
                'high': round(p + 180.0, 2),
                'low': round(p - 180.0, 2),
                'close': round(p, 2),
                'volume': 1500.0 if i not in (40, 70) else 3500.0,
            })

        s_neutral = evaluate_futures_bars('BTCUSDT', bars[:50])
        s_bull = evaluate_futures_bars('BTCUSDT', bars[:50], htf_trend='BULL')
        s_bear = evaluate_futures_bars('BTCUSDT', bars[:50], htf_trend='BEAR')
        self.assertGreater(s_bull['score'], s_neutral['score'])
        self.assertLess(s_bear['score'], s_bull['score'])

        with patch.object(self.server.futures.client, 'klines', return_value=bars):
            code, res = self.request('/api/futures/backtest', 'POST', {
                'symbol': 'BTCUSDT', 'interval': '1h', 'leverage': 5, 'limit': 120,
                'config': {'entryScore': 62, 'stopLossRoePct': 6.0},
            }, self.a)
        self.assertEqual(code, 200)
        self.assertEqual(res['liquidations'], 0)
        self.assertGreater(len(res['curve']), 50)
        self.assertGreater(len(res['trades']), 0)

    def test_command_overview_endpoint_and_tenant_isolation(self):
        self.request('/api/paper/accounts', 'POST', {'name': 'AliceCN', 'currency': 'CNY', 'initialCash': 100000}, self.a)
        with patch.object(self.server.futures.client, 'public_market_map', return_value={}):
            self.request('/api/futures/accounts', 'POST', {'name': 'AlicePerp', 'mode': 'paper', 'leverage': 5, 'initialBalance': 8000}, self.a)

        c_a, ov_a = self.request('/api/command/overview', user=self.a)
        self.assertEqual(c_a, 200)
        self.assertEqual(len(ov_a['spotAccounts']), 1)
        self.assertEqual(len(ov_a['futuresAccounts']), 1)
        self.assertIn('CN', ov_a['marketRegimes'])
        self.assertIn('US', ov_a['marketRegimes'])

        # User B sees zero of Alice's spot or futures accounts
        c_b, ov_b = self.request('/api/command/overview', user=self.b)
        self.assertEqual(c_b, 200)
        self.assertEqual(ov_b['spotAccounts'], [])
        self.assertEqual(ov_b['futuresAccounts'], [])


if __name__ == '__main__':
    unittest.main()
