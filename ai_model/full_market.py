"""Full-market K-line sync and Alpha158 cross-sectional engine covering ALL CN/HK/US stocks.

Scales QuantLab's AI Strategy Engine from ~100 stocks to the complete 3-market directory
(5,580+ CN A-shares, 2,800+ HKEX equities, 5,900+ US NASDAQ/NYSE equities = 14,300+ stocks)
using HTTP/1.1 Keep-Alive connection pooling (~200 stocks/sec) and compact binary numpy caching.
"""
import http.client
import json
import math
import pickle
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from features import FEATURE_NAMES, alpha158

ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = ROOT / 'runtime' / 'ai_models'
PANEL_DIR = MODEL_DIR / 'panels'
UNIVERSE_FILE = MODEL_DIR / 'universe_full.json'


def load_full_universe(market):
    """Return list of {'symbol', 'name', 'exchange', 'currency', 'tencentCode'} for all stocks in market."""
    market = market.upper()
    if not UNIVERSE_FILE.exists():
        return []
    try:
        data = json.loads(UNIVERSE_FILE.read_text(encoding='utf-8'))
        rows = (data.get('markets') or {}).get(market) or []
        if market == 'CN':
            # Exclude ST / delisting-整理 risk-warning shells from automated training & buying
            rows = [r for r in rows if not re.search(r'ST|退', (r.get('name') or '').upper())]
        return rows
    except Exception:
        return []


def _resolve_missing_us_codes(items):
    """Batch-resolve Tencent US exchange suffixes (e.g. AAPL.OQ, CAT.N) for any US stocks missing tencentCode."""
    missing = [x for x in items if not x.get('tencentCode')]
    if not missing:
        return items
    code_map = {}
    for start in range(0, len(missing), 450):
        chunk = missing[start:start + 450]
        q_str = ','.join('us' + x['symbol'] for x in chunk)
        try:
            req = urllib.request.Request(
                'https://qt.gtimg.cn/q=' + q_str,
                headers={'User-Agent': 'Mozilla/5.0 QuantLab-AI/2.0', 'Referer': 'https://gu.qq.com/'},
            )
            raw = urllib.request.urlopen(req, timeout=10).read().decode('gbk', errors='ignore')
            for m in re.finditer(r'v_us([^=]+)="([^"]*)"', raw):
                sym = m.group(1)
                fields = m.group(2).split('~')
                if len(fields) > 3 and fields[2] and fields[3]:
                    try:
                        if float(fields[3]) > 0:
                            code_map[sym] = fields[2].strip()
                    except ValueError:
                        pass
        except Exception:
            pass
    for x in items:
        if not x.get('tencentCode') and x['symbol'] in code_map:
            x['tencentCode'] = code_map[x['symbol']]
    return items


