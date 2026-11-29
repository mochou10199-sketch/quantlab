"""LightGBM + Qlib Alpha158 cross-sectional return prediction model per market (CN/HK/US).

Fetches real public daily OHLCV history (Yahoo Finance / Sina Finance) for liquid
representative stocks in each market, computes 158 strictly causal Alpha158 factors,
trains LightGBM with strict chronological out-of-sample split (with horizon embargo),
and persists model + OOS validation metrics under runtime/ai_models/.
"""
import ctypes
import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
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

from features import FEATURE_NAMES, alpha158, bars_frame

ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = ROOT / 'runtime' / 'ai_models'

# Representative liquid stocks per market (CSI 300 / HSI / S&P 500 core) for real-data training & cross-sectional ranking.
MARKET_BENCHMARK = {
    'CN': ('000300.SS', '沪深 300'),
    'HK': ('^HSI', '恒生指数'),
    'US': ('^GSPC', '标普 500'),
}

MARKET_UNIVERSE = {
    'CN': [
        '600519.SS', '601318.SS', '600036.SS', '601166.SS', '600276.SS',
        '600900.SS', '601012.SS', '600030.SS', '601899.SS', '600887.SS',
        '601398.SS', '600028.SS', '601857.SS', '600309.SS', '603259.SS',
        '600000.SS', '600016.SS', '600019.SS', '600029.SS', '600031.SS',
        '600048.SS', '600050.SS', '600104.SS', '600196.SS', '600346.SS',
        '600406.SS', '600436.SS', '600438.SS', '600547.SS', '600585.SS',
        '600660.SS', '600690.SS', '600809.SS', '600893.SS', '600941.SS',
        '601088.SS', '601138.SS', '601211.SS', '601225.SS', '601288.SS',
        '601328.SS', '601601.SS', '601628.SS', '601668.SS', '601688.SS',
        '601766.SS', '601816.SS', '601888.SS', '601919.SS', '601988.SS',
        '603288.SS', '603501.SS', '603986.SS', '688981.SS', '688111.SS',
        '688256.SS', '688041.SS', '688012.SS', '688008.SS', '688169.SS',
        '688599.SS', '688223.SS', '603019.SS', '601127.SS', '600418.SS',
        '600584.SS', '603893.SS', '605117.SS', '600150.SS', '600760.SS',
        '601728.SS', '600938.SS', '601698.SS', '603799.SS', '603369.SS',
        '000858.SZ', '000333.SZ', '002594.SZ', '300750.SZ', '000001.SZ',
        '002415.SZ', '300059.SZ', '000651.SZ', '002475.SZ', '000002.SZ',
        '002714.SZ', '300015.SZ', '002352.SZ', '000568.SZ', '300124.SZ',
        '000063.SZ', '000100.SZ', '000661.SZ', '000725.SZ', '002027.SZ',
        '002230.SZ', '002304.SZ', '002371.SZ', '300274.SZ', '300760.SZ',
        '300308.SZ', '300502.SZ', '300394.SZ', '300474.SZ', '300033.SZ',
        '300498.SZ', '300122.SZ', '002241.SZ', '002463.SZ', '002916.SZ',
        '000977.SZ', '000938.SZ', '002049.SZ', '002156.SZ', '002459.SZ',
        '002129.SZ', '000792.SZ', '002050.SZ', '300450.SZ', '300782.SZ',
    ],
    'HK': [
        '0700.HK', '9988.HK', '3690.HK', '0941.HK', '1299.HK',
        '0005.HK', '0388.HK', '1810.HK', '9618.HK', '9999.HK',
        '1211.HK', '2318.HK', '0939.HK', '1398.HK', '3988.HK',
        '0883.HK', '0857.HK', '2020.HK', '0027.HK', '0016.HK',
        '0001.HK', '0669.HK', '2382.HK', '9888.HK', '2015.HK',
        '0002.HK', '0003.HK', '0006.HK', '0011.HK', '0012.HK',
        '0017.HK', '0066.HK', '0175.HK', '0241.HK', '0267.HK',
        '0288.HK', '0291.HK', '0386.HK', '0688.HK', '0762.HK',
        '0823.HK', '0960.HK', '0968.HK', '0981.HK', '0992.HK',
        '1024.HK', '1038.HK', '1044.HK', '1093.HK', '1109.HK',
        '1113.HK', '1177.HK', '1876.HK', '1928.HK', '2269.HK',
        '2313.HK', '2319.HK', '2331.HK', '2388.HK', '2628.HK',
        '9868.HK', '9866.HK', '9961.HK', '9626.HK', '6618.HK',
        '0268.HK', '3888.HK', '0772.HK', '1347.HK', '0285.HK',
        '2333.HK', '9992.HK', '6160.HK', '1801.HK', '3692.HK',
        '1088.HK', '2899.HK', '1378.HK', '1919.HK', '2601.HK',
    ],
    'US': [
        'AAPL', 'MSFT', 'NVDA', 'GOOGL', 'AMZN',
        'META', 'TSLA', 'BRK-B', 'AVGO', 'JPM',
        'LLY', 'V', 'UNH', 'XOM', 'MA',
        'JNJ', 'PG', 'HD', 'COST', 'ABBV',
        'MRK', 'CRM', 'AMD', 'NFLX', 'PEP',
        'KO', 'ADBE', 'CSCO', 'WMT', 'BAC',
        'ORCL', 'ACN', 'TMO', 'MCD', 'ABT',
        'DHR', 'LIN', 'WFC', 'INTC', 'QCOM',
        'TXN', 'INTU', 'AMAT', 'NOW', 'ISRG',
        'GE', 'CAT', 'RTX', 'HON', 'UNP',
        'IBM', 'GS', 'MS', 'BLK', 'SCHW',
        'AXP', 'SPGI', 'C', 'AMGN', 'GILD',
        'VRTX', 'REGN', 'BMY', 'SYK', 'BSX',
        'LOW', 'NKE', 'SBUX', 'TGT', 'BKNG',
        'CVX', 'COP', 'SLB', 'NEE', 'DUK',
        'DIS', 'CMCSA', 'TMUS', 'VZ', 'T',
        'PLTR', 'SMCI', 'APP', 'COIN', 'MSTR',
        'ARM', 'CRWD', 'PANW', 'SNOW', 'NET',
        'DDOG', 'MDB', 'SHOP', 'UBER', 'ANET',
        'MU', 'MRVL', 'KLAC', 'LRCX', 'ASML',
        'TSM', 'DELL', 'VST', 'CEG', 'GEV',
        'HOOD', 'SOFI', 'DASH', 'ABNB', 'MELI',
        'SPOT', 'TTD', 'SNPS', 'CDNS', 'FTNT',
        'ZS', 'PYPL', 'PH', 'ETN', 'URI',
    ],
}


