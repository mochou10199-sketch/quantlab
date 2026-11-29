"""Binance USDⓈ-M Perpetual Futures 7x24h Long/Short Pro Engine (Paper + Testnet + Mainnet).

Capabilities:
- Institutional Order-Flow & Whale Positioning (`/futures/data/topLongShortPositionRatio`,
  `/futures/data/takerlongshortRatio`, `/futures/data/openInterestHist`) + Kronos/LightGBM AI fusion
- Concentrated Top-K breakout offense (bidirectional LONG & SHORT with configurable 1x-50x leverage)
- Partial Scale-Out (50% profit lock at Target 1 + risk-free runner) & Floating-Profit Pyramiding
- Anti-Martingale dynamic streak sizing (hot-hand boost / consecutive-loss shield)
- Smart Conditional & OCO Sniper Orders + Panic Flatten nuclear button + Long/Short PnL attribution
- Strict Binance API compliance: `agent-` clientOrderIds, masked keys, SQLCipher storage, Mainnet `CONFIRM` gate.
"""
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import hmac
import json
import math
import secrets
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

from trade_analytics import analyze_futures_orders

MAINNET_BASE = 'https://fapi.binance.com'
TESTNET_BASE = 'https://demo-fapi.binance.com'
SKILL_USER_AGENT = 'binance-derivatives-trading-usds-futures/1.0.0 (Skill)'

FUTURES_UNIVERSE = {
    'BTCUSDT':  {'name': 'Bitcoin 永续',   'qtyStep': 0.001, 'minQty': 0.001, 'priceDec': 2},
    'ETHUSDT':  {'name': 'Ethereum 永续',  'qtyStep': 0.001, 'minQty': 0.005, 'priceDec': 2},
    'SOLUSDT':  {'name': 'Solana 永续',    'qtyStep': 0.1,   'minQty': 0.1,   'priceDec': 3},
    'BNBUSDT':  {'name': 'BNB 永续',       'qtyStep': 0.01,  'minQty': 0.01,  'priceDec': 2},
    'XRPUSDT':  {'name': 'XRP 永续',       'qtyStep': 0.1,   'minQty': 1.0,   'priceDec': 4},
    'DOGEUSDT': {'name': 'Dogecoin 永续',  'qtyStep': 1.0,   'minQty': 10.0,  'priceDec': 5},
    'SUIUSDT':  {'name': 'Sui 永续',       'qtyStep': 0.1,   'minQty': 1.0,   'priceDec': 4},
    'AVAXUSDT': {'name': 'Avalanche 永续', 'qtyStep': 0.1,   'minQty': 0.1,   'priceDec': 3},
    'LINKUSDT': {'name': 'Chainlink 永续', 'qtyStep': 0.01,  'minQty': 0.1,   'priceDec': 3},
    'AAVEUSDT': {'name': 'Aave 永续',      'qtyStep': 0.01,  'minQty': 0.05,  'priceDec': 2},
    'WIFUSDT':  {'name': 'dogwifhat 永续', 'qtyStep': 0.1,   'minQty': 1.0,   'priceDec': 4},
    '1000PEPEUSDT': {'name': '1000PEPE 永续', 'qtyStep': 1.0, 'minQty': 100.0, 'priceDec': 6},
}

FUTURES_DEFAULTS = {
    'interval': '15m',
    'entryScore': 66.0,
    'marginPct': 35.0,
    'reservePct': 15.0,
    'maxPositions': 2,
    'stopLossRoePct': 6.0,
    'atrStopMult': 1.6,
    'trailingMult': 1.8,
    'pyramidEnabled': True,
    'scaleOutEnabled': True,
    'allowShort': True,
    'volTargetEnabled': True,
    'exchangeHardStopEnabled': True,
    'executionStyle': 'taker_instant',
    'maxDrawdownPct': 22.0,
    'dailyLossPct': 10.0,
    'intervalSeconds': 15,
    'takerFeeBps': 4.0,
    'makerFeeBps': 1.5,
}

FUTURES_LIMITS = {
    'entryScore': (52.0, 92.0),
    'marginPct': (5.0, 60.0),
    'reservePct': (5.0, 80.0),
    'maxPositions': (1, 6),
    'stopLossRoePct': (2.0, 25.0),
    'atrStopMult': (0.8, 4.0),
    'trailingMult': (1.0, 5.0),
    'maxDrawdownPct': (5.0, 50.0),
    'dailyLossPct': (2.0, 30.0),
    'intervalSeconds': (10, 600),
    'takerFeeBps': (0.0, 30.0),
    'makerFeeBps': (0.0, 20.0),
}

STAT_ARB_UNIVERSE = [
    ('BTCUSDT', 'ETHUSDT'),
    ('SOLUSDT', 'SUIUSDT'),
    ('AVAXUSDT', 'LINKUSDT'),
    ('DOGEUSDT', '1000PEPEUSDT'),
    ('BNBUSDT', 'ETHUSDT'),
    ('AAVEUSDT', 'LINKUSDT'),
]


def compute_vol_targeted_leverage(base_leverage, atr_pct, target_atr=0.012, max_cap=50):
    """Normalize per-contract leverage by real-time ATR% so 1-ATR ROE risk stays constant across majors & memes."""
    base = max(1, int(base_leverage or 5))
    if not atr_pct or atr_pct <= 0:
        return min(max_cap, base)
    raw = base * (float(target_atr) / max(0.0035, float(atr_pct)))
    upper = min(max_cap, max(base, int(round(base * 1.5))))
    return max(1, min(upper, int(round(raw))))


def iso_now():
    return datetime.now(timezone.utc).isoformat()


def make_client_order_id():
    alphabet = string.ascii_letters + string.digits
    return 'agent-' + ''.join(secrets.choice(alphabet) for _ in range(18))


def mask_api_key(key):
    key = str(key or '')
    if len(key) <= 9:
        return key[:2] + '...' + key[-2:] if len(key) >= 4 else '***'
    return f'{key[:5]}...{key[-4:]}'


def mask_secret(secret):
    secret = str(secret or '')
    return f'***...{secret[-5:]}' if len(secret) >= 5 else '***'


def round_step(qty, step):
    if step <= 0:
        return qty
    decimals = max(0, int(round(-math.log10(step)))) if step < 1 else 0
    floored = math.floor((qty + 1e-12) / step) * step
    return round(floored, decimals)