def sync_full_market_klines(market, bars_count=140, max_workers=24, refresh=False, max_age_hours=16, progress_cb=None):
    """Fetch & cache compact daily OHLCV arrays for ALL stocks in `market` (~5,500 CN / ~2,800 HK / ~5,900 US).

    Cache format (`runtime/ai_models/panels/{market}_full_klines.pkl`):
      {
        'market': market,
        'fetchedAt': iso_str,
        'stocks': {
           symbol: {'dates': list[str], 'ohlcv': np.ndarray(shape=(T, 5), dtype=float32)}  # cols: open, high, low, close, volume
        }
      }
    """
    market = market.upper()
    PANEL_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = PANEL_DIR / f'{market}_full_klines.pkl'

    universe = load_full_universe(market)
    if not universe:
        return None

    existing = {}
    if cache_path.exists() and not refresh:
        try:
            cached = pickle.loads(cache_path.read_bytes())
            age_h = (time.time() - cache_path.stat().st_mtime) / 3600.0
            existing = cached.get('stocks') or {}
            if age_h < max_age_hours and len(existing) >= int(len(universe) * 0.72):
                return cached
        except Exception:
            existing = {}

    if market == 'US':
        universe = _resolve_missing_us_codes(universe)

    to_fetch = [x for x in universe if x['symbol'] not in existing or len(existing[x['symbol']]['dates']) < 65]
    if not to_fetch and existing:
        return {'market': market, 'fetchedAt': datetime.now(timezone.utc).isoformat(), 'stocks': existing}

    tls = threading.local()

    def _fetch_tencent_keepalive(tc_code, is_cn_shares=False):
        conn = getattr(tls, 'gt_conn', None)
        for _ in range(2):
            try:
                if conn is None:
                    conn = http.client.HTTPSConnection('proxy.finance.qq.com', timeout=8)
                    tls.gt_conn = conn
                path = f'/ifzqgtimg/appstock/app/newfqkline/get?param={urllib.parse.quote(tc_code, safe=".,")},day,,,{bars_count},qfq'
                conn.request('GET', path, headers={'Connection': 'keep-alive', 'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'})
                resp = conn.getresponse()
                raw = resp.read()
                if resp.status != 200:
                    conn.close()
                    conn = None
                    tls.gt_conn = None
                    continue
                d = (json.loads(raw).get('data') or {}).get(tc_code) or {}
                rows = d.get('qfqday') or d.get('day') or []
                dates = []
                arr = []
                mult = 100.0 if is_cn_shares else 1.0
                for r in rows:
                    if len(r) < 6:
                        continue
                    try:
                        day = str(r[0])[:10]
                        o, c, h, l, v = float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]) * mult
                        if min(o, h, l, c) <= 0 or v < 0 or h < max(o, c) or l > min(o, c):
                            continue
                        dates.append(day)
                        arr.append((o, h, l, c, v))
                    except (ValueError, TypeError):
                        continue
                if len(dates) >= 20:
                    return dates, np.asarray(arr, dtype=np.float32)
                return None
            except Exception:
                try:
                    if conn:
                        conn.close()
                except Exception:
                    pass
                conn = None
                tls.gt_conn = None
        return None

    def _fetch_sina_bj(sym):
        conn = getattr(tls, 'sina_conn', None)
        for _ in range(2):
            try:
                if conn is None:
                    conn = http.client.HTTPSConnection('money.finance.sina.com.cn', timeout=8)
                    tls.sina_conn = conn
                path = f'/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=no&datalen={bars_count}'
                conn.request('GET', path, headers={'Connection': 'keep-alive', 'User-Agent': 'Mozilla/5.0'})
                resp = conn.getresponse()
                raw = resp.read()
                if resp.status != 200:
                    continue
                rows = json.loads(raw)
                if not isinstance(rows, list):
                    return None
                dates, arr = [], []
                for r in rows:
                    try:
                        day = str(r.get('day', ''))[:10]
                        o, h, l, c, v = float(r['open']), float(r['high']), float(r['low']), float(r['close']), float(r['volume'])
                        if min(o, h, l, c) <= 0 or v < 0 or h < max(o, c) or l > min(o, c):
                            continue
                        dates.append(day)
                        arr.append((o, h, l, c, v))
                    except (KeyError, ValueError, TypeError):
                        continue
                if len(dates) >= 20:
                    return dates, np.asarray(arr, dtype=np.float32)
                return None
            except Exception:
                try:
                    if conn:
                        conn.close()
                except Exception:
                    pass
                conn = None
                tls.sina_conn = None
        return None

    def _worker(item):
        sym = item['symbol']
        if market == 'CN':
            if sym.startswith('bj'):
                res = _fetch_sina_bj(sym)
            else:
                res = _fetch_tencent_keepalive(sym, is_cn_shares=True)
        elif market == 'HK':
            res = _fetch_tencent_keepalive('hk' + sym, is_cn_shares=False)
        else:
            tc = item.get('tencentCode')
            if not tc:
                return sym, None
            res = _fetch_tencent_keepalive('us' + tc, is_cn_shares=False)
        return sym, res

    stocks = dict(existing)
    total = len(to_fetch)
    done = 0
    if progress_cb:
        progress_cb(f'全市场高速采集 {market} 历史日线（共 {len(universe)} 只，待拉取 {total} 只）...', 0, len(universe))

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for sym, res in pool.map(_worker, to_fetch, chunksize=16):
            done += 1
            if res is not None:
                dates, ohlcv = res
                stocks[sym] = {'dates': dates, 'ohlcv': ohlcv}
            if progress_cb and (done % 250 == 0 or done == total):
                progress_cb(f'全市场高速采集 {market} 日线：{len(stocks)}/{len(universe)} 只已缓存', done, total)

    payload = {
        'market': market,
        'fetchedAt': datetime.now(timezone.utc).isoformat(),
        'universeTotal': len(universe),
        'symbolCount': len(stocks),
        'stocks': stocks,
    }
    if len(stocks) >= 20:
        tmp_path = cache_path.with_suffix('.pkl.tmp')
        tmp_path.write_bytes(pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL))
        tmp_path.replace(cache_path)
    return payload


