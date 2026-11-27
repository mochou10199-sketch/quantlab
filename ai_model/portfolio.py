"""Walk-Forward multi-model ensemble (LightGBM + PyTorch GRU) and Top-K/Drop-N portfolio backtester.

Implements an institutional-style daily/weekly cross-sectional alpha pipeline:
1. Strict chronological Walk-Forward training with horizon embargo (zero lookahead).
2. Multi-family rank ensemble: GBDT (LightGBM on Alpha158) + Sequence NN (PyTorch GRU).
3. Top-K / Drop-N turnover-controlled rotation + Equal or Inverse-Volatility (Risk Parity) weighting.
4. Realistic transaction cost model (commission + slippage + market stamp duty).
5. Persists latest cross-sectional rankings & target weights for QuantLab UI and Autopilot.
"""
import ctypes
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import torch as _torch
    _omp = Path(_torch.__file__).parent / 'lib' / 'libomp.dylib'
    if _omp.exists():
        ctypes.CDLL(str(_omp))
except Exception:
    pass

import lightgbm as lgb
import numpy as np
import pandas as pd

from cross_section import GRU_FEATURES, build_cross_sectional_panel
from features import FEATURE_NAMES
from gru_engine import build_sequences, train_and_predict_gru

ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = ROOT / 'runtime' / 'ai_models'

STAMP_SELL_BPS = {'CN': 5.0, 'HK': 10.0, 'US': 0.2}


def _yahoo_to_quantlab_symbol(market, ticker):
    """Map Yahoo Finance ticker (e.g. 600519.SS, 0700.HK, AAPL) to QuantLab symbol."""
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
        return code.zfill(5) if code.isdigit() else code
    return ticker.replace('-', '.')


def _rank_norm(arr):
    if len(arr) <= 1:
        return np.zeros_like(arr, dtype=np.float64)
    s = pd.Series(arr)
    return (s.rank(pct=True).values * 2.0 - 1.0).astype(np.float64)


def _spearman(a, b):
    if len(a) < 5:
        return None
    v = pd.Series(a).rank().corr(pd.Series(b).rank())
    return float(v) if pd.notna(v) and math.isfinite(v) else None


def _train_lgbm_fold(X_tr, y_tr, X_te):
    if len(X_tr) < 100 or len(X_te) == 0:
        return np.zeros(len(X_te), dtype=np.float32)
    # Use last 15% of training fold as internal early-stopping validation (strictly before test fold)
    split = int(len(X_tr) * 0.85)
    dtrain = lgb.Dataset(X_tr[:split], label=y_tr[:split], feature_name=FEATURE_NAMES)
    dval = lgb.Dataset(X_tr[split:], label=y_tr[split:], feature_name=FEATURE_NAMES, reference=dtrain)
    params = {
        'objective': 'huber',
        'alpha': 0.03,
        'metric': 'huber',
        'learning_rate': 0.035,
        'num_leaves': 31,
        'max_depth': 6,
        'min_data_in_leaf': 50,
        'feature_fraction': 0.65,
        'bagging_fraction': 0.8,
        'bagging_freq': 5,
        'lambda_l1': 1.5,
        'lambda_l2': 6.0,
        'verbose': -1,
        'seed': 42,
        'n_jobs': 4,
    }
    booster = lgb.train(
        params,
        dtrain,
        num_boost_round=250,
        valid_sets=[dval],
        callbacks=[lgb.early_stopping(stopping_rounds=25, verbose=False)],
    )
    return booster.predict(X_te, num_iteration=booster.best_iteration).astype(np.float32)


def _select_diversified(candidates, existing, need, ret_window, corr_cap=0.78, max_corr_peers=1):
    """Pick up to `need` stocks from ordered `candidates` while avoiding correlated sector/theme clusters."""
    if need <= 0 or not candidates:
        return []
    if ret_window is None or len(ret_window) < 15:
        return list(candidates[:need])
    cols = set(ret_window.columns)
    corr_mat = ret_window.corr()
    picked = []
    deferred = []
    for cand in candidates:
        if len(picked) >= need:
            break
        if cand in cols:
            peers = 0
            for h in list(existing) + picked:
                if h in cols and h != cand:
                    c_val = corr_mat.at[cand, h]
                    if pd.notna(c_val) and float(c_val) >= corr_cap:
                        peers += 1
            if peers > max_corr_peers:
                deferred.append(cand)
                continue
        picked.append(cand)
    if len(picked) < need and deferred:
        picked.extend(deferred[:need - len(picked)])
    return picked


