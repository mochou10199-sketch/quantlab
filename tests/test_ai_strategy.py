"""Tests for local AI strategy integration (Alpha158 causality, AI backtest, AI autopilot, API)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'app'))

import quant
import server
import trading_rules as trading


def make_bars(n=90, start_price=100.0):
    base = datetime(2026, 6, 1, tzinfo=timezone.utc)
    bars = []
    price = start_price
    for i in range(n):
        d = (base + timedelta(days=i)).date().isoformat()
        price = max(5.0, price * (1.0 + (0.004 if (i // 10) % 2 == 0 else -0.002)))
        bars.append({
            'date': d,
            'open': round(price * 0.998, 4),
            'high': round(price * 1.01, 4),
            'low': round(price * 0.99, 4),
            'close': round(price, 4),
            'volume': 100000 + i * 100,
        })
    return bars


class AIStrategyTests(unittest.TestCase):
    def test_alpha158_strict_causality_in_venv(self):
        venv_py = ROOT / '.venv-ai' / 'bin' / 'python'
        if not venv_py.exists():
            self.skipTest('.venv-ai not present')
        code = (
            "import sys, numpy as np, pandas as pd;"
            f"sys.path.insert(0, {str(ROOT / 'ai_model')!r});"
            "from features import alpha158, FEATURE_NAMES;"
            "assert len(FEATURE_NAMES) == 158;"
            "rng = np.random.default_rng(7);"
            "c = 100 + np.cumsum(rng.normal(0, 1, 90));"
            "df1 = pd.DataFrame(dict(open=c*0.99, high=c*1.02, low=c*0.98, close=c, volume=np.full(90, 1e5)));"
            "df2 = df1.copy(); df2.iloc[75:, :] *= 3.5;"
            "f1, f2 = alpha158(df1).iloc[:75], alpha158(df2).iloc[:75];"
            "diff = (f1.fillna(0) - f2.fillna(0)).abs().max().max();"
            "assert diff == 0.0, f'Lookahead detected: {diff}';"
            "print('CAUSAL_OK')"
        )
        out = subprocess.check_output([str(venv_py), '-c', code], text=True).strip()
        self.assertEqual(out, 'CAUSAL_OK')

    def test_backtest_ai_fusion_executes_next_open_and_records_meta(self):
        bars = make_bars(80)
        signals = [None] * 80
        signals[62] = 'buy'
        signals[70] = 'sell'
        ai_signals = {
            'market': 'US',
            'mode': 'fusion',
            'horizon': 5,
            'weights': {'lgbm': 0.6, 'kronos': 0.4},
            'signals': signals,
            'scores': [None] * 80,
        }
        report = quant.backtest(bars, {'strategy': 'ai_fusion', 'initialCash': 50000}, ai_signals=ai_signals)
        self.assertEqual(report['parameters']['strategy'], 'ai_fusion')
        self.assertEqual(report['aiMeta']['mode'], 'fusion')
        self.assertEqual(len(report['trades']), 2)
        # Signal on bar 62 must execute on bar 63 open, never bar 62
        self.assertEqual(report['trades'][0]['signalDate'], bars[62]['date'])
        self.assertEqual(report['trades'][0]['date'], bars[63]['date'])
        self.assertEqual(report['trades'][0]['side'], 'buy')
        self.assertEqual(report['trades'][1]['signalDate'], bars[70]['date'])
        self.assertEqual(report['trades'][1]['date'], bars[71]['date'])
        self.assertEqual(report['trades'][1]['side'], 'sell')

    def test_backtest_ai_requires_valid_signals(self):
        bars = make_bars(70)
        with self.assertRaises(ValueError):
            quant.backtest(bars, {'strategy': 'ai_lgbm'}, ai_signals=None)

    def test_autopilot_ai_mode_validation_and_buy_sell(self):
        os.environ['QUANTLAB_AI_DISABLE'] = '1'
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        srv = server.make_server(Path(tmp.name) / 'test.db', port=0, worker=False, strict_data=True)
        self.addCleanup(srv.server_close)

        now_dt = datetime.now(timezone.utc)
        day = trading.local_time('US', now_dt).date().isoformat()
        with srv.store.db() as db:
            uid_val = server.uid('usr')
            tenant = server.uid('tenant')
            db.execute('INSERT INTO users VALUES (?,?,?,?,?)', (uid_val, 'tester', server.password_hash('TestPass12345!'), tenant, server.now()))
            acc_id = server.uid('paper')
            db.execute('INSERT INTO paper_accounts VALUES (?,?,?,?,?,?,?)', (acc_id, tenant, 'US AI', 'USD', 100000, 100000, server.now()))
            db.execute('INSERT INTO market_stocks VALUES (?,?,?,?,?,?,?,?)', ('US', 'AAPL', 'Apple', 'NASDAQ', 'USD', None, 'test', now_dt.isoformat()))
            bars = make_bars(75)
            db.execute('INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?)', ('ds-us', tenant, 'US:AAPL', 'US', 'USD', 'test', now_dt.isoformat(), json.dumps(bars)))
            db.execute('INSERT INTO dataset_sources VALUES (?,?,?,?,?,?,?,?)', ('ds-us', 'US', 'AAPL', 'https://example.org', now_dt.isoformat(), 'hash', None, now_dt.isoformat()))
            q = {'price': 150.0, 'previousClose': 149.0, 'currency': 'USD', 'asOf': now_dt.isoformat(), 'fetchedAt': now_dt.isoformat(), 'source': 'test'}
            db.execute('INSERT INTO market_quotes VALUES (?,?,?,?,?)', ('US', 'AAPL', json.dumps(q), now_dt.isoformat(), None))
            cfg = {'buyScore': 65, 'maxPositionPct': 20, 'reservePct': 20, 'maxPositions': 5, 'stopLossPct': 8, 'takeProfitPct': 20, 'trailingPct': 10, 'maxDrawdownPct': 15, 'dailyLossPct': 5, 'maxDailyTrades': 8, 'intervalSeconds': 60, 'feeBps': 3, 'slippageBps': 5, 'aiMode': 'ai_fusion', 'aiBuyScore': 55, 'aiSellScore': 45}
            db.execute('INSERT INTO paper_autopilot(account_id,tenant_id,enabled,config,status,updated_at) VALUES (?,?,?,?,?,?)', (acc_id, tenant, 1, json.dumps(cfg), 'waiting', now_dt.isoformat()))

        mock_buy = {'direction': 'up', 'score': 72.5, 'fusedReturn': 0.021}
        with patch.object(srv.ai, 'predict', return_value=mock_buy), \
             patch('trading_rules.session', return_value={'canFill': True, 'phase': 'continuous', 'tradeDate': day}):
            srv.autopilot.cycle(acc_id, force=True)

        with srv.store.db() as db:
            orders = db.execute('SELECT side, quantity FROM paper_orders WHERE account_id=?', (acc_id,)).fetchall()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]['side'], 'buy')

        # Now AI turns bearish -> should sell
        mock_sell = {'direction': 'down', 'score': 35.0, 'fusedReturn': -0.025}
        with srv.store.db() as db:
            now2 = datetime.now(timezone.utc).isoformat()
            q2 = {'price': 151.0, 'previousClose': 149.0, 'currency': 'USD', 'asOf': now2, 'fetchedAt': now2, 'source': 'test'}
            db.execute('UPDATE market_quotes SET quote=? WHERE market=? AND symbol=?', (json.dumps(q2), 'US', 'AAPL'))
        with patch.object(srv.ai, 'predict', return_value=mock_sell), \
             patch('trading_rules.session', return_value={'canFill': True, 'phase': 'continuous', 'tradeDate': day}):
            srv.autopilot.cycle(acc_id, force=True)

        with srv.store.db() as db:
            orders = db.execute('SELECT side FROM paper_orders WHERE account_id=? ORDER BY rowid', (acc_id,)).fetchall()
        self.assertEqual([o['side'] for o in orders], ['buy', 'sell'])

    def test_intraday_bar_synthesis_ai_rotation_and_breakeven_lock(self):
        from auto_trader import _atr_pct, _conviction_scale, _intraday_bars
        bars = make_bars(30, start_price=100.0)
        last_day = bars[-1]['date']
        next_day = '2026-11-27'
        q = {'price': 112.5, 'open': 110.0, 'high': 113.0, 'low': 109.5, 'volume': 5000, 'volumeUnit': '手'}
        synth = _intraday_bars('CN', bars, q, next_day)
        self.assertEqual(len(synth), len(bars) + 1)
        self.assertEqual(synth[-1]['date'], next_day)
        self.assertEqual(synth[-1]['close'], 112.5)
        self.assertGreaterEqual(synth[-1]['high'], synth[-1]['close'])
        self.assertLessEqual(synth[-1]['low'], synth[-1]['open'])
        # Replacing same-day bar does not duplicate date
        synth_same = _intraday_bars('CN', synth, {**q, 'price': 113.8, 'high': 114.0}, next_day)
        self.assertEqual(len(synth_same), len(synth))
        self.assertEqual(synth_same[-1]['close'], 113.8)
        self.assertIsNotNone(_atr_pct(bars))
        self.assertEqual((_conviction_scale(75), _conviction_scale(63), _conviction_scale(55)), (1.0, 0.8, 0.6))

        # Verify AI weak-to-strong rotation & breakeven profit lock in Autopilot
        os.environ['QUANTLAB_AI_DISABLE'] = '1'
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        srv = server.make_server(Path(tmp.name) / 'rot.db', port=0, worker=False, strict_data=True)
        self.addCleanup(srv.server_close)
        now_dt = datetime.now(timezone.utc)
        day = trading.local_time('US', now_dt).date().isoformat()
        with srv.store.db() as db:
            uid_val = server.uid('usr')
            tenant = server.uid('tenant')
            db.execute('INSERT INTO users VALUES (?,?,?,?,?)', (uid_val, 'rotuser', server.password_hash('RotPass12345!'), tenant, server.now()))
            acc_id = server.uid('paper')
            db.execute('INSERT INTO paper_accounts VALUES (?,?,?,?,?,?,?)', (acc_id, tenant, 'US Rot', 'USD', 100000, 60000, server.now()))
            for sym, name, pr in [('INTC', 'Intel', 100.0), ('NVDA', 'NVIDIA', 200.0)]:
                db.execute('INSERT INTO market_stocks VALUES (?,?,?,?,?,?,?,?)', ('US', sym, name, 'NASDAQ', 'USD', None, 'test', now_dt.isoformat()))
                ds_id = 'ds-' + sym.lower()
                db.execute('INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?)', (ds_id, tenant, 'US:' + sym, 'US', 'USD', 'test', now_dt.isoformat(), json.dumps(make_bars(75, pr))))
                db.execute('INSERT INTO dataset_sources VALUES (?,?,?,?,?,?,?,?)', (ds_id, 'US', sym, 'https://example.org', now_dt.isoformat(), 'h', None, now_dt.isoformat()))
                qq = {'price': pr, 'previousClose': pr, 'currency': 'USD', 'asOf': now_dt.isoformat(), 'fetchedAt': now_dt.isoformat(), 'source': 'test'}
                db.execute('INSERT INTO market_quotes VALUES (?,?,?,?,?)', ('US', sym, json.dumps(qq), now_dt.isoformat(), None))
            # Already holding maxPositions=1 in weak INTC
            db.execute('INSERT INTO paper_positions VALUES (?,?,?,?)', (acc_id, 'US:INTC', 400, 40000.0))
            cfg = {'buyScore': 65, 'maxPositionPct': 35, 'reservePct': 10, 'maxPositions': 1, 'stopLossPct': 5, 'takeProfitPct': 20, 'trailingPct': 6, 'maxDrawdownPct': 30, 'dailyLossPct': 10, 'maxDailyTrades': 20, 'intervalSeconds': 60, 'feeBps': 3, 'slippageBps': 5, 'aiMode': 'ai_fusion', 'aiBuyScore': 53, 'aiSellScore': 47}
            db.execute('INSERT INTO paper_autopilot(account_id,tenant_id,enabled,config,status,updated_at) VALUES (?,?,?,?,?,?)', (acc_id, tenant, 1, json.dumps(cfg), 'waiting', now_dt.isoformat()))

        def fake_predict(market, symbol, bars, **kw):
            if symbol == 'INTC':
                return {'direction': 'neutral', 'score': 51.0, 'fusedReturn': 0.002}
            return {'direction': 'up', 'score': 82.0, 'fusedReturn': 0.038}

        with patch.object(srv.ai, 'predict', side_effect=fake_predict), \
             patch('trading_rules.session', return_value={'canFill': True, 'phase': 'continuous', 'tradeDate': day}):
            srv.autopilot.cycle(acc_id, force=True)

        with srv.store.db() as db:
            orders = [(r['symbol'], r['side']) for r in db.execute('SELECT symbol, side FROM paper_orders WHERE account_id=? ORDER BY rowid', (acc_id,))]
        self.assertEqual(orders, [('US:INTC', 'sell'), ('US:NVDA', 'buy')])

    def test_new_user_with_empty_workspace_can_enable_autopilot_when_directory_exists(self):
        os.environ['QUANTLAB_AI_DISABLE'] = '1'
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        srv = server.make_server(Path(tmp.name) / 'test.db', port=0, worker=False, strict_data=True)
        self.addCleanup(srv.server_close)

        now_iso = datetime.now(timezone.utc).isoformat()
        with srv.store.db() as db:
            uid_val = server.uid('usr')
            tenant = server.uid('tenant')
            db.execute('INSERT INTO users VALUES (?,?,?,?,?)', (uid_val, 'newbie', server.password_hash('NewUser12345!'), tenant, now_iso))
            acc_id = server.uid('paper')
            db.execute('INSERT INTO paper_accounts VALUES (?,?,?,?,?,?,?)', (acc_id, tenant, 'US New', 'USD', 50000, 50000, now_iso))
            # Public market directory exists, but new user has zero datasets and zero potential_results.
            db.execute('INSERT INTO market_stocks VALUES (?,?,?,?,?,?,?,?)', ('US', 'AAPL', 'Apple', 'NASDAQ', 'USD', None, 'test', now_iso))

        class DummyHandler:
            command = 'POST'
            def response(self, code, data):
                return code, data

        with srv.store.db() as db:
            code, data = srv.autopilot.api(DummyHandler(), db, {'tenant_id': tenant}, f'/api/paper/accounts/{acc_id}/autopilot', {'enabled': True})
        self.assertEqual(code, 200)
        self.assertTrue(data['enabled'])
        self.assertEqual(data['status'], 'waiting')

    def test_cross_section_neutralize_and_gru_smoke_in_venv(self):
        venv_py = ROOT / '.venv-ai' / 'bin' / 'python'
        if not venv_py.exists():
            self.skipTest('.venv-ai not present')
        code = (
            "import sys, numpy as np;"
            f"sys.path.insert(0, {str(ROOT / 'ai_model')!r});"
            "from cross_section import _neutralize_matrix;"
            "from gru_engine import train_and_predict_gru;"
            "rng = np.random.default_rng(0);"
            "exp = rng.normal(size=(20, 2));"
            "val = exp @ np.array([[2.0, -1.0], [0.5, 3.0]]) + rng.normal(scale=0.1, size=(20, 2));"
            "res = _neutralize_matrix(val, exp);"
            "assert abs(np.corrcoef(res[:, 0], exp[:, 0])[0, 1]) < 1e-4;"
            "X_tr = rng.normal(size=(96, 10, 6)).astype(np.float32);"
            "y_tr = rng.normal(scale=0.02, size=(96,)).astype(np.float32);"
            "X_ev = rng.normal(size=(16, 10, 6)).astype(np.float32);"
            "p = train_and_predict_gru(X_tr, y_tr, X_ev, epochs=2);"
            "assert p.shape == (16,) and np.all(np.isfinite(p));"
            "print('ENSEMBLE_OK')"
        )
        out = subprocess.check_output([str(venv_py), '-c', code], text=True).strip()
        self.assertEqual(out, 'ENSEMBLE_OK')

    def test_autopilot_topk_rotation_buy_and_drop(self):
        os.environ['QUANTLAB_AI_DISABLE'] = '1'
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        srv = server.make_server(Path(tmp.name) / 'test.db', port=0, worker=False, strict_data=True)
        self.addCleanup(srv.server_close)

        now_dt = datetime.now(timezone.utc)
        day = trading.local_time('US', now_dt).date().isoformat()
        with srv.store.db() as db:
            uid_val = server.uid('usr')
            tenant = server.uid('tenant')
            db.execute('INSERT INTO users VALUES (?,?,?,?,?)', (uid_val, 'quant', server.password_hash('QuantPass1234!'), tenant, server.now()))
            acc_id = server.uid('paper')
            db.execute('INSERT INTO paper_accounts VALUES (?,?,?,?,?,?,?)', (acc_id, tenant, 'US TopK', 'USD', 100000, 100000, server.now()))
            db.execute('INSERT INTO market_stocks VALUES (?,?,?,?,?,?,?,?)', ('US', 'AAPL', 'Apple', 'NASDAQ', 'USD', None, 'test', now_dt.isoformat()))
            bars = make_bars(75)
            db.execute('INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?)', ('ds-aapl', tenant, 'US:AAPL', 'US', 'USD', 'test', now_dt.isoformat(), json.dumps(bars)))
            db.execute('INSERT INTO dataset_sources VALUES (?,?,?,?,?,?,?,?)', ('ds-aapl', 'US', 'AAPL', 'https://example.org', now_dt.isoformat(), 'hash', None, now_dt.isoformat()))
            q = {'price': 100.0, 'previousClose': 99.0, 'currency': 'USD', 'asOf': now_dt.isoformat(), 'fetchedAt': now_dt.isoformat(), 'source': 'test'}
            db.execute('INSERT INTO market_quotes VALUES (?,?,?,?,?)', ('US', 'AAPL', json.dumps(q), now_dt.isoformat(), None))
            cfg = {'buyScore': 65, 'maxPositionPct': 20, 'reservePct': 20, 'maxPositions': 5, 'stopLossPct': 8, 'takeProfitPct': 20, 'trailingPct': 10, 'maxDrawdownPct': 15, 'dailyLossPct': 5, 'maxDailyTrades': 8, 'intervalSeconds': 60, 'feeBps': 3, 'slippageBps': 5, 'aiMode': 'topk_rotation', 'aiBuyScore': 55, 'aiSellScore': 45}
            db.execute('INSERT INTO paper_autopilot(account_id,tenant_id,enabled,config,status,updated_at) VALUES (?,?,?,?,?,?)', (acc_id, tenant, 1, json.dumps(cfg), 'waiting', now_dt.isoformat()))

        rank_top = {'market': 'US', 'rankings': [{'symbol': 'AAPL', 'rank': 1, 'targetWeight': 0.25, 'ensembleScore': 92.0}]}
        with patch.object(srv.ai, 'portfolio_rankings', return_value=rank_top), \
             patch('trading_rules.session', return_value={'canFill': True, 'phase': 'continuous', 'tradeDate': day}):
            srv.autopilot.cycle(acc_id, force=True)

        with srv.store.db() as db:
            orders = db.execute('SELECT side, quantity FROM paper_orders WHERE account_id=?', (acc_id,)).fetchall()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]['side'], 'buy')

        # Rank drops outside buffer (5 + 4 = 9) -> should trigger rotation sell
        rank_drop = {'market': 'US', 'rankings': [{'symbol': 'AAPL', 'rank': 15, 'targetWeight': 0.0, 'ensembleScore': 18.0}]}
        with srv.store.db() as db:
            now2 = datetime.now(timezone.utc).isoformat()
            q2 = {'price': 101.0, 'previousClose': 99.0, 'currency': 'USD', 'asOf': now2, 'fetchedAt': now2, 'source': 'test'}
            db.execute('UPDATE market_quotes SET quote=? WHERE market=? AND symbol=?', (json.dumps(q2), 'US', 'AAPL'))
        with patch.object(srv.ai, 'portfolio_rankings', return_value=rank_drop), \
             patch('trading_rules.session', return_value={'canFill': True, 'phase': 'continuous', 'tradeDate': day}):
            srv.autopilot.cycle(acc_id, force=True)

        with srv.store.db() as db:
            orders = db.execute('SELECT side FROM paper_orders WHERE account_id=? ORDER BY rowid', (acc_id,)).fetchall()
        self.assertEqual([o['side'] for o in orders], ['buy', 'sell'])

    def test_ai_client_cache_tolerates_micro_ticks_and_recomputes_on_jump(self):
        from ai_client import AIClient
        client = AIClient(port=8770, auto_start=False)
        bars = make_bars(40, start_price=100.0)
        calls = []

        def fake_req(method, path, body=None, timeout=15.0):
            calls.append(body['bars'][-1]['close'])
            return 200, {'score': 65.0, 'direction': 'up', 'fusedReturn': 0.015}

        with patch.object(client, 'ensure_running', return_value=True), \
             patch.object(client, '_request', side_effect=fake_req):
            client.predict('US', 'AAPL', bars, cache_ttl=120, move_tolerance=0.004)
            # 0.1% tick -> should hit cache (no extra RPC)
            bars_tiny = bars[:-1] + [{**bars[-1], 'close': round(bars[-1]['close'] * 1.001, 4)}]
            client.predict('US', 'AAPL', bars_tiny, cache_ttl=120, move_tolerance=0.004)
            self.assertEqual(len(calls), 1)
            # 1.0% jump -> exceeds 0.4% tolerance -> must recompute
            bars_jump = bars[:-1] + [{**bars[-1], 'close': round(bars[-1]['close'] * 1.01, 4)}]
            client.predict('US', 'AAPL', bars_jump, cache_ttl=120, move_tolerance=0.004)
            self.assertEqual(len(calls), 2)

    def test_correlation_and_sector_cluster_cap(self):
        from auto_trader import _exceeds_cluster_cap
        os.environ['QUANTLAB_AI_DISABLE'] = '1'
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        srv = server.make_server(Path(tmp.name) / 'test.db', port=0, worker=False, strict_data=True)
        self.addCleanup(srv.server_close)

        now_iso = datetime.now(timezone.utc).isoformat()
        bars_a = make_bars(45, start_price=100.0)
        bars_b = [{**b, 'close': round(b['close'] * 1.5, 4)} for b in bars_a]  # r = 1.0 with A
        bars_c = [{**b, 'close': round(b['close'] * 0.8, 4)} for b in bars_a]  # r = 1.0 with A & B
        # Uncorrelated zig-zag series
        bars_indep = [
            {**b, 'close': round(100.0 + (2.0 if i % 3 == 0 else -1.0) * (1 if i % 2 == 0 else -1), 4)}
            for i, b in enumerate(bars_a)
        ]

        with srv.store.db() as db:
            uid_val = server.uid('usr')
            tenant = server.uid('tenant')
            db.execute('INSERT INTO users VALUES (?,?,?,?,?)', (uid_val, 'divuser', server.password_hash('DivPass12345!'), tenant, now_iso))
            acc_id = server.uid('paper')
            db.execute('INSERT INTO paper_accounts VALUES (?,?,?,?,?,?,?)', (acc_id, tenant, 'US Div', 'USD', 100000, 60000, now_iso))
            for sym, b_list in [('NVDA', bars_a), ('AMD', bars_b), ('AVGO', bars_c), ('KO', bars_indep)]:
                db.execute('INSERT INTO market_stocks VALUES (?,?,?,?,?,?,?,?)', ('US', sym, sym, 'NASDAQ', 'USD', None, 'test', now_iso))
                db.execute('INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?)', ('ds-' + sym, tenant, 'US:' + sym, 'US', 'USD', 'test', now_iso, json.dumps(b_list)))
            db.execute('INSERT INTO paper_positions VALUES (?,?,?,?)', (acc_id, 'US:NVDA', 10, 1000))
            db.execute('INSERT INTO paper_positions VALUES (?,?,?,?)', (acc_id, 'US:AMD', 10, 1500))

            # 3rd perfectly correlated stock (AVGO) must be blocked by cluster cap
            self.assertTrue(_exceeds_cluster_cap(db, tenant, acc_id, {'market': 'US', 'symbol': 'AVGO', 'sector': None}))
            # Uncorrelated stock (KO) must be allowed
            self.assertFalse(_exceeds_cluster_cap(db, tenant, acc_id, {'market': 'US', 'symbol': 'KO', 'sector': None}))


if __name__ == '__main__':
    unittest.main()
