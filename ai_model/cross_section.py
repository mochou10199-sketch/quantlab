"""Cross-sectional data cache, rank normalization, and style neutralization.

Inspired by institutional multi-factor pipelines (e.g. Microsoft Qlib / High-Flyer):
- Caches real public 5y daily OHLCV panels per market locally under runtime/ai_models/panels/
  so repeated Walk-Forward trainings and portfolio backtests are fast and reproducible.
- Applies strictly date-local (cross-sectional) rank normalization to [-1, 1] and
  OLS residualization against volatility and liquidity proxy (log dollar volume)
  without any lookahead across dates.
"""
import json
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from features import FEATURE_NAMES, alpha158, bars_frame
from lgbm_engine import MARKET_BENCHMARK, MARKET_UNIVERSE, _fetch_yahoo_bars

ROOT = Path(__file__).resolve().parent.parent
PANEL_DIR = ROOT / 'runtime' / 'ai_models' / 'panels'
UNIVERSE_FILE = ROOT / 'runtime' / 'ai_models' / 'universe_full.json'

TENCENT_INDEX_CODE = {
    'CN': 'sh000300',
    'HK': 'hkHSI',
    'US': 'us.INX',
}

# 24 core OHLCV/alpha features fed into the sequence GRU model (compact, fast, high signal)
GRU_FEATURES = [
    'KMID', 'KLEN', 'KMID2', 'KUP', 'KLOW', 'KSFT',
    'ROC5', 'ROC10', 'ROC20', 'MA5', 'MA10', 'MA20', 'MA60',
    'STD5', 'STD20', 'BETA5', 'BETA20', 'RSQR20', 'RSV20',
    'CORR5', 'CORR20', 'CNTD5', 'CNTD20', 'VMA5',
]


def _load_tc_code_map(market):
    if not UNIVERSE_FILE.exists():
        return {}
    try:
        rows = (json.loads(UNIVERSE_FILE.read_text(encoding='utf-8')).get('markets') or {}).get(market.upper()) or []
        return {r['symbol']: r['tencentCode'] for r in rows if r.get('symbol') and r.get('tencentCode')}
    except Exception:
        return {}


def _yahoo_ticker_to_tencent_code(market, ticker, tc_map):
    m = market.upper()
    if m == 'CN':
        if ticker.endswith('.SS'):
            return 'sh' + ticker[:-3]
        if ticker.endswith('.SZ'):
            return 'sz' + ticker[:-3]
        if ticker.endswith('.BJ'):
            return 'bj' + ticker[:-3]
        return ticker
    if m == 'HK':
        code = ticker.replace('.HK', '')
        return 'hk' + (code.zfill(5) if code.isdigit() else code)
    sym_dot = ticker.replace('-', '.')
    tc = tc_map.get(sym_dot) or tc_map.get(ticker)
    if tc:
        return 'us' + tc
    return None


def _fetch_tencent_5y_bars(tc_code, bars_count=1250, timeout=10):
    if not tc_code:
        return []
    url = (
        'https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param='
        + urllib.parse.quote(f'{tc_code},day,,,{bars_count},qfq', safe=',.')
    )
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 QuantLab-AI/2.0', 'Referer': 'https://gu.qq.com/'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        js = json.loads(resp.read().decode('utf-8', errors='ignore'))
    sub = (js.get('data') or {}).get(tc_code)
    if not isinstance(sub, dict):
        return []
    rows = sub.get('qfqday') or sub.get('day') or []
    mult = 100.0 if tc_code.startswith(('sh6', 'sz0', 'sz3')) else 1.0
    bars = []
    for r in rows:
        if len(r) < 6:
            continue
        try:
            day = str(r[0])[:10]
            o, c, h, l, v = float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]) * mult
            if min(o, h, l, c) <= 0 or v < 0 or h < max(o, c) or l > min(o, c):
                continue
            bars.append({'date': day, 'open': o, 'high': h, 'low': l, 'close': c, 'volume': v})
        except (ValueError, TypeError):
            continue
    return bars