def _compute_weights(symbols, vols, weighting='inv_vol', max_weight=0.25, scores=None):
    if not symbols:
        return {}
    if weighting == 'alpha_tilt' and scores:
        # Exponential conviction tilt toward top alpha & high-elasticity leaders
        raw = {}
        for idx, s in enumerate(symbols):
            sc = float(scores.get(s, 0.0))
            v = vols.get(s)
            v = float(v) if (v is not None and math.isfinite(v) and v > 0.005) else 0.022
            elasticity_boost = min(1.45, max(0.85, v / 0.022))
            rank_decay = math.exp(-0.35 * idx)
            raw[s] = math.exp(max(-2.0, min(2.0, sc * 1.5))) * rank_decay * elasticity_boost
        tot = sum(raw.values()) or 1.0
        weights = {s: raw[s] / tot for s in symbols}
        cap = max(0.45, max_weight, 1.0 / len(symbols) + 1e-6)
        for _ in range(4):
            excess = sum(max(0.0, w - cap) for w in weights.values())
            if excess <= 1e-9:
                break
            uncapped = [s for s, w in weights.items() if w < cap - 1e-9]
            if not uncapped:
                break
            u_sum = sum(weights[s] for s in uncapped) or 1.0
            for s in weights:
                if weights[s] >= cap - 1e-9:
                    weights[s] = cap
                else:
                    weights[s] += excess * (weights[s] / u_sum)
        s_tot = sum(weights.values()) or 1.0
        return {s: round(w / s_tot, 6) for s, w in weights.items()}
    if weighting != 'inv_vol':
        w = 1.0 / len(symbols)
        return {s: w for s in symbols}
    inv = {}
    for s in symbols:
        v = vols.get(s)
        v = float(v) if (v is not None and math.isfinite(v) and v > 0.005) else 0.02
        inv[s] = 1.0 / v
    total = sum(inv.values()) or 1.0
    weights = {s: inv[s] / total for s in symbols}
    # Cap single-stock weight and re-normalize
    cap = max(max_weight, 1.0 / len(symbols) + 1e-6)
    for _ in range(4):
        excess = sum(max(0.0, w - cap) for w in weights.values())
        if excess <= 1e-9:
            break
        uncapped = [s for s, w in weights.items() if w < cap - 1e-9]
        if not uncapped:
            break
        u_sum = sum(weights[s] for s in uncapped) or 1.0
        for s in weights:
            if weights[s] >= cap - 1e-9:
                weights[s] = cap
            else:
                weights[s] += excess * (weights[s] / u_sum)
    s_tot = sum(weights.values()) or 1.0
    return {s: round(w / s_tot, 6) for s, w in weights.items()}


def _rankings_path(market):
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    return MODEL_DIR / f'rankings_{market.upper()}.json'


def load_saved_rankings(market):
    p = _rankings_path(market)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding='utf-8'))
    except Exception:
        return None


