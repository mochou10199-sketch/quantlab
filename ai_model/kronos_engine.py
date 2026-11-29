"""Kronos-small foundation model wrapper for OHLCV candlestick forecasting.

Upstream: https://github.com/shiyu-coder/Kronos (MIT License)
Weights: NeoQuasar/Kronos-small (24.7M params) + NeoQuasar/Kronos-Tokenizer-base
"""
import math
import os
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
KRONOS_SRC = ROOT / '.vendor' / 'kronos-src'
HF_CACHE = ROOT / 'runtime' / 'ai_models' / 'hf'


def _future_business_dates(last_date, pred_len):
    start = pd.Timestamp(last_date) + pd.Timedelta(days=1)
    return pd.Series(pd.bdate_range(start=start, periods=pred_len))


def compute_probabilistic_cone(sampled_close_matrix, dates, last_close, hist_daily_vol=0.018):
    """Compute P10 / P50 / P90 probabilistic fan cone and Upside/Downside Skewness from sampled trajectories.

    `sampled_close_matrix`: shape [K, H] (K trajectories over H future steps).
    Incorporates a minimum causal volatility floor (`0.35 * hist_daily_vol * sqrt(t)`) so small K
    never collapses P10/P90 to zero width.
    """
    arr = np.asarray(sampled_close_matrix, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[None, :]
    k_cnt, h_len = arr.shape
    fan = []
    for t in range(h_len):
        col = arr[:, t]
        p10 = float(np.percentile(col, 10))
        p50 = float(np.percentile(col, 50))
        p90 = float(np.percentile(col, 90))
        min_half_spread = last_close * max(0.003, 0.45 * float(hist_daily_vol) * math.sqrt(t + 1))
        if (p90 - p10) < 2.0 * min_half_spread:
            mid = p50
            p10 = min(p10, mid - min_half_spread)
            p90 = max(p90, mid + min_half_spread)
        fan.append({
            'date': str(dates[t]),
            'p10': round(max(0.0001, p10), 4),
            'p50': round(max(0.0001, p50), 4),
            'p90': round(max(0.0001, p90), 4),
        })
    end_p10 = fan[-1]['p10']
    end_p50 = fan[-1]['p50']
    end_p90 = fan[-1]['p90']
    r10 = (end_p10 / last_close - 1.0) if last_close > 0 else 0.0
    r50 = (end_p50 / last_close - 1.0) if last_close > 0 else 0.0
    r90 = (end_p90 / last_close - 1.0) if last_close > 0 else 0.0
    upside = max(0.001, r90)
    downside = max(0.002, abs(min(-0.002, r10)))
    skew_ratio = upside / downside
    return {
        'sampleCount': int(k_cnt),
        'samplePaths': int(k_cnt),
        'p10Return': round(r10, 5),
        'p50Return': round(r50, 5),
        'p90Return': round(r90, 5),
        'dispersionPct': round((r90 - r10) * 100.0, 2),
        'upsideDownsideSkew': round(min(9.9, skew_ratio), 2),
        'fan': fan,
    }


class KronosEngine:
    def __init__(self, model_id='NeoQuasar/Kronos-small', tokenizer_id='NeoQuasar/Kronos-Tokenizer-base', device=None):
        self.model_id = model_id
        self.tokenizer_id = tokenizer_id
        self.requested_device = device
        self.device = None
        self.predictor = None
        self.loaded_at = None
        self.load_error = None
        self.param_count = 0
        self._lock = threading.Lock()

    def ensure_loaded(self):
        if self.predictor is not None:
            return self.predictor
        with self._lock:
            if self.predictor is not None:
                return self.predictor
            os.environ.setdefault('HF_HOME', str(HF_CACHE))
            HF_CACHE.mkdir(parents=True, exist_ok=True)
            if str(KRONOS_SRC) not in sys.path:
                sys.path.insert(0, str(KRONOS_SRC))
            import torch
            from model import Kronos, KronosPredictor, KronosTokenizer

            # Pick a single consistent device up front so RoPE cos/sin cache stays on one device.
            if self.requested_device:
                dev = self.requested_device
            elif hasattr(torch.backends, 'mps') and torch.backends.mps.is_available():
                dev = 'mps'
            elif torch.cuda.is_available():
                dev = 'cuda:0'
            else:
                dev = 'cpu'
            def _load_pair():
                cached = (HF_CACHE / 'hub').exists()
                if cached:
                    try:
                        return (
                            KronosTokenizer.from_pretrained(self.tokenizer_id, local_files_only=True),
                            Kronos.from_pretrained(self.model_id, local_files_only=True),
                        )
                    except Exception:
                        pass
                return (
                    KronosTokenizer.from_pretrained(self.tokenizer_id),
                    Kronos.from_pretrained(self.model_id),
                )

            try:
                tok, mdl = _load_pair()
                self.param_count = int(sum(p.numel() for p in mdl.parameters()))
                self.predictor = KronosPredictor(mdl, tok, device=dev, max_context=512)
                self.device = dev
                self.loaded_at = time.time()
                self.load_error = None
            except Exception as exc:
                if dev != 'cpu':
                    tok, mdl = _load_pair()
                    self.param_count = int(sum(p.numel() for p in mdl.parameters()))
                    self.predictor = KronosPredictor(mdl, tok, device='cpu', max_context=512)
                    self.device = 'cpu'
                    self.loaded_at = time.time()
                    self.load_error = None
                else:
                    self.load_error = str(exc)
                    raise
            return self.predictor

    def status(self):
        return {
            'modelId': self.model_id,
            'tokenizerId': self.tokenizer_id,
            'loaded': self.predictor is not None,
            'device': self.device or 'unloaded',
            'paramCount': self.param_count,
            'sourceRepo': 'https://github.com/shiyu-coder/Kronos',
            'weightsCached': (HF_CACHE / 'hub').exists(),
            'error': self.load_error,
        }

    def predict_bars(self, bars, pred_len=5, sample_count=5, temperature=0.85, lookback=256):
        """Predict future OHLCV path + P10/P50/P90 probabilistic cone from historical daily bars (no lookahead)."""
        if not bars or len(bars) < 20:
            raise ValueError('Kronos 推理至少需要 20 根历史日线')
        predictor = self.ensure_loaded()
        recent = bars[-min(len(bars), lookback):]
        df = pd.DataFrame(recent)
        ts = pd.to_datetime(df['date']).reset_index(drop=True)
        x_df = df[['open', 'high', 'low', 'close', 'volume']].astype(float).reset_index(drop=True)
        y_ts = _future_business_dates(ts.iloc[-1], pred_len)
        last_close = float(x_df['close'].iloc[-1])
        closes_hist = x_df['close'].values
        rets_hist = np.diff(closes_hist[-21:]) / np.maximum(1e-9, closes_hist[-21:-1]) if len(closes_hist) >= 6 else np.array([0.018])
        hist_vol = float(np.std(rets_hist)) if len(rets_hist) >= 2 else 0.018

        k_paths = max(3, min(8, int(sample_count or 5)))
        with self._lock:
            import torch
            torch.manual_seed(42)
            if hasattr(predictor, 'predict_batch'):
                pred_dfs = predictor.predict_batch(
                    [x_df] * k_paths,
                    [ts] * k_paths,
                    [y_ts] * k_paths,
                    pred_len=pred_len,
                    T=temperature,
                    top_p=0.9,
                    sample_count=1,
                    verbose=False,
                )
            else:
                pred_dfs = [
                    predictor.predict(df=x_df, x_timestamp=ts, y_timestamp=y_ts, pred_len=pred_len, T=temperature, top_p=0.9, sample_count=1, verbose=False)
                    for _ in range(k_paths)
                ]

        close_mat = np.vstack([p_df['close'].values.astype(float) for p_df in pred_dfs])
        open_med = np.median(np.vstack([p_df['open'].values.astype(float) for p_df in pred_dfs]), axis=0)
        high_med = np.percentile(np.vstack([p_df['high'].values.astype(float) for p_df in pred_dfs]), 80, axis=0)
        low_med = np.percentile(np.vstack([p_df['low'].values.astype(float) for p_df in pred_dfs]), 20, axis=0)
        close_med = np.median(close_mat, axis=0)

        date_strs = [pd.Timestamp(d).strftime('%Y-%m-%d') for d in pred_dfs[0].index]
        cone = compute_probabilistic_cone(close_mat, date_strs, last_close, hist_daily_vol=hist_vol)

        path = []
        for idx_t, d_str in enumerate(date_strs):
            c = float(close_med[idx_t])
            o = float(open_med[idx_t])
            h = max(float(high_med[idx_t]), o, c, cone['fan'][idx_t]['p90'])
            l = min(float(low_med[idx_t]), o, c, cone['fan'][idx_t]['p10'])
            path.append({
                'date': d_str,
                'open': round(o, 4),
                'high': round(h, 4),
                'low': round(max(0.0001, l), 4),
                'close': round(c, 4),
                'p10': cone['fan'][idx_t]['p10'],
                'p50': cone['fan'][idx_t]['p50'],
                'p90': cone['fan'][idx_t]['p90'],
            })
        end_close = float(close_med[-1])
        expected_return = (end_close / last_close - 1.0) if last_close > 0 else 0.0
        expected_return = max(-0.5, min(0.5, expected_return))
        score = max(0.0, min(100.0, 50.0 + math.tanh(expected_return / 0.05) * 45.0))
        return {
            'model': self.model_id,
            'device': self.device,
            'horizon': pred_len,
            'lastDate': str(recent[-1]['date']),
            'lastClose': last_close,
            'predictedClose': round(end_close, 4),
            'expectedReturn': round(expected_return, 6),
            'score': round(score, 2),
            'cone': cone,
            'path': path,
        }

    def rolling_returns(self, bars, start_idx, pred_len=5, stride=5, lookback=160, max_windows=24):
        """Batch rolling Kronos inference for historical backtests without lookahead.

        Evaluates every `stride` bars on the trailing `max_windows` checkpoints and
        forward-fills each prediction until the next checkpoint (never using future bars).
        """
        n = len(bars)
        if n <= start_idx:
            return {}
        indices = list(range(start_idx, n, max(1, stride)))
        if len(indices) > max_windows:
            indices = indices[-max_windows:]
        predictor = self.ensure_loaded()
        df_full = pd.DataFrame(bars)
        ts_full = pd.to_datetime(df_full['date'])
        ohlcv_full = df_full[['open', 'high', 'low', 'close', 'volume']].astype(float)

        df_list, x_ts_list, y_ts_list, last_closes = [], [], [], []
        for i in indices:
            lo = max(0, i + 1 - lookback)
            sub_df = ohlcv_full.iloc[lo:i + 1].reset_index(drop=True)
            sub_ts = ts_full.iloc[lo:i + 1].reset_index(drop=True)
            if len(sub_df) < 20:
                continue
            df_list.append(sub_df)
            x_ts_list.append(sub_ts)
            y_ts_list.append(_future_business_dates(sub_ts.iloc[-1], pred_len))
            last_closes.append((i, float(sub_df['close'].iloc[-1])))
        if not df_list:
            return {}

        results = {}
        batch_size = 8
        with self._lock:
            import torch
            torch.manual_seed(42)
            for b in range(0, len(df_list), batch_size):
                preds = predictor.predict_batch(
                    df_list[b:b + batch_size],
                    x_ts_list[b:b + batch_size],
                    y_ts_list[b:b + batch_size],
                    pred_len=pred_len,
                    T=0.8,
                    top_p=0.9,
                    sample_count=1,
                    verbose=False,
                )
                for (bar_idx, last_c), pred_df in zip(last_closes[b:b + batch_size], preds):
                    end_c = float(pred_df['close'].iloc[-1])
                    ret = (end_c / last_c - 1.0) if last_c > 0 else 0.0
                    results[bar_idx] = max(-0.5, min(0.5, ret))
        return results
