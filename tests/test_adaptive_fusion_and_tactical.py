import json
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'app'))
sys.path.insert(0, str(ROOT / 'ai_model'))
sys.path.insert(0, str(ROOT / 'tests'))

import test_potential as helpers
import trading_rules as trading
from fusion import _adaptive_fusion


class AdaptiveFusionAndTacticalTests(unittest.TestCase):
    setUp = helpers.PotentialAPITests.setUp
    tearDown = helpers.PotentialAPITests.tearDown
    request = helpers.PotentialAPITests.request
    user = helpers.PotentialAPITests.user

    def test_icir_adaptive_fusion_and_disagreement_dampening(self):
        # Strong ICIR=2.0 + aligned positive predictions -> weight shifts up & conviction boosted
        w_strong, fused_aligned, agr1 = _adaptive_fusion(0.6, {'rankIcir': 2.0}, 0.020, 0.015)
        self.assertGreater(w_strong, 0.65)
        self.assertEqual(agr1, 'aligned')
        raw_linear = w_strong * 0.020 + (1.0 - w_strong) * 0.015
        self.assertGreater(fused_aligned, raw_linear)

        # Weak ICIR=0.2 + opposing predictions -> weight shifts down & divergent dampening applied
        w_weak, fused_div, agr2 = _adaptive_fusion(0.6, {'rankIcir': 0.2}, 0.020, -0.015)
        self.assertLess(w_weak, 0.55)
        self.assertEqual(agr2, 'divergent')
        raw_div = w_weak * 0.020 + (1.0 - w_weak) * (-0.015)
        self.assertLess(abs(fused_div), abs(raw_div))

    def test_futures_reverse_breakeven_equity_curve_and_sse_isolation(self):
        fake_market = {
            'BTCUSDT': {'symbol': 'BTCUSDT', 'name': 'Bitcoin 永续', 'price': 60000.0, 'markPrice': 60000.0, 'changePct': 1.5, 'fundingRate': 0.0001},
        }
        with patch.object(self.server.futures.client, 'public_market_map', return_value=fake_market):
            _, acc = self.request('/api/futures/accounts', 'POST', {
                'name': 'Tactical Perp', 'mode': 'paper', 'leverage': 5, 'initialBalance': 10000,
            }, self.a)
            fid = acc['id']

            # User B cannot subscribe to Alice's futures SSE stream
            self.assertEqual(self.request(f'/api/futures/accounts/{fid}/events', user=self.b)[0], 404)

            # Open LONG at ~60,000
            c1, _ = self.request(f'/api/futures/accounts/{fid}/order', 'POST', {
                'symbol': 'BTCUSDT', 'action': 'OPEN_LONG', 'marginUsdt': 2000, 'leverage': 5,
            }, self.a)
            self.assertEqual(c1, 201)

            # Cannot LOCK_BREAKEVEN before in profit -> 409
            self.assertEqual(self.request(f'/api/futures/accounts/{fid}/order', 'POST', {
                'symbol': 'BTCUSDT', 'action': 'LOCK_BREAKEVEN',
            }, self.a)[0], 409)

            # Price rises to 61,500 -> LOCK_BREAKEVEN succeeds & stages protective stop above entry!
            fake_market['BTCUSDT']['markPrice'] = 61500.0
            be_code, be_res = self.request(f'/api/futures/accounts/{fid}/order', 'POST', {
                'symbol': 'BTCUSDT', 'action': 'LOCK_BREAKEVEN',
            }, self.a)
            self.assertEqual(be_code, 201)
            self.assertGreater(be_res['triggerPrice'], 60000.0)

            # 1-Click REVERSE -> closes LONG for profit and flips immediately to SHORT!
            rev_code, _ = self.request(f'/api/futures/accounts/{fid}/order', 'POST', {
                'symbol': 'BTCUSDT', 'action': 'REVERSE',
            }, self.a)
            self.assertEqual(rev_code, 201)

            snap = self.request(f'/api/futures/accounts/{fid}', user=self.a)[1]
            self.assertEqual(len(snap['positions']), 1)
            self.assertEqual(snap['positions'][0]['side'], 'SHORT')
            self.assertGreaterEqual(len(snap['equityHistory']), 2)
            self.assertGreater(snap['wallet_balance'], 10150.0)

    def test_unattended_autopilot_records_background_equity_snapshots(self):
        os.environ['QUANTLAB_AI_DISABLE'] = '1'
        self.server.strict_data = True
        _, acc = self.request('/api/paper/accounts', 'POST', {'name': 'Unattended', 'currency': 'USD', 'initialCash': 50000}, self.a)
        aid = acc['id']
        now_dt = datetime.now(timezone.utc)
        day = trading.local_time('US', now_dt).date().isoformat()
        with self.server.store.db() as db:
            db.execute('DELETE FROM paper_equity_snapshots WHERE account_id=?', (aid,))
            db.execute('INSERT OR REPLACE INTO market_stocks VALUES(?,?,?,?,?,?,?,?)', ('US', 'AAPL', 'Apple', 'NASDAQ', 'USD', 'Tech', 'test', now_dt.isoformat()))

        self.request(f'/api/paper/accounts/{aid}/autopilot', 'POST', {'enabled': True}, self.a)
        with patch('trading_rules.session', return_value={'canFill': True, 'phase': 'continuous', 'tradeDate': day}):
            self.server.autopilot.cycle(aid, force=True)

        with self.server.store.db() as db:
            cnt = db.execute('SELECT count(*) FROM paper_equity_snapshots WHERE account_id=?', (aid,)).fetchone()[0]
        self.assertEqual(cnt, 1)


if __name__ == '__main__':
    unittest.main()
