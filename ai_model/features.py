"""Alpha158 factor set, re-implemented with pandas from Microsoft Qlib's public definition.

Reference: https://github.com/microsoft/qlib  qlib/contrib/data/loader.py (Alpha158DL).
Only information available at the close of day t is used for row t. Labels look forward
and are produced separately; they are never used as features.
"""
import numpy as np
import pandas as pd

WINDOWS = (5, 10, 20, 30, 60)
EPS = 1e-12


def _rolling_slope_stats(close, d):
    """Rolling linear regression of close on time index 0..d-1 (Qlib Slope/Rsquare/Resi)."""
    t = pd.Series(np.arange(len(close), dtype=float), index=close.index)
    x_mean = (d - 1) / 2.0
    var_x = (d * d - 1) / 12.0
    sum_y = close.rolling(d).sum()
    sum_ty = (close * t).rolling(d).sum()
    start = t - (d - 1)
    sum_xy = sum_ty - start * sum_y  # sum over window of (local index) * y
    mean_y = sum_y / d
    cov = sum_xy / d - x_mean * mean_y
    slope = cov / var_x
    std_y = close.rolling(d).std(ddof=0)
    r = cov / (np.sqrt(var_x) * std_y + EPS)
    intercept = mean_y - slope * x_mean
    resi = close - (intercept + slope * (d - 1))
    return slope, r * r, resi


def _idx(series, d, fn):
    # Qlib IdxMax/IdxMin: 1-based position of the extreme inside the trailing window.
    return series.rolling(d).apply(lambda a: fn(a) + 1, raw=True)


def alpha158(df):
    """df: one stock, columns open/high/low/close/volume, ascending date index."""
    o, h, l, c, v = (df[k].astype(float) for k in ('open', 'high', 'low', 'close', 'volume'))
    f = {}
    rng = h - l + EPS
    f['KMID'] = (c - o) / o
    f['KLEN'] = (h - l) / o
    f['KMID2'] = (c - o) / rng
    f['KUP'] = (h - np.maximum(o, c)) / o
    f['KUP2'] = (h - np.maximum(o, c)) / rng
    f['KLOW'] = (np.minimum(o, c) - l) / o
    f['KLOW2'] = (np.minimum(o, c) - l) / rng
    f['KSFT'] = (2 * c - h - l) / o
    f['KSFT2'] = (2 * c - h - l) / rng
    f['OPEN0'] = o / c
    f['HIGH0'] = h / c
    f['LOW0'] = l / c
    # Public daily feeds do not provide VWAP; typical price is used as a documented proxy.
    f['VWAP0'] = ((h + l + c) / 3) / c
    prev = c.shift(1)
    diff = c - prev
    vdiff = v - v.shift(1)
    logv = np.log(v + 1)
    ret = c / prev
    vchg = np.log(v / v.shift(1).replace(0, np.nan) + 1)
    absret_v = (ret - 1).abs() * v
    for d in WINDOWS:
        f['ROC%d' % d] = c.shift(d) / c
        f['MA%d' % d] = c.rolling(d).mean() / c
        f['STD%d' % d] = c.rolling(d).std(ddof=0) / c
        slope, rsq, resi = _rolling_slope_stats(c, d)
        f['BETA%d' % d] = slope / c
        f['RSQR%d' % d] = rsq
        f['RESI%d' % d] = resi / c
        hmax, lmin = h.rolling(d).max(), l.rolling(d).min()
        f['MAX%d' % d] = hmax / c
        f['MIN%d' % d] = lmin / c
        f['QTLU%d' % d] = c.rolling(d).quantile(0.8) / c
        f['QTLD%d' % d] = c.rolling(d).quantile(0.2) / c
        f['RANK%d' % d] = c.rolling(d).rank(pct=True)
        f['RSV%d' % d] = (c - lmin) / (hmax - lmin + EPS)
        imax, imin = _idx(h, d, np.argmax), _idx(l, d, np.argmin)
        f['IMAX%d' % d] = imax / d
        f['IMIN%d' % d] = imin / d
        f['IMXD%d' % d] = (imax - imin) / d
        f['CORR%d' % d] = c.rolling(d).corr(logv)
        f['CORD%d' % d] = ret.rolling(d).corr(vchg)
        up, down = (diff > 0).astype(float), (diff < 0).astype(float)
        up[diff.isna()] = np.nan
        down[diff.isna()] = np.nan
        f['CNTP%d' % d] = up.rolling(d).mean()
        f['CNTN%d' % d] = down.rolling(d).mean()
        f['CNTD%d' % d] = f['CNTP%d' % d] - f['CNTN%d' % d]
        absum = diff.abs().rolling(d).sum() + EPS
        f['SUMP%d' % d] = diff.clip(lower=0).rolling(d).sum() / absum
        f['SUMN%d' % d] = (-diff).clip(lower=0).rolling(d).sum() / absum
        f['SUMD%d' % d] = f['SUMP%d' % d] - f['SUMN%d' % d]
        f['VMA%d' % d] = v.rolling(d).mean() / (v + EPS)
        f['VSTD%d' % d] = v.rolling(d).std(ddof=0) / (v + EPS)
        f['WVMA%d' % d] = absret_v.rolling(d).std(ddof=0) / (absret_v.rolling(d).mean() + EPS)
        vabs = vdiff.abs().rolling(d).sum() + EPS
        f['VSUMP%d' % d] = vdiff.clip(lower=0).rolling(d).sum() / vabs
        f['VSUMN%d' % d] = (-vdiff).clip(lower=0).rolling(d).sum() / vabs
        f['VSUMD%d' % d] = f['VSUMP%d' % d] - f['VSUMN%d' % d]
    out = pd.DataFrame(f, index=df.index)
    return out.replace([np.inf, -np.inf], np.nan)


FEATURE_NAMES = list(alpha158(pd.DataFrame({k: np.linspace(1, 2, 80) for k in ('open', 'high', 'low', 'close', 'volume')})).columns)
assert len(FEATURE_NAMES) == 158, len(FEATURE_NAMES)


def bars_frame(bars):
    df = pd.DataFrame(bars)
    df['date'] = pd.to_datetime(df['date'])
    df = df.sort_values('date').drop_duplicates('date').set_index('date')
    return df[['open', 'high', 'low', 'close', 'volume']].astype(float)


def leader_resonance_factors(bars, sector_avg_chg_pct=0.0, sector_up_ratio=0.5):
    """Strictly causal Turnover Surge + Sector Relative Strength alpha diagnostics (preserving 158 LightGBM columns)."""
    df = bars_frame(bars)
    if len(df) < 20:
        return {'volSurge5': 1.0, 'rs20': 0.0, 'sectorAlpha': 0.0}
    c = df['close']
    v = df['volume']
    vol5 = float(v.iloc[-5:].mean())
    vol20 = float(v.iloc[-20:].mean()) + EPS
    vol_surge = vol5 / vol20
    ret5_pct = float((c.iloc[-1] / (c.iloc[-6] + EPS) - 1.0) * 100.0) if len(c) >= 6 else 0.0
    rel_strength = ret5_pct - float(sector_avg_chg_pct)
    sec_alpha = (float(sector_avg_chg_pct) * 0.0008) + ((float(sector_up_ratio) - 0.5) * 0.004) + (0.002 if vol_surge >= 1.35 and rel_strength > 0 else 0.0)
    return {
        'volSurge5': round(vol_surge, 3),
        'ret5Pct': round(ret5_pct, 2),
        'relativeStrengthPct': round(rel_strength, 2),
        'sectorAlpha': round(max(-0.012, min(0.015, sec_alpha)), 5),
    }
