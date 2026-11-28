import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'app'))
sys.path.insert(0, str(ROOT / 'tests'))

import test_potential as helpers
import trading_rules as trading
from futures_engine import evaluate_futures_bars
from trade_analytics import analyze_futures_orders, analyze_paper_orders


def make_bars(n=45, start=100.0, step=0.4):
    d0 = datetime(2026, 6, 1, tzinfo=timezone.utc)
    bars = []
    p = start
    for i in range(n):
        p += step
        bars.append({
            'date': (d0 + timedelta(days=i)).strftime('%Y-%m-%d'),
            'open': round(p - 0.3, 4),
            'high': round(p + 0.6, 4),
            'low': round(p - 0.6, 4),
            'close': round(p, 4),
            'volume': 50000.0,
        })
    return bars


class ProExecutionSuiteTests(unittest.TestCase):
    setUp = helpers.PotentialAPITests.setUp
    tearDown = helpers.PotentialAPITests.tearDown
    request = helpers.PotentialAPITests.request
    user = helpers.PotentialAPITests.user

    def test_anti_martingale_streak_sizing_and_attribution(self):
        # 2 consecutive wins -> 1.15x hot_hand in aggressive mode
        orders_win = [
            {'symbol': 'US:NVDA', 'side': 'buy', 'quantity': 10, 'price': 100.0, 'fee': 1.0},
            {'symbol': 'US:NVDA', 'side': 'sell', 'quantity': 10, 'price': 112.0, 'fee': 1.0},
            {'symbol': 'US:AMD', 'side': 'buy', 'quantity': 10, 'price': 100.0, 'fee': 1.0},
            {'symbol': 'US:AMD', 'side': 'sell', 'quantity': 10, 'price': 108.0, 'fee': 1.0},
        ]
        rep_win = analyze_paper_orders(orders_win, 100000.0, aggressive=True)
        self.assertEqual(rep_win['closedTrades'], 2)
        self.assertEqual(rep_win['winRate'], 1.0)
        self.assertEqual(rep_win['sizing']['multiplier'], 1.15)
        self.assertEqual(rep_win['sizing']['regime'], 'hot_hand')

        # 3 consecutive losses -> 0.45x cold_shield
        orders_loss = []
        for sym in ('A', 'B', 'C'):
            orders_loss.append({'symbol': 'US:' + sym, 'side': 'buy', 'quantity': 10, 'price': 100.0, 'fee': 1.0})
            orders_loss.append({'symbol': 'US:' + sym, 'side': 'sell', 'quantity': 10, 'price': 94.0, 'fee': 1.0})
        rep_loss = analyze_paper_orders(orders_loss, 100000.0, aggressive=True)
        self.assertEqual(rep_loss['sizing']['multiplier'], 0.45)
        self.assertEqual(rep_loss['sizing']['regime'], 'cold_shield')

        # Futures long vs short breakdown
        f_ords = [
            {'symbol': 'BTCUSDT', 'side': 'BUY', 'position_side': 'LONG', 'reduce_only': 0, 'quantity': 0.1, 'price': 60000, 'fee': 2.4, 'realized_pnl': 0},
            {'symbol': 'BTCUSDT', 'side': 'SELL', 'position_side': 'LONG', 'reduce_only': 1, 'quantity': 0.1, 'price': 62000, 'fee': 2.48, 'realized_pnl': 200.0},
            {'symbol': 'SOLUSDT', 'side': 'SELL', 'position_side': 'SHORT', 'reduce_only': 1, 'quantity': 10.0, 'price': 180, 'fee': 0.72, 'realized_pnl': 150.0},
        ]
        f_rep = analyze_futures_orders(f_ords, 10000.0)
        self.assertEqual(f_rep['longTrades'], 1)
        self.assertEqual(f_rep['shortTrades'], 1)
        self.assertEqual(f_rep['winRate'], 1.0)

    def test_stock_conditional_oco_scale_out_and_panic_flatten(self):
        os.environ['QUANTLAB_AI_DISABLE'] = '1'
        self.server.strict_data = True
        _, acc = self.request('/api/paper/accounts', 'POST', {'name': 'US Pro', 'currency': 'USD', 'initialCash': 100000}, self.a)
        aid = acc['id']
        now_dt = datetime.now(timezone.utc)
        day = trading.local_time('US', now_dt).date().isoformat()
        bars = make_bars(40, start=85.0, step=0.35)

        with self.server.store.db() as db:
            tenant = db.execute("SELECT tenant_id FROM users WHERE username='alice'").fetchone()[0]
            db.execute('INSERT OR REPLACE INTO market_stocks VALUES(?,?,?,?,?,?,?,?)', ('US', 'NVDA', 'NVIDIA', 'NASDAQ', 'USD', 'Tech', 'test', now_dt.isoformat()))
            db.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?,?)', ('ds-nvda', tenant, 'US:NVDA', 'US', 'USD', 'test', now_dt.isoformat(), json.dumps(bars)))
            db.execute('INSERT INTO dataset_sources VALUES(?,?,?,?,?,?,?,?)', ('ds-nvda', 'US', 'NVDA', 'https://example.org', now_dt.isoformat(), 'h', None, now_dt.isoformat()))

        def set_quote(px):
            q = {'price': px, 'open': px, 'high': px + 0.5, 'low': px - 0.5, 'previousClose': 100.0, 'volume': 90000, 'currency': 'USD', 'asOf': now_dt.isoformat(), 'fetchedAt': now_dt.isoformat(), 'source': 'test'}
            with self.server.store.db() as db:
                db.execute('INSERT OR REPLACE INTO market_quotes VALUES(?,?,?,?,?)', ('US', 'NVDA', json.dumps(q), now_dt.isoformat(), None))

        # 1. Stage Limit Buy at <= 98.0 -> triggers when price dips to 97.5
        set_quote(100.0)
        c_code, c_res = self.request(f'/api/paper/accounts/{aid}/conditional-orders', 'POST', {
            'symbol': 'NVDA', 'orderType': 'limit_buy', 'quantity': 200, 'triggerPrice': 98.0,
        }, self.a)
        self.assertEqual(c_code, 201)
        # User isolation check on new endpoints
        self.assertEqual(self.request(f'/api/paper/accounts/{aid}/conditional-orders', user=self.b)[0], 404)
        self.assertEqual(self.request(f'/api/paper/accounts/{aid}/analytics', user=self.b)[0], 404)
        self.assertEqual(self.request(f'/api/paper/accounts/{aid}/flatten', 'POST', {}, self.b)[0], 404)

        set_quote(97.5)
        with patch('trading_rules.session', return_value={'canFill': True, 'phase': 'continuous', 'tradeDate': day}):
            self.assertEqual(self.server.autopilot.evaluate_conditionals(aid), 1)

        # 2. Stage OCO on 50 shares (TP >= 104.0, SL <= 92.0) -> price hits 105.0 -> TP triggers, SL auto-cancels!
        o_code, o_res = self.request(f'/api/paper/accounts/{aid}/conditional-orders', 'POST', {
            'symbol': 'NVDA', 'orderType': 'oco', 'quantity': 50, 'triggerPrice': 104.0, 'secondaryPrice': 92.0,
        }, self.a)
        self.assertEqual(o_code, 201)
        self.assertEqual(len(o_res['ids']), 2)

        set_quote(105.0)
        with patch('trading_rules.session', return_value={'canFill': True, 'phase': 'continuous', 'tradeDate': day}):
            self.assertEqual(self.server.autopilot.evaluate_conditionals(aid), 1)
        conds = self.request(f'/api/paper/accounts/{aid}/conditional-orders', user=self.a)[1]['orders']
        statuses = {c['order_type']: c['status'] for c in conds if c['oco_group']}
        self.assertEqual(statuses, {'take_profit': 'triggered', 'stop_loss': 'cancelled_oco'})

        # 3. Autopilot Partial Scale-Out: 150 shares held at ~$97.5; price surges to $108 (+10.7%) -> sells 75 shares (50%), keeps 75 shares!
        self.request(f'/api/paper/accounts/{aid}/autopilot', 'POST', {
            'enabled': True, 'config': {'aiMode': 'turbo_offense', 'takeProfitPct': 200, 'stopLossPct': 6, 'trailingPct': 12},
        }, self.a)
        set_quote(108.0)
        with patch.object(self.server.ai, 'predict', return_value={'direction': 'up', 'score': 82.0, 'fusedReturn': 0.03}), \
             patch('trading_rules.session', return_value={'canFill': True, 'phase': 'continuous', 'tradeDate': day}):
            self.server.autopilot.cycle(aid, force=True)

        snap_mid = self.request(f'/api/paper/accounts/{aid}', user=self.a)[1]
        self.assertEqual(snap_mid['positions'][0]['quantity'], 75)

        # 4. Panic Flatten -> stops Autopilot & sells remaining 75 shares!
        set_quote(108.5)
        with patch('trading_rules.session', return_value={'canFill': True, 'phase': 'continuous', 'tradeDate': day}):
            f_code, f_res = self.request(f'/api/paper/accounts/{aid}/flatten', 'POST', {}, self.a)
        self.assertEqual(f_code, 200)
        self.assertEqual(len(f_res['closedPositions']), 1)
        snap_end = self.request(f'/api/paper/accounts/{aid}', user=self.a)[1]
        self.assertEqual(len(snap_end['positions']), 0)

        ana = self.request(f'/api/paper/accounts/{aid}/analytics', user=self.a)[1]
        self.assertGreater(ana['realizedNetPnl'], 1000.0)
        self.assertEqual(ana['winRate'], 1.0)

    def test_futures_whale_flow_kronos_scale_out_conditionals_and_flatten(self):
        d0 = datetime(2026, 6, 1, tzinfo=timezone.utc)
        bars = [
            {
                'date': (d0 + timedelta(minutes=15 * i)).strftime('%Y-%m-%d'),
                'open': 60000.0 + i * 15.0,
                'high': 60500.0 + i * 15.0,
                'low': 59500.0 + i * 15.0,
                'close': 60020.0 + i * 15.0,
                'volume': 100.0,
            }
            for i in range(45)
        ]
        base_sig = evaluate_futures_bars('BTCUSDT', bars, funding_rate=0.0)
        boosted_sig = evaluate_futures_bars(
            'BTCUSDT', bars, funding_rate=-0.0003,
            flow={'topPositionRatio': 1.45, 'takerBuySellRatio': 1.25, 'oiChangePct': 2.1},
            ai_pred={'direction': 'up', 'fusedReturn': 0.012},
        )
        self.assertEqual(boosted_sig['direction'], 'LONG')
        self.assertGreater(boosted_sig['score'], base_sig['score'])

        fake_market = {
            'BTCUSDT': {'symbol': 'BTCUSDT', 'name': 'Bitcoin 永续', 'price': 60000.0, 'markPrice': 60000.0, 'changePct': 2.0, 'fundingRate': -0.0002},
        }
        with patch.object(self.server.futures.client, 'public_market_map', return_value=fake_market):
            _, facc = self.request('/api/futures/accounts', 'POST', {'name': 'Pro Perp', 'mode': 'paper', 'leverage': 5, 'initialBalance': 10000}, self.a)
            fid = facc['id']

            # Conditional breakout_long @ 60500
            cc, _ = self.request(f'/api/futures/accounts/{fid}/conditional-orders', 'POST', {
                'symbol': 'BTCUSDT', 'orderType': 'breakout_long', 'triggerPrice': 60500.0, 'marginUsdt': 2000.0,
            }, self.a)
            self.assertEqual(cc, 201)

            fake_market['BTCUSDT']['markPrice'] = 60600.0
            self.assertEqual(self.server.futures.evaluate_conditionals(fid), 1)
            pos0 = self.request(f'/api/futures/accounts/{fid}', user=self.a)[1]['positions'][0]
            full_qty = pos0['quantity']

            # Manual REDUCE_HALF at 62,000 -> locks half profit, sets scale_out_stage=1
            fake_market['BTCUSDT']['markPrice'] = 62000.0
            rh_code, _ = self.request(f'/api/futures/accounts/{fid}/order', 'POST', {'symbol': 'BTCUSDT', 'action': 'REDUCE_HALF'}, self.a)
            self.assertEqual(rh_code, 201)
            pos1 = self.request(f'/api/futures/accounts/{fid}', user=self.a)[1]['positions'][0]
            self.assertAlmostEqual(pos1['quantity'], full_qty * 0.5, places=2)
            self.assertEqual(pos1['scale_out_stage'], 1)

            # Panic Flatten nuclear button closes remaining half & stops autopilot
            fl_code, fl_res = self.request(f'/api/futures/accounts/{fid}/flatten', 'POST', {}, self.a)
            self.assertEqual(fl_code, 200)
            self.assertEqual(len(fl_res['account']['positions']), 0)
            self.assertGreater(fl_res['account']['analytics']['realizedNetPnl'], 150.0)


if __name__ == '__main__':
    unittest.main()