def _fundamental_quality_scores(items, fundamentals_map):
    """Compute cross-sectional 0..100 fundamental quality score for live ranking only (never backfilled)."""
    if not fundamentals_map:
        return {}
    metrics_keys = [
        ('cashMargin', True),
        ('netMargin', True),
        ('revenueGrowth', True),
        ('profitGrowth', True),
        ('debtRatio', False),
        ('pe', False),
        ('pb', False),
    ]
    rows = []
    syms = []
    for item in items:
        sym = item['symbol']
        m = fundamentals_map.get(sym)
        if not m:
            continue
        row = {}
        for k, _ in metrics_keys:
            v = m.get(k)
            if v is not None and isinstance(v, (int, float)) and math.isfinite(v):
                if k in ('pe', 'pb') and v <= 0:
                    continue
                row[k] = float(v)
        if len(row) >= 2:
            rows.append(row)
            syms.append(sym)
    if len(rows) < 3:
        return {}
    df = pd.DataFrame(rows, index=syms)
    parts = []
    for k, higher_better in metrics_keys:
        if k in df.columns and df[k].notna().sum() >= 3:
            r = df[k].rank(pct=True)
            parts.append(r if higher_better else (1.0 - r))
    if not parts:
        return {}
    avg = pd.concat(parts, axis=1).mean(axis=1)
    return {sym: round(float(val * 100.0), 1) for sym, val in avg.items() if pd.notna(val)}