def _ema(values, span):
    if not values:
        return []
    alpha = 2.0 / (span + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(alpha * v + (1.0 - alpha) * out[-1])
    return out


def evaluate_futures_bars(symbol, bars, funding_rate=0.0, flow=None, ai_pred=None, htf_trend=None, obi_info=None):
    """Strictly causal bidirectional (LONG / SHORT) evaluator fusing price, 4h MTF, whale flow, L2 OBI & Kronos AI."""
    if not bars or len(bars) < 35:
        return {
            'symbol': symbol,
            'direction': 'NEUTRAL',
            'score': 50.0,
            'atrPct': 0.015,
            'stopDistPct': 0.02,
            'pyramidTriggerPct': 0.022,
            'ema10': None,
            'ema20': None,
            'volRatio': 1.0,
            'flow': flow or {},
            'reason': 'K 线样本不足',
        }
    closes = [float(b['close']) for b in bars]
    highs = [float(b['high']) for b in bars]
    lows = [float(b['low']) for b in bars]
    vols = [float(b['volume']) for b in bars]
    price = closes[-1]

    ema10 = _ema(closes, 10)[-1]
    ema20 = _ema(closes, 20)[-1]
    ema55 = _ema(closes, min(55, len(closes)))[-1]

    trs = []
    for i in range(max(1, len(bars) - 14), len(bars)):
        c_prev = closes[i - 1]
        if c_prev > 0:
            trs.append(max(highs[i] - lows[i], abs(highs[i] - c_prev), abs(lows[i] - c_prev)) / c_prev)
    atr_pct = sum(trs) / len(trs) if trs else 0.012
    atr_pct = max(0.003, min(0.12, atr_pct))

    prev_high20 = max(highs[-21:-1]) if len(highs) >= 21 else max(highs[:-1])
    prev_low20 = min(lows[-21:-1]) if len(lows) >= 21 else min(lows[:-1])

    avg_vol20 = (sum(vols[-21:-1]) / 20.0) if len(vols) >= 21 else (sum(vols) / max(1, len(vols)))
    vol_ratio = vols[-1] / max(1e-9, avg_vol20)

    ret3 = price / closes[-4] - 1.0 if len(closes) >= 4 else 0.0
    ret12 = price / closes[-13] - 1.0 if len(closes) >= 13 else 0.0

    norm_ret3 = ret3 / max(0.004, atr_pct * 1.7)
    norm_ret12 = ret12 / max(0.008, atr_pct * 3.4)

    long_pts = 50.0
    short_pts = 50.0
    reasons = []

    if price > ema10 > ema20:
        long_pts += 12.0
        if ema20 > ema55:
            long_pts += 6.0
    elif price < ema10 < ema20:
        short_pts += 12.0
        if ema20 < ema55:
            short_pts += 6.0

    if price >= prev_high20:
        long_pts += 14.0
        reasons.append('突破20周期高点')
    elif price >= prev_high20 * 0.994 and ret3 > 0:
        long_pts += 7.0
        reasons.append('逼近20周期压力位')

    if price <= prev_low20:
        short_pts += 14.0
        reasons.append('跌破20周期低点')
    elif price <= prev_low20 * 1.006 and ret3 < 0:
        short_pts += 7.0
        reasons.append('逼近20周期破位线')

    if norm_ret3 > 0.35:
        long_pts += min(12.0, norm_ret3 * 7.5)
    elif norm_ret3 < -0.35:
        short_pts += min(12.0, abs(norm_ret3) * 7.5)

    if norm_ret12 > 0.4:
        long_pts += min(8.0, norm_ret12 * 4.5)
    elif norm_ret12 < -0.4:
        short_pts += min(8.0, abs(norm_ret12) * 4.5)

    if vol_ratio >= 1.35:
        boost = min(8.0, (vol_ratio - 1.0) * 5.0)
        if ret3 >= 0:
            long_pts += boost
            reasons.append(f'放量 {vol_ratio:.1f}x 点火')
        else:
            short_pts += boost
            reasons.append(f'放量 {vol_ratio:.1f}x 下杀')

    squeeze_type = None
    oi_chg_val = float((flow or {}).get('oiChangePct') or 0.0)
    taker_val = float((flow or {}).get('takerBuySellRatio') or 1.0)
    top_val = float((flow or {}).get('topPositionRatio') or 1.0)

    # Liquidation Cascade / Squeeze Hunter (Extreme Funding + OI/Flow Breakout)
    if funding_rate <= -0.00025 and (oi_chg_val >= 1.0 or vol_ratio >= 1.5) and (price >= prev_high20 * 0.996 or taker_val >= 1.14):
        squeeze_type = 'SHORT_SQUEEZE'
        long_pts += 8.5
        reasons.append(f'🔥负费率轧空狙击({funding_rate*100:.3f}%)')
    elif funding_rate >= 0.00045 and (oi_chg_val >= 1.0 or top_val >= 1.45) and (price <= prev_low20 * 1.004 or ret3 <= -0.008):
        squeeze_type = 'LONG_SQUEEZE'
        short_pts += 8.5
        reasons.append(f'🩸高费率多杀多狙击(+{funding_rate*100:.3f}%)')
    elif funding_rate <= -0.0002 and long_pts > 56:
        long_pts += 4.5
        reasons.append('负费率逼空')
    elif funding_rate >= 0.0004 and short_pts > 56:
        short_pts += 4.5
        reasons.append('高费率拥挤')

    # Whale & Order-Flow Institutional Factors (Top Trader L/S Ratio + Taker Buy/Sell + OI Delta)
    if flow:
        top_r = flow.get('topPositionRatio')
        taker_r = flow.get('takerBuySellRatio')
        oi_chg = flow.get('oiChangePct')
        if taker_r is not None and taker_r >= 1.14:
            long_pts += 5.5
            reasons.append(f'主动买盘吃单 {taker_r:.2f}x')
        elif taker_r is not None and taker_r <= 0.88:
            short_pts += 5.5
            reasons.append(f'主动卖盘砸盘 {taker_r:.2f}x')
        if top_r is not None and top_r >= 1.25 and ret3 >= 0:
            long_pts += 4.0
            reasons.append(f'大户多空比 {top_r:.2f}')
        elif top_r is not None and top_r <= 0.92 and ret3 <= 0:
            short_pts += 4.0
            reasons.append(f'大户偏空 {top_r:.2f}')
        if oi_chg is not None and oi_chg >= 0.8:
            if ret3 >= 0:
                long_pts += 4.0
                reasons.append(f'OI增仓 +{oi_chg:.1f}%')
            else:
                short_pts += 4.0
                reasons.append(f'空头增仓 +{oi_chg:.1f}%')

    # Local Kronos + LightGBM Time-Series Foundation Model Resonance
    if ai_pred and isinstance(ai_pred, dict):
        f_ret = float(ai_pred.get('fusedReturn') or 0.0)
        if ai_pred.get('direction') == 'up' and f_ret >= 0.003:
            long_pts += 6.5
            reasons.append(f'Kronos AI看涨({f_ret*100:+.1f}%)')
        elif ai_pred.get('direction') == 'down' and f_ret <= -0.003:
            short_pts += 6.5
            reasons.append(f'Kronos AI看跌({f_ret*100:+.1f}%)')

    # Higher-Timeframe (4h) Trend Anchor: boost aligned trades, dampen counter-trend whipsaws
    if htf_trend == 'BULL':
        long_pts += 6.0
        short_pts -= 5.0
        reasons.append('4h大趋势多头共振')
    elif htf_trend == 'BEAR':
        short_pts += 6.0
        long_pts -= 5.0
        reasons.append('4h大趋势空头共振')

    # L2 Order Book Microstructure Imbalance (OBI Bid/Ask Walls)
    obi_val = (obi_info or {}).get('obi')
    if obi_val is not None:
        obi_f = float(obi_val)
        if obi_f >= 0.20:
            long_pts += 4.5
            reasons.append(f'L2买墙托底(OBI {obi_f:+.2f})')
        elif obi_f <= -0.20:
            short_pts += 4.5
            reasons.append(f'L2卖墙压制(OBI {obi_f:+.2f})')

    if long_pts >= short_pts and long_pts >= 56.0:
        direction = 'LONG'
        score = min(99.0, round(long_pts, 1))
        if not reasons:
            reasons.append('均线多头顺势推进')
    elif short_pts > long_pts and short_pts >= 56.0:
        direction = 'SHORT'
        score = min(99.0, round(short_pts, 1))
        if not reasons:
            reasons.append('均线空头破位加速')
    else:
        direction = 'NEUTRAL'
        score = round(max(long_pts, short_pts), 1)
        reasons.append('多空震荡观望')

    return {
        'symbol': symbol,
        'price': price,
        'direction': direction,
        'score': score,
        'atrPct': round(atr_pct, 5),
        'stopDistPct': round(min(0.05, max(0.007, 1.6 * atr_pct)), 5),
        'pyramidTriggerPct': round(max(0.012, 1.5 * atr_pct), 5),
        'ema10': round(ema10, 6),
        'ema20': round(ema20, 6),
        'ema55': round(ema55, 6),
        'volRatio': round(vol_ratio, 2),
        'ret3Pct': round(ret3 * 100.0, 2),
        'ret12Pct': round(ret12 * 100.0, 2),
        'flow': flow or {},
        'obi': obi_info or {},
        'htfTrend': htf_trend,
        'squeezeType': squeeze_type,
        'fundingRate': round(float(funding_rate or 0.0), 6),
        'aiFusedReturn': ai_pred.get('fusedReturn') if isinstance(ai_pred, dict) else None,
        'reason': ' · '.join(reasons),
    }


def scan_funding_carry(live_map):
    """Scan Delta-Neutral Funding Rate Harvest opportunities (Short high-positive-funding / Long low-funding hedge)."""
    if not live_map:
        return []
    items = [v for v in live_map.values() if isinstance(v, dict) and v.get('markPrice', 0) > 0]
    if len(items) < 2:
        return []
    majors = [live_map[m] for m in ('BTCUSDT', 'ETHUSDT', 'BNBUSDT') if m in live_map and live_map[m].get('markPrice', 0) > 0]
    hedge_pool = majors or items
    out = []
    for it in items:
        sym = it['symbol']
        fr = float(it.get('fundingRate') or 0.0)
        if fr >= 0.00010:
            hedge = min((h for h in hedge_pool if h['symbol'] != sym), key=lambda x: float(x.get('fundingRate') or 0.0), default=None)
            if not hedge:
                continue
            net_8h = fr - float(hedge.get('fundingRate') or 0.0)
            ann_pct = net_8h * 3.0 * 365.0 * 100.0
            if ann_pct >= 8.0:
                out.append({
                    'strategyType': 'funding_carry',
                    'legASymbol': sym,
                    'legASide': 'SHORT',
                    'legAFundingPct': round(fr * 100.0, 4),
                    'legBSymbol': hedge['symbol'],
                    'legBSide': 'LONG',
                    'legBFundingPct': round(float(hedge.get('fundingRate') or 0.0) * 100.0, 4),
                    'net8hYieldPct': round(net_8h * 100.0, 4),
                    'annualizedYieldPct': round(ann_pct, 2),
                    'summary': f'做空高费率 {sym} (+{fr*100:.4f}%/8h) + 对冲做多 {hedge["symbol"]} → 净年化收租 +{ann_pct:.1f}%',
                })
        elif fr <= -0.00015:
            hedge = max((h for h in hedge_pool if h['symbol'] != sym), key=lambda x: float(x.get('fundingRate') or 0.0), default=None)
            if not hedge:
                continue
            net_8h = float(hedge.get('fundingRate') or 0.0) - fr
            ann_pct = net_8h * 3.0 * 365.0 * 100.0
            if ann_pct >= 10.0:
                out.append({
                    'strategyType': 'funding_carry',
                    'legASymbol': sym,
                    'legASide': 'LONG',
                    'legAFundingPct': round(fr * 100.0, 4),
                    'legBSymbol': hedge['symbol'],
                    'legBSide': 'SHORT',
                    'legBFundingPct': round(float(hedge.get('fundingRate') or 0.0) * 100.0, 4),
                    'net8hYieldPct': round(net_8h * 100.0, 4),
                    'annualizedYieldPct': round(ann_pct, 2),
                    'summary': f'做多负费率 {sym} ({fr*100:.4f}%/8h) + 对冲做空 {hedge["symbol"]} → 净年化收租 +{ann_pct:.1f}%',
                })
    out.sort(key=lambda x: x['annualizedYieldPct'], reverse=True)
    return out[:8]


def evaluate_pair_cointegration(sym_a, bars_a, sym_b, bars_b):
    """Strictly causal log-price OLS spread, correlation, half-life & Z-score evaluator for Statistical Arbitrage."""
    map_a = {b['date'][:16]: float(b['close']) for b in (bars_a or []) if float(b.get('close') or 0) > 0}
    map_b = {b['date'][:16]: float(b['close']) for b in (bars_b or []) if float(b.get('close') or 0) > 0}
    common = sorted(set(map_a.keys()) & set(map_b.keys()))[-60:]
    if len(common) < 30:
        return None
    xs = [math.log(map_a[d]) for d in common]
    ys = [math.log(map_b[d]) for d in common]
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 1e-12 or vy <= 1e-12:
        return None
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    corr = cov / math.sqrt(vx * vy)
    beta = cov / vy
    alpha = mx - beta * my
    spread = [x - alpha - beta * y for x, y in zip(xs, ys)]
    s_mean = sum(spread) / len(spread)
    s_std = math.sqrt(sum((s - s_mean) ** 2 for s in spread) / max(1, len(spread)))
    if s_std <= 1e-9:
        return None
    z_now = (spread[-1] - s_mean) / s_std

    # Estimate AR(1) mean-reversion half-life: ds_t = lambda * s_{t-1}
    s_lag = spread[:-1]
    ds = [spread[i] - spread[i - 1] for i in range(1, len(spread))]
    m_lag = sum(s_lag) / len(s_lag)
    v_lag = sum((v - m_lag) ** 2 for v in s_lag)
    lam = sum((s_lag[i] - m_lag) * ds[i] for i in range(len(ds))) / max(1e-12, v_lag)
    half_life = round(-math.log(2.0) / lam, 1) if -0.95 < lam < -0.01 else 24.0

    signal = 'NEUTRAL'
    leg_a_side = 'NONE'
    leg_b_side = 'NONE'
    if corr >= 0.55 and z_now >= 1.8:
        signal = 'SHORT_A_LONG_B'
        leg_a_side = 'SHORT'
        leg_b_side = 'LONG'
    elif corr >= 0.55 and z_now <= -1.8:
        signal = 'LONG_A_SHORT_B'
        leg_a_side = 'LONG'
        leg_b_side = 'SHORT'

    return {
        'pair': f'{sym_a}/{sym_b}',
        'legASymbol': sym_a,
        'legBSymbol': sym_b,
        'legASide': leg_a_side,
        'legBSide': leg_b_side,
        'signal': signal,
        'zScore': round(z_now, 2),
        'correlation': round(corr, 3),
        'hedgeBeta': round(beta, 3),
        'halfLifeBars': min(99.0, max(1.0, half_life)),
        'priceA': round(math.exp(xs[-1]), 6),
        'priceB': round(math.exp(ys[-1]), 6),
    }


def _funding_slot_utc(now_dt=None):
    dt = now_dt or datetime.now(timezone.utc)
    slot_hour = (dt.hour // 8) * 8
    return f'{dt.strftime("%Y-%m-%d")}-H{slot_hour:02d}'


def compute_btc_macro_gate(btc_item):
    """Evaluate BTCUSDT lead-lag macro gate to protect altcoin longs during BTC cascades & boost aligned shorts."""
    if not btc_item or not isinstance(btc_item, dict):
        return {'regime': 'BTC_NEUTRAL', 'allowAltLong': True, 'allowAltShort': True, 'shortBoost': 0.0, 'longBoost': 0.0, 'summary': 'BTC 中性震荡'}
    sig = btc_item.get('signal') or {}
    ret3 = float(sig.get('ret3Pct') or 0.0)
    htf = sig.get('htfTrend')
    d = sig.get('direction', 'NEUTRAL')
    taker = float((sig.get('flow') or {}).get('takerBuySellRatio') or 1.0)
    if (d == 'SHORT' and float(sig.get('score') or 50) >= 65.0) or ret3 <= -1.2 or (htf == 'BEAR' and taker <= 0.88):
        return {
            'regime': 'BTC_DUMP_ALERT',
            'allowAltLong': False,
            'allowAltShort': True,
            'shortBoost': 4.0,
            'longBoost': -6.0,
            'btcPrice': btc_item.get('markPrice'),
            'btcRet3Pct': ret3,
            'summary': f'⚠️ BTC 破位下杀预警 ({ret3:+.2f}%) · 拦截山寨接飞刀多单，优先做空狩猎',
        }
    if (d == 'LONG' and float(sig.get('score') or 50) >= 68.0 and ret3 >= 0.8) or sig.get('squeezeType') == 'SHORT_SQUEEZE':
        return {
            'regime': 'BTC_SQUEEZE_PUMP',
            'allowAltLong': True,
            'allowAltShort': False,
            'shortBoost': -5.0,
            'longBoost': 3.5,
            'btcPrice': btc_item.get('markPrice'),
            'btcRet3Pct': ret3,
            'summary': f'🚀 BTC 领涨冲锋 ({ret3:+.2f}%) · 拦截逆势摸顶空单，多头火力全开',
        }
    return {
        'regime': 'BTC_BULL_DRIVE' if d == 'LONG' else 'BTC_NEUTRAL',
        'allowAltLong': True,
        'allowAltShort': True,
        'shortBoost': 0.0,
        'longBoost': 1.5 if d == 'LONG' else 0.0,
        'btcPrice': btc_item.get('markPrice'),
        'btcRet3Pct': ret3,
        'summary': f'BTC 龙头常态运行 ({ret3:+.2f}%) · 多空双向自由博弈',
    }


def simulate_futures_backtest(symbol, bars, leverage=5, initial_balance=10000.0, config=None):
    """Strictly causal bar-by-bar USDⓈ-M Perpetual Futures backtester (LONG & SHORT + Pyramid + Scale-Out + Liquidation)."""
    if symbol not in FUTURES_UNIVERSE:
        raise ValueError(f'不支持的合约标的：{symbol}')
    if not bars or len(bars) < 50:
        raise ValueError('历史 K 线不足 50 根，无法回测')
    spec = FUTURES_UNIVERSE[symbol]
    cfg = {**FUTURES_DEFAULTS, **(config or {})}
    lev = max(1, min(50, int(leverage or 5)))
    fee_rate = float(cfg.get('takerFeeBps', 4.0)) / 10000.0
    slip_rate = 0.0003

    wallet = float(initial_balance)
    peak_eq = wallet
    max_dd = 0.0
    liquidations = 0
    pos = None  # dict(side, qty, entry, margin, peak, pyramids, scaled)
    orders_chron = []
    trades_log = []
    curve = []
    first_close = float(bars[35]['close'])

    def _liq_px(side, entry):
        mmr = 0.005
        return max(0.0, entry * (1.0 - 1.0 / lev + mmr)) if side == 'LONG' else entry * (1.0 + 1.0 / lev - mmr)

    for i in range(35, len(bars) - 1):
        hist = bars[:i + 1]
        nxt = bars[i + 1]
        open_nxt = float(nxt['open'])
        high_nxt = float(nxt['high'])
        low_nxt = float(nxt['low'])
        close_nxt = float(nxt['close'])

        sig = evaluate_futures_bars(symbol, hist)
        atr = float(sig.get('atrPct') or 0.015)

        # Intrabar liquidation check on held position during bar i+1
        if pos is not None:
            liq = _liq_px(pos['side'], pos['entry'])
            hit_liq = (pos['side'] == 'LONG' and low_nxt <= liq) or (pos['side'] == 'SHORT' and high_nxt >= liq)
            if hit_liq:
                loss = pos['margin']
                fee = liq * pos['qty'] * fee_rate
                wallet = max(0.0, wallet - loss - fee)
                liquidations += 1
                orders_chron.append({'symbol': symbol, 'side': 'SELL' if pos['side'] == 'LONG' else 'BUY', 'position_side': pos['side'], 'reduce_only': 1, 'quantity': pos['qty'], 'price': liq, 'fee': fee, 'realized_pnl': -loss})
                trades_log.append({'date': nxt['date'], 'action': 'LIQUIDATION', 'side': pos['side'], 'quantity': pos['qty'], 'price': round(liq, spec['priceDec']), 'netPnl': round(-loss - fee, 2), 'reason': '⚠️ 盘中触及强平价爆仓'})
                pos = None

        # Execute close / scale-out / pyramid / entry at next bar open based on bar i close signal
        if pos is not None:
            cur_c = float(hist[-1]['close'])
            is_long = pos['side'] == 'LONG'
            pos['peak'] = max(pos['peak'], cur_c) if is_long else min(pos['peak'], cur_c)
            move = (cur_c / pos['entry'] - 1.0) if is_long else (pos['entry'] / cur_c - 1.0)
            pk_move = (pos['peak'] / pos['entry'] - 1.0) if is_long else (pos['entry'] / pos['peak'] - 1.0)
            pullback = (pos['peak'] - cur_c) / pos['peak'] if is_long else (cur_c - pos['peak']) / pos['peak']
            roe_pct = move * lev * 100.0
            hard_stop = float(cfg['atrStopMult']) * atr
            trail_stop = min(float(cfg['trailingMult']) * atr, 1.2 * atr if pk_move >= 3.0 * atr else 9.0)

            close_reason = None
            if roe_pct <= -float(cfg['stopLossRoePct']):
                close_reason = f'冷血硬止损 (-{cfg["stopLossRoePct"]}% ROE)'
            elif move <= -hard_stop:
                close_reason = 'ATR 破位冷血砍仓'
            elif pk_move >= 1.4 * atr and pullback >= trail_stop:
                close_reason = '棘轮移动锁利离场'
            elif pos['scaled'] and move <= 0.0025:
                close_reason = '半仓止盈后保本护盾离场'
            elif pk_move >= 1.3 * atr and move <= 0.0015:
                close_reason = '浮盈保本护盾离场'
            elif sig['direction'] not in ('NEUTRAL', pos['side']) and sig['score'] >= float(cfg['entryScore']):
                close_reason = f'趋势反转平仓 ({sig["direction"]})'

            if close_reason:
                fill_p = open_nxt * (1.0 - slip_rate if is_long else 1.0 + slip_rate)
                mult = 1.0 if is_long else -1.0
                pnl = (fill_p - pos['entry']) * pos['qty'] * mult
                fee = fill_p * pos['qty'] * fee_rate
                wallet = max(0.0, wallet + pnl - fee)
                orders_chron.append({'symbol': symbol, 'side': 'SELL' if is_long else 'BUY', 'position_side': pos['side'], 'reduce_only': 1, 'quantity': pos['qty'], 'price': fill_p, 'fee': fee, 'realized_pnl': pnl})
                trades_log.append({'date': nxt['date'], 'action': 'CLOSE', 'side': pos['side'], 'quantity': pos['qty'], 'price': round(fill_p, spec['priceDec']), 'netPnl': round(pnl - fee, 2), 'reason': close_reason})
                pos = None
            elif cfg.get('scaleOutEnabled', True) and not pos['scaled'] and move >= max(0.022, 2.2 * atr):
                half_q = round_step(pos['qty'] * 0.5, spec['qtyStep'])
                if half_q >= spec['minQty'] and (pos['qty'] - half_q) >= spec['minQty']:
                    fill_p = open_nxt * (1.0 - slip_rate if is_long else 1.0 + slip_rate)
                    mult = 1.0 if is_long else -1.0
                    pnl = (fill_p - pos['entry']) * half_q * mult
                    fee = fill_p * half_q * fee_rate
                    wallet = max(0.0, wallet + pnl - fee)
                    pos['margin'] *= (pos['qty'] - half_q) / pos['qty']
                    pos['qty'] = round(pos['qty'] - half_q, 6)
                    pos['scaled'] = True
                    orders_chron.append({'symbol': symbol, 'side': 'SELL' if is_long else 'BUY', 'position_side': pos['side'], 'reduce_only': 1, 'quantity': half_q, 'price': fill_p, 'fee': fee, 'realized_pnl': pnl})
                    trades_log.append({'date': nxt['date'], 'action': 'REDUCE_HALF', 'side': pos['side'], 'quantity': half_q, 'price': round(fill_p, spec['priceDec']), 'netPnl': round(pnl - fee, 2), 'reason': '💰 阶梯减半仓锁利'})
            elif cfg.get('pyramidEnabled', True) and pos['pyramids'] < 1 and move >= max(0.012, 1.5 * atr) and sig['direction'] == pos['side']:
                add_m = min(pos['margin'] * 0.45, max(0.0, wallet - pos['margin'] - wallet * float(cfg['reservePct']) / 100.0))
                fill_p = open_nxt * (1.0 + slip_rate if is_long else 1.0 - slip_rate)
                add_q = round_step((add_m * lev) / fill_p, spec['qtyStep'])
                if add_q >= spec['minQty']:
                    fee = add_q * fill_p * fee_rate
                    wallet = max(0.0, wallet - fee)
                    tot_q = pos['qty'] + add_q
                    pos['entry'] = (pos['entry'] * pos['qty'] + fill_p * add_q) / tot_q
                    pos['qty'] = round(tot_q, 6)
                    pos['margin'] += (add_q * fill_p) / lev
                    pos['pyramids'] += 1
                    orders_chron.append({'symbol': symbol, 'side': 'BUY' if is_long else 'SELL', 'position_side': pos['side'], 'reduce_only': 0, 'quantity': add_q, 'price': fill_p, 'fee': fee, 'realized_pnl': 0.0})
                    trades_log.append({'date': nxt['date'], 'action': 'PYRAMID', 'side': pos['side'], 'quantity': add_q, 'price': round(fill_p, spec['priceDec']), 'netPnl': None, 'reason': '⚡ 浮盈顺势滚仓加码'})

        if pos is None and wallet >= 20.0 and sig['direction'] != 'NEUTRAL' and sig['score'] >= float(cfg['entryScore']):
            d = sig['direction']
            if d == 'LONG' or cfg.get('allowShort', True):
                streak_m = analyze_futures_orders(orders_chron, initial_balance)['sizing']['multiplier']
                alloc_m = min(wallet * float(cfg['marginPct']) / 100.0 * streak_m, wallet * (1.0 - float(cfg['reservePct']) / 100.0))
                fill_p = open_nxt * (1.0 + slip_rate if d == 'LONG' else 1.0 - slip_rate)
                qty = round_step((alloc_m * lev) / fill_p, spec['qtyStep'])
                if qty >= spec['minQty']:
                    fee = qty * fill_p * fee_rate
                    wallet = max(0.0, wallet - fee)
                    pos = {'side': d, 'qty': qty, 'entry': fill_p, 'margin': (qty * fill_p) / lev, 'peak': fill_p, 'pyramids': 0, 'scaled': False}
                    orders_chron.append({'symbol': symbol, 'side': 'BUY' if d == 'LONG' else 'SELL', 'position_side': d, 'reduce_only': 0, 'quantity': qty, 'price': fill_p, 'fee': fee, 'realized_pnl': 0.0})
                    trades_log.append({'date': nxt['date'], 'action': 'OPEN_' + d, 'side': d, 'quantity': qty, 'price': round(fill_p, spec['priceDec']), 'netPnl': None, 'reason': f'⚡ 点火开{"多" if d=="LONG" else "空"} ({sig["score"]}分)'})

        upnl = 0.0
        if pos is not None:
            mult = 1.0 if pos['side'] == 'LONG' else -1.0
            upnl = (close_nxt - pos['entry']) * pos['qty'] * mult
        eq = max(0.0, wallet + upnl)
        peak_eq = max(peak_eq, eq)
        if peak_eq > 0:
            max_dd = max(max_dd, (peak_eq - eq) / peak_eq)
        curve.append({
            'date': nxt['date'][:16].replace('T', ' '),
            'equity': round(eq, 2),
            'benchmark': round(initial_balance * (close_nxt / first_close), 2),
        })

    final_eq = curve[-1]['equity'] if curve else initial_balance
    bench_eq = curve[-1]['benchmark'] if curve else initial_balance
    return {
        'symbol': symbol,
        'barCount': len(bars),
        'leverage': lev,
        'initialBalance': initial_balance,
        'finalEquity': final_eq,
        'totalReturnPct': round((final_eq / initial_balance - 1.0) * 100.0, 2),
        'benchmarkReturnPct': round((bench_eq / initial_balance - 1.0) * 100.0, 2),
        'maxDrawdownPct': round(max_dd * 100.0, 2),
        'liquidations': liquidations,
        'analytics': analyze_futures_orders(orders_chron, initial_balance),
        'curve': curve,
        'trades': trades_log[-60:][::-1],
    }


class BinanceFuturesClient:
    def __init__(self):
        self._ticker_cache = (0.0, {})
        self._kline_cache = {}
        self._flow_cache = {}
        self._lock = threading.Lock()
        self.ws_stream = None

    def _http_json(self, url, method='GET', headers=None, timeout=7.0):
        req_headers = {'User-Agent': SKILL_USER_AGENT, 'Accept': 'application/json', 'Accept-Encoding': 'gzip'}
        if headers:
            req_headers.update(headers)
        last_err = None
        for attempt in range(2):
            req = urllib.request.Request(url, method=method, headers=req_headers)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw_bytes = resp.read()
                    if resp.headers.get('Content-Encoding', '').lower() == 'gzip':
                        raw_bytes = gzip.decompress(raw_bytes)
                    raw = raw_bytes.decode('utf-8')
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                detail = exc.read()
                if exc.headers and exc.headers.get('Content-Encoding', '').lower() == 'gzip':
                    try:
                        detail = gzip.decompress(detail)
                    except Exception:
                        pass
                text = detail.decode('utf-8', errors='replace')
                try:
                    msg = json.loads(text).get('msg') or text
                except Exception:
                    msg = text
                raise RuntimeError(f'Binance API HTTP {exc.code}: {msg}') from None
            except Exception as exc:
                last_err = exc
                if attempt == 0 and method == 'GET':
                    time.sleep(0.2)
                    continue
        raise RuntimeError(f'Binance 网络连接异常: {last_err}') from None

    def public_market_map(self, cache_ttl=4.0):
        now_m = time.monotonic()
        ws_live = self.ws_stream.latest_quotes(max_age=5.0) if self.ws_stream else {}
        eff_ttl = 30.0 if ws_live else cache_ttl
        with self._lock:
            cached_ts, cached_map = self._ticker_cache
            if now_m - cached_ts < eff_ttl and cached_map:
                if not ws_live:
                    return cached_map
                merged = {}
                for sym, base_row in cached_map.items():
                    w = ws_live.get(sym)
                    if w:
                        merged[sym] = {**base_row, 'markPrice': w['markPrice'], 'price': w['markPrice'], 'fundingRate': w['fundingRate'], 'asOf': w['asOf']}
                    else:
                        merged[sym] = base_row
                return merged
        try:
            tickers = self._http_json(f'{MAINNET_BASE}/fapi/v1/ticker/24hr', timeout=5.0)
            premiums = self._http_json(f'{MAINNET_BASE}/fapi/v1/premiumIndex', timeout=5.0) if not ws_live else []
        except Exception:
            if ws_live:
                return {
                    sym: {
                        'symbol': sym,
                        'name': FUTURES_UNIVERSE[sym]['name'],
                        'price': w['markPrice'],
                        'markPrice': w['markPrice'],
                        'changePct': 0.0,
                        'high24h': w['markPrice'],
                        'low24h': w['markPrice'],
                        'quoteVolume': 0.0,
                        'fundingRate': w['fundingRate'],
                        'asOf': w['asOf'],
                    }
                    for sym, w in ws_live.items() if sym in FUTURES_UNIVERSE
                }
            raise
        prem_map = {p['symbol']: p for p in premiums if isinstance(p, dict) and p.get('symbol')}
        out = {}
        for t in tickers:
            sym = t.get('symbol')
            if sym not in FUTURES_UNIVERSE:
                continue
            pr = prem_map.get(sym) or {}
            w = ws_live.get(sym)
            last_p = float(t.get('lastPrice') or 0.0)
            mark_p = float(w['markPrice']) if w else float(pr.get('markPrice') or last_p)
            f_rate = float(w['fundingRate']) if w else float(pr.get('lastFundingRate') or 0.0)
            out[sym] = {
                'symbol': sym,
                'name': FUTURES_UNIVERSE[sym]['name'],
                'price': last_p,
                'markPrice': mark_p,
                'changePct': float(t.get('priceChangePercent') or 0.0),
                'high24h': float(t.get('highPrice') or 0.0),
                'low24h': float(t.get('lowPrice') or 0.0),
                'quoteVolume': float(t.get('quoteVolume') or 0.0),
                'fundingRate': f_rate,
                'asOf': w['asOf'] if w else iso_now(),
            }
        with self._lock:
            self._ticker_cache = (now_m, out)
        return out

    def klines(self, symbol, interval='15m', limit=96, cache_ttl=15.0):
        key = (symbol, interval, limit)
        now_m = time.monotonic()
        with self._lock:
            cached = self._kline_cache.get(key)
            if cached and now_m - cached[0] < cache_ttl:
                return cached[1]
        qs = urllib.parse.urlencode({'symbol': symbol, 'interval': interval, 'limit': limit})
        rows = self._http_json(f'{MAINNET_BASE}/fapi/v1/klines?{qs}', timeout=6.0)
        bars = [
            {
                'date': datetime.fromtimestamp(int(r[0]) / 1000.0, tz=timezone.utc).isoformat(),
                'open': float(r[1]),
                'high': float(r[2]),
                'low': float(r[3]),
                'close': float(r[4]),
                'volume': float(r[5]),
            }
            for r in rows if len(r) >= 6
        ]
        with self._lock:
            self._kline_cache[key] = (now_m, bars)
        return bars

    def institutional_flow(self, symbol, period='15m', cache_ttl=45.0):
        """Fetch Top Trader Long/Short Position Ratio, Taker Buy/Sell Ratio & OI Change %."""
        p_norm = period if period in ('5m', '15m', '30m', '1h', '2h', '4h', '1d') else '15m'
        key = (symbol, p_norm)
        now_m = time.monotonic()
        with self._lock:
            cached = self._flow_cache.get(key)
            if cached and now_m - cached[0] < cache_ttl:
                return cached[1]
        flow = {'topPositionRatio': None, 'takerBuySellRatio': None, 'oiChangePct': None}
        qs = urllib.parse.urlencode({'symbol': symbol, 'period': p_norm, 'limit': 2})
        try:
            top_rows = self._http_json(f'{MAINNET_BASE}/futures/data/topLongShortPositionRatio?{qs}', timeout=3.5)
            if top_rows and isinstance(top_rows, list):
                flow['topPositionRatio'] = round(float(top_rows[-1].get('longShortRatio') or 1.0), 3)
        except Exception:
            pass
        try:
            tk_rows = self._http_json(f'{MAINNET_BASE}/futures/data/takerlongshortRatio?{qs}', timeout=3.5)
            if tk_rows and isinstance(tk_rows, list):
                flow['takerBuySellRatio'] = round(float(tk_rows[-1].get('buySellRatio') or 1.0), 3)
        except Exception:
            pass
        try:
            oi_rows = self._http_json(f'{MAINNET_BASE}/futures/data/openInterestHist?{qs}', timeout=3.5)
            if oi_rows and isinstance(oi_rows, list) and len(oi_rows) >= 2:
                oi0 = float(oi_rows[-2].get('sumOpenInterest') or 0.0)
                oi1 = float(oi_rows[-1].get('sumOpenInterest') or 0.0)
                if oi0 > 0:
                    flow['oiChangePct'] = round((oi1 / oi0 - 1.0) * 100.0, 2)
        except Exception:
            pass
        with self._lock:
            self._flow_cache[key] = (now_m, flow)
        return flow

    def signed_request(self, method, path, params, api_key, secret_key, testnet=True):
        base = TESTNET_BASE if testnet else MAINNET_BASE
        payload = dict(params or {})
        payload['timestamp'] = int(time.time() * 1000)
        payload.setdefault('recvWindow', 5000)
        encoded = urllib.parse.urlencode(payload, quote_via=urllib.parse.quote)
        sig = hmac.new(secret_key.encode('utf-8'), encoded.encode('utf-8'), hashlib.sha256).hexdigest()
        url = f'{base}{path}?{encoded}&signature={sig}'
        return self._http_json(url, method=method, headers={'X-MBX-APIKEY': api_key}, timeout=8.0)

    def orderbook_obi(self, symbol, limit=20, cache_ttl=5.0):
        """Fetch L2 Order Book top-N depth and compute Bid/Ask Order Book Imbalance (OBI) & liquidity walls."""
        key = ('obi', symbol, limit)
        now_m = time.monotonic()
        with self._lock:
            cached = self._flow_cache.get(key)
            if cached and now_m - cached[0] < cache_ttl:
                return cached[1]
        qs = urllib.parse.urlencode({'symbol': symbol, 'limit': limit})
        try:
            depth = self._http_json(f'{MAINNET_BASE}/fapi/v1/depth?{qs}', timeout=2.5)
            bids = [(float(p), float(q)) for p, q in (depth.get('bids') or []) if float(q) > 0]
            asks = [(float(p), float(q)) for p, q in (depth.get('asks') or []) if float(q) > 0]
            if not bids or not asks:
                return {}
            bid_notional = sum(p * q for p, q in bids)
            ask_notional = sum(p * q for p, q in asks)
            obi = (bid_notional - ask_notional) / max(1e-9, bid_notional + ask_notional)
            best_bid, best_ask = bids[0][0], asks[0][0]
            mid = 0.5 * (best_bid + best_ask)
            spread_bps = ((best_ask - best_bid) / max(1e-9, mid)) * 10000.0
            bid_wall = max(bids, key=lambda x: x[0] * x[1])[0]
            ask_wall = max(asks, key=lambda x: x[0] * x[1])[0]
            res = {
                'obi': round(obi, 3),
                'bestBid': best_bid,
                'bestAsk': best_ask,
                'spreadBps': round(spread_bps, 2),
                'bidWallPrice': bid_wall,
                'askWallPrice': ask_wall,
            }
            with self._lock:
                self._flow_cache[key] = (now_m, res)
            return res
        except Exception:
            return {}


class FuturesService:
    def __init__(self, server, error_cls):
        self.server = server
        self.store = server.store
        self.error = error_cls
        self.client = BinanceFuturesClient()
        self.wakeup = threading.Event()
        self._radar_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix='futures-radar')
        from ws_stream import BinanceMarkPriceStream
        self.ws_stream = BinanceMarkPriceStream(FUTURES_UNIVERSE.keys(), on_tick_callback=self._on_ws_tick)
        self.client.ws_stream = self.ws_stream
        self._last_ws_cond_check = 0.0

    def _on_ws_tick(self, updated_quotes):
        """Sub-second conditional/breakeven order wakeup driven directly by 1s WebSocket markPrice frames."""
        now_m = time.monotonic()
        if now_m - self._last_ws_cond_check < 0.8:
            return
        self._last_ws_cond_check = now_m
        self.wakeup.set()

    def evaluate_arb_pairs(self, account_id, live_map=None):
        """Auto-close open Statistical Arbitrage / Funding Carry pairs upon mean-reversion or breakdown."""
        with self.store.db() as db:
            open_arbs = [dict(r) for r in db.execute("SELECT * FROM futures_arb_pairs WHERE account_id=? AND status='open'", (account_id,)).fetchall()]
            if not open_arbs:
                return 0
            acc_row = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_id,)).fetchone()
            if not acc_row:
                return 0
            tenant = acc_row['tenant_id']

        if live_map is None:
            try:
                live_map = self.client.public_market_map(cache_ttl=3.0)
            except Exception:
                live_map = {}

        closed_count = 0
        for arb in open_arbs:
            sym_a, sym_b = arb['leg_a_symbol'], arb['leg_b_symbol']
            exit_reason = None
            if arb['strategy_type'] == 'stat_arb':
                try:
                    ba = self.client.klines(sym_a, interval='1h', limit=70, cache_ttl=20.0)
                    bb = self.client.klines(sym_b, interval='1h', limit=70, cache_ttl=20.0)
                    ev = evaluate_pair_cointegration(sym_a, ba, sym_b, bb)
                except Exception:
                    ev = None
                if ev:
                    cur_z = float(ev['zScore'])
                    entry_z = float(arb['entry_zscore']) if arb.get('entry_zscore') is not None else None
                    tgt_z = float(arb.get('target_zscore') or 0.35)
                    stp_z = float(arb.get('stop_zscore') or 3.6)
                    reverted = (abs(cur_z) <= tgt_z) or (entry_z is not None and entry_z >= 1.2 and cur_z <= tgt_z) or (entry_z is not None and entry_z <= -1.2 and cur_z >= -tgt_z)
                    if reverted:
                        exit_reason = f'⚖️ 配对套利均值回归达标双腿止盈 (当前 Z={cur_z:+.2f}σ ≤ 目标 {tgt_z}σ)'
                    elif abs(cur_z) >= stp_z:
                        exit_reason = f'⚠️ 配对价差发散超界双腿止损 (当前 Z={cur_z:+.2f}σ ≥ 止损 {stp_z}σ)'
            elif arb['strategy_type'] == 'funding_carry' and live_map:
                ra = float((live_map.get(sym_a) or {}).get('fundingRate') or 0.0)
                rb = float((live_map.get(sym_b) or {}).get('fundingRate') or 0.0)
                # Net 8h carry received by (leg_a_side, leg_b_side)
                ca = ra if arb['leg_a_side'] == 'SHORT' else -ra
                cb = rb if arb['leg_b_side'] == 'SHORT' else -rb
                if (ca + cb) < -0.00015:
                    exit_reason = f'💸 费率收租组合净利差转负 ({(ca+cb)*100:+.4f}%/8h) 自动双腿平仓'

            if exit_reason:
                with self.store.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    cur_st = db.execute('SELECT status FROM futures_arb_pairs WHERE id=?', (arb['id'],)).fetchone()
                    if not cur_st or cur_st['status'] != 'open':
                        continue
                    confirm_tok = 'CONFIRM' if acc_row['mode'] == 'mainnet' else None
                    for sym_leg in (sym_a, sym_b):
                        p_chk = db.execute('SELECT quantity FROM futures_positions WHERE account_id=? AND symbol=?', (account_id, sym_leg)).fetchone()
                        if p_chk and p_chk['quantity'] > 0:
                            fresh_acc = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_id,)).fetchone()
                            self.execute_order(db, tenant, fresh_acc, sym_leg, 'CLOSE', reason=exit_reason, confirm=confirm_tok)
                    db.execute("UPDATE futures_arb_pairs SET status='closed',closed_at=?,note=? WHERE id=?", (iso_now(), exit_reason[:120], arb['id']))
                    self._event(db, account_id, 'filled', exit_reason, {'arbId': arb['id'], 'pair': f'{sym_a}/{sym_b}'})
                    self._notify(tenant, account_id)
                    closed_count += 1
        return closed_count

    def _event(self, db, account_id, kind, message, detail=None):
        db.execute(
            'INSERT INTO futures_events(account_id,created_at,kind,message,detail) VALUES(?,?,?,?,?)',
            (account_id, iso_now(), kind, message, json.dumps(detail or {}, ensure_ascii=False)),
        )

    def _owned_account(self, db, tenant, account_id):
        row = db.execute('SELECT * FROM futures_accounts WHERE id=? AND tenant_id=?', (account_id, tenant)).fetchone()
        if not row:
            raise self.error(404, '合约账户不存在')
        return row

    def _credential(self, db, tenant, credential_id):
        row = db.execute(
            "SELECT * FROM broker_credentials WHERE id=? AND tenant_id=? AND provider='binance_futures'",
            (credential_id, tenant),
        ).fetchone()
        if not row:
            raise self.error(404, '未找到对应的币安 API 密钥配置')
        return row, json.loads(row['config_json'])

    def _liquidation_price(self, side, entry_price, leverage):
        maint_margin_rate = 0.005
        if side == 'LONG':
            return max(0.0, entry_price * (1.0 - 1.0 / max(1, leverage) + maint_margin_rate))
        return entry_price * (1.0 + 1.0 / max(1, leverage) - maint_margin_rate)

    def _account_snapshot(self, db, row, live_map=None):
        acc = dict(row)
        acc.pop('tenant_id', None)
        acc['autopilotEnabled'] = bool(acc.pop('autopilot_enabled', 0))
        acc['config'] = {**FUTURES_DEFAULTS, **json.loads(acc.pop('config_json') or '{}')}
        if live_map is None:
            try:
                live_map = self.client.public_market_map()
            except Exception:
                live_map = {}

        positions = []
        total_margin = 0.0
        total_upnl = 0.0
        total_funding = 0.0
        for p in db.execute('SELECT * FROM futures_positions WHERE account_id=? AND quantity>0', (acc['id'],)):
            pos = dict(p)
            pos.setdefault('scale_out_stage', 0)
            pos.setdefault('funding_accrued', 0.0)
            tk_info = live_map.get(pos['symbol']) or {}
            mk = tk_info.get('markPrice') or pos['entry_price']
            f_rate = float(tk_info.get('fundingRate') or 0.0)
            notional = mk * pos['quantity']
            direction_mult = 1.0 if pos['side'] == 'LONG' else -1.0
            upnl = (mk - pos['entry_price']) * pos['quantity'] * direction_mult
            roe = upnl / max(1e-8, pos['margin'])
            liq = self._liquidation_price(pos['side'], pos['entry_price'], pos['leverage'])
            adverse_funding = bool((pos['side'] == 'LONG' and f_rate >= 0.0004) or (pos['side'] == 'SHORT' and f_rate <= -0.0003))
            f_accrued = float(pos.get('funding_accrued') or 0.0)
            pos.update(
                name=FUTURES_UNIVERSE.get(pos['symbol'], {}).get('name', pos['symbol']),
                markPrice=mk,
                fundingRate=round(f_rate, 6),
                fundingAccrued=round(f_accrued, 4),
                adverseFundingWarning=adverse_funding,
                notional=round(notional, 2),
                unrealizedPnl=round(upnl, 2),
                roePct=round(roe * 100.0, 2),
                liquidationPrice=round(liq, FUTURES_UNIVERSE.get(pos['symbol'], {}).get('priceDec', 4)),
                hardStopPrice=pos.get('hard_stop_price'),
                exchangeSlProtected=bool(pos.get('exchange_sl_order_id')),
            )
            total_margin += pos['margin']
            total_upnl += upnl
            total_funding += f_accrued
            positions.append(pos)

        equity = acc['wallet_balance'] + total_upnl
        available = max(0.0, acc['wallet_balance'] - total_margin + min(0.0, total_upnl))
        orders_desc = [
            dict(r)
            for r in db.execute(
                'SELECT id,client_order_id,symbol,side,position_side,reduce_only,quantity,price,leverage,fee,realized_pnl,mode,reason,exchange_order_id,created_at FROM futures_orders WHERE account_id=? ORDER BY created_at DESC LIMIT 80',
                (acc['id'],),
            )
        ]
        all_chron = [
            dict(r)
            for r in db.execute(
                'SELECT symbol,side,position_side,reduce_only,quantity,price,fee,realized_pnl FROM futures_orders WHERE account_id=? ORDER BY rowid ASC',
                (acc['id'],),
            )
        ]
        excursion_rows = [
            dict(r)
            for r in db.execute(
                "SELECT symbol,side,mfe_pct,mae_pct,realized_pct,closed_at FROM trade_excursions_log WHERE account_id=? AND venue='futures' ORDER BY id DESC LIMIT 40",
                (acc['id'],),
            )
        ]
        analytics = analyze_futures_orders(all_chron, acc['initial_balance'], excursions=excursion_rows)
        arb_pairs = [
            dict(r)
            for r in db.execute(
                'SELECT id,strategy_type,leg_a_symbol,leg_a_side,leg_b_symbol,leg_b_side,margin_usdt,leverage,entry_zscore,target_zscore,stop_zscore,status,note,opened_at,closed_at FROM futures_arb_pairs WHERE account_id=? ORDER BY opened_at DESC LIMIT 20',
                (acc['id'],),
            )
        ]
        cond_orders = [
            dict(r)
            for r in db.execute(
                'SELECT id,symbol,order_type,action,trigger_price,margin_usdt,leverage,oco_group,status,note,created_at,updated_at FROM futures_conditional_orders WHERE account_id=? ORDER BY created_at DESC LIMIT 40',
                (acc['id'],),
            )
        ]
        events = [
            {**dict(r), 'detail': json.loads(r['detail'])}
            for r in db.execute(
                'SELECT created_at,kind,message,detail FROM futures_events WHERE account_id=? ORDER BY id DESC LIMIT 40',
                (acc['id'],),
            )
        ]
        acc.update(
            equity=round(equity, 2),
            availableBalance=round(available, 2),
            usedMargin=round(total_margin, 2),
            unrealizedPnl=round(total_upnl, 2),
            totalFundingAccrued=round(total_funding, 4),
            totalReturnPct=round((equity / max(1.0, acc['initial_balance']) - 1.0) * 100.0, 2),
            positions=positions,
            orders=orders_desc[:60],
            conditionalOrders=cond_orders,
            arbPairs=arb_pairs,
            analytics=analytics,
            events=events,
        )
        try:
            prev_sn = db.execute('SELECT observed_at,wallet_balance,peak_equity FROM futures_equity_snapshots WHERE account_id=? ORDER BY observed_at DESC LIMIT 1', (acc['id'],)).fetchone()
            now_dt = datetime.now(timezone.utc)
            pk_eq = max(equity, float(prev_sn['peak_equity']) if prev_sn else float(acc['initial_balance']))
            dd_eq = max(0.0, 1.0 - equity / pk_eq) if pk_eq > 0 else 0.0
            if (not prev_sn) or (now_dt - datetime.fromisoformat(prev_sn['observed_at'])).total_seconds() >= 60.0 or abs(float(prev_sn['wallet_balance']) - float(acc['wallet_balance'])) > 1e-4:
                db.execute('INSERT INTO futures_equity_snapshots VALUES(?,?,?,?,?,?,?)', (acc['id'], now_dt.isoformat(), round(equity, 2), round(acc['wallet_balance'], 2), round(total_upnl, 2), round(pk_eq, 2), round(dd_eq, 5)))
            hist_rows = [dict(r) for r in db.execute('SELECT observed_at,equity,drawdown FROM futures_equity_snapshots WHERE account_id=? ORDER BY observed_at DESC LIMIT 400', (acc['id'],)).fetchall()][::-1]
            acc['equityHistory'] = [{'date': r['observed_at'][:16].replace('T', ' '), 'equity': r['equity'], 'drawdown': r['drawdown']} for r in hist_rows]
        except Exception:
            acc['equityHistory'] = []
        return acc

    def _notify(self, tenant, account_id):
        ev = getattr(self.server, 'paper_events', None)
        if ev:
            try:
                ev.publish(tenant, account_id)
            except Exception:
                pass

    def settle_account_funding(self, db, account_row, live_map, now_dt=None):
        """Settle 8-hour perpetual funding fee/rebate (00:00 / 08:00 / 16:00 UTC) for paper positions."""
        if account_row['mode'] != 'paper':
            return 0.0
        dt = now_dt or datetime.now(timezone.utc)
        slot = _funding_slot_utc(dt)
        wallet = float(account_row['wallet_balance'])
        total_settled = 0.0
        settled_items = []
        for p in db.execute('SELECT * FROM futures_positions WHERE account_id=? AND quantity>0', (account_row['id'],)).fetchall():
            pos = dict(p)
            last_slot = pos.get('last_funding_slot')
            if last_slot == slot:
                continue
            try:
                open_slot = _funding_slot_utc(datetime.fromisoformat(pos['opened_at']))
            except Exception:
                open_slot = None
            if last_slot is None and open_slot == slot and now_dt is None:
                db.execute('UPDATE futures_positions SET last_funding_slot=? WHERE account_id=? AND symbol=?', (slot, account_row['id'], pos['symbol']))
                continue
            tk = (live_map or {}).get(pos['symbol']) or {}
            f_rate = float(tk.get('fundingRate') or 0.0)
            mk = float(tk.get('markPrice') or pos['entry_price'])
            notional = float(pos['quantity']) * mk
            # Positive funding rate: LONG pays SHORT; Negative funding rate: SHORT pays LONG
            cash_delta = (-notional * f_rate) if pos['side'] == 'LONG' else (notional * f_rate)
            wallet = max(0.0, wallet + cash_delta)
            new_accrued = float(pos.get('funding_accrued') or 0.0) + cash_delta
            total_settled += cash_delta
            db.execute(
                'UPDATE futures_positions SET funding_accrued=?,last_funding_slot=?,updated_at=? WHERE account_id=? AND symbol=?',
                (round(new_accrued, 6), slot, iso_now(), account_row['id'], pos['symbol']),
            )
            if abs(cash_delta) >= 1e-4:
                settled_items.append({'symbol': pos['symbol'], 'side': pos['side'], 'fundingRate': f_rate, 'cashDelta': round(cash_delta, 4)})
        if settled_items:
            db.execute('UPDATE futures_accounts SET wallet_balance=?,updated_at=? WHERE id=?', (round(wallet, 6), iso_now(), account_row['id']))
            verb = '净收取' if total_settled >= 0 else '净支付'
            self._event(db, account_row['id'], 'funding', f'💸 8h 资金费率结算（{slot}）：{verb} {total_settled:+.4f} USDT', {'slot': slot, 'items': settled_items})
        return round(total_settled, 4)

    def reconcile_account(self, db, tenant, account_row, auto_heal=False, confirm=None):
        """Reconcile local futures positions & balance against Binance Testnet/Mainnet (or audit paper ledger)."""
        mode = account_row['mode']
        if mode == 'paper':
            pos_rows = [dict(r) for r in db.execute('SELECT symbol,side,quantity,entry_price,leverage,margin FROM futures_positions WHERE account_id=? AND quantity>0', (account_row['id'],)).fetchall()]
            return {
                'accountId': account_row['id'],
                'mode': 'paper',
                'inSync': True,
                'driftCount': 0,
                'walletBalance': round(float(account_row['wallet_balance']), 2),
                'exchangeWalletBalance': round(float(account_row['wallet_balance']), 2),
                'items': [
                    {'symbol': p['symbol'], 'localSide': p['side'], 'localQty': p['quantity'], 'exchangeSide': p['side'], 'exchangeQty': p['quantity'], 'deltaQty': 0.0, 'status': 'SYNCED'}
                    for p in pos_rows
                ],
                'checkedAt': iso_now(),
            }
        if auto_heal and mode == 'mainnet' and confirm != 'CONFIRM':
            raise self.error(409, '实盘主网执行仓位对账同步需输入 CONFIRM 确认')
        _, cred_cfg = self._credential(db, tenant, account_row['credential_id'])
        testnet = (mode == 'testnet')
        bals = self.client.signed_request('GET', '/fapi/v2/balance', {}, cred_cfg['apiKey'], cred_cfg['secretKey'], testnet=testnet)
        risks = self.client.signed_request('GET', '/fapi/v2/positionRisk', {}, cred_cfg['apiKey'], cred_cfg['secretKey'], testnet=testnet)
        usdt_bal = next((float(b.get('balance') or 0.0) for b in (bals or []) if b.get('asset') == 'USDT'), float(account_row['wallet_balance']))

        ex_map = {}
        for r in (risks or []):
            sym = r.get('symbol')
            amt = float(r.get('positionAmt') or 0.0)
            if sym in FUTURES_UNIVERSE and abs(amt) > 0:
                ex_map[sym] = {
                    'side': 'LONG' if amt > 0 else 'SHORT',
                    'qty': abs(amt),
                    'entryPrice': float(r.get('entryPrice') or 0.0),
                    'leverage': int(float(r.get('leverage') or account_row['leverage'] or 5)),
                    'markPrice': float(r.get('markPrice') or r.get('entryPrice') or 0.0),
                }
        loc_map = {
            r['symbol']: dict(r)
            for r in db.execute('SELECT * FROM futures_positions WHERE account_id=? AND quantity>0', (account_row['id'],)).fetchall()
        }
        all_syms = sorted(set(ex_map.keys()) | set(loc_map.keys()))
        items = []
        drifts = 0
        for sym in all_syms:
            loc = loc_map.get(sym)
            ex = ex_map.get(sym)
            l_side = loc['side'] if loc else 'NONE'
            l_qty = float(loc['quantity']) if loc else 0.0
            e_side = ex['side'] if ex else 'NONE'
            e_qty = float(ex['qty']) if ex else 0.0
            synced = (l_side == e_side) and abs(l_qty - e_qty) < 1e-6
            if not synced:
                drifts += 1
            items.append({
                'symbol': sym,
                'localSide': l_side,
                'localQty': l_qty,
                'exchangeSide': e_side,
                'exchangeQty': e_qty,
                'deltaQty': round(e_qty - l_qty, 6),
                'status': 'SYNCED' if synced else 'DRIFT',
            })
            if auto_heal and not synced:
                if not ex:
                    db.execute('DELETE FROM futures_positions WHERE account_id=? AND symbol=?', (account_row['id'], sym))
                else:
                    margin = round((ex['qty'] * ex['entryPrice']) / max(1, ex['leverage']), 4)
                    db.execute(
                        'INSERT INTO futures_positions(account_id,symbol,side,quantity,entry_price,leverage,margin,peak_price,pyramid_count,opened_at,updated_at,scale_out_stage) VALUES(?,?,?,?,?,?,?,?,0,?,?,0) ON CONFLICT(account_id,symbol) DO UPDATE SET side=excluded.side,quantity=excluded.quantity,entry_price=excluded.entry_price,leverage=excluded.leverage,margin=excluded.margin,updated_at=excluded.updated_at',
                        (account_row['id'], sym, ex['side'], ex['qty'], ex['entryPrice'], ex['leverage'], margin, ex['markPrice'], iso_now(), iso_now()),
                    )
        bal_drift = abs(usdt_bal - float(account_row['wallet_balance'])) >= 0.02
        if auto_heal and (drifts > 0 or bal_drift):
            db.execute('UPDATE futures_accounts SET wallet_balance=?,updated_at=? WHERE id=?', (usdt_bal, iso_now(), account_row['id']))
            self._event(db, account_row['id'], 'control', f'🔄 已完成币安柜台双向对账校准（修复仓位偏差 {drifts} 项，同步余额 {usdt_bal:.2f} USDT）', {'drifts': drifts})
            self._notify(tenant, account_row['id'])

        return {
            'accountId': account_row['id'],
            'mode': mode,
            'inSync': (drifts == 0 and not bal_drift) or auto_heal,
            'driftCount': 0 if auto_heal else drifts,
            'walletBalance': round(usdt_bal if auto_heal else float(account_row['wallet_balance']), 2),
            'exchangeWalletBalance': round(usdt_bal, 2),
            'healed': bool(auto_heal and (drifts > 0 or bal_drift)),
            'items': items,
            'checkedAt': iso_now(),
        }

    def execute_order(self, db, tenant, account_row, symbol, action, margin_usdt=None, leverage=None, reason='手动合约委托', confirm=None, execution_style=None):
        """Execute OPEN_LONG, OPEN_SHORT, ADD_LONG, ADD_SHORT, REDUCE_HALF, REVERSE, LOCK_BREAKEVEN, or CLOSE."""
        if symbol not in FUTURES_UNIVERSE:
            raise self.error(400, f'不支持的合约标的：{symbol}')
        spec = FUTURES_UNIVERSE[symbol]
        mode = account_row['mode']
        if mode == 'mainnet' and confirm != 'CONFIRM':
            raise self.error(409, '实盘主网交易受安全锁保护：请在确认框输入 CONFIRM 后再执行')

        live_map = self.client.public_market_map(cache_ttl=2.0)
        ticker = live_map.get(symbol)
        if not ticker or ticker['markPrice'] <= 0:
            raise self.error(503, f'未能获取 {symbol} 最新合约标记价格')
        mark_price = float(ticker['markPrice'])
        cfg = {**FUTURES_DEFAULTS, **json.loads(account_row['config_json'] or '{}')}
        lev = int(leverage or account_row['leverage'] or 5)
        lev = max(1, min(50, lev))
        exec_style = str(execution_style or cfg.get('executionStyle') or 'taker_instant')
        use_maker = (exec_style == 'maker_priority') and action in ('OPEN_LONG', 'OPEN_SHORT', 'ADD_LONG', 'ADD_SHORT')
        fee_rate = float(cfg.get('makerFeeBps', 1.5) if use_maker else cfg.get('takerFeeBps', 4.0)) / 10000.0

        pos = db.execute('SELECT * FROM futures_positions WHERE account_id=? AND symbol=?', (account_row['id'], symbol)).fetchone()

        if action == 'LOCK_BREAKEVEN':
            if not pos or pos['quantity'] <= 0:
                raise self.error(409, f'{symbol} 当前无持仓，无法设置保本止损')
            is_long = pos['side'] == 'LONG'
            if (is_long and mark_price <= pos['entry_price'] * 1.0015) or ((not is_long) and mark_price >= pos['entry_price'] * 0.9985):
                raise self.error(409, '当前尚未产生足够顺势浮盈，暂无法将止损上移至成本保护线之上')
            be_price = round(pos['entry_price'] * (1.0012 if is_long else 0.9988), spec['priceDec'])
            ot = 'close_sl_long' if is_long else 'close_sl_short'
            stamp_iso = iso_now()
            db.execute("UPDATE futures_conditional_orders SET status='cancelled',updated_at=? WHERE account_id=? AND symbol=? AND order_type=? AND status='open'", (stamp_iso, account_row['id'], symbol, ot))
            cid = 'fcond_' + uuid.uuid4().hex
            db.execute('INSERT INTO futures_conditional_orders VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (cid, tenant, account_row['id'], symbol, ot, 'CLOSE', be_price, None, pos['leverage'], None, 'open', '🛡️ 一键保本护盾', stamp_iso, stamp_iso))
            self._event(db, account_row['id'], 'control', f'🛡️ {symbol} 已开启一键保本止损护盾（触发价 {be_price}）', {'symbol': symbol, 'triggerPrice': be_price})
            self._notify(tenant, account_row['id'])
            return {'conditionalOrderId': cid, 'symbol': symbol, 'triggerPrice': be_price, 'action': 'LOCK_BREAKEVEN'}

        if action == 'REVERSE':
            if not pos or pos['quantity'] <= 0:
                raise self.error(409, f'{symbol} 当前无持仓可反手')
            prev_margin = float(pos['margin'])
            opp_action = 'OPEN_SHORT' if pos['side'] == 'LONG' else 'OPEN_LONG'
            self.execute_order(db, tenant, account_row, symbol, 'CLOSE', reason=f'⇄ 一键反手平掉原 {pos["side"]} 仓', confirm=confirm)
            fresh_row = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_row['id'],)).fetchone()
            res = self.execute_order(db, tenant, fresh_row, symbol, opp_action, margin_usdt=prev_margin, leverage=pos['leverage'], reason=f'⇄ 一键反手开立新 {"空" if opp_action=="OPEN_SHORT" else "多"} 仓', confirm=confirm)
            self._notify(tenant, account_row['id'])
            return res
        client_oid = make_client_order_id()
        ex_oid = None

        if action in ('CLOSE', 'REDUCE_HALF'):
            if not pos or pos['quantity'] <= 0:
                raise self.error(409, f'{symbol} 当前无持仓可平')
            close_side = 'SELL' if pos['side'] == 'LONG' else 'BUY'
            full_qty = float(pos['quantity'])
            if action == 'REDUCE_HALF':
                qty = round_step(full_qty * 0.5, spec['qtyStep'])
                if qty < spec['minQty'] or (full_qty - qty) < spec['minQty']:
                    raise self.error(409, f'{symbol} 持仓量不足以拆分减半仓')
            else:
                qty = full_qty
            fill_price = round(mark_price * (0.9997 if close_side == 'SELL' else 1.0003), spec['priceDec'])
            if mode in ('testnet', 'mainnet'):
                _, cred_cfg = self._credential(db, tenant, account_row['credential_id'])
                if action == 'CLOSE' and pos['exchange_sl_order_id']:
                    try:
                        self.client.signed_request(
                            'DELETE', '/fapi/v1/order',
                            {'symbol': symbol, 'orderId': pos['exchange_sl_order_id']},
                            cred_cfg['apiKey'], cred_cfg['secretKey'], testnet=(mode == 'testnet'),
                        )
                    except Exception:
                        pass
                resp = self.client.signed_request(
                    'POST', '/fapi/v1/order',
                    {'symbol': symbol, 'side': close_side, 'type': 'MARKET', 'quantity': qty, 'reduceOnly': 'true', 'newClientOrderId': client_oid},
                    cred_cfg['apiKey'], cred_cfg['secretKey'], testnet=(mode == 'testnet'),
                )
                ex_oid = str(resp.get('orderId') or '')
                if float(resp.get('avgPrice') or 0) > 0:
                    fill_price = float(resp['avgPrice'])
            mult = 1.0 if pos['side'] == 'LONG' else -1.0
            pnl = (fill_price - pos['entry_price']) * qty * mult
            fee = fill_price * qty * fee_rate
            new_wallet = max(0.0, account_row['wallet_balance'] + pnl - fee)
            db.execute('UPDATE futures_accounts SET wallet_balance=?,updated_at=? WHERE id=?', (new_wallet, iso_now(), account_row['id']))
            if action == 'REDUCE_HALF':
                rem_qty = round(full_qty - qty, 6)
                rem_margin = round(pos['margin'] * (rem_qty / full_qty), 4)
                db.execute(
                    'UPDATE futures_positions SET quantity=?,margin=?,scale_out_stage=1,updated_at=? WHERE account_id=? AND symbol=?',
                    (rem_qty, rem_margin, iso_now(), account_row['id'], symbol),
                )
            else:
                entry_p = float(pos['entry_price'])
                best_p = float(pos['peak_price'] if pos['peak_price'] is not None else fill_price)
                worst_p = float(pos['worst_price'] if pos['worst_price'] is not None else entry_p)
                if pos['side'] == 'LONG':
                    best_p = max(best_p, fill_price, entry_p)
                    worst_p = min(worst_p, fill_price, entry_p)
                    mfe_pct = (best_p / max(1e-9, entry_p) - 1.0) * 100.0
                    mae_pct = (worst_p / max(1e-9, entry_p) - 1.0) * 100.0
                    real_pct = (fill_price / max(1e-9, entry_p) - 1.0) * 100.0
                else:
                    best_p = min(best_p, fill_price, entry_p)
                    worst_p = max(worst_p, fill_price, entry_p)
                    mfe_pct = (entry_p / max(1e-9, best_p) - 1.0) * 100.0
                    mae_pct = (entry_p / max(1e-9, worst_p) - 1.0) * 100.0
                    real_pct = (entry_p / max(1e-9, fill_price) - 1.0) * 100.0
                db.execute(
                    'INSERT INTO trade_excursions_log(tenant_id,venue,account_id,symbol,side,entry_price,exit_price,mfe_pct,mae_pct,realized_pct,closed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (tenant, 'futures', account_row['id'], symbol, pos['side'], entry_p, fill_price, round(mfe_pct, 3), round(mae_pct, 3), round(real_pct, 3), iso_now()),
                )
                db.execute('DELETE FROM futures_positions WHERE account_id=? AND symbol=?', (account_row['id'], symbol))
            oid = 'ford_' + uuid.uuid4().hex
            db.execute(
                'INSERT INTO futures_orders VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (oid, tenant, account_row['id'], client_oid, symbol, close_side, pos['side'], 1, qty, fill_price, pos['leverage'], round(fee, 4), round(pnl, 4), mode, reason, ex_oid, iso_now()),
            )
            self._event(db, account_row['id'], 'filled', reason, {'symbol': symbol, 'action': action, 'side': pos['side'], 'quantity': qty, 'price': fill_price, 'realizedPnl': round(pnl - fee, 2)})
            return {'orderId': oid, 'clientOrderId': client_oid, 'price': fill_price, 'quantity': qty, 'realizedPnl': round(pnl - fee, 2)}

        target_side = 'LONG' if action in ('OPEN_LONG', 'ADD_LONG') else 'SHORT'
        order_side = 'BUY' if target_side == 'LONG' else 'SELL'
        if pos and pos['quantity'] > 0 and pos['side'] != target_side:
            self.execute_order(db, tenant, account_row, symbol, 'CLOSE', reason=f'反手前平掉原 {pos["side"]} 仓位', confirm=confirm)
            account_row = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_row['id'],)).fetchone()
            pos = None

        snap = self._account_snapshot(db, account_row, live_map=live_map)
        streak_mult = float((snap.get('analytics') or {}).get('sizing', {}).get('multiplier', 1.0))
        budget_margin = float(margin_usdt) if margin_usdt else (snap['equity'] * float(cfg['marginPct']) / 100.0 * streak_mult)
        max_avail = snap['availableBalance'] - snap['equity'] * float(cfg['reservePct']) / 100.0
        alloc_margin = min(budget_margin, max_avail)
        if alloc_margin < 5.0:
            raise self.error(409, '可用保证金不足（扣除保留保证金缓冲后低于 5 USDT）')

        if use_maker:
            fill_price = round(mark_price * (0.9999 if order_side == 'BUY' else 1.0001), spec['priceDec'])
        else:
            fill_price = round(mark_price * (1.0003 if order_side == 'BUY' else 0.9997), spec['priceDec'])
        qty = round_step((alloc_margin * lev) / fill_price, spec['qtyStep'])
        if qty < spec['minQty']:
            raise self.error(409, f'折算下单数量 {qty} 小于 {symbol} 最小委托量 {spec["minQty"]}')

        if mode in ('testnet', 'mainnet'):
            _, cred_cfg = self._credential(db, tenant, account_row['credential_id'])
            try:
                self.client.signed_request('POST', '/fapi/v1/leverage', {'symbol': symbol, 'leverage': lev}, cred_cfg['apiKey'], cred_cfg['secretKey'], testnet=(mode == 'testnet'))
            except Exception:
                pass
            resp = None
            if use_maker:
                try:
                    resp = self.client.signed_request(
                        'POST', '/fapi/v1/order',
                        {'symbol': symbol, 'side': order_side, 'type': 'LIMIT', 'timeInForce': 'GTX', 'price': fill_price, 'quantity': qty, 'newClientOrderId': client_oid},
                        cred_cfg['apiKey'], cred_cfg['secretKey'], testnet=(mode == 'testnet'),
                    )
                except Exception:
                    resp = None
            if resp is None:
                resp = self.client.signed_request(
                    'POST', '/fapi/v1/order',
                    {'symbol': symbol, 'side': order_side, 'type': 'MARKET', 'quantity': qty, 'newClientOrderId': make_client_order_id() if use_maker else client_oid},
                    cred_cfg['apiKey'], cred_cfg['secretKey'], testnet=(mode == 'testnet'),
                )
            ex_oid = str(resp.get('orderId') or '')
            if float(resp.get('avgPrice') or 0) > 0:
                fill_price = float(resp['avgPrice'])

        notional = qty * fill_price
        actual_margin = notional / lev
        fee = notional * fee_rate
        new_wallet = max(0.0, account_row['wallet_balance'] - fee)
        db.execute('UPDATE futures_accounts SET wallet_balance=?,leverage=?,updated_at=? WHERE id=?', (new_wallet, lev, iso_now(), account_row['id']))

        if pos and pos['quantity'] > 0:
            tot_q = pos['quantity'] + qty
            avg_entry = (pos['entry_price'] * pos['quantity'] + fill_price * qty) / tot_q
            eff_entry = round(avg_entry, spec['priceDec'])
            peak = max(pos['peak_price'], fill_price) if target_side == 'LONG' else min(pos['peak_price'], fill_price)
            db.execute(
                'UPDATE futures_positions SET quantity=?,entry_price=?,leverage=?,margin=?,peak_price=?,pyramid_count=pyramid_count+1,updated_at=? WHERE account_id=? AND symbol=?',
                (round(tot_q, 6), eff_entry, lev, round(pos['margin'] + actual_margin, 4), peak, iso_now(), account_row['id'], symbol),
            )
        else:
            eff_entry = fill_price
            db.execute(
                'INSERT INTO futures_positions(account_id,symbol,side,quantity,entry_price,leverage,margin,peak_price,worst_price,pyramid_count,opened_at,updated_at,scale_out_stage) VALUES(?,?,?,?,?,?,?,?,?,0,?,?,0)',
                (account_row['id'], symbol, target_side, qty, fill_price, lev, round(actual_margin, 4), fill_price, fill_price, iso_now(), iso_now()),
            )

        hard_sl_px = None
        sl_oid = None
        if cfg.get('exchangeHardStopEnabled', True):
            stop_dist = max(0.004, min(0.25, float(cfg.get('stopLossRoePct', 6.0)) / 100.0 / max(1, lev)))
            hard_sl_px = round(eff_entry * (1.0 - stop_dist if target_side == 'LONG' else 1.0 + stop_dist), spec['priceDec'])
            if mode in ('testnet', 'mainnet'):
                if pos and pos['exchange_sl_order_id']:
                    try:
                        self.client.signed_request(
                            'DELETE', '/fapi/v1/order',
                            {'symbol': symbol, 'orderId': pos['exchange_sl_order_id']},
                            cred_cfg['apiKey'], cred_cfg['secretKey'], testnet=(mode == 'testnet'),
                        )
                    except Exception:
                        pass
                try:
                    sl_resp = self.client.signed_request(
                        'POST', '/fapi/v1/order',
                        {
                            'symbol': symbol,
                            'side': 'SELL' if target_side == 'LONG' else 'BUY',
                            'type': 'STOP_MARKET',
                            'stopPrice': hard_sl_px,
                            'closePosition': 'true',
                            'workingType': 'MARK_PRICE',
                            'newClientOrderId': make_client_order_id(),
                        },
                        cred_cfg['apiKey'], cred_cfg['secretKey'], testnet=(mode == 'testnet'),
                    )
                    sl_oid = str((sl_resp or {}).get('orderId') or 'ex_sl_active')
                except Exception:
                    sl_oid = None
            else:
                sl_oid = 'sim_sl_' + uuid.uuid4().hex[:10]
            db.execute(
                'UPDATE futures_positions SET hard_stop_price=?,exchange_sl_order_id=? WHERE account_id=? AND symbol=?',
                (hard_sl_px, sl_oid, account_row['id'], symbol),
            )

        oid = 'ford_' + uuid.uuid4().hex
        db.execute(
            'INSERT INTO futures_orders VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (oid, tenant, account_row['id'], client_oid, symbol, order_side, target_side, 0, qty, fill_price, lev, round(fee, 4), 0.0, mode, reason, ex_oid, iso_now()),
        )
        self._event(db, account_row['id'], 'filled', reason, {'symbol': symbol, 'action': action, 'side': target_side, 'quantity': qty, 'price': fill_price, 'leverage': lev, 'hardStopPrice': hard_sl_px, 'exchangeSlOrderId': sl_oid})
        if getattr(self.server, 'risk_ops', None):
            cat = 'squeeze' if ('轧空' in reason or '多杀多' in reason) else 'fill'
            self.server.risk_ops.notify_async(tenant, cat, f'合约成交：{symbol} {action} ({lev}x)', f'成交价 {fill_price} · 数量 {qty} · 硬止损 {hard_sl_px or "未设"} · {reason}', {'accountId': account_row['id'], 'symbol': symbol, 'action': action})
        return {'orderId': oid, 'clientOrderId': client_oid, 'price': fill_price, 'quantity': qty, 'leverage': lev, 'hardStopPrice': hard_sl_px, 'exchangeSlOrderId': sl_oid}

    def market_radar(self, interval='15m'):
        live_map = self.client.public_market_map()
        ai_svc = getattr(self.server, 'ai', None)
        use_ai = bool(ai_svc and getattr(ai_svc, 'auto_start', False))

        def _eval_one(sym):
            tk = live_map.get(sym) or {'symbol': sym, 'name': FUTURES_UNIVERSE[sym]['name'], 'price': 0.0, 'markPrice': 0.0, 'changePct': 0.0, 'fundingRate': 0.0}
            try:
                bars = self.client.klines(sym, interval=interval, limit=80)
                flow = self.client.institutional_flow(sym, period=interval)
                htf_trend = None
                if interval in ('5m', '15m', '1h'):
                    try:
                        h_bars = self.client.klines(sym, interval='4h', limit=60, cache_ttl=120.0)
                        if len(h_bars) >= 30:
                            hc = [float(x['close']) for x in h_bars]
                            he20, he55 = _ema(hc, 20)[-1], _ema(hc, min(55, len(hc)))[-1]
                            if hc[-1] > he20 > he55:
                                htf_trend = 'BULL'
                            elif hc[-1] < he20 < he55:
                                htf_trend = 'BEAR'
                    except Exception:
                        htf_trend = None
                ai_pred = None
                if use_ai and len(bars) >= 35:
                    try:
                        ai_pred = ai_svc.predict('US', sym, bars, horizon=5, use_kronos=True, cache_ttl=90)
                    except Exception:
                        ai_pred = None
                sig = evaluate_futures_bars(
                    sym, bars,
                    funding_rate=tk.get('fundingRate', 0.0),
                    flow=flow,
                    ai_pred=ai_pred,
                    htf_trend=htf_trend,
                    obi_info=self.client.orderbook_obi(sym, limit=20),
                )
            except Exception:
                sig = {'direction': 'NEUTRAL', 'score': 50.0, 'atrPct': 0.015, 'stopDistPct': 0.02, 'pyramidTriggerPct': 0.022, 'flow': {}, 'reason': '行情拉取受限'}
            return {**tk, 'signal': sig}

        radar = list(self._radar_pool.map(_eval_one, list(FUTURES_UNIVERSE.keys())))
        radar.sort(key=lambda x: (1 if x['signal']['direction'] != 'NEUTRAL' else 0, x['signal']['score']), reverse=True)
        return radar

    def evaluate_conditionals(self, account_id):
        with self.store.db() as db:
            open_rows = db.execute("SELECT * FROM futures_conditional_orders WHERE account_id=? AND status='open' ORDER BY created_at ASC", (account_id,)).fetchall()
            if not open_rows:
                return 0
            acc_row = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_id,)).fetchone()
            if not acc_row:
                return 0
            tenant = acc_row['tenant_id']
        try:
            live_map = self.client.public_market_map(cache_ttl=2.0)
        except Exception:
            return 0
        triggered_n = 0
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for c in open_rows:
                st = db.execute('SELECT status FROM futures_conditional_orders WHERE id=?', (c['id'],)).fetchone()
                if not st or st['status'] != 'open':
                    continue
                tk = live_map.get(c['symbol'])
                if not tk or tk['markPrice'] <= 0:
                    continue
                mk = float(tk['markPrice'])
                tp = float(c['trigger_price'])
                ot = c['order_type']
                hit = (
                    (ot in ('limit_long', 'breakout_short', 'close_sl_long', 'close_tp_short') and mk <= tp)
                    or (ot in ('breakout_long', 'limit_short', 'close_tp_long', 'close_sl_short') and mk >= tp)
                )
                if not hit:
                    continue
                fresh_acc = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_id,)).fetchone()
                confirm_tok = 'CONFIRM' if fresh_acc['mode'] == 'mainnet' else None
                try:
                    self.execute_order(
                        db, tenant, fresh_acc, c['symbol'], c['action'],
                        margin_usdt=c['margin_usdt'], leverage=c['leverage'],
                        reason=f'🎯 合约条件单触发 ({ot} @ {mk} 触及 {tp})',
                        confirm=confirm_tok,
                    )
                    stamp_iso = iso_now()
                    db.execute("UPDATE futures_conditional_orders SET status='triggered',updated_at=? WHERE id=?", (stamp_iso, c['id']))
                    if c['oco_group']:
                        db.execute("UPDATE futures_conditional_orders SET status='cancelled_oco',updated_at=? WHERE account_id=? AND oco_group=? AND id<>? AND status='open'", (stamp_iso, account_id, c['oco_group'], c['id']))
                    triggered_n += 1
                except Exception:
                    continue
        return triggered_n

    def cycle_account(self, account_id, force=False):
        try:
            self.evaluate_conditionals(account_id)
            self.evaluate_arb_pairs(account_id)
        except Exception:
            pass
        with self.store.db() as db:
            row = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_id,)).fetchone()
            if not row or not row['autopilot_enabled']:
                return False
            cfg = {**FUTURES_DEFAULTS, **json.loads(row['config_json'] or '{}')}
            if not force and time.time() - float(row['last_run'] or 0) < float(cfg['intervalSeconds']):
                return False
            tenant = row['tenant_id']
            interval = cfg.get('interval', '15m')

        try:
            radar = self.market_radar(interval=interval)
            live_map = {r['symbol']: r for r in radar}
        except Exception as exc:
            with self.store.db() as db:
                self._event(db, account_id, 'error', f'合约行情雷达刷新失败：{exc}')
            return False

        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_id,)).fetchone()
            if not row or not row['autopilot_enabled']:
                return False
            self.settle_account_funding(db, row, live_map)
            row = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_id,)).fetchone()
            db.execute('UPDATE futures_accounts SET last_run=?,updated_at=? WHERE id=?', (time.time(), iso_now(), account_id))
            snap = self._account_snapshot(db, row, live_map=live_map)
            equity = snap['equity']
            today = datetime.now(timezone.utc).date().isoformat()
            high = max(float(row['high_water'] or equity), equity)
            day_eq = float(row['day_equity']) if row['day'] == today and row['day_equity'] else equity
            db.execute('UPDATE futures_accounts SET high_water=?,day=?,day_equity=? WHERE id=?', (high, today, day_eq, account_id))

            if (high > 0 and (1.0 - equity / high) >= float(cfg['maxDrawdownPct']) / 100.0) or (day_eq > 0 and (1.0 - equity / day_eq) >= float(cfg['dailyLossPct']) / 100.0):
                db.execute("UPDATE futures_accounts SET autopilot_enabled=0,status='risk_paused' WHERE id=?", (account_id,))
                self._event(db, account_id, 'risk', '合约账户触及回撤/日亏熔断线，已暂停自动开仓', {'equity': equity, 'highWater': high})
                if getattr(self.server, 'risk_ops', None):
                    self.server.risk_ops.notify_async(tenant, 'risk', f'🚨 合约账户 {row["name"]} 熔断停机', f'当前净值 {equity:.2f} USDT 触及风控回撤红线，已自动停止开仓。', {'accountId': account_id, 'equity': equity})
                return True

            sig_map = {r['symbol']: r['signal'] for r in radar}
            confirm_tok = 'CONFIRM' if row['mode'] == 'mainnet' else None
            actions_done = 0
            closed_this_cycle = set()
            now_iso = iso_now()
            active_blackout = db.execute(
                "SELECT * FROM macro_blackout_windows WHERE tenant_id=? AND market_scope IN ('CRYPTO','ALL') AND starts_at<=? AND ends_at>=? ORDER BY max_leverage_cap ASC LIMIT 1",
                (tenant, now_iso, now_iso),
            ).fetchone()
            arb_rows = db.execute("SELECT leg_a_symbol,leg_b_symbol FROM futures_arb_pairs WHERE account_id=? AND status='open'", (account_id,)).fetchall()
            arb_locked_syms = {r['leg_a_symbol'] for r in arb_rows} | {r['leg_b_symbol'] for r in arb_rows}

            # 1. Cold-Blooded Defense, MFE/MAE Tracking, Macro Breakeven Shield, Scale-Out & Pyramiding
            for pos in list(snap['positions']):
                sym = pos['symbol']
                mk = pos['markPrice']
                # Leg-Lock Whitelist: never break a single leg of an active Delta-Neutral Arbitrage pair unless liquidation imminent!
                if sym in arb_locked_syms:
                    is_l_arb = pos['side'] == 'LONG'
                    if not ((is_l_arb and mk <= pos['liquidationPrice'] * 1.005) or ((not is_l_arb) and mk >= pos['liquidationPrice'] * 0.995)):
                        continue
                sig = sig_map.get(sym) or {}
                atr = float(sig.get('atrPct') or 0.015)
                is_long = pos['side'] == 'LONG'
                peak = max(pos['peak_price'], mk) if is_long else min(pos['peak_price'], mk)
                prev_worst = float(pos['worst_price']) if pos.get('worst_price') is not None else float(pos['entry_price'])
                worst = min(prev_worst, mk) if is_long else max(prev_worst, mk)
                db.execute('UPDATE futures_positions SET peak_price=?,worst_price=? WHERE account_id=? AND symbol=?', (peak, worst, account_id, sym))
                if active_blackout and active_blackout['auto_breakeven']:
                    if (is_long and mk >= pos['entry_price'] * 1.003) or ((not is_long) and mk <= pos['entry_price'] * 0.997):
                        try:
                            self.execute_order(db, tenant, row, sym, 'LOCK_BREAKEVEN', reason=f'🛡️ 宏观高危窗口[{active_blackout["title"]}]自动上移保本护盾', confirm=confirm_tok)
                        except Exception:
                            pass

                move_from_entry = (mk / pos['entry_price'] - 1.0) if is_long else (pos['entry_price'] / mk - 1.0)
                peak_move = (peak / pos['entry_price'] - 1.0) if is_long else (pos['entry_price'] / peak - 1.0)
                pullback = (peak - mk) / peak if is_long else (mk - peak) / peak
                roe_pct = pos['roePct']
                scale_stage = int(pos.get('scale_out_stage') or 0)

                hard_stop_move = float(cfg['atrStopMult']) * atr
                trail_stop_move = float(cfg['trailingMult']) * atr
                if peak_move >= 3.0 * atr:
                    trail_stop_move = min(trail_stop_move, 1.2 * atr)

                close_reason = None
                if (is_long and mk <= pos['liquidationPrice']) or ((not is_long) and mk >= pos['liquidationPrice']):
                    close_reason = f'⚠️ 触及强平价格线 ({pos["liquidationPrice"]}) 强制减仓平仓'
                elif pos.get('hard_stop_price') and ((is_long and mk <= float(pos['hard_stop_price'])) or ((not is_long) and mk >= float(pos['hard_stop_price']))):
                    close_reason = f'🔒 触发柜台级断网防爆硬止损线 ({pos["hard_stop_price"]})'
                elif roe_pct <= -float(cfg['stopLossRoePct']):
                    close_reason = f'冷血硬止损斩仓（保证金 ROE {roe_pct:+.1f}% 触及 -{cfg["stopLossRoePct"]}% 红线）'
                elif move_from_entry <= -hard_stop_move:
                    close_reason = f'ATR 破位冷血砍仓（反向波动 {move_from_entry*100:+.2f}% 超过 {cfg["atrStopMult"]}x ATR）'
                elif peak_move >= 1.4 * atr and pullback >= trail_stop_move:
                    close_reason = f'棘轮移动止盈锁利（峰值顺势 +{peak_move*100:.2f}%，回撤 {pullback*100:.2f}% 离场）'
                elif scale_stage >= 1 and move_from_entry <= 0.0025:
                    close_reason = '半仓止盈后底仓零风险护盾离场（守住保底利润）'
                elif peak_move >= 1.3 * atr and move_from_entry <= 0.0015:
                    close_reason = f'浮盈保本护盾离场（曾顺势 +{peak_move*100:.2f}%，回撤至成本线绝不转亏）'
                elif sig.get('direction') and sig['direction'] not in ('NEUTRAL', pos['side']) and float(sig.get('score', 50)) >= float(cfg['entryScore']):
                    close_reason = f'多空趋势反转冷血平仓（新信号转为 {sig["direction"]} · {sig["score"]:.1f} 分）'

                if close_reason:
                    row_fresh = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_id,)).fetchone()
                    self.execute_order(db, tenant, row_fresh, sym, 'CLOSE', reason=close_reason, confirm=confirm_tok)
                    closed_this_cycle.add(sym)
                    actions_done += 1
                    continue

                # Partial Scale-Out at +2.2x ATR (after optional pyramid at +1.5x ATR)
                if cfg.get('scaleOutEnabled', True) and scale_stage == 0 and move_from_entry >= max(0.022, 2.2 * atr):
                    row_fresh = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_id,)).fetchone()
                    try:
                        self.execute_order(
                            db, tenant, row_fresh, sym, 'REDUCE_HALF',
                            reason=f'💰 阶梯分批止盈：ROE {roe_pct:+.1f}% 达首目标，先平 50% 仓位落袋锁利，留半仓零风险博大波段',
                            confirm=confirm_tok,
                        )
                        actions_done += 1
                        continue
                    except Exception:
                        pass

                # Floating-profit Pyramiding at +1.5x ATR
                if cfg.get('pyramidEnabled') and pos['pyramid_count'] < 1 and move_from_entry >= max(0.012, 1.5 * atr):
                    if sig.get('direction') == pos['side'] and float(sig.get('score', 0)) >= float(cfg['entryScore']):
                        row_fresh = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_id,)).fetchone()
                        add_act = 'ADD_LONG' if is_long else 'ADD_SHORT'
                        try:
                            self.execute_order(
                                db, tenant, row_fresh, sym, add_act,
                                margin_usdt=pos['margin'] * 0.45,
                                leverage=row_fresh['leverage'],
                                reason=f'⚡ 全攻全守浮盈滚仓加码（底仓 ROE {roe_pct:+.1f}%，顺势追加 45% 仓位博大波段）',
                                confirm=confirm_tok,
                            )
                            actions_done += 1
                        except Exception:
                            pass

            # 2. Concentrated Heavy Offense on Top Signals (with BTC Lead-Lag Macro Gate & Squeeze Hunter)
            btc_gate = compute_btc_macro_gate(live_map.get('BTCUSDT'))
            held_syms = {r['symbol'] for r in db.execute('SELECT symbol FROM futures_positions WHERE account_id=? AND quantity>0', (account_id,))}
            sizing_lbl = snap['analytics']['sizing']['label']
            for item in radar:
                if len(held_syms) >= int(cfg['maxPositions']):
                    break
                sym = item['symbol']
                if sym in held_syms or sym in closed_this_cycle or sym in arb_locked_syms:
                    continue
                sig = item['signal']
                d = sig['direction']
                if d == 'NEUTRAL':
                    continue
                if sym != 'BTCUSDT':
                    if d == 'LONG' and not btc_gate['allowAltLong'] and sig.get('squeezeType') != 'SHORT_SQUEEZE':
                        continue
                    if d == 'SHORT' and not btc_gate['allowAltShort'] and sig.get('squeezeType') != 'LONG_SQUEEZE':
                        continue
                eff_score = float(sig['score']) + ((btc_gate['shortBoost'] if d == 'SHORT' else btc_gate['longBoost']) if sym != 'BTCUSDT' else 0.0)
                req_score = float(cfg['entryScore']) + (5.0 if active_blackout else 0.0)
                if eff_score < req_score:
                    continue
                if d == 'SHORT' and not cfg.get('allowShort', True):
                    continue
                row_fresh = db.execute('SELECT * FROM futures_accounts WHERE id=?', (account_id,)).fetchone()
                act = 'OPEN_LONG' if d == 'LONG' else 'OPEN_SHORT'
                eff_lev = int(row_fresh['leverage'])
                if cfg.get('volTargetEnabled', True):
                    eff_lev = compute_vol_targeted_leverage(eff_lev, sig.get('atrPct', 0.012))
                if active_blackout:
                    eff_lev = min(eff_lev, max(1, int(active_blackout['max_leverage_cap'] or 3)))
                sq_tag = ' · 🔥轧空瀑布' if sig.get('squeezeType') == 'SHORT_SQUEEZE' else (' · 🩸多杀多瀑布' if sig.get('squeezeType') == 'LONG_SQUEEZE' else '')
                try:
                    self.execute_order(
                        db, tenant, row_fresh, sym, act,
                        leverage=eff_lev,
                        reason=f'⚡ 全攻全守重拳开{"多" if d=="LONG" else "空"}（{eff_score:.1f} 分 · 动态杠杆 {eff_lev}x{sq_tag} · {sizing_lbl} · {sig["reason"]}）',
                        confirm=confirm_tok,
                    )
                    held_syms.add(sym)
                    actions_done += 1
                except Exception:
                    continue

            db.execute("UPDATE futures_accounts SET status='running' WHERE id=?", (account_id,))
            if actions_done == 0:
                self._event(db, account_id, 'cycle', f'7×24h 雷达巡检完成（持仓 {len(held_syms)}/{cfg["maxPositions"]}，净值 {equity:.2f} USDT）', {'equity': equity})
            else:
                self._notify(tenant, account_id)
        return True

    def api(self, handler, db, user, path, body):
        tenant = user['tenant_id']
        method = handler.command

        if path == '/api/futures/backtest' and method == 'POST':
            symbol = str(body.get('symbol') or 'BTCUSDT').upper()
            interval = str(body.get('interval') or '15m')
            if symbol not in FUTURES_UNIVERSE:
                raise self.error(400, f'不支持的合约标的：{symbol}')
            if interval not in ('5m', '15m', '1h', '4h', '1d'):
                raise self.error(400, 'K 线周期仅支持 5m、15m、1h、4h、1d')
            limit = max(80, min(500, int(body.get('limit') or 320)))
            leverage = max(1, min(50, int(body.get('leverage') or 5)))
            initial = max(100.0, min(1e7, float(body.get('initialBalance') or 10000.0)))
            cfg = body.get('config') if isinstance(body.get('config'), dict) else {}
            try:
                bars = self.client.klines(symbol, interval=interval, limit=limit, cache_ttl=30.0)
                res = simulate_futures_backtest(symbol, bars, leverage=leverage, initial_balance=initial, config=cfg)
                res['interval'] = interval
                return handler.response(200, res)
            except Exception as exc:
                raise self.error(503 if 'Binance' in str(exc) else 400, str(exc))

        if path == '/api/futures/radar' and method == 'GET':
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(handler.path).query)
            interval = (q.get('interval', ['15m'])[0] or '15m')
            if interval not in ('5m', '15m', '1h', '4h', '1d'):
                raise self.error(400, 'K 线周期仅支持 5m、15m、1h、4h、1d')
            try:
                pairs = self.market_radar(interval=interval)
                btc_item = next((p for p in pairs if p['symbol'] == 'BTCUSDT'), None)
                squeezes = [
                    {'symbol': p['symbol'], 'squeezeType': p['signal'].get('squeezeType'), 'score': p['signal']['score'], 'fundingRate': p.get('fundingRate', 0.0)}
                    for p in pairs if p['signal'].get('squeezeType')
                ]
                return handler.response(200, {
                    'interval': interval,
                    'wsStream': self.ws_stream.status(),
                    'btcMacro': compute_btc_macro_gate(btc_item),
                    'squeezeAlerts': squeezes,
                    'pairs': pairs,
                })
            except Exception as exc:
                raise self.error(503, str(exc))

        if path == '/api/futures/credentials':
            if method == 'GET':
                rows = db.execute(
                    "SELECT id,name,mode,config_json,created_at FROM broker_credentials WHERE tenant_id=? AND provider='binance_futures' ORDER BY created_at DESC",
                    (tenant,),
                ).fetchall()
                items = []
                for r in rows:
                    c = json.loads(r['config_json'])
                    items.append({
                        'id': r['id'],
                        'name': r['name'],
                        'mode': r['mode'],
                        'apiKeyMasked': mask_api_key(c.get('apiKey', '')),
                        'secretMasked': mask_secret(c.get('secretKey', '')),
                        'createdAt': r['created_at'],
                    })
                return handler.response(200, {'credentials': items})
            if method == 'POST':
                name = str(body.get('name') or '').strip()
                mode = str(body.get('mode') or 'testnet').strip().lower()
                api_key = str(body.get('apiKey') or '').strip()
                secret_key = str(body.get('secretKey') or '').strip()
                if not 1 <= len(name) <= 60:
                    raise self.error(400, '请填写凭证名称（1-60 字）')
                if mode not in ('testnet', 'mainnet'):
                    raise self.error(400, '环境模式必须为 testnet 或 mainnet')
                if len(api_key) < 10 or len(secret_key) < 10:
                    raise self.error(400, '请填写有效的 Binance API Key 与 Secret Key')
                cid = 'bcred_' + uuid.uuid4().hex
                stamp = iso_now()
                db.execute(
                    'INSERT INTO broker_credentials VALUES(?,?,?,?,?,?,?,?)',
                    (cid, tenant, 'binance_futures', name, mode, json.dumps({'apiKey': api_key, 'secretKey': secret_key}), stamp, stamp),
                )
                return handler.response(201, {
                    'id': cid,
                    'name': name,
                    'mode': mode,
                    'apiKeyMasked': mask_api_key(api_key),
                    'secretMasked': mask_secret(secret_key),
                })

        if path == '/api/futures/accounts':
            if method == 'GET':
                try:
                    live_map = self.client.public_market_map()
                except Exception:
                    live_map = {}
                accounts = [
                    self._account_snapshot(db, r, live_map=live_map)
                    for r in db.execute('SELECT * FROM futures_accounts WHERE tenant_id=? ORDER BY created_at DESC', (tenant,))
                ]
                return handler.response(200, {'accounts': accounts})
            if method == 'POST':
                name = str(body.get('name') or '全攻全守合约账户').strip()
                mode = str(body.get('mode') or 'paper').strip().lower()
                leverage = int(body.get('leverage') or 5)
                initial = float(body.get('initialBalance') or 10000.0)
                cred_id = body.get('credentialId') or None
                if not 1 <= len(name) <= 80 or mode not in ('paper', 'testnet', 'mainnet'):
                    raise self.error(400, '账户名称或运行模式非法')
                if not 1 <= leverage <= 50 or not 50 <= initial <= 1e8:
                    raise self.error(400, '杠杆倍数（1-50x）或初始保证金（50-100,000,000 USDT）超出范围')
                if mode in ('testnet', 'mainnet'):
                    if not cred_id:
                        raise self.error(400, 'Testnet 或实盘模式必须选择已绑定的币安 API 密钥')
                    cred_row, cred_cfg = self._credential(db, tenant, cred_id)
                    if cred_row['mode'] != mode:
                        raise self.error(400, f'所选密钥环境 ({cred_row["mode"]}) 与账户模式 ({mode}) 不匹配')
                    try:
                        bals = self.client.signed_request('GET', '/fapi/v2/balance', {}, cred_cfg['apiKey'], cred_cfg['secretKey'], testnet=(mode == 'testnet'))
                        usdt_row = next((b for b in bals if b.get('asset') == 'USDT'), None)
                        if usdt_row and float(usdt_row.get('balance') or 0) > 0:
                            initial = float(usdt_row['balance'])
                    except Exception as exc:
                        raise self.error(502, f'验证币安合约账户失败：{exc}')
                aid = 'facc_' + uuid.uuid4().hex
                stamp = iso_now()
                db.execute(
                    'INSERT INTO futures_accounts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (aid, tenant, name, mode, cred_id, initial, initial, leverage, 0, json.dumps(FUTURES_DEFAULTS), 'stopped', initial, None, None, 0.0, stamp, stamp),
                )
                row = db.execute('SELECT * FROM futures_accounts WHERE id=?', (aid,)).fetchone()
                return handler.response(201, self._account_snapshot(db, row))

        m_acc = path.split('/')
        # /api/futures/accounts/<id>
        if len(m_acc) == 5 and m_acc[:4] == ['', 'api', 'futures', 'accounts'] and method == 'GET':
            row = self._owned_account(db, tenant, m_acc[4])
            return handler.response(200, self._account_snapshot(db, row))

        # /api/futures/accounts/<id>/order
        if len(m_acc) == 6 and m_acc[:4] == ['', 'api', 'futures', 'accounts'] and m_acc[5] == 'order' and method == 'POST':
            db.execute('BEGIN IMMEDIATE')
            row = self._owned_account(db, tenant, m_acc[4])
            symbol = str(body.get('symbol') or '').upper()
            action = str(body.get('action') or '').upper()
            if action not in ('OPEN_LONG', 'OPEN_SHORT', 'ADD_LONG', 'ADD_SHORT', 'REDUCE_HALF', 'REVERSE', 'LOCK_BREAKEVEN', 'CLOSE'):
                raise self.error(400, '交易动作必须为 OPEN_LONG、OPEN_SHORT、ADD_LONG、ADD_SHORT、REDUCE_HALF、REVERSE、LOCK_BREAKEVEN 或 CLOSE')
            margin_usdt = float(body['marginUsdt']) if body.get('marginUsdt') else None
            lev = int(body['leverage']) if body.get('leverage') else None
            res = self.execute_order(
                db, tenant, row, symbol, action,
                margin_usdt=margin_usdt, leverage=lev,
                reason=str(body.get('reason') or f'手动执行 {action}'),
                confirm=body.get('confirm'),
                execution_style=body.get('executionStyle'),
            )
            self._notify(tenant, row['id'])
            return handler.response(201, res)

        # /api/futures/accounts/<id>/flatten
        if len(m_acc) == 6 and m_acc[:4] == ['', 'api', 'futures', 'accounts'] and m_acc[5] == 'flatten' and method == 'POST':
            db.execute('BEGIN IMMEDIATE')
            row = self._owned_account(db, tenant, m_acc[4])
            if row['mode'] == 'mainnet' and body.get('confirm') != 'CONFIRM':
                raise self.error(409, '实盘主网一键全平需输入 CONFIRM 确认')
            stamp_iso = iso_now()
            db.execute("UPDATE futures_accounts SET autopilot_enabled=0,status='stopped',updated_at=? WHERE id=?", (stamp_iso, row['id']))
            cancelled = db.execute("UPDATE futures_conditional_orders SET status='cancelled',updated_at=? WHERE account_id=? AND status='open'", (stamp_iso, row['id'])).rowcount
            closed = []
            for p in db.execute('SELECT symbol FROM futures_positions WHERE account_id=? AND quantity>0', (row['id'],)).fetchall():
                fresh_row = db.execute('SELECT * FROM futures_accounts WHERE id=?', (row['id'],)).fetchone()
                r = self.execute_order(db, tenant, fresh_row, p['symbol'], 'CLOSE', reason='🚨 核按钮一键紧急全平避险', confirm=body.get('confirm'))
                closed.append({'symbol': p['symbol'], **r})
            self._event(db, row['id'], 'control', f'🚨 已执行一键紧急全平（停止滚仓、撤条件单 {cancelled} 笔、平仓 {len(closed)} 个品种）', {'closed': closed})
            updated = db.execute('SELECT * FROM futures_accounts WHERE id=?', (row['id'],)).fetchone()
            return handler.response(200, {'closed': closed, 'cancelledConditionals': cancelled, 'account': self._account_snapshot(db, updated)})

        # /api/futures/accounts/<id>/conditional-orders
        if len(m_acc) == 6 and m_acc[:4] == ['', 'api', 'futures', 'accounts'] and m_acc[5] == 'conditional-orders':
            row = self._owned_account(db, tenant, m_acc[4])
            if method == 'GET':
                items = [dict(r) for r in db.execute('SELECT * FROM futures_conditional_orders WHERE account_id=? ORDER BY created_at DESC LIMIT 50', (row['id'],))]
                return handler.response(200, {'orders': items})
            if method == 'POST':
                if row['mode'] == 'mainnet' and body.get('confirm') != 'CONFIRM':
                    raise self.error(409, '实盘主网预埋条件单需输入 CONFIRM 确认')
                sym = str(body.get('symbol') or '').upper()
                if sym not in FUTURES_UNIVERSE:
                    raise self.error(400, f'不支持的合约标的：{sym}')
                otype = str(body.get('orderType') or '')
                allowed = {'limit_long': 'OPEN_LONG', 'breakout_long': 'OPEN_LONG', 'limit_short': 'OPEN_SHORT', 'breakout_short': 'OPEN_SHORT', 'close_tp_long': 'CLOSE', 'close_sl_long': 'CLOSE', 'close_tp_short': 'CLOSE', 'close_sl_short': 'CLOSE'}
                if otype not in allowed:
                    raise self.error(400, '不支持的合约条件单类型')
                trig = float(body.get('triggerPrice') or 0.0)
                if not math.isfinite(trig) or trig <= 0:
                    raise self.error(400, '请填写大于 0 的触发价格')
                margin_u = float(body['marginUsdt']) if body.get('marginUsdt') else None
                lev = int(body['leverage']) if body.get('leverage') else int(row['leverage'])
                cid = 'fcond_' + uuid.uuid4().hex
                stamp_iso = iso_now()
                db.execute(
                    'INSERT INTO futures_conditional_orders VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (cid, tenant, row['id'], sym, otype, allowed[otype], trig, margin_u, lev, None, 'open', str(body.get('note') or '')[:120], stamp_iso, stamp_iso),
                )
                self.wakeup.set()
                return handler.response(201, {'id': cid})

        # /api/futures/accounts/<id>/conditional-orders/<cid>/cancel
        if len(m_acc) == 8 and m_acc[:4] == ['', 'api', 'futures', 'accounts'] and m_acc[5] == 'conditional-orders' and m_acc[7] == 'cancel' and method == 'POST':
            row = self._owned_account(db, tenant, m_acc[4])
            db.execute("UPDATE futures_conditional_orders SET status='cancelled',updated_at=? WHERE id=? AND account_id=? AND status='open'", (iso_now(), m_acc[6], row['id']))
            return handler.response(200, {'ok': True})

        # /api/futures/accounts/<id>/autopilot
        if len(m_acc) == 6 and m_acc[:4] == ['', 'api', 'futures', 'accounts'] and m_acc[5] == 'autopilot' and method == 'POST':
            db.execute('BEGIN IMMEDIATE')
            row = self._owned_account(db, tenant, m_acc[4])
            enabled = bool(body.get('enabled'))
            if row['mode'] == 'mainnet' and enabled and body.get('confirm') != 'CONFIRM':
                raise self.error(409, '开启实盘主网全自动合约滚仓前，必须输入 CONFIRM 确认')
            supplied = body.get('config') or {}
            merged = {**FUTURES_DEFAULTS, **json.loads(row['config_json'] or '{}'), **supplied}
            for k, (lo, hi) in FUTURES_LIMITS.items():
                v = float(merged[k])
                if not lo <= v <= hi:
                    raise self.error(400, f'合约风控参数超出范围：{k} ({lo}~{hi})')
                merged[k] = int(v) if k in ('maxPositions', 'intervalSeconds') else v
            merged['pyramidEnabled'] = bool(merged.get('pyramidEnabled', True))
            merged['scaleOutEnabled'] = bool(merged.get('scaleOutEnabled', True))
            merged['allowShort'] = bool(merged.get('allowShort', True))
            merged['volTargetEnabled'] = bool(merged.get('volTargetEnabled', True))
            merged['exchangeHardStopEnabled'] = bool(merged.get('exchangeHardStopEnabled', True))
            if merged.get('executionStyle') not in ('taker_instant', 'maker_priority'):
                merged['executionStyle'] = 'taker_instant'
            if merged.get('interval') not in ('5m', '15m', '1h', '4h'):
                merged['interval'] = '15m'
            lev = int(body.get('leverage') or row['leverage'])
            if not 1 <= lev <= 50:
                raise self.error(400, '杠杆倍数需在 1–50x 之间')
            status = 'running' if enabled else 'stopped'
            db.execute(
                'UPDATE futures_accounts SET autopilot_enabled=?,leverage=?,config_json=?,status=?,last_run=0,updated_at=? WHERE id=?',
                (int(enabled), lev, json.dumps(merged), status, iso_now(), row['id']),
            )
            self._event(db, row['id'], 'control', '已开启 7×24h 全攻全守合约滚仓引擎' if enabled else '已停止合约自动滚仓引擎', {'leverage': lev, 'config': merged})
            self.wakeup.set()
            updated = db.execute('SELECT * FROM futures_accounts WHERE id=?', (row['id'],)).fetchone()
            return handler.response(200, self._account_snapshot(db, updated))

        if path == '/api/futures/arbitrage' and method == 'GET':
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(handler.path).query)
            iv = (q.get('interval', ['1h'])[0] or '1h')
            if iv not in ('15m', '1h', '4h', '1d'):
                iv = '1h'
            try:
                live_map = self.client.public_market_map(cache_ttl=5.0)
            except Exception:
                live_map = {}
            carry = scan_funding_carry(live_map)
            pairs_out = []
            for sa, sb in STAT_ARB_UNIVERSE:
                try:
                    ba = self.client.klines(sa, interval=iv, limit=70, cache_ttl=30.0)
                    bb = self.client.klines(sb, interval=iv, limit=70, cache_ttl=30.0)
                    ev = evaluate_pair_cointegration(sa, ba, sb, bb)
                    if ev:
                        pairs_out.append(ev)
                except Exception:
                    continue
            pairs_out.sort(key=lambda x: (1 if x['signal'] != 'NEUTRAL' else 0, abs(x['zScore'])), reverse=True)
            open_arbs = [dict(r) for r in db.execute("SELECT * FROM futures_arb_pairs WHERE tenant_id=? AND status='open' ORDER BY opened_at DESC", (tenant,)).fetchall()]
            for oa in open_arbs:
                oa.pop('tenant_id', None)
            return handler.response(200, {'interval': iv, 'carryOpportunities': carry, 'pairOpportunities': pairs_out, 'openArbPairs': open_arbs})

        # /api/futures/accounts/<id>/arbitrage
        if len(m_acc) == 6 and m_acc[:4] == ['', 'api', 'futures', 'accounts'] and m_acc[5] == 'arbitrage' and method == 'POST':
            db.execute('BEGIN IMMEDIATE')
            row = self._owned_account(db, tenant, m_acc[4])
            if row['mode'] == 'mainnet' and body.get('confirm') != 'CONFIRM':
                raise self.error(409, '实盘主网开启双腿对冲套利需输入 CONFIRM 确认')
            stype = str(body.get('strategyType') or 'stat_arb')
            sym_a = str(body.get('legASymbol') or '').upper()
            side_a = str(body.get('legASide') or '').upper()
            sym_b = str(body.get('legBSymbol') or '').upper()
            side_b = str(body.get('legBSide') or '').upper()
            if sym_a not in FUTURES_UNIVERSE or sym_b not in FUTURES_UNIVERSE or sym_a == sym_b:
                raise self.error(400, '请选择两个不同的有效永续合约标的')
            if side_a not in ('LONG', 'SHORT') or side_b not in ('LONG', 'SHORT') or side_a == side_b:
                raise self.error(400, '市场中性套利要求双腿方向相反（一多一空）')
            tot_margin = max(20.0, float(body.get('marginUsdt') or 1000.0))
            lev = max(1, min(20, int(body.get('leverage') or min(5, row['leverage']))))
            half_m = round(tot_margin * 0.5, 2)
            act_a = 'OPEN_LONG' if side_a == 'LONG' else 'OPEN_SHORT'
            act_b = 'OPEN_LONG' if side_b == 'LONG' else 'OPEN_SHORT'
            res_a = self.execute_order(db, tenant, row, sym_a, act_a, margin_usdt=half_m, leverage=lev, reason=f'⚖️ 中性套利开立 A 腿 ({stype})', confirm=body.get('confirm'), execution_style='maker_priority')
            row_fresh = db.execute('SELECT * FROM futures_accounts WHERE id=?', (row['id'],)).fetchone()
            res_b = self.execute_order(db, tenant, row_fresh, sym_b, act_b, margin_usdt=half_m, leverage=lev, reason=f'⚖️ 中性套利开立 B 腿 ({stype})', confirm=body.get('confirm'), execution_style='maker_priority')
            pid = 'arb_' + uuid.uuid4().hex
            z_in = float(body['entryZscore']) if body.get('entryZscore') is not None else None
            db.execute(
                'INSERT INTO futures_arb_pairs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (pid, tenant, row['id'], stype, sym_a, side_a, sym_b, side_b, tot_margin, lev, z_in, None, 0.35, 3.6, 'open', str(body.get('note') or stype)[:120], iso_now(), None),
            )
            self._notify(tenant, row['id'])
            return handler.response(201, {'id': pid, 'legA': res_a, 'legB': res_b})

        # /api/futures/accounts/<id>/arbitrage/<pid>/close
        if len(m_acc) == 8 and m_acc[:4] == ['', 'api', 'futures', 'accounts'] and m_acc[5] == 'arbitrage' and m_acc[7] == 'close' and method == 'POST':
            db.execute('BEGIN IMMEDIATE')
            row = self._owned_account(db, tenant, m_acc[4])
            arb = db.execute("SELECT * FROM futures_arb_pairs WHERE id=? AND account_id=? AND status='open'", (m_acc[6], row['id'])).fetchone()
            if not arb:
                raise self.error(404, '未找到活跃的套利组合')
            closed_legs = []
            for sym_leg in (arb['leg_a_symbol'], arb['leg_b_symbol']):
                p_chk = db.execute('SELECT quantity FROM futures_positions WHERE account_id=? AND symbol=?', (row['id'], sym_leg)).fetchone()
                if p_chk and p_chk['quantity'] > 0:
                    fresh_r = db.execute('SELECT * FROM futures_accounts WHERE id=?', (row['id'],)).fetchone()
                    r_cl = self.execute_order(db, tenant, fresh_r, sym_leg, 'CLOSE', reason='⚖️ 中性套利组合双腿平仓落袋', confirm=body.get('confirm'))
                    closed_legs.append({'symbol': sym_leg, **r_cl})
            db.execute("UPDATE futures_arb_pairs SET status='closed',closed_at=? WHERE id=?", (iso_now(), arb['id']))
            self._notify(tenant, row['id'])
            return handler.response(200, {'id': arb['id'], 'closedLegs': closed_legs})

        # /api/futures/accounts/<id>/reconcile
        if len(m_acc) == 6 and m_acc[:4] == ['', 'api', 'futures', 'accounts'] and m_acc[5] == 'reconcile':
            row = self._owned_account(db, tenant, m_acc[4])
            if method == 'GET':
                return handler.response(200, self.reconcile_account(db, tenant, row, auto_heal=False))
            if method == 'POST':
                db.execute('BEGIN IMMEDIATE')
                return handler.response(200, self.reconcile_account(db, tenant, row, auto_heal=bool(body.get('autoHeal', True)), confirm=body.get('confirm')))

        raise self.error(404, '合约接口不存在')

    def start(self, stop_event):
        self.ws_stream.start(stop_event)
        def loop():
            while not stop_event.is_set():
                self.wakeup.wait(2.5)
                self.wakeup.clear()
                if stop_event.is_set():
                    break
                try:
                    with self.store.db() as db:
                        auto_ids = [r[0] for r in db.execute('SELECT id FROM futures_accounts WHERE autopilot_enabled=1').fetchall()]
                        cond_ids = [r[0] for r in db.execute("SELECT DISTINCT account_id FROM futures_conditional_orders WHERE status='open'").fetchall()]
                        arb_ids = [r[0] for r in db.execute("SELECT DISTINCT account_id FROM futures_arb_pairs WHERE status='open'").fetchall()]
                    for cid_acc in cond_ids:
                        if stop_event.is_set():
                            break
                        if cid_acc not in auto_ids:
                            try:
                                self.evaluate_conditionals(cid_acc)
                            except Exception:
                                pass
                    for aid_arb in arb_ids:
                        if stop_event.is_set():
                            break
                        if aid_arb not in auto_ids:
                            try:
                                self.evaluate_arb_pairs(aid_arb)
                            except Exception:
                                pass
                    for aid in auto_ids:
                        if stop_event.is_set():
                            break
                        try:
                            self.cycle_account(aid)
                        except Exception:
                            pass
                except Exception:
                    pass
        threading.Thread(target=loop, daemon=True, name='futures-autopilot').start()