def _fetch_yahoo_bars(ticker, range_str='5y', timeout=15):
    url = (
        'https://query1.finance.yahoo.com/v8/finance/chart/'
        + urllib.parse.quote(ticker, safe='')
        + f'?interval=1d&range={range_str}'
    )
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 QuantLab-AI/1.0'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    result = data['chart']['result'][0]
    ts = result.get('timestamp') or []
    ind = result['indicators']['quote'][0]
    bars = []
    for i, t in enumerate(ts):
        o, h, l, c, v = (ind.get(k, [None] * len(ts))[i] for k in ('open', 'high', 'low', 'close', 'volume'))
        if None in (o, h, l, c, v):
            continue
        o, h, l, c, v = float(o), float(h), float(l), float(c), float(v)
        if min(o, h, l, c) <= 0 or v < 0 or h < max(o, c) or l > min(o, c):
            continue
        day = datetime.fromtimestamp(t, timezone.utc).date().isoformat()
        bars.append({'date': day, 'open': o, 'high': h, 'low': l, 'close': c, 'volume': v})
    return bars


def _spearman(a, b):
    if len(a) < 5:
        return None
    sa = pd.Series(a).rank()
    sb = pd.Series(b).rank()
    val = sa.corr(sb)
    return float(val) if pd.notna(val) and math.isfinite(val) else None