def build_full_market_dataset(market, horizon=5, stride=2, max_train_rows_per_stock=45, progress_cb=None):
    """Compute causal Alpha158 across ALL valid stocks in `market` with bounded memory (<350 MB).

    Returns:
      train_df: DataFrame of sampled historical labeled rows across ALL valid stocks in the market
      latest_items: list of dicts with latest-bar feature vector & vol20 for EVERY valid stock in the market
      valid_symbols: list of all valid QuantLab symbols in the market
    """
    cache = sync_full_market_klines(market, bars_count=145, progress_cb=progress_cb)
    if not cache or len(cache.get('stocks') or {}) < 20:
        return None

    stocks = cache['stocks']
    name_map = {x['symbol']: x.get('name', x['symbol']) for x in load_full_universe(market)}
    short_h = max(1, min(2, horizon))

    def _compute_one(item):
        sym, data = item
        dates = data['dates']
        ohlcv = data['ohlcv']
        if len(dates) < 66:
            return None
        df = pd.DataFrame(
            ohlcv,
            index=pd.to_datetime(dates),
            columns=['open', 'high', 'low', 'close', 'volume'],
        )
        feats = alpha158(df)
        close_s = df['close']
        vol20 = float(close_s.pct_change().iloc[-20:].std(ddof=0)) if len(close_s) >= 21 else 0.02
        latest_vec = feats[FEATURE_NAMES].iloc[-1].values.astype(np.float32)
        latest_info = {
            'symbol': sym,
            'name': name_map.get(sym, sym),
            'asOfDate': dates[-1],
            'close': float(close_s.iloc[-1]),
            'vol20': vol20 if math.isfinite(vol20) and vol20 > 0 else 0.02,
            'x': latest_vec,
        }

        fwd_main = (close_s.shift(-horizon) / close_s - 1.0).clip(-0.35, 0.35)
        fwd_short = (close_s.shift(-short_h) / close_s - 1.0).clip(-0.25, 0.25)
        tail_f = feats.iloc[60:]
        meta_df = pd.DataFrame({
            '__label_raw__': fwd_main.iloc[60:].astype(np.float32),
            '__label_short__': fwd_short.iloc[60:].astype(np.float32),
            '__date__': df.index[60:],
        }, index=tail_f.index)
        valid_mask = meta_df['__label_raw__'].notna() & meta_df['__label_short__'].notna()
        if int(valid_mask.sum()) < 10:
            return (sym, None, latest_info)
        idx_keep = meta_df.index[valid_mask]
        if stride > 1 and len(idx_keep) > max_train_rows_per_stock:
            idx_keep = idx_keep[::stride][-max_train_rows_per_stock:]
        sub = pd.concat([
            tail_f.loc[idx_keep, FEATURE_NAMES].astype(np.float32),
            meta_df.loc[idx_keep],
        ], axis=1)
        sub['__symbol__'] = sym
        return (sym, sub, latest_info)

    all_items = list(stocks.items())
    total = len(all_items)
    frames = []
    latest_items = []
    valid_symbols = []

    if progress_cb:
        progress_cb(f'全市场计算 {market} {total} 只股票 158 维 Alpha158 因子...', 0, total)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for idx, out in enumerate(pool.map(_compute_one, all_items, chunksize=32), 1):
            if out is not None:
                sym, sub_df, lat = out
                latest_items.append(lat)
                if sub_df is not None:
                    frames.append(sub_df)
                    valid_symbols.append(sym)
            if progress_cb and (idx % 400 == 0 or idx == total):
                progress_cb(f'已计算 {market} 全市场 Alpha158 因子：{idx}/{total} 只', idx, total)

    if len(frames) < 10:
        return None

    train_panel = pd.concat(frames, ignore_index=True)
    return {
        'market': market,
        'universeTotal': cache.get('universeTotal', total),
        'panel': train_panel,
        'latestItems': latest_items,
        'symbols': valid_symbols,
        'fetchedAt': cache.get('fetchedAt'),
    }