def load_market_bars(market, refresh=False, max_age_hours=24):
    """Load or incrementally fetch real 5y daily bars for the market universe + index benchmark."""
    market = market.upper()
    if market not in MARKET_UNIVERSE:
        raise ValueError('市场必须为 CN、HK 或 US')
    PANEL_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = PANEL_DIR / f'{market}_5y.json'
    existing = {}
    existing_bench = None
    bench_ticker, bench_name = MARKET_BENCHMARK[market]

    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding='utf-8'))
            age_hours = (time.time() - cache_path.stat().st_mtime) / 3600.0
            existing = cached.get('stocks') or {}
            existing_bench = cached.get('benchmark')
            if not refresh and age_hours < max_age_hours and len(existing) >= int(len(MARKET_UNIVERSE[market]) * 0.85) and existing_bench and len(existing_bench.get('bars') or []) >= 120:
                return cached
        except Exception:
            existing = {}

    tc_map = _load_tc_code_map(market)
    stocks = {} if refresh else dict(existing)
    missing = [t for t in MARKET_UNIVERSE[market] if t not in stocks or len(stocks[t]) < 120]

    def _fetch_one(ticker):
        tc_code = _yahoo_ticker_to_tencent_code(market, ticker, tc_map)
        if tc_code:
            try:
                bars = _fetch_tencent_5y_bars(tc_code, bars_count=1250, timeout=10)
                if len(bars) >= 120:
                    return ticker, bars
            except Exception:
                pass
        try:
            bars = _fetch_yahoo_bars(ticker, range_str='5y', timeout=12)
            return ticker, bars if len(bars) >= 120 else None
        except Exception:
            return ticker, None

    if missing:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for ticker, bars in pool.map(_fetch_one, missing):
                if bars:
                    stocks[ticker] = bars

    bench = existing_bench if (existing_bench and len(existing_bench.get('bars') or []) >= 120 and not refresh) else None
    if not bench:
        idx_tc = TENCENT_INDEX_CODE.get(market)
        if idx_tc:
            try:
                b_bars = _fetch_tencent_5y_bars(idx_tc, bars_count=1250, timeout=10)
                if len(b_bars) >= 120:
                    bench = {'ticker': bench_ticker, 'name': bench_name, 'bars': b_bars}
            except Exception:
                pass
        if not bench:
            try:
                b_bars = _fetch_yahoo_bars(bench_ticker, range_str='5y', timeout=15)
                if len(b_bars) >= 120:
                    bench = {'ticker': bench_ticker, 'name': bench_name, 'bars': b_bars}
            except Exception:
                pass

    if len(stocks) < 5:
        if cache_path.exists():
            return json.loads(cache_path.read_text(encoding='utf-8'))
        raise RuntimeError(f'{market} 可用历史股票不足（仅 {len(stocks)} 只），请稍后重试')

    payload = {
        'market': market,
        'fetchedAt': datetime.now(timezone.utc).isoformat(),
        'symbolCount': len(stocks),
        'benchmark': bench,
        'stocks': stocks,
    }
    cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    return payload


def _neutralize_matrix(values, exposures):
    """OLS residualize each column of `values` (N x F) against `exposures` (N x E) on a single date."""
    n = values.shape[0]
    if n < exposures.shape[1] + 3:
        return values
    X = np.column_stack([np.ones(n, dtype=np.float64), exposures])
    # Replace NaNs in exposures with column median (0 after rank norm)
    X = np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)
    Y = np.nan_to_num(values, nan=0.0, posinf=0.0, neginf=0.0)
    with np.errstate(divide='ignore', over='ignore', invalid='ignore'):
        xtx = X.T @ X + 1e-6 * np.eye(X.shape[1])
        beta = np.linalg.solve(xtx, X.T @ Y)
        resid = Y - X @ beta
    resid = np.nan_to_num(resid, nan=0.0, posinf=0.0, neginf=0.0)
    resid[np.isnan(values)] = np.nan
    return resid


