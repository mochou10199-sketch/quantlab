import io
import json
import math
import socket
import struct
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
from auto_trader import _breakout_profile, detect_cn_broken_board, normalize_split_cliffs
from public_data import PublicData
from ws_stream import BinanceMarkPriceStream, build_ws_client_frame, recv_ws_frame


class DeepWaterPropTests(unittest.TestCase):
    setUp = helpers.PotentialAPITests.setUp
    tearDown = helpers.PotentialAPITests.tearDown
    request = helpers.PotentialAPITests.request
    user = helpers.PotentialAPITests.user

    def test_arb_pair_leg_lock_guard_and_zscore_auto_exit(self):
        fake_map = {
            'BTCUSDT': {'symbol': 'BTCUSDT', 'name': 'BTC', 'price': 60000.0, 'markPrice': 60000.0, 'changePct': 0.5, 'fundingRate': 0.0001},
            'ETHUSDT': {'symbol': 'ETHUSDT', 'name': 'ETH', 'price': 3000.0, 'markPrice': 3000.0, 'changePct': 0.4, 'fundingRate': 0.0001},
        }
        with patch.object(self.server.futures.client, 'public_market_map', return_value=fake_map):
            _, acc = self.request('/api/futures/accounts', 'POST', {'name': 'Arb Safe', 'mode': 'paper', 'leverage': 4, 'initialBalance': 10000}, self.a)
            fid = acc['id']

            # Open statistical arbitrage pair: SHORT BTC / LONG ETH at entryZscore=+2.4
            c_arb, arb_res = self.request(f'/api/futures/accounts/{fid}/arbitrage', 'POST', {
                'strategyType': 'stat_arb',
                'legASymbol': 'BTCUSDT', 'legASide': 'SHORT',
                'legBSymbol': 'ETHUSDT', 'legBSide': 'LONG',
                'marginUsdt': 2000, 'leverage': 4, 'entryZscore': 2.4,
            }, self.a)
            self.assertEqual(c_arb, 201)

            # Enable directional autopilot with tight 2% ROE stop, move BTC against SHORT by -3% (+12% ROE loss on BTC leg)
            # Leg-Lock Guard MUST protect BTCUSDT from single-leg directional stop-out!
            self.request(f'/api/futures/accounts/{fid}/autopilot', 'POST', {'enabled': True, 'leverage': 4, 'config': {'stopLossRoePct': 2.0}}, self.a)
            fake_map['BTCUSDT']['markPrice'] = 61800.0
            fake_radar = [
                {'symbol': 'BTCUSDT', **fake_map['BTCUSDT'], 'signal': {'direction': 'LONG', 'score': 88.0, 'atrPct': 0.01, 'reason': 'pump'}},
                {'symbol': 'ETHUSDT', **fake_map['ETHUSDT'], 'signal': {'direction': 'LONG', 'score': 82.0, 'atrPct': 0.01, 'reason': 'pump'}},
            ]
            # While spread Z-score is ~ +1.7σ (between target 0.35σ and stop 3.6σ), neither leg is broken!
            diverged_b = [{'date': f'2026-03-01T{i:02d}:00:00Z' if i < 24 else f'2026-03-02T{i-24:02d}:00:00Z', 'close': 100.0 + i * 0.5} for i in range(40)]
            diverged_a = [{'date': b['date'], 'close': b['close'] * 20.0 * (1.0052 if idx == 39 else (1.0 + 0.004 * math.sin(idx)))} for idx, b in enumerate(diverged_b)]
            with patch.object(self.server.futures, 'market_radar', return_value=fake_radar), \
                 patch.object(self.server.futures.client, 'klines', side_effect=lambda sym, **kw: diverged_a if sym == 'BTCUSDT' else diverged_b):
                self.server.futures.cycle_account(fid, force=True)

            snap_locked = self.request(f'/api/futures/accounts/{fid}', user=self.a)[1]
            self.assertEqual(len(snap_locked['positions']), 2, 'Leg-Lock Guard must prevent breaking one leg of active arb pair!')
            pos_sides = {p['symbol']: p['side'] for p in snap_locked['positions']}
            self.assertEqual(pos_sides['BTCUSDT'], 'SHORT')
            self.assertEqual(pos_sides['ETHUSDT'], 'LONG')

            # Now spread mean-reverts to Z ~ 0.0 -> evaluate_arb_pairs automatically unwinds BOTH legs!
            converged_a = [{'date': b['date'], 'close': b['close'] * 20.0 * (1.0 + 0.002 * math.sin(idx) if idx < 39 else 1.0)} for idx, b in enumerate(diverged_b)]
            with patch.object(self.server.futures.client, 'klines', side_effect=lambda sym, **kw: converged_a if sym == 'BTCUSDT' else diverged_b):
                closed_n = self.server.futures.evaluate_arb_pairs(fid, live_map=fake_map)
            self.assertEqual(closed_n, 1)
            snap_unwound = self.request(f'/api/futures/accounts/{fid}', user=self.a)[1]
            self.assertEqual(len(snap_unwound['positions']), 0)
            self.assertEqual(snap_unwound['arbPairs'][0]['status'], 'closed')

    def test_forward_adjusted_yahoo_and_unadjusted_split_cliff_cleaner(self):
        # 1. Yahoo 2-for-1 split adjustment via adjclose
        p = PublicData()
        ts1, ts2 = 1700000000, 1700086400
        yahoo_payload = {
            'chart': {'result': [{
                'meta': {'currency': 'USD', 'regularMarketTime': ts2 + 86400, 'regularMarketPrice': 105.0, 'previousClose': 102.0},
                'timestamp': [ts1, ts2],
                'indicators': {
                    'quote': [{'open': [200.0, 101.0], 'high': [206.0, 106.0], 'low': [198.0, 100.0], 'close': [204.0, 102.0], 'volume': [1000, 2200]}],
                    'adjclose': [{'adjclose': [102.0, 102.0]}],
                },
            }]}
        }
        with patch.object(p, 'request', return_value=yahoo_payload):
            hist = p.yahoo({'market': 'US', 'symbol': 'NVDA', 'currency': 'USD'})
        self.assertAlmostEqual(hist['ohlcv'][0]['close'], 102.0, places=3)
        self.assertAlmostEqual(hist['ohlcv'][0]['open'], 100.0, places=3)
        self.assertEqual(hist['ohlcv'][0]['volume'], 2000)

        # 2. Unadjusted 10-for-1 split cliff (e.g. Sina raw bars dropping 1000 -> 100 overnight)
        raw_bars = [
            {'date': f'2026-01-{i+1:02d}', 'open': 1000.0, 'high': 1015.0, 'low': 990.0, 'close': 1005.0, 'volume': 5000}
            for i in range(18)
        ] + [
            {'date': '2026-01-20', 'open': 101.0, 'high': 104.0, 'low': 100.0, 'close': 103.0, 'volume': 52000},
            {'date': '2026-01-21', 'open': 103.0, 'high': 106.0, 'low': 102.0, 'close': 105.0, 'volume': 55000},
        ]
        cleaned = normalize_split_cliffs(raw_bars)
        self.assertAlmostEqual(cleaned[0]['close'], 100.5, delta=2.0)
        bp = _breakout_profile('CN', 'sh688256', raw_bars, {'price': 105.5, 'volume': 600, 'volumeUnit': '手'})
        # Post-split price 105.5 is ABOVE cleaned MA20 (~101), NOT falsely judged below unadjusted MA20 (~900)!
        self.assertLess(bp['ma20'], 110.0)
        self.assertTrue(bp['isBreakout'])

    def test_cn_broken_board_escape_and_entry_guard(self):
        # 20cm ChiNext stock touched +19.8% limit-up (high=119.8) then dumped -6.5% to 112.0 -> Broken Board!
        bb_20cm = detect_cn_broken_board('sz300750', {'previousClose': 100.0, 'high': 119.8, 'price': 112.0})
        self.assertTrue(bb_20cm['isBrokenBoard'])

        # 10cm Main board sealed solidly at +10.0% (high=110.0, price=110.0) -> NOT broken!
        sealed_10cm = detect_cn_broken_board('sh600519', {'previousClose': 100.0, 'high': 110.0, 'price': 110.0})
        self.assertFalse(sealed_10cm['isBrokenBoard'])
        self.assertFalse(sealed_10cm['isUpperShadowTrap'])

    def test_rfc6455_websocket_stream_and_cross_asset_capital_compass(self):
        # 1. Verify RFC 6455 frame codec & BinanceMarkPriceStream memory ingestion + REST overlay
        s1, s2 = socket.socketpair()
        try:
            frame_bytes = build_ws_client_frame(b'ping-check', opcode=0x9)
            s1.sendall(frame_bytes)
            fin, op, payload = recv_ws_frame(s2)
            self.assertTrue(fin)
            self.assertEqual(op, 0x9)
            self.assertEqual(payload, b'ping-check')
        finally:
            s1.close()
            s2.close()

        ticks = []
        ws = BinanceMarkPriceStream(['BTCUSDT', 'ETHUSDT'], on_tick_callback=lambda u: ticks.append(u))
        n = ws.ingest_payload(json.dumps([
            {'s': 'BTCUSDT', 'p': '64321.50', 'i': '64310.00', 'r': '0.00025'},
            {'s': 'UNKNOWN', 'p': '1.23', 'r': '0.0'},
        ]))
        self.assertEqual(n, 1)
        self.assertEqual(len(ticks), 1)
        self.assertAlmostEqual(ws.latest_quotes()['BTCUSDT']['markPrice'], 64321.50)

        # 2. Verify Cross-Asset Capital Compass & Holding Correlation Heatmap Matrix
        stamp = datetime.now(timezone.utc).isoformat()
        _, p_acc = self.request('/api/paper/accounts', 'POST', {'name': 'Compass Spot', 'currency': 'USD', 'initialCash': 100000}, self.a)
        with self.server.store.db() as db:
            tenant = db.execute('SELECT tenant_id FROM paper_accounts WHERE id=?', (p_acc['id'],)).fetchone()[0]
            bars_1 = [{'date': (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)).strftime('%Y-%m-%d'), 'open': 100 + i, 'high': 102 + i, 'low': 99 + i, 'close': 100 + i * 1.2, 'volume': 10000} for i in range(25)]
            bars_2 = [{'date': (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)).strftime('%Y-%m-%d'), 'open': 200 + i * 2, 'high': 204 + i * 2, 'low': 198 + i * 2, 'close': 200 + i * 2.4, 'volume': 12000} for i in range(25)]
            for sym, nm, b_list in [('AAPL', 'Apple', bars_1), ('MSFT', 'Microsoft', bars_2)]:
                db.execute('INSERT OR REPLACE INTO market_stocks VALUES(?,?,?,?,?,?,?,?)', ('US', sym, nm, 'NASDAQ', 'USD', 'Tech', 'test', stamp))
                ds_id = 'ds_cmp_' + sym
                db.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?,?)', (ds_id, tenant, 'US:' + sym, 'US', 'USD', 'yahoo', stamp, json.dumps(b_list)))
                db.execute('INSERT INTO dataset_sources VALUES(?,?,?,?,?,?,NULL,?)', (ds_id, 'US', sym, 'https://finance.yahoo.com', stamp, 'hash', stamp))
                db.execute('INSERT INTO paper_positions VALUES(?,?,?,?)', (p_acc['id'], 'US:' + sym, 50, 5000.0))

        c_cp, cp = self.request('/api/risk/capital-compass', user=self.a)
        self.assertEqual(c_cp, 200)
        self.assertEqual(len(cp['battlefields']), 4)
        self.assertAlmostEqual(sum(b['recommendedWeightPct'] for b in cp['battlefields']), 100.0, delta=0.5)
        self.assertEqual(len(cp['correlationMatrix']['labels']), 2)
        self.assertGreaterEqual(len(cp['correlationMatrix']['highCorrelationAlerts']), 1)


if __name__ == '__main__':
    unittest.main()
