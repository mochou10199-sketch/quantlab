import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'app'))
sys.path.insert(0, str(ROOT / 'tests'))

import test_potential as helpers

VENV_PY = ROOT / '.venv-ai' / 'bin' / 'python'


class CrownJewel100Tests(unittest.TestCase):
    setUp = helpers.PotentialAPITests.setUp
    tearDown = helpers.PotentialAPITests.tearDown
    request = helpers.PotentialAPITests.request
    user = helpers.PotentialAPITests.user

    def test_kronos_fan_cone_gru_and_tri_fusion_treeshap(self):
        self.assertTrue(VENV_PY.exists(), '.venv-ai/bin/python must exist')
        script = r"""
import json, tempfile
from pathlib import Path
import numpy as np
import pandas as pd

from features import FEATURE_NAMES, alpha158
from kronos_engine import compute_probabilistic_cone
from gru_engine import GRUAlphaEngine, SEQ_FEATURES
from lgbm_engine import LGBMAlphaEngine, _explain_factor_name, lgb
from fusion import _three_family_fusion

assert len(FEATURE_NAMES) == 158, f"Expected 158 Alpha158 features, got {len(FEATURE_NAMES)}"

# 1. Kronos Probabilistic Fan Cone & Asymmetric Skewness
dates = ["2026-04-01", "2026-04-02", "2026-04-03", "2026-04-04", "2026-04-07"]
bull_skew_samples = np.array([
    [100.5, 101.0, 101.5, 102.0, 102.5],
    [99.8,  100.0, 100.2, 100.5, 100.8],
    [101.0, 102.0, 103.5, 105.0, 107.5],
    [101.5, 103.0, 106.0, 109.0, 114.0],
    [99.5,  99.7,  100.0, 100.2, 100.4],
], dtype=float)
cone_up = compute_probabilistic_cone(bull_skew_samples, dates, last_close=100.0, hist_daily_vol=0.015)
assert cone_up["p10Return"] < cone_up["p50Return"] < cone_up["p90Return"]
assert cone_up["upsideDownsideSkew"] >= 1.85, cone_up
assert len(cone_up["fan"]) == 5

bear_tail_samples = np.array([
    [99.0, 97.0, 94.0, 90.0, 86.0],
    [100.2, 100.4, 100.5, 100.6, 100.8],
    [99.8, 99.5, 99.2, 99.0, 98.8],
    [100.1, 100.2, 100.3, 100.4, 100.5],
    [98.5, 96.0, 93.0, 89.0, 84.0],
], dtype=float)
cone_tail = compute_probabilistic_cone(bear_tail_samples, dates, last_close=100.0, hist_daily_vol=0.015)
assert cone_tail["upsideDownsideSkew"] < 0.75, cone_tail

# 2. Three-Family Fusion Resonance & Tail-Trap Dampening
f_boost, _, agr_3, votes_3, skew_m_up = _three_family_fusion(
    0.6, {"dailyRankIc": 0.055}, 0.024, 0.021, 0.028, cone=cone_up
)
assert agr_3 == "unanimous_3of3"
assert votes_3["up"] == 3
assert skew_m_up > 1.0
assert f_boost > 0.025

f_damp, _, agr_div, votes_div, skew_m_dn = _three_family_fusion(
    0.6, {"dailyRankIc": 0.045}, 0.018, -0.012, 0.005, cone=cone_tail
)
assert agr_div == "divergent"
assert skew_m_dn < 1.0
assert f_damp < 0.012

# 3. GRUAlphaEngine Causal Sequence Fit/Save/Reload + LightGBM TreeSHAP Attribution
rng = np.random.default_rng(42)
n_bars = 145
close = 50.0 * np.cumprod(1.0 + rng.normal(0.0015, 0.016, n_bars))
bars = [
    {
        "date": f"2025-{(i//28)+1:02d}-{(i%28)+1:02d}",
        "open": float(c * 0.997),
        "high": float(c * 1.012),
        "low": float(c * 0.988),
        "close": float(c),
        "volume": float(1_000_000 * (1.0 + 0.2 * np.sin(i))),
    }
    for i, c in enumerate(close)
]
df_bars = pd.DataFrame(bars)
feats = alpha158(df_bars)
assert list(feats.columns) == FEATURE_NAMES

with tempfile.TemporaryDirectory() as tmp:
    tdir = Path(tmp)
    # Test GRU checkpoint training & single-stock inference
    (tdir / "panels").mkdir()
    (tdir / "panels" / "CN_5y.json").write_text(json.dumps({"stocks": {"SYM1": bars, "SYM2": bars, "SYM3": bars}}))
    gru = GRUAlphaEngine(model_dir=tdir)
    assert gru.ensure_ready("CN")
    gru_reloaded = GRUAlphaEngine(model_dir=tdir)
    pred_g = gru_reloaded.predict_latest_from_features("CN", feats)
    assert pred_g is not None and "expectedReturn" in pred_g and 0 <= pred_g["score"] <= 100

    # Test LightGBM TreeSHAP single-stock attribution
    X = feats.iloc[30:-5].replace([np.inf, -np.inf], np.nan).to_numpy(dtype=np.float32)
    y = (df_bars["close"].shift(-5) / df_bars["close"] - 1.0).iloc[30:-5].to_numpy(dtype=np.float32)
    dtrain = lgb.Dataset(X, label=y, feature_name=FEATURE_NAMES)
    booster = lgb.train({"objective": "regression", "verbosity": -1, "num_leaves": 7, "min_data_in_leaf": 5}, dtrain, num_boost_round=12)
    booster.save_model(str(tdir / "lgbm_alpha158_CN.txt"))
    (tdir / "lgbm_alpha158_CN.meta.json").write_text(json.dumps({
        "market": "CN", "horizon": 5, "predStd": 0.018,
        "oosMetrics": {"dailyRankIc": 0.052},
        "topFeatures": [{"name": "roc_5", "gainShare": 0.15}],
    }))
    lgbm_eng = LGBMAlphaEngine(model_dir=tdir)
    pred_l = lgbm_eng.predict_latest("CN", bars)
    assert len(pred_l["shapDrivers"]) >= 3
    assert "涨跌幅" in _explain_factor_name("roc_5")
    assert all("shap" in d and "label" in d for d in pred_l["shapDrivers"])

print("AI_CROWN_JEWEL_OK")
"""
        proc = subprocess.run(
            [str(VENV_PY), '-c', script],
            cwd=str(ROOT / 'ai_model'),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f'AI Crown Jewel test failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}')
        self.assertIn('AI_CROWN_JEWEL_OK', proc.stdout)

    def test_exchange_side_native_stop_market_hard_sl(self):
        fake_map = {
            'BTCUSDT': {'symbol': 'BTCUSDT', 'name': 'BTC 永续', 'price': 60000.0, 'markPrice': 60000.0, 'changePct': 1.2, 'fundingRate': 0.0001},
        }
        c_cred, cred = self.request('/api/futures/credentials', 'POST', {
            'name': 'Binance Testnet Key',
            'mode': 'testnet',
            'apiKey': 'AbCdEf1234567890XyZ9876',
            'secretKey': 'SeCrEtKeY1234567890AbCdEfGhIjKl',
        }, self.a)
        self.assertEqual(c_cred, 201)

        signed_calls = []

        def fake_signed(method, path, params, api_key, secret_key, testnet=True):
            signed_calls.append((method, path, dict(params), testnet))
            if method == 'GET' and path == '/fapi/v2/balance':
                return [{'asset': 'USDT', 'balance': '10000.0'}]
            if method == 'POST' and path == '/fapi/v1/order':
                if params.get('type') == 'STOP_MARKET':
                    return {'orderId': 'sl_ord_999', 'status': 'NEW'}
                return {'orderId': 'mkt_ord_101', 'avgPrice': '60000.0'}
            return {'status': 'CANCELED'}

        with patch.object(self.server.futures.client, 'public_market_map', return_value=fake_map), \
             patch.object(self.server.futures.client, 'signed_request', side_effect=fake_signed):
            c_acc, acc = self.request('/api/futures/accounts', 'POST', {
                'name': 'Testnet HardSL Desk',
                'mode': 'testnet',
                'credentialId': cred['id'],
                'leverage': 5,
                'initialBalance': 10000,
            }, self.a)
            self.assertEqual(c_acc, 201)
            fid = acc['id']

            c_open, o_res = self.request(f'/api/futures/accounts/{fid}/order', 'POST', {
                'symbol': 'BTCUSDT',
                'action': 'OPEN_LONG',
                'marginUsdt': 1000,
                'leverage': 5,
            }, self.a)
            self.assertEqual(c_open, 201)
            # 6% ROE stop at 5x leverage => 1.2% price move below 60000 => 59280.0
            self.assertAlmostEqual(o_res['hardStopPrice'], 59280.0, places=1)
            self.assertEqual(o_res['exchangeSlOrderId'], 'sl_ord_999')

            sl_calls = [c for c in signed_calls if c[0] == 'POST' and c[1] == '/fapi/v1/order' and c[2].get('type') == 'STOP_MARKET']
            self.assertEqual(len(sl_calls), 1)
            self.assertEqual(sl_calls[0][2]['side'], 'SELL')
            self.assertEqual(sl_calls[0][2]['closePosition'], 'true')
            self.assertEqual(sl_calls[0][2]['workingType'], 'MARK_PRICE')
            self.assertTrue(str(sl_calls[0][2]['newClientOrderId']).startswith('agent-'))

            snap = self.request(f'/api/futures/accounts/{fid}', user=self.a)[1]
            self.assertEqual(len(snap['positions']), 1)
            self.assertTrue(snap['positions'][0]['exchangeSlProtected'])
            self.assertAlmostEqual(snap['positions'][0]['hardStopPrice'], 59280.0, places=1)

            # Closing position must automatically cancel the exchange-side STOP_MARKET order!
            c_close, _ = self.request(f'/api/futures/accounts/{fid}/order', 'POST', {
                'symbol': 'BTCUSDT',
                'action': 'CLOSE',
            }, self.a)
            self.assertEqual(c_close, 201)
            del_calls = [c for c in signed_calls if c[0] == 'DELETE' and c[1] == '/fapi/v1/order' and c[2].get('orderId') == 'sl_ord_999']
            self.assertEqual(len(del_calls), 1)

    def test_multi_pod_bandit_arena_and_tenant_isolation(self):
        code_sp, sp_res = self.request('/api/arena/spawn-pods', 'POST', {'currency': 'CNY', 'initialCash': 100000}, self.a)
        self.assertEqual(code_sp, 201)
        self.assertEqual(len(sp_res['created']), 3)
        pod_ids = {p['aiMode']: p['accountId'] for p in sp_res['created']}
        self.assertEqual(set(pod_ids.keys()), {'turbo_offense', 'ai_fusion', 'topk_rotation'})

        # Simulate strong outperformance in turbo_offense (+25%) and drawdown in topk_rotation (-14%)
        with self.server.store.db() as db:
            db.execute('UPDATE paper_accounts SET cash=125000 WHERE id=?', (pod_ids['turbo_offense'],))
            db.execute('UPDATE paper_accounts SET cash=86000 WHERE id=?', (pod_ids['topk_rotation'],))

        c_lb, lb = self.request('/api/arena/leaderboard', user=self.a)
        self.assertEqual(c_lb, 200)
        self.assertEqual(lb['podCount'], 3)
        top_pod = lb['pods'][0]
        bot_pod = lb['pods'][-1]
        self.assertEqual(top_pod['accountId'], pod_ids['turbo_offense'])
        self.assertEqual(top_pod['tier'], 'CHAMPION')
        self.assertGreater(top_pod['recommendedScale'], 1.15)
        self.assertEqual(bot_pod['accountId'], pod_ids['topk_rotation'])
        self.assertEqual(bot_pod['tier'], 'THROTTLED')
        self.assertLess(bot_pod['recommendedScale'], 0.88)

        # Apply Bandit Rebalance: Champion Pod expands maxPositionPct, Throttled Pod contracts!
        c_rb, rb = self.request('/api/arena/rebalance', 'POST', {}, self.a)
        self.assertEqual(c_rb, 200)
        adj_map = {x['accountId']: x for x in rb['adjustments']}
        self.assertGreater(adj_map[pod_ids['turbo_offense']]['newMaxPositionPct'], 35.0)
        self.assertLess(adj_map[pod_ids['topk_rotation']]['newMaxPositionPct'], 20.0)

        # Strict Multi-Tenant Isolation: Tenant B sees 0 Arena Pods
        _, lb_b = self.request('/api/arena/leaderboard', user=self.b)
        self.assertEqual(lb_b['podCount'], 0)

    def test_sqlcipher_encrypted_hot_backup_and_hmac_verification(self):
        c_bk, bk = self.request('/api/security/backups', 'POST', {}, self.a)
        self.assertEqual(c_bk, 201)
        self.assertTrue(bk['encrypted'])
        self.assertEqual(bk['algorithm'], 'AES-256-CBC')
        self.assertEqual(bk['integrity'], 'HMAC-SHA512 per page')
        self.assertEqual(bk['check'], 'passed')
        self.assertNotIn('/', bk['filename'])
        self.assertEqual(len(bk['sha256']), 64)

        bfile = self.server.store.security.path.parent / 'backups' / bk['filename']
        self.assertTrue(bfile.exists())
        raw_head = bfile.read_bytes()[:16]
        self.assertNotEqual(raw_head, b'SQLite format 3\x00', 'Backup must be SQLCipher encrypted, never plaintext SQLite!')

        # Verify encrypted backup opens cleanly with SQLCipher key and passes integrity check
        conn = self.server.store.security.connect(bfile)
        try:
            cnt = conn.execute('SELECT count(*) FROM users').fetchone()[0]
            self.assertGreaterEqual(cnt, 2)
        finally:
            conn.close()

        c_list, listed = self.request('/api/security/backups', user=self.a)
        self.assertEqual(c_list, 200)
        self.assertGreaterEqual(len(listed['backups']), 1)
        self.assertEqual(listed['backups'][0]['filename'], bk['filename'])


if __name__ == '__main__':
    unittest.main()