def build_cross_sectional_panel(market, horizon=5, neutralize=True, refresh=False):
    """Build a strictly causal multi-stock panel with Alpha158 + cross-sectional rank/neutralization.

    Returns dict with:
      panel: DataFrame indexed by (date, symbol) with FEATURE_NAMES + raw_close, raw_open,
             vol20, fwd_ret, excess_fwd_ret, label
      dates: sorted unique pd.Timestamp array
      symbols: list of tickers
      fetchedAt: ISO timestamp of underlying real data
    """
    raw = load_market_bars(market, refresh=refresh)
    frames = []
    for sym, bars in raw['stocks'].items():
        df = bars_frame(bars)
        if len(df) < 120:
            continue
        feats = alpha158(df)
        feats['__open__'] = df['open']
        feats['__close__'] = df['close']
        feats['__volume__'] = df['volume']
        feats['__vol20__'] = df['close'].pct_change().rolling(20).std(ddof=0)
        feats['__liq20__'] = np.log((df['close'] * df['volume']).rolling(20).mean().clip(lower=1.0) + 1.0)
        # Forward `horizon`-day and short 2-day returns (used ONLY as strictly embargoed training labels)
        short_h = max(1, min(2, horizon))
        feats['__fwd_ret__'] = (df['close'].shift(-horizon) / df['close'] - 1.0).clip(-0.35, 0.35)
        feats['__fwd_short__'] = (df['close'].shift(-short_h) / df['close'] - 1.0).clip(-0.25, 0.25)
        # Next-day open-to-open return for realistic execution accounting
        feats['__next_open__'] = df['open'].shift(-1)
        feats['__symbol__'] = sym
        feats['__date__'] = df.index
        frames.append(feats.iloc[60:])

    if not frames:
        raise RuntimeError(f'{market} 无法构建横截面面板')

    panel = pd.concat(frames, ignore_index=True)
    panel = panel.sort_values(['__date__', '__symbol__']).reset_index(drop=True)

    # Cross-sectional excess forward return (strip market beta on each date) + multi-horizon blend
    date_mean_fwd = panel.groupby('__date__')['__fwd_ret__'].transform('mean')
    date_mean_short = panel.groupby('__date__')['__fwd_short__'].transform('mean')
    panel['__excess_fwd__'] = panel['__fwd_ret__'] - date_mean_fwd
    panel['__excess_blend__'] = 0.70 * panel['__excess_fwd__'] + 0.30 * (panel['__fwd_short__'] - date_mean_short)

    # Cross-sectional rank normalization to [-1, 1] per date (strictly same-date, zero lookahead)
    feat_cols = list(FEATURE_NAMES)
    ranked = panel.groupby('__date__')[feat_cols].rank(pct=True) * 2.0 - 1.0

    if neutralize:
        # Neutralize against same-day volatility rank & liquidity rank
        exp_df = panel.groupby('__date__')[['__vol20__', '__liq20__']].rank(pct=True) * 2.0 - 1.0
        arr = ranked.values.astype(np.float64)
        exp_arr = exp_df.values.astype(np.float64)
        # Group slices by date (panel is already sorted by __date__)
        dates_arr = panel['__date__'].values
        boundaries = np.flatnonzero(dates_arr[1:] != dates_arr[:-1]) + 1
        starts = np.concatenate(([0], boundaries))
        ends = np.concatenate((boundaries, [len(panel)]))
        for s, e in zip(starts, ends):
            if e - s >= 6:
                arr[s:e] = _neutralize_matrix(arr[s:e], exp_arr[s:e])
        panel[feat_cols] = arr.astype(np.float32)
    else:
        panel[feat_cols] = ranked.values.astype(np.float32)

    return {
        'market': market.upper(),
        'panel': panel,
        'dates': np.sort(panel['__date__'].unique()),
        'symbols': sorted(raw['stocks'].keys()),
        'benchmark': raw.get('benchmark'),
        'fetchedAt': raw.get('fetchedAt'),
    }