def _pearson(a, b):
    if len(a) < 5:
        return None
    val = pd.Series(a).corr(pd.Series(b))
    return float(val) if pd.notna(val) and math.isfinite(val) else None


class LGBMAlphaEngine:
    def __init__(self, model_dir=MODEL_DIR):
        self.model_dir = Path(model_dir)
        self.model_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._boosters = {}
        self._meta = {}
        self.train_state = {'running': False, 'market': None, 'stage': 'idle', 'progress': 0, 'total': 0, 'error': None, 'updatedAt': None}
        self._load_existing()

    def _model_path(self, market):
        return self.model_dir / f'lgbm_alpha158_{market.upper()}.txt'

    def _meta_path(self, market):
        return self.model_dir / f'lgbm_alpha158_{market.upper()}.meta.json'

    def _load_existing(self):
        for m in ('CN', 'HK', 'US'):
            mp = self._model_path(m)
            jp = self._meta_path(m)
            if mp.exists() and jp.exists():
                try:
                    self._boosters[m] = lgb.Booster(model_file=str(mp))
                    self._meta[m] = json.loads(jp.read_text(encoding='utf-8'))
                except Exception:
                    pass

    def status(self):
        markets = {}
        for m in ('CN', 'HK', 'US'):
            meta = self._meta.get(m)
            markets[m] = {
                'trained': m in self._boosters,
                'meta': meta,
            }
        return {
            'featureCount': len(FEATURE_NAMES),
            'featureSet': 'Alpha158 (Microsoft Qlib definition)',
            'markets': markets,
            'training': dict(self.train_state),
        }

    def train_market(self, market, horizon=5, extra_datasets=None, progress_cb=None):
        """Fetch real public daily bars, build Alpha158 dataset, train LightGBM with strict OOS split."""
        market = market.upper()
        if market not in MARKET_UNIVERSE:
            raise ValueError('市场必须为 CN、HK 或 US')
        tickers = list(MARKET_UNIVERSE[market])
        frames = []
        used_tickers = []
        total = len(tickers) + (len(extra_datasets) if extra_datasets else 0)
        done = 0

        def _report(stage, cur_done=None, cur_tot=None):
            if progress_cb:
                progress_cb(stage, done if cur_done is None else cur_done, total if cur_tot is None else cur_tot)

        short_h = max(1, min(2, horizon))
        max_h = max(horizon, short_h)
        full_data = None
        universe_total = None
        latest_items = None
        try:
            from full_market import build_full_market_dataset
            full_data = build_full_market_dataset(market, horizon=horizon, progress_cb=_report)
        except Exception as exc:
            print(f'[WARN] full_market dataset build failed for {market}, falling back to core universe: {exc}', flush=True)
            full_data = None

        if full_data is not None:
            all_df = full_data['panel']
            used_tickers = list(full_data['symbols'])
            universe_total = int(full_data.get('universeTotal') or len(used_tickers))
            latest_items = full_data.get('latestItems') or []
        else:
            # Fallback to representative universe when full universe directory is not exported yet
            cached_stocks = {}
            panel_cache = self.model_dir / 'panels' / f'{market}_5y.json'
            if panel_cache.exists():
                try:
                    if (time.time() - panel_cache.stat().st_mtime) / 3600.0 < 18:
                        cached_stocks = (json.loads(panel_cache.read_text(encoding='utf-8')).get('stocks') or {})
                except Exception:
                    cached_stocks = {}

            def _fetch_ticker(ticker):
                if ticker in cached_stocks and len(cached_stocks[ticker]) >= 120:
                    return ticker, cached_stocks[ticker]
                try:
                    bars = _fetch_yahoo_bars(ticker, range_str='5y', timeout=12)
                    return ticker, bars if len(bars) >= 120 else None
                except Exception:
                    return ticker, None

            _report(f'并发拉取 {market} 活跃股票池历史日线（{len(tickers)} 只）...')
            with ThreadPoolExecutor(max_workers=8) as pool:
                for ticker, bars in pool.map(_fetch_ticker, tickers):
                    done += 1
                    if done % 10 == 0:
                        _report(f'已处理 {market} 股票日线与 Alpha158 因子：{done}/{len(tickers)}')
                    if not bars:
                        continue
                    try:
                        df = bars_frame(bars)
                        feats = alpha158(df)
                        fwd_main = (df['close'].shift(-horizon) / df['close'] - 1.0).clip(-0.35, 0.35)
                        fwd_short = (df['close'].shift(-short_h) / df['close'] - 1.0).clip(-0.25, 0.25)
                        feats['__label_raw__'] = fwd_main
                        feats['__label_short__'] = fwd_short
                        feats['__symbol__'] = ticker
                        feats['__date__'] = df.index
                        valid = feats.iloc[60:].dropna(subset=['__label_raw__', '__label_short__'])
                        if len(valid) >= 40:
                            frames.append(valid)
                            used_tickers.append(ticker)
                    except Exception:
                        pass

            if extra_datasets:
                for sym, bars in extra_datasets:
                    _report(f'合并工作区数据集：{sym}')
                    try:
                        if len(bars) >= 120:
                            df = bars_frame(bars)
                            feats = alpha158(df)
                            fwd_main = (df['close'].shift(-horizon) / df['close'] - 1.0).clip(-0.35, 0.35)
                            fwd_short = (df['close'].shift(-short_h) / df['close'] - 1.0).clip(-0.25, 0.25)
                            feats['__label_raw__'] = fwd_main
                            feats['__label_short__'] = fwd_short
                            feats['__symbol__'] = sym
                            feats['__date__'] = df.index
                            valid = feats.iloc[60:].dropna(subset=['__label_raw__', '__label_short__'])
                            if len(valid) >= 40:
                                frames.append(valid)
                                used_tickers.append(sym)
                    except Exception:
                        pass
                    done += 1

            if len(frames) < 3:
                raise RuntimeError(f'{market} 可用真实训练股票不足（仅 {len(frames)} 只），请检查网络后重试')
            all_df = pd.concat(frames, ignore_index=True)

        _report(f'训练 {market} 全市场 LightGBM ({len(used_tickers)} 只股票)...')
        all_df = all_df.sort_values('__date__').reset_index(drop=True)
        # Drop sparse/zombie dates with too few active cross-sectional stocks so demeaning & chronological split stay clean
        min_cs = max(5, min(50, int(len(used_tickers) * 0.05)))
        date_counts = all_df.groupby('__date__')['__label_raw__'].transform('count')
        if int((date_counts >= min_cs).sum()) >= 500:
            all_df = all_df[date_counts >= min_cs].reset_index(drop=True)

        # Cross-sectional demeaned multi-horizon excess return target (2d + 5d blend, strictly same-date demean)
        cs_main = all_df['__label_raw__'] - all_df.groupby('__date__')['__label_raw__'].transform('mean')
        cs_short = all_df['__label_short__'] - all_df.groupby('__date__')['__label_short__'].transform('mean')
        all_df['__target__'] = (0.70 * cs_main + 0.30 * cs_short).astype(np.float32)

        # Sample-weighted chronological 80/20 split with strict `max_h` trading-day embargo
        per_date_n = all_df.groupby('__date__').size().sort_index()
        unique_dates = per_date_n.index.to_numpy()
        cum_share = per_date_n.cumsum().to_numpy() / float(len(all_df))
        split_idx = int(np.searchsorted(cum_share, 0.80))
        split_idx = max(max_h + 2, min(split_idx, len(unique_dates) - 3))
        embargo_idx = max(0, split_idx - max_h)
        train_cutoff = unique_dates[embargo_idx]
        val_start = unique_dates[split_idx]

        train_df = all_df[all_df['__date__'] <= train_cutoff]
        val_df = all_df[all_df['__date__'] >= val_start]

        X_train = train_df[FEATURE_NAMES].values.astype(np.float32)
        y_train = train_df['__target__'].values.astype(np.float32)
        X_val = val_df[FEATURE_NAMES].values.astype(np.float32)
        y_val_target = val_df['__target__'].values.astype(np.float32)
        y_val = val_df['__label_raw__'].values.astype(np.float32)

        dtrain = lgb.Dataset(X_train, label=y_train, feature_name=FEATURE_NAMES)
        dval = lgb.Dataset(X_val, label=y_val_target, feature_name=FEATURE_NAMES, reference=dtrain)

        params = {
            'objective': 'huber',
            'alpha': 0.03,
            'metric': 'huber',
            'learning_rate': 0.03,
            'num_leaves': 31,
            'max_depth': 6,
            'min_data_in_leaf': 60,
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
            num_boost_round=400,
            valid_sets=[dval],
            callbacks=[lgb.early_stopping(stopping_rounds=40, verbose=False)],
        )

        val_pred = booster.predict(X_val, num_iteration=booster.best_iteration)
        ic = _pearson(val_pred, y_val)
        rank_ic = _spearman(val_pred, y_val)
        dir_acc = float(np.mean((val_pred > 0) == (y_val > 0)))

        # Cross-sectional daily RankIC (standard Qlib evaluation metric)
        val_eval = pd.DataFrame({'date': val_df['__date__'].values, 'pred': val_pred, 'y': y_val})
        daily_ics = []
        top_rets, bot_rets = [], []
        for _, grp in val_eval.groupby('date'):
            if len(grp) >= 6:
                c = _spearman(grp['pred'].values, grp['y'].values)
                if c is not None:
                    daily_ics.append(c)
                k = max(1, len(grp) // 5)
                top_rets.append(float(grp.nlargest(k, 'pred')['y'].mean()))
                bot_rets.append(float(grp.nsmallest(k, 'pred')['y'].mean()))
        mean_daily_rank_ic = float(np.mean(daily_ics)) if daily_ics else rank_ic
        icir = (
            float(np.mean(daily_ics) / (np.std(daily_ics) + 1e-12))
            if len(daily_ics) >= 5 else None
        )
        top_minus_bot = float(np.mean(top_rets) - np.mean(bot_rets)) if top_rets else None

        gains = booster.feature_importance(importance_type='gain')
        top_idx = np.argsort(gains)[::-1][:12]
        total_gain = float(np.sum(gains)) + 1e-12
        top_features = [
            {'name': FEATURE_NAMES[i], 'gainShare': round(float(gains[i] / total_gain), 4)}
            for i in top_idx if gains[i] > 0
        ]

        # Generate full-market live cross-sectional ranking across ALL valid stocks in the market
        ranked_count = 0
        if latest_items:
            _report(f'生成 {market} 全市场 {len(latest_items)} 只股票横截面 AI 排名...')
            X_lat = np.vstack([it['x'] for it in latest_items]).astype(np.float32)
            preds_lat = booster.predict(X_lat, num_iteration=booster.best_iteration)
            pct_ranks = pd.Series(preds_lat).rank(pct=True).values
            ranked_list = []
            as_of_max = max((it['asOfDate'] for it in latest_items), default=str(pd.Timestamp(val_df['__date__'].max()).date()))
            for it, pr, rk_pct in zip(latest_items, preds_lat, pct_ranks):
                sc = round(float(rk_pct * 100.0), 2)
                ranked_list.append({
                    'ticker': it['symbol'],
                    'symbol': it['symbol'],
                    'name': it.get('name', it['symbol']),
                    'close': round(float(it['close']), 4),
                    'vol20': round(float(it['vol20']), 5),
                    'lgbmPred': round(float(pr), 6),
                    'gruPred': None,
                    'aiScore': sc,
                    'fundamentalScore': None,
                    'ensembleScore': sc,
                })
            ranked_list.sort(key=lambda x: (x['ensembleScore'], x['lgbmPred']), reverse=True)
            for idx_r, item in enumerate(ranked_list):
                item['rank'] = idx_r + 1
            top_k_default = 8
            top_slice = ranked_list[:top_k_default]
            inv_vols = {x['symbol']: 1.0 / max(0.008, float(x['vol20'] or 0.02)) for x in top_slice}
            inv_sum = sum(inv_vols.values()) or 1.0
            for item in ranked_list:
                item['targetWeight'] = round(inv_vols[item['symbol']] / inv_sum, 6) if item['symbol'] in inv_vols else 0.0
            ranked_count = len(ranked_list)
            rk_snapshot = {
                'market': market,
                'asOfDate': as_of_max,
                'generatedAt': datetime.now(timezone.utc).isoformat(),
                'weighting': 'inv_vol',
                'topK': top_k_default,
                'nDrop': 2,
                'universeScope': 'full_market',
                'totalRanked': ranked_count,
                'models': ['LightGBM-Alpha158-FullMarket'],
                'neutralized': True,
                'rankings': ranked_list,
            }
            (self.model_dir / f'rankings_{market}.json').write_text(json.dumps(rk_snapshot, ensure_ascii=False), encoding='utf-8')

        meta = {
            'market': market,
            'horizon': horizon,
            'trainedAt': datetime.now(timezone.utc).isoformat(),
            'symbolCount': len(used_tickers),
            'universeTotal': universe_total or len(used_tickers),
            'fullMarketRankedCount': ranked_count or len(used_tickers),
            'symbols': used_tickers[:200],
            'trainSamples': int(len(train_df)),
            'valSamples': int(len(val_df)),
            'trainPeriod': [str(pd.Timestamp(train_df['__date__'].min()).date()), str(pd.Timestamp(train_cutoff).date())],
            'valPeriod': [str(pd.Timestamp(val_start).date()), str(pd.Timestamp(val_df['__date__'].max()).date())],
            'bestIteration': int(booster.best_iteration or 0),
            'oosMetrics': {
                'ic': round(ic, 4) if ic is not None else None,
                'rankIc': round(rank_ic, 4) if rank_ic is not None else None,
                'dailyRankIc': round(mean_daily_rank_ic, 4) if mean_daily_rank_ic is not None else None,
                'rankIcir': round(icir, 4) if icir is not None else None,
                'directionalAccuracy': round(dir_acc, 4),
                'topMinusBottomReturn': round(top_minus_bot, 5) if top_minus_bot is not None else None,
            },
            'topFeatures': top_features,
            'note': '严格按时间切分（前80%训练并留出5日隔离期，后20%样本外验证）；历史样本外指标不保证未来实盘收益。',
        }

        mp = self._model_path(market)
        jp = self._meta_path(market)
        booster.save_model(str(mp))
        jp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
        with self._lock:
            self._boosters[market] = booster
            self._meta[market] = meta
        return meta

    def predict_series(self, market, bars):
        """Vectorized strictly causal Alpha158 + LightGBM prediction for every bar index."""
        market = market.upper()
        with self._lock:
            booster = self._boosters.get(market)
            meta = self._meta.get(market)
        if booster is None:
            return None, None, None
        df = bars_frame(bars)
        feats = alpha158(df)
        X = feats[FEATURE_NAMES].values.astype(np.float32)
        preds = booster.predict(X, num_iteration=booster.best_iteration)
        return preds, feats, meta

    def predict_latest(self, market, bars):
        if len(bars) < 65:
            raise ValueError('LightGBM Alpha158 推理至少需要 65 根历史日线（用于 60 日滚动因子预热）')
        preds, feats, meta = self.predict_series(market, bars)
        if preds is None:
            return None
        pred_ret = float(preds[-1])
        pred_ret = max(-0.35, min(0.35, pred_ret))
        score = max(0.0, min(100.0, 50.0 + math.tanh(pred_ret / 0.04) * 45.0))
        latest_row = feats.iloc[-1]
        top_signals = []
        for item in (meta.get('topFeatures') or [])[:8]:
            fname = item['name']
            val = latest_row.get(fname)
            top_signals.append({
                'name': fname,
                'value': round(float(val), 4) if pd.notna(val) and math.isfinite(float(val)) else None,
                'gainShare': item['gainShare'],
            })

        # Exact TreeSHAP local feature attribution on latest bar (`pred_contrib=True`)
        shap_drivers = []
        try:
            with self._lock:
                booster = self._boosters.get(market.upper())
            if booster is not None:
                x_last = feats[FEATURE_NAMES].iloc[-1:].values.astype(np.float32)
                contribs = booster.predict(x_last, num_iteration=booster.best_iteration, pred_contrib=True)[0]
                feat_contribs = contribs[:len(FEATURE_NAMES)]
                ranked_idx = np.argsort(np.abs(feat_contribs))[::-1][:6]
                for idx_f in ranked_idx:
                    c_val = float(feat_contribs[idx_f])
                    if abs(c_val) < 1e-6:
                        continue
                    fn = FEATURE_NAMES[idx_f]
                    fv = latest_row.get(fn)
                    shap_drivers.append({
                        'name': fn,
                        'label': _explain_factor_name(fn),
                        'value': round(float(fv), 4) if pd.notna(fv) and math.isfinite(float(fv)) else None,
                        # `shap` is the public contract consumed by the UI and
                        # documented in the Wave 4 interface.  Keep the older
                        # alias for callers that adopted the first draft.
                        'shap': round(c_val, 6),
                        'shapImpact': round(c_val, 6),
                        'direction': 'bullish' if c_val > 0 else 'bearish',
                    })
        except Exception:
            shap_drivers = []

        return {
            'model': f'LightGBM-Alpha158-{market.upper()}',
            'horizon': meta.get('horizon', 5),
            'expectedReturn': round(pred_ret, 6),
            'score': round(score, 2),
            'trainedAt': meta.get('trainedAt'),
            'oosMetrics': meta.get('oosMetrics'),
            'topFactorValues': top_signals,
            'shapDrivers': shap_drivers,
            '_feats': feats,
        }


def _explain_factor_name(fname):
    """Map Alpha158 feature codes to stable, human-readable Chinese labels.

    Training metadata from older model files may contain either the canonical
    ``ROC5`` spelling or Qlib-style ``roc_5`` names, so normalize separators
    and case before matching.  Longest-prefix matching prevents ``MAX`` and
    ``MIN`` from being incorrectly classified as the generic ``MA`` family.
    """
    raw_name = str(fname or '').strip()
    normalized = raw_name.upper().replace('_', '')
    prefixes = {
        'VSUMP': '成交量上行变化占比',
        'VSUMN': '成交量下行变化占比',
        'VSUMD': '主动放量净强度',
        'WVMA': '量价波动能量',
        'VSTD': '成交量波动率',
        'CORD': '量价变化一致性',
        'CNTP': '上涨K线占比',
        'CNTN': '下跌K线占比',
        'CNTD': '阴阳线胜率净差',
        'SUMP': '上涨动量占比',
        'SUMN': '下跌动量占比',
        'SUMD': '多空动量净强度',
        'IMAX': '区间最高点位置',
        'IMIN': '区间最低点位置',
        'IMXD': '高低点相对位置',
        'QTLU': '区间上分位价格',
        'QTLD': '区间下分位价格',
        'RANK': '区间价格分位',
        'ROC': '价格涨跌幅',
        'MA': '均线乖离度',
        'STD': '收益率波动率',
        'BETA': '趋势线性斜率',
        'RSQR': '趋势拟合优度R²',
        'RESI': '趋势回归残差',
        'MAX': '区间最高价距离',
        'MIN': '区间最低价距离',
        'RSV': '区间强弱分位(RSV)',
        'CORR': '量价相关性',
        'CORD': '量变价变一致性',
        'CNTD': '阴阳线胜率净差',
        'SUMD': '多空动量净强度',
        'VMA': '成交量均量比',
        'WVMA': '量价波动能量',
        'VSUMD': '主动放量净强度',
        'KMID': '日K实体多空力度',
        'KLEN': '日内振幅强度',
        'KUP': '上影线抛压比',
        'KLOW': '下影线承接比',
        'KSFT': '收盘重心偏移',
    }
    for pfx, desc in sorted(prefixes.items(), key=lambda item: len(item[0]), reverse=True):
        if normalized.startswith(pfx):
            win = normalized[len(pfx):]
            return f'{win}日{desc}' if win.isdigit() else desc
    return raw_name