def run_walk_forward_portfolio(
    market='CN',
    top_k=8,
    n_drop=2,
    rebalance_days=15,
    horizon=5,
    weighting='inv_vol',
    use_gru=True,
    neutralize=True,
    fee_bps=3.0,
    slippage_bps=5.0,
    step_days=120,
    refresh_data=False,
    fundamentals_map=None,
):
    """Run full Walk-Forward multi-model ensemble + Top-K/Drop-N portfolio backtest."""
    t_start = time.time()
    market = market.upper()
    built = build_cross_sectional_panel(market, horizon=horizon, neutralize=neutralize, refresh=refresh_data)
    panel = built['panel']
    dates = built['dates']
    symbols = built['symbols']

    if len(dates) < 260 or len(symbols) < 5:
        raise RuntimeError(f'{market} 历史交易日({len(dates)})或股票数({len(symbols)})不足，无法进行滚动组合回测')

    top_k = max(2, min(int(top_k), len(symbols) - 1))
    n_drop = max(1, min(int(n_drop), top_k))
    rebalance_days = max(1, min(int(rebalance_days), 30))

    X_all = panel[FEATURE_NAMES].values.astype(np.float32)
    y_all = panel['__excess_fwd__'].values.astype(np.float32)
    y_train_all = panel['__excess_blend__'].values.astype(np.float32) if '__excess_blend__' in panel.columns else y_all
    has_label = np.isfinite(y_all) & np.isfinite(y_train_all)
    date_col = panel['__date__'].values

    X_seq, seq_valid = (build_sequences(panel, GRU_FEATURES, seq_len=15) if use_gru else (None, None))

    # Walk-Forward folds: start OOS after initial 45% of dates (min 220 trading days)
    init_idx = max(220, int(len(dates) * 0.45))
    folds = []
    cur = init_idx
    while cur < len(dates) - 5:
        end = min(len(dates), cur + step_days)
        folds.append((cur, end))
        cur = end

    oos_lgbm = np.full(len(panel), np.nan, dtype=np.float64)
    oos_gru = np.full(len(panel), np.nan, dtype=np.float64)
    oos_ensemble = np.full(len(panel), np.nan, dtype=np.float64)
    fold_reports = []

    for f_idx, (test_start_i, test_end_i) in enumerate(folds):
        embargo_i = max(0, test_start_i - horizon - 1)
        train_cutoff = dates[embargo_i]
        test_start_d = dates[test_start_i]
        test_end_d = dates[test_end_i - 1]

        tr_mask = (date_col <= train_cutoff) & has_label
        te_mask = (date_col >= test_start_d) & (date_col <= test_end_d)

        pred_l = _train_lgbm_fold(X_all[tr_mask], y_train_all[tr_mask], X_all[te_mask])
        oos_lgbm[te_mask] = pred_l

        if use_gru:
            tr_gru = tr_mask & seq_valid
            te_gru = te_mask & seq_valid
            pred_g = np.zeros(int(np.sum(te_mask)), dtype=np.float32)
            if np.sum(tr_gru) >= 128 and np.sum(te_gru) > 0:
                raw_g = train_and_predict_gru(X_seq[tr_gru], y_train_all[tr_gru], X_seq[te_gru], epochs=6, seed=42 + f_idx)
                # Map te_gru predictions back into te_mask positions
                te_indices = np.flatnonzero(te_mask)
                te_gru_indices = np.flatnonzero(te_gru)
                pos_map = {idx: k for k, idx in enumerate(te_indices)}
                for idx, val in zip(te_gru_indices, raw_g):
                    pred_g[pos_map[idx]] = val
            oos_gru[te_mask] = pred_g

        # Cross-sectional rank blending per day inside this OOS fold
        te_indices = np.flatnonzero(te_mask)
        sub_dates = date_col[te_indices]
        daily_ics_ens, daily_ics_l, daily_ics_g = [], [], []
        for d in np.unique(sub_dates):
            d_pos = te_indices[sub_dates == d]
            rl = _rank_norm(oos_lgbm[d_pos])
            if use_gru and np.any(oos_gru[d_pos] != 0):
                rg = _rank_norm(oos_gru[d_pos])
                ens = 0.65 * rl + 0.35 * rg
            else:
                ens = rl
            oos_ensemble[d_pos] = ens
            y_d = y_all[d_pos]
            ok = np.isfinite(y_d)
            if np.sum(ok) >= 5:
                c_e = _spearman(ens[ok], y_d[ok])
                c_l = _spearman(oos_lgbm[d_pos][ok], y_d[ok])
                if c_e is not None:
                    daily_ics_ens.append(c_e)
                if c_l is not None:
                    daily_ics_l.append(c_l)
                if use_gru:
                    c_g = _spearman(oos_gru[d_pos][ok], y_d[ok])
                    if c_g is not None:
                        daily_ics_g.append(c_g)

        fold_reports.append({
            'fold': f_idx + 1,
            'trainEnd': str(pd.Timestamp(train_cutoff).date()),
            'testPeriod': [str(pd.Timestamp(test_start_d).date()), str(pd.Timestamp(test_end_d).date())],
            'trainSamples': int(np.sum(tr_mask)),
            'testSamples': int(np.sum(te_mask)),
            'ensembleRankIc': round(float(np.mean(daily_ics_ens)), 4) if daily_ics_ens else None,
            'lgbmRankIc': round(float(np.mean(daily_ics_l)), 4) if daily_ics_l else None,
            'gruRankIc': round(float(np.mean(daily_ics_g)), 4) if daily_ics_g else None,
        })

    # === Latest-date live ranking (trained on all labeled history up to today - horizon) ===
    latest_date = dates[-1]
    latest_mask = (date_col == latest_date)
    full_tr_mask = has_label
    latest_l = _train_lgbm_fold(X_all[full_tr_mask], y_train_all[full_tr_mask], X_all[latest_mask])
    latest_g = np.zeros(int(np.sum(latest_mask)), dtype=np.float32)
    if use_gru:
        tr_g_all = full_tr_mask & seq_valid
        te_g_lat = latest_mask & seq_valid
        if np.sum(tr_g_all) >= 128 and np.sum(te_g_lat) > 0:
            raw_g = train_and_predict_gru(X_seq[tr_g_all], y_train_all[tr_g_all], X_seq[te_g_lat], epochs=8, seed=99)
            lat_idx = np.flatnonzero(latest_mask)
            pos_map = {idx: k for k, idx in enumerate(lat_idx)}
            for idx, val in zip(np.flatnonzero(te_g_lat), raw_g):
                latest_g[pos_map[idx]] = val

    rl_lat = _rank_norm(latest_l)
    rg_lat = _rank_norm(latest_g) if (use_gru and np.any(latest_g != 0)) else np.zeros_like(rl_lat)
    ens_lat = (0.65 * rl_lat + 0.35 * rg_lat) if (use_gru and np.any(latest_g != 0)) else rl_lat

    latest_rows = panel.loc[latest_mask].reset_index(drop=True)
    ens_pct = pd.Series(ens_lat).rank(pct=True).values if len(ens_lat) else np.array([])
    ranked_items = []
    for i in range(len(latest_rows)):
        row = latest_rows.iloc[i]
        ticker = str(row['__symbol__'])
        vol20 = float(row['__vol20__']) if pd.notna(row['__vol20__']) and math.isfinite(float(row['__vol20__'])) else None
        ai_score = round(float(ens_pct[i] * 100.0), 2)
        ranked_items.append({
            'ticker': ticker,
            'symbol': _yahoo_to_quantlab_symbol(market, ticker),
            'close': round(float(row['__close__']), 4),
            'vol20': round(vol20, 5) if vol20 is not None else None,
            'lgbmPred': round(float(latest_l[i]), 6),
            'gruPred': round(float(latest_g[i]), 6) if use_gru else None,
            'aiScore': ai_score,
            'fundamentalScore': None,
            'ensembleScore': ai_score,
        })

    # Merge with full-market rankings if available BEFORE fundamental blending so all stocks share one calibrated scale
    rk_path = _rankings_path(market)
    merged_rankings = list(ranked_items)
    if rk_path.exists():
        try:
            prev_rk = json.loads(rk_path.read_text(encoding='utf-8')).get('rankings') or []
            if len(prev_rk) > len(ranked_items):
                seen_syms = {x['symbol'] for x in ranked_items}
                for old_item in prev_rk:
                    if old_item['symbol'] not in seen_syms:
                        item_copy = dict(old_item)
                        if item_copy.get('aiScore') is None:
                            item_copy['aiScore'] = float(item_copy.get('ensembleScore', 50.0))
                        merged_rankings.append(item_copy)
                        seen_syms.add(old_item['symbol'])
        except Exception:
            merged_rankings = list(ranked_items)

    fund_scores = _fundamental_quality_scores(merged_rankings, fundamentals_map)
    if fund_scores:
        for item in merged_rankings:
            base_ai = float(item.get('aiScore') if item.get('aiScore') is not None else item.get('ensembleScore', 50.0))
            fs = fund_scores.get(item['symbol'])
            item['fundamentalScore'] = fs
            # Neutral 50.0 prior for stocks without fundamentals keeps calibrated score scale identical across all stocks
            eff_fs = fs if fs is not None else 50.0
            item['ensembleScore'] = round(0.85 * base_ai + 0.15 * eff_fs, 2)
    else:
        for item in merged_rankings:
            item['ensembleScore'] = round(float(item.get('aiScore') if item.get('aiScore') is not None else item.get('ensembleScore', 50.0)), 2)

    merged_rankings.sort(key=lambda x: (x.get('ensembleScore', 0.0), x.get('lgbmPred', 0.0)), reverse=True)
    for idx, item in enumerate(merged_rankings):
        item['rank'] = idx + 1

    # De-cluster highly correlated candidates when forming latest Top-K target portfolio
    full_ret_piv = panel.pivot_table(index='__date__', columns='__symbol__', values='__close__').sort_index().pct_change(fill_method=None)
    recent_ret_win = full_ret_piv.iloc[-35:] if len(full_ret_piv) >= 15 else None
    sym_to_ticker = {x['symbol']: x['ticker'] for x in merged_rankings if x.get('ticker')}
    ordered_tickers = [x['ticker'] for x in merged_rankings[:min(len(merged_rankings), top_k * 4)] if x.get('ticker')]
    div_tickers = set(_select_diversified(ordered_tickers, [], top_k, recent_ret_win))
    top_items = [x for x in merged_rankings if x.get('ticker') in div_tickers][:top_k]
    if len(top_items) < top_k:
        used_s = {x['symbol'] for x in top_items}
        for x in merged_rankings:
            if x['symbol'] not in used_s:
                top_items.append(x)
                used_s.add(x['symbol'])
            if len(top_items) >= top_k:
                break

    target_weights = _compute_weights(
        [x['symbol'] for x in top_items],
        {x['symbol']: x.get('vol20') for x in top_items},
        weighting=weighting,
        scores={x['symbol']: (x.get('ensembleScore', 50.0) - 50.0) / 25.0 for x in top_items},
    )
    for item in merged_rankings:
        item['targetWeight'] = target_weights.get(item['symbol'], 0.0)

    # Persist latest rankings for UI and Autopilot Top-K rotation
    ranking_snapshot = {
        'market': market,
        'asOfDate': str(pd.Timestamp(latest_date).date()),
        'generatedAt': datetime.now(timezone.utc).isoformat(),
        'weighting': weighting,
        'topK': top_k,
        'nDrop': n_drop,
        'universeScope': 'full_market' if len(merged_rankings) > len(ranked_items) else 'core_panel',
        'totalRanked': len(merged_rankings),
        'models': ['LightGBM-Alpha158', 'PyTorch-AlphaGRU'] if use_gru else ['LightGBM-Alpha158'],
        'neutralized': neutralize,
        'rankings': merged_rankings,
    }
    rk_path.write_text(json.dumps(ranking_snapshot, ensure_ascii=False), encoding='utf-8')

    # === Top-K / Drop-N Portfolio Simulation (Strictly Out-of-Sample) ===
    panel = panel.copy()
    panel['__oos_score__'] = oos_ensemble
    oos_panel = panel[np.isfinite(panel['__oos_score__'])].copy()
    oos_dates = sorted(pd.Timestamp(d) for d in oos_panel['__date__'].unique())
    if len(oos_dates) < 10:
        raise RuntimeError('样本外交易日不足，无法完成组合回测')

    # Build fast lookup maps per date (keyed consistently by pd.Timestamp)
    by_date = {}
    for d, grp in oos_panel.groupby('__date__', sort=True):
        by_date[pd.Timestamp(d)] = {
            'scores': dict(zip(grp['__symbol__'], grp['__oos_score__'])),
            'closes': dict(zip(grp['__symbol__'], grp['__close__'])),
            'vols': dict(zip(grp['__symbol__'], grp['__vol20__'])),
        }

    # Pre-compute close-to-close next-day returns per symbol for daily portfolio mark-to-market
    stamp_bps = STAMP_SELL_BPS.get(market, 0.0)
    buy_cost_rate = (fee_bps + slippage_bps) / 10000.0
    sell_cost_rate = (fee_bps + slippage_bps + stamp_bps) / 10000.0

    # Optional real market index benchmark (CSI 300 / HSI / S&P 500)
    bench_info = built.get('benchmark') or {}
    index_closes = {}
    if bench_info.get('bars'):
        for b in bench_info['bars']:
            index_closes[b['date']] = float(b['close'])

    holdings = {}  # symbol -> weight
    port_nav = 1.0
    bench_nav = 1.0
    index_nav = 1.0
    last_idx_close = None
    curve = []
    daily_port_rets = []
    daily_bench_rets = []
    daily_excess_rets = []
    daily_index_excess = []
    turnovers = []
    rebalance_count = 0

    for idx in range(len(oos_dates) - 1):
        d_today = oos_dates[idx]
        d_next = oos_dates[idx + 1]
        info_t = by_date[d_today]
        info_n = by_date[d_next]

        # Rebalance decision at d_today close, effective for d_today -> d_next return
        turnover_day = 0.0
        cost_day = 0.0
        if idx == 0 or idx % rebalance_days == 0:
            scores_t = info_t['scores']
            ranked_syms = sorted(scores_t.keys(), key=lambda s: scores_t[s], reverse=True)
            ret_win = full_ret_piv.loc[:d_today].iloc[-35:] if len(full_ret_piv) >= 15 else None
            if not holdings:
                selected = _select_diversified(ranked_syms, [], top_k, ret_win)
            else:
                # Keep valid currently held symbols sorted by today's score
                current = [s for s in holdings if s in scores_t]
                current.sort(key=lambda s: scores_t[s], reverse=True)
                # Drop up to n_drop worst held stocks if better candidates exist outside holdings
                non_held = [s for s in ranked_syms if s not in holdings]
                buffer_cut = top_k + n_drop * 2
                rank_pos = {s: r for r, s in enumerate(ranked_syms)}
                to_drop = []
                for s in reversed(current):
                    if len(to_drop) >= n_drop:
                        break
                    if rank_pos.get(s, 9999) >= buffer_cut or (non_held and scores_t[non_held[0]] > scores_t[s]):
                        to_drop.append(s)
                kept = [s for s in current if s not in to_drop]
                need = max(0, top_k - len(kept))
                selected = kept + _select_diversified(non_held, kept, need, ret_win)

            new_weights = _compute_weights(selected, info_t['vols'], weighting=weighting, scores=scores_t)
            all_syms = set(holdings) | set(new_weights)
            buy_turn = sum(max(0.0, new_weights.get(s, 0.0) - holdings.get(s, 0.0)) for s in all_syms)
            sell_turn = sum(max(0.0, holdings.get(s, 0.0) - new_weights.get(s, 0.0)) for s in all_syms)
            turnover_day = 0.5 * (buy_turn + sell_turn)
            cost_day = buy_turn * buy_cost_rate + sell_turn * sell_cost_rate
            holdings = new_weights
            rebalance_count += 1
        turnovers.append(turnover_day)

        # Realized next-day return of portfolio & equal-weight universe benchmark
        p_ret = 0.0
        w_active = 0.0
        for s, w in holdings.items():
            c0 = info_t['closes'].get(s)
            c1 = info_n['closes'].get(s)
            if c0 and c1 and c0 > 0:
                p_ret += w * (c1 / c0 - 1.0)
                w_active += w
        if w_active > 0 and w_active < 0.999:
            p_ret /= w_active
        p_ret -= cost_day

        b_rets = [
            info_n['closes'][s] / info_t['closes'][s] - 1.0
            for s in info_t['closes']
            if s in info_n['closes'] and info_t['closes'][s] > 0
        ]
        b_ret = float(np.mean(b_rets)) if b_rets else 0.0

        d_str = str(pd.Timestamp(d_next).date())
        d_prev_str = str(pd.Timestamp(d_today).date())
        ic0 = index_closes.get(d_prev_str, last_idx_close)
        ic1 = index_closes.get(d_str)
        if ic0 and ic1 and ic0 > 0:
            i_ret = ic1 / ic0 - 1.0
            index_nav *= (1.0 + i_ret)
            daily_index_excess.append(p_ret - i_ret)
            last_idx_close = ic1
        elif ic1:
            last_idx_close = ic1

        port_nav *= (1.0 + p_ret)
        bench_nav *= (1.0 + b_ret)
        daily_port_rets.append(p_ret)
        daily_bench_rets.append(b_ret)
        daily_excess_rets.append(p_ret - b_ret)
        curve.append({
            'date': d_str,
            'portfolio': round(port_nav, 5),
            'benchmark': round(bench_nav, 5),
            'index': round(index_nav, 5) if index_closes else None,
            'excess': round(port_nav / bench_nav, 5) if bench_nav > 0 else 1.0,
        })

    # === Performance Metrics ===
    n_days = len(daily_port_rets)
    ann_factor = 252.0 / max(1, n_days)
    ann_return = port_nav ** ann_factor - 1.0
    bench_ann = bench_nav ** ann_factor - 1.0
    ann_alpha = ann_return - bench_ann

    pr_arr = np.array(daily_port_rets, dtype=np.float64)
    ex_arr = np.array(daily_excess_rets, dtype=np.float64)
    sharpe = float(np.mean(pr_arr) / (np.std(pr_arr) + 1e-12) * math.sqrt(252))
    info_ratio = float(np.mean(ex_arr) / (np.std(ex_arr) + 1e-12) * math.sqrt(252))

    nav_arr = np.array([c['portfolio'] for c in curve], dtype=np.float64)
    peaks = np.maximum.accumulate(nav_arr)
    max_dd = float(np.max((peaks - nav_arr) / peaks)) if len(nav_arr) else 0.0

    ex_nav = np.array([c['excess'] for c in curve], dtype=np.float64)
    ex_peaks = np.maximum.accumulate(ex_nav)
    excess_max_dd = float(np.max((ex_peaks - ex_nav) / ex_peaks)) if len(ex_nav) else 0.0

    ann_turnover = float(np.sum(turnovers) * ann_factor)
    daily_win_rate = float(np.mean(ex_arr > 0)) if len(ex_arr) else 0.0

    # Yearly breakdown
    yearly = {}
    for pt, pr, br in zip(curve, daily_port_rets, daily_bench_rets):
        yr = pt['date'][:4]
        if yr not in yearly:
            yearly[yr] = {'year': yr, 'p': 1.0, 'b': 1.0, 'days': 0}
        yearly[yr]['p'] *= (1.0 + pr)
        yearly[yr]['b'] *= (1.0 + br)
        yearly[yr]['days'] += 1
    yearly_table = [
        {
            'year': v['year'],
            'days': v['days'],
            'portfolioReturn': round(v['p'] - 1.0, 4),
            'benchmarkReturn': round(v['b'] - 1.0, 4),
            'excessReturn': round((v['p'] - 1.0) - (v['b'] - 1.0), 4),
        }
        for _, v in sorted(yearly.items())
    ]

    # Downsample curve to <= 260 points for smooth UI rendering while preserving endpoints
    if len(curve) > 260:
        idxs = np.linspace(0, len(curve) - 1, 260).round().astype(int)
        curve_out = [curve[i] for i in sorted(set(idxs))]
    else:
        curve_out = curve

    index_ann = (index_nav ** ann_factor - 1.0) if daily_index_excess else None
    index_alpha = (ann_return - index_ann) if index_ann is not None else None
    index_ir = (
        float(np.mean(daily_index_excess) / (np.std(daily_index_excess) + 1e-12) * math.sqrt(252))
        if len(daily_index_excess) >= 10 else None
    )

    fold_ics = [f['ensembleRankIc'] for f in fold_reports if f['ensembleRankIc'] is not None]

    return {
        'market': market,
        'elapsedSeconds': round(time.time() - t_start, 2),
        'dataFetchedAt': built['fetchedAt'],
        'universeSize': len(symbols),
        'indexBenchmark': {'ticker': bench_info.get('ticker'), 'name': bench_info.get('name')} if index_ann is not None else None,
        'oosPeriod': [curve[0]['date'], curve[-1]['date']],
        'oosDays': n_days,
        'config': {
            'topK': top_k,
            'nDrop': n_drop,
            'rebalanceDays': rebalance_days,
            'horizon': horizon,
            'weighting': weighting,
            'useGru': use_gru,
            'neutralize': neutralize,
            'feeBps': fee_bps,
            'slippageBps': slippage_bps,
            'sellStampBps': stamp_bps,
            'fundamentalEnhancedCount': len(fund_scores),
        },
        'metrics': {
            'totalReturn': round(port_nav - 1.0, 4),
            'benchmarkTotalReturn': round(bench_nav - 1.0, 4),
            'annualReturn': round(ann_return, 4),
            'benchmarkAnnualReturn': round(bench_ann, 4),
            'annualAlpha': round(ann_alpha, 4),
            'indexAnnualReturn': round(index_ann, 4) if index_ann is not None else None,
            'indexAnnualAlpha': round(index_alpha, 4) if index_alpha is not None else None,
            'indexInformationRatio': round(index_ir, 3) if index_ir is not None else None,
            'sharpe': round(sharpe, 3),
            'informationRatio': round(info_ratio, 3),
            'maxDrawdown': round(max_dd, 4),
            'excessMaxDrawdown': round(excess_max_dd, 4),
            'annualTurnover': round(ann_turnover, 2),
            'excessDailyWinRate': round(daily_win_rate, 4),
            'rebalanceCount': rebalance_count,
            'meanFoldRankIc': round(float(np.mean(fold_ics)), 4) if fold_ics else None,
        },
        'yearly': yearly_table,
        'folds': fold_reports,
        'curve': curve_out,
        'latestPortfolio': top_items,
        'latestRankingsCount': len(ranked_items),
        'disclaimer': 'Walk-Forward 样本外组合回测采用严格时间切分与隔离期，已计入双边佣金、滑点及卖方印花税；仍未建模冲击成本、停牌、涨跌停排队及存活偏差，不构成实盘收益保证。',
    }
