"""Persistent paper-only trading controller; all fills use the shared exchange validator."""
import json
import logging
import hashlib
import math
import queue
import re
import threading
import time
import uuid
from datetime import datetime,timezone
from potential import directional_outlook
from public_data import iso_now
from trade_analytics import analyze_paper_orders

logger=logging.getLogger(__name__)
import trading_rules as trading

DEFAULTS=dict(buyScore=65,maxPositionPct=20,reservePct=20,maxPositions=5,stopLossPct=8,takeProfitPct=20,trailingPct=10,maxDrawdownPct=15,dailyLossPct=5,maxDailyTrades=8,intervalSeconds=60,feeBps=3,slippageBps=5,aiMode='potential',aiBuyScore=55,aiSellScore=45)
LIMITS=dict(buyScore=(60,95),maxPositionPct=(1,60),reservePct=(2,80),maxPositions=(1,10),stopLossPct=(1,30),takeProfitPct=(2,500),trailingPct=(1,30),maxDrawdownPct=(2,50),dailyLossPct=(1,25),maxDailyTrades=(1,40),intervalSeconds=(60,3600),feeBps=(0,100),slippageBps=(0,100),aiBuyScore=(50,90),aiSellScore=(10,50))
AI_MODES={'potential','ai_fusion','hybrid','topk_rotation','turbo_offense'}
INTEGER_FIELDS={'maxPositions','maxDailyTrades','intervalSeconds'}
MARKET={'CNY':'CN','HKD':'HK','USD':'US'}
CORE_PRIORITY={
    'CN':('sh600519','sh601318','sh600036','sh600030','sh601166','sh600276','sh600900','sh601012','sh601899','sh600887','sh601398','sh600028','sh601857','sh600309','sh603259','sh688256','sh688041','sh688012','sh688008','sh603019','sh601127','sz000858','sz000333','sz002594','sz300750','sz000001','sz002415','sz300059','sz000651','sz002475','sz002714','sz300015','sz002352','sz000568','sz300124','sz002371','sz300274','sz300760','sz300308','sz300502','sz300394','sz300033','sz002463','sz000977'),
    'HK':('00700','09988','03690','00941','01299','00005','00388','01810','09618','09999','01211','02318','00939','01398','03988','00883','00857','02020','00027','00016','00001','00006','00669','02382','09888','02015','01024','00981','01093','02269','09868','09961','09626','01347','00285','09992','02899'),
    'US':('AAPL','MSFT','NVDA','GOOGL','AMZN','META','TSLA','BRK.B','AVGO','JPM','LLY','V','UNH','XOM','MA','COST','HD','PG','JNJ','ABBV','CRM','AMD','NFLX','ORCL','KO','PEP','WMT','BAC','QCOM','AMAT','PLTR','SMCI','APP','COIN','MSTR','ARM','CRWD','PANW','SNOW','NET','MU','MRVL','ANET','TSM','DELL','VST','CEG','GEV','HOOD','UBER','SHOP'),
}


def _session_elapsed_fraction(market, now_dt=None):
    t = trading.local_time(market, now_dt)
    m = t.hour * 60 + t.minute
    if market == 'CN':
        if m <= 570: return 0.12
        if m < 690: return max(0.12, (m - 570) / 240.0)
        if m < 780: return 0.50
        return min(1.0, max(0.50, (120 + m - 780) / 240.0))
    if market == 'HK':
        if m <= 570: return 0.12
        if m < 720: return max(0.12, (m - 570) / 330.0)
        if m < 780: return 150.0 / 330.0
        return min(1.0, max(0.45, (150 + m - 780) / 330.0))
    if m <= 570: return 0.12
    return min(1.0, max(0.12, (m - 570) / 390.0))


def _intraday_bars(market, bars, quote, trade_date):
    """Synthesize a strictly causal intraday daily bar from live quote snapshot."""
    if not bars or not quote or not trade_date:
        return bars
    price = quote.get('price')
    if not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0:
        return bars
    last_date = bars[-1].get('date', '')
    if trade_date < last_date:
        return bars
    prev_close = float(bars[-1]['close']) if last_date < trade_date else (float(bars[-2]['close']) if len(bars) >= 2 else float(price))
    o = float(quote.get('open') or quote.get('previousClose') or prev_close)
    if not math.isfinite(o) or o <= 0:
        o = float(price)
    h = max(float(quote.get('high') or price), o, float(price))
    l_raw = float(quote.get('low') or price)
    l = min(l_raw if l_raw > 0 else float(price), o, float(price))
    recent_vols = [float(b['volume']) for b in bars[-20:] if b.get('volume') and float(b['volume']) > 0]
    avg_vol = (sum(recent_vols) / len(recent_vols)) if recent_vols else 100000.0
    q_vol = quote.get('volume')
    if isinstance(q_vol, (int, float)) and math.isfinite(q_vol) and q_vol > 0:
        raw_vol = float(q_vol) * (100.0 if quote.get('volumeUnit') == '手' else 1.0)
        frac = _session_elapsed_fraction(market)
        proj_vol = max(0.25 * avg_vol, min(8.0 * avg_vol, raw_vol / frac))
    else:
        proj_vol = avg_vol
    live_bar = {
        'date': trade_date,
        'open': round(o, 4),
        'high': round(h, 4),
        'low': round(l, 4),
        'close': round(float(price), 4),
        'volume': round(proj_vol, 2),
    }
    if last_date == trade_date:
        return bars[:-1] + [live_bar]
    return bars + [live_bar]


def normalize_split_cliffs(bars):
    """Causally forward-adjust unadjusted stock split / bonus-share cliffs so MA, ATR & AI signals never misfire."""
    if not bars or len(bars) < 3:
        return bars
    out = [dict(b) for b in bars]
    cum_factor = 1.0
    # Traverse backward using unmutated `bars` to detect overnight split ratios, scaling `out[i - 1]` cleanly!
    for i in range(len(bars) - 1, 0, -1):
        c_prev = float(bars[i - 1].get('close') or 0.0)
        o_cur = float(bars[i].get('open') or 0.0)
        c_cur = float(bars[i].get('close') or 0.0)
        if c_prev > 0 and o_cur > 0 and c_cur > 0:
            gap_ratio = o_cur / c_prev
            intraday_body = abs(c_cur - o_cur) / o_cur
            if 0.05 <= gap_ratio <= 0.76 and intraday_body <= 0.095:
                cum_factor *= gap_ratio
        if abs(cum_factor - 1.0) > 1e-4:
            prev_b = out[i - 1]
            for k in ('open', 'high', 'low', 'close'):
                if prev_b.get(k):
                    prev_b[k] = round(float(prev_b[k]) * cum_factor, 4)
            if prev_b.get('volume') and cum_factor > 0:
                prev_b['volume'] = round(float(prev_b['volume']) / cum_factor, 2)
    return out


def detect_cn_broken_board(symbol, quote):
    """Detect A-share Broken Limit-Up ('炸板大面') & deep intraday upper-shadow traps ('冲高回落避雷针')."""
    res = {'isBrokenBoard': False, 'isUpperShadowTrap': False, 'pullbackFromHighPct': 0.0, 'highGainPct': 0.0}
    if not quote:
        return res
    px = float(quote.get('price') or 0.0)
    hi = float(quote.get('high') or 0.0)
    prev = float(quote.get('previousClose') or 0.0)
    if min(px, hi, prev) <= 0 or hi < px:
        return res
    sym_u = str(symbol or '').upper().split(':')[-1]
    if sym_u.startswith(('SH688', 'SZ300', 'SZ301')):
        limit_touch_pct = 18.8   # 20cm STAR / ChiNext board near/at limit-up
        rally_trap_pct = 11.0
    elif sym_u.startswith('BJ'):
        limit_touch_pct = 28.0   # 30cm BSE board
        rally_trap_pct = 15.0
    else:
        limit_touch_pct = 9.4    # 10cm Main board
        rally_trap_pct = 6.2

    high_gain_pct = (hi / prev - 1.0) * 100.0
    cur_gain_pct = (px / prev - 1.0) * 100.0
    pullback_pct = (hi - px) / hi * 100.0
    res['highGainPct'] = round(high_gain_pct, 2)
    res['pullbackFromHighPct'] = round(pullback_pct, 2)

    if high_gain_pct >= limit_touch_pct and pullback_pct >= 3.2:
        res['isBrokenBoard'] = True
    elif high_gain_pct >= rally_trap_pct and pullback_pct >= 4.8 and cur_gain_pct <= high_gain_pct * 0.35:
        res['isUpperShadowTrap'] = True
    return res


def _atr_pct(bars, period=14):
    """Compute causal 14-day ATR as a fraction of latest close."""
    bars = normalize_split_cliffs(bars)
    if not bars or len(bars) < period + 1:
        return None
    tail = bars[-(period + 1):]
    trs = []
    for i in range(1, len(tail)):
        h, l, c_prev = float(tail[i]['high']), float(tail[i]['low']), float(tail[i - 1]['close'])
        if min(h, l, c_prev) <= 0:
            continue
        trs.append(max(h - l, abs(h - c_prev), abs(l - c_prev)) / c_prev)
    if len(trs) < period // 2:
        return None
    val = sum(trs) / len(trs)
    return val if 0.004 <= val <= 0.18 else None


def _conviction_scale(score, turbo=False):
    """Conviction-tiered position sizing multiplier for AI signals."""
    if turbo:
        if score >= 74.0:
            return 1.15
        if score >= 64.0:
            return 1.00
        return 0.85
    if score >= 70.0:
        return 1.00
    if score >= 60.0:
        return 0.80
    return 0.60


def _breakout_profile(market, symbol, raw_bars, quote=None):
    """Causal trend & breakout diagnostics: MA10, MA20, 20d breakout, and board elasticity bonus."""
    info = {'ma10': None, 'ma20': None, 'high20': None, 'volRatio': 1.0, 'isBreakout': False, 'elasticBonus': 0.0}
    sym_u = (symbol or '').upper()
    if market == 'CN' and (sym_u.startswith('SH688') or sym_u.startswith('SZ300') or sym_u.startswith('SZ301') or sym_u.startswith('BJ')):
        info['elasticBonus'] = 0.004  # Prioritize 20cm/30cm high-elasticity boards in Turbo mode
    elif market == 'US' and sym_u in {'TQQQ', 'SOXL', 'UPRO', 'NVDL', 'TSLL', 'SQQQ', 'SOXS', 'NVDA', 'MSTR', 'PLTR', 'SMCI', 'COIN', 'AMD', 'TSLA', 'APP'}:
        info['elasticBonus'] = 0.004
    elif market == 'HK' and sym_u in {'07226', '07552', '07200', '07500', '01810', '09868', '03690', '00981', '01024'}:
        info['elasticBonus'] = 0.004
    try:
        bars = json.loads(raw_bars) if isinstance(raw_bars, str) else (raw_bars or [])
        bars = normalize_split_cliffs(bars)
        if len(bars) < 12:
            return info
        closes = [float(b['close']) for b in bars[-22:] if b.get('close') and float(b['close']) > 0]
        highs = [float(b.get('high') or b['close']) for b in bars[-21:-1] if b.get('close')]
        vols = [float(b.get('volume') or 0) for b in bars[-21:-1] if b.get('volume') and float(b['volume']) > 0]
        if len(closes) >= 10:
            info['ma10'] = sum(closes[-10:]) / 10.0
        if len(closes) >= 20:
            info['ma20'] = sum(closes[-20:]) / 20.0
        if highs:
            info['high20'] = max(highs)
        cur_p = float(quote['price']) if (quote and quote.get('price')) else closes[-1]
        if vols and quote and quote.get('volume'):
            avg_v = sum(vols) / len(vols)
            raw_v = float(quote['volume']) * (100.0 if quote.get('volumeUnit') == '手' else 1.0)
            proj_v = raw_v / max(0.12, _session_elapsed_fraction(market))
            info['volRatio'] = proj_v / max(1.0, avg_v)
        above_trend = (info['ma10'] is None or cur_p >= info['ma10'] * 0.995) and (info['ma20'] is None or cur_p >= info['ma20'])
        near_high = (info['high20'] is None or cur_p >= info['high20'] * 0.965)
        info['isBreakout'] = bool(above_trend and (near_high or info['volRatio'] >= 1.25))
    except Exception:
        pass
    return info


def _round_trip_cost(market, config):
    stamp_bps = 5.0 if market == 'CN' else (20.0 if market == 'HK' else 0.2)
    return (2.0 * float(config.get('feeBps', 3.0)) + 2.0 * float(config.get('slippageBps', 5.0)) + stamp_bps) / 10000.0


def _liquidity_cap_budget(raw_bars, max_participation=0.02, retail_floor=150000.0):
    """Cap single-order budget at 2% of 20-day average daily turnover (with retail floor) to prevent book sweep."""
    try:
        bars = json.loads(raw_bars) if isinstance(raw_bars, str) else (raw_bars or [])
        if len(bars) < 20:
            return None
        turnovers = [
            float(b['close']) * float(b['volume'])
            for b in bars[-20:]
            if b.get('close') and b.get('volume') and float(b['close']) > 0 and float(b['volume']) > 0
        ]
        if len(turnovers) < 12:
            return None
        adv20 = sum(turnovers) / len(turnovers)
        return max(retail_floor, adv20 * max_participation)
    except Exception:
        return None


def _return_map_from_bars(raw_bars, window=35):
    try:
        bars = json.loads(raw_bars) if isinstance(raw_bars, str) else (raw_bars or [])
        tail = bars[-(window + 1):]
        out = {}
        for i in range(1, len(tail)):
            c0, c1 = float(tail[i - 1]['close']), float(tail[i]['close'])
            if c0 > 0 and c1 > 0:
                out[tail[i]['date']] = c1 / c0 - 1.0
        return out
    except Exception:
        return {}


def _pearson_dict(a, b, min_overlap=15):
    common = [d for d in a if d in b]
    if len(common) < min_overlap:
        return None
    xs = [a[d] for d in common]
    ys = [b[d] for d in common]
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 1e-12 or vy <= 1e-12:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(vx * vy)


def _exceeds_cluster_cap(db, tenant, account_id, stock, corr_cap=0.78, max_sector=2, max_corr_peers=1):
    """Prevent stacking >2 same-sector or highly return-correlated (r>=0.78) positions."""
    held_rows = db.execute('SELECT symbol FROM paper_positions WHERE account_id=? AND quantity>0', (account_id,)).fetchall()
    if len(held_rows) < 2:
        return False
    cand_sym = stock['market'] + ':' + stock['symbol']
    cand_sec = (stock.get('sector') or '').strip()
    if cand_sec:
        same_sec = 0
        pairs = [r['symbol'].split(':', 1) for r in held_rows if ':' in r['symbol']]
        if pairs:
            by_mkt = {}
            for m_k, s_k in pairs:
                by_mkt.setdefault(m_k, []).append(s_k)
            for m_k, syms in by_mkt.items():
                ph = ','.join('?' for _ in syms)
                for s_row in db.execute(f'SELECT sector FROM market_stocks WHERE market=? AND symbol IN ({ph})', (m_k, *syms)):
                    if (s_row['sector'] or '').strip() == cand_sec:
                        same_sec += 1
        if same_sec >= max_sector:
            return True
    cand_ds = db.execute('SELECT bars FROM datasets WHERE tenant_id=? AND symbol=? ORDER BY imported_at DESC LIMIT 1', (tenant, cand_sym)).fetchone()
    if not cand_ds:
        return False
    cand_rets = _return_map_from_bars(cand_ds['bars'])
    if len(cand_rets) < 15:
        return False
    corr_peers = 0
    for r in held_rows:
        h_ds = db.execute('SELECT bars FROM datasets WHERE tenant_id=? AND symbol=? ORDER BY imported_at DESC LIMIT 1', (tenant, r['symbol'])).fetchone()
        if not h_ds:
            continue
        c_val = _pearson_dict(cand_rets, _return_map_from_bars(h_ds['bars']))
        if c_val is not None and c_val >= corr_cap:
            corr_peers += 1
            if corr_peers > max_corr_peers:
                return True
    return False

def compute_market_regime(bench_bars, quote_changes=None):
    """Strictly causal 4-stage institutional Market Regime state machine (index trend + breadth + vol)."""
    closes = [float(b['close']) for b in (bench_bars or [])[-65:] if b.get('close') and float(b['close']) > 0]
    chgs = [float(x) for x in (quote_changes or []) if isinstance(x, (int, float)) and math.isfinite(x)]
    breadth = (sum(1 for x in chgs if x > 0) / len(chgs)) if len(chgs) >= 5 else None
    surge_ratio = (sum(1 for x in chgs if x >= 4.0) / len(chgs)) if len(chgs) >= 5 else 0.0

    if len(closes) < 20:
        return {'regime': 'unknown', 'exposureCap': 0.0, 'scoreBonus': 0.0, 'turboPosBoost': 0.0, 'breadth': round(breadth, 3) if breadth is not None else None}

    last_c = closes[-1]
    ma10 = sum(closes[-10:]) / 10.0
    ma20 = sum(closes[-20:]) / 20.0
    ma60 = sum(closes[-60:]) / 60.0 if len(closes) >= 60 else ma20
    ret5 = (last_c / closes[-6] - 1.0) if len(closes) >= 6 else 0.0
    rets = [closes[i] / closes[i - 1] - 1.0 for i in range(max(1, len(closes) - 14), len(closes))]
    ann_vol = (math.sqrt(sum(r * r for r in rets) / max(1, len(rets))) * math.sqrt(252.0)) if rets else 0.18

    base = {
        'indexClose': round(last_c, 2),
        'ma10': round(ma10, 2),
        'ma20': round(ma20, 2),
        'ma60': round(ma60, 2),
        'ret5': round(ret5, 4),
        'annualVol': round(ann_vol, 4),
        'breadth': round(breadth, 3) if breadth is not None else None,
        'surgeRatio': round(surge_ratio, 3),
    }
    if (last_c < ma20 * 0.97 and ret5 <= -0.038) or (last_c < ma20 and breadth is not None and breadth < 0.22):
        return {**base, 'regime': 'defensive', 'exposureCap': 0.40, 'scoreBonus': 5.5, 'turboPosBoost': 0.65}
    if last_c < ma20 and (ret5 <= -0.015 or (breadth is not None and breadth < 0.38)):
        return {**base, 'regime': 'caution', 'exposureCap': 0.70, 'scoreBonus': 2.0, 'turboPosBoost': 0.85}
    if last_c > ma10 > ma20 and (ret5 >= 0.015 or (breadth is not None and breadth >= 0.60) or surge_ratio >= 0.06):
        return {**base, 'regime': 'super_bull', 'exposureCap': 1.0, 'scoreBonus': -1.5, 'turboPosBoost': 1.12}
    return {**base, 'regime': 'bull', 'exposureCap': 1.0, 'scoreBonus': 0.0, 'turboPosBoost': 1.0}


def rank_sector_leaders(db, market, top_n=6):
    """Aggregate real-time sector capital inflow, breadth, surge count & #1 leading stock."""
    buckets = {}
    rows = db.execute(
        'SELECT s.symbol,s.name,s.sector,q.quote FROM market_quotes q JOIN market_stocks s ON s.market=q.market AND s.symbol=q.symbol WHERE q.market=? AND q.error IS NULL AND q.quote IS NOT NULL',
        (market,),
    ).fetchall()
    for r in rows:
        sec = (r['sector'] or '').strip()
        if not sec or sec in ('未分类', 'Other', 'Unknown', '-'):
            continue
        try:
            qd = json.loads(r['quote'])
            chg = qd.get('changePct')
            if chg is None or not math.isfinite(float(chg)):
                continue
            chg = float(chg)
            amt = float(qd.get('amount') or qd.get('volume') or 0.0)
        except Exception:
            continue
        b = buckets.setdefault(sec, {'sector': sec, 'count': 0, 'up': 0, 'surge': 0, 'sumChg': 0.0, 'turnover': 0.0, 'leader': None})
        b['count'] += 1
        if chg > 0:
            b['up'] += 1
        if chg >= 4.5:
            b['surge'] += 1
        b['sumChg'] += chg
        b['turnover'] += max(0.0, amt)
        if b['leader'] is None or chg > b['leader']['changePct']:
            b['leader'] = {'symbol': r['symbol'], 'name': r['name'], 'changePct': round(chg, 2)}

    min_members = 2 if len(rows) >= 12 else 1
    ranked = []
    for sec, b in buckets.items():
        if b['count'] < min_members:
            continue
        avg_chg = b['sumChg'] / b['count']
        up_ratio = b['up'] / b['count']
        surge_density = b['surge'] / b['count']
        heat = 50.0 + avg_chg * 6.2 + (up_ratio - 0.5) * 32.0 + surge_density * 45.0
        heat = max(5.0, min(99.0, round(heat, 1)))
        ranked.append({
            'sector': sec,
            'heatScore': heat,
            'avgChangePct': round(avg_chg, 2),
            'upRatio': round(up_ratio, 3),
            'surgeCount': b['surge'],
            'stockCount': b['count'],
            'leader': b['leader'],
        })
    ranked.sort(key=lambda x: (x['heatScore'], x['avgChangePct'], x['surgeCount']), reverse=True)
    for idx, item in enumerate(ranked, start=1):
        item['rank'] = idx
    return ranked[:top_n] if top_n else ranked


class AutoTrader:
    def __init__(self,server,execute,error):
        self.server=server;self.store=server.store;self.execute=execute;self.error=error
        self.wakeup=threading.Event();self.prepare_wakeup=threading.Event();self.dirty_lock=threading.Lock();self.dirty_markets={}
        self._ai_jobs=queue.Queue(maxsize=64);self._ai_lock=threading.Lock();self._ai_pending=set();self._ai_results={};self._ai_worker_started=False;self._ai_last_error=None
    def quote_committed(self,market):
        with self.dirty_lock:self.dirty_markets.setdefault(market,time.perf_counter_ns())
        self.wakeup.set()
    def event(self,db,account,kind,message,detail=None):
        stamp=iso_now();payload=json.dumps(detail or{},ensure_ascii=False)
        if kind in ('wait','cycle'):
            last=db.execute('SELECT id,created_at,kind,message FROM paper_auto_events WHERE account_id=? ORDER BY id DESC LIMIT 1',(account,)).fetchone()
            if last and last['kind']==kind and last['message']==message:
                try:
                    if 0<=(datetime.now(timezone.utc)-datetime.fromisoformat(last['created_at'])).total_seconds()<55:
                        db.execute('UPDATE paper_auto_events SET created_at=?,detail=? WHERE id=?',(stamp,payload,last['id']));return
                except Exception:pass
        db.execute('INSERT INTO paper_auto_events(account_id,created_at,kind,message,detail) VALUES(?,?,?,?,?)',(account,stamp,kind,message,payload))
    def api(self,handler,db,user,path,body):
        match=re.fullmatch(r'/api/paper/accounts/([^/]+)/autopilot',path)
        if not match:raise self.error(404,'自动交易接口不存在')
        identity=match[1];account=db.execute('SELECT * FROM paper_accounts WHERE id=? AND tenant_id=?',(identity,user['tenant_id'])).fetchone()
        if not account:raise self.error(404,'模拟账户不存在')
        if handler.command=='POST':
            if not isinstance(body.get('enabled'),bool):raise self.error(400,'必须明确指定开启或停止')
            supplied=body.get('config',{})
            if not isinstance(supplied,dict)or set(supplied)-set(DEFAULTS):raise self.error(400,'自动交易参数非法')
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT * FROM paper_autopilot WHERE account_id=?',(identity,)).fetchone()
            config={**DEFAULTS,**(json.loads(old['config'])if old else{}),**supplied}
            for key,value in config.items():
                if key=='aiMode':
                    if value not in AI_MODES:raise self.error(400,'信号源必须为 potential、ai_fusion、hybrid、topk_rotation 或 turbo_offense')
                    continue
                lo,hi=LIMITS[key]
                if isinstance(value,bool)or not isinstance(value,(int,float))or not math.isfinite(value)or not lo<=value<=hi or (key in INTEGER_FIELDS and int(value)!=value):raise self.error(400,'参数超出范围：'+key)
            enabled=body['enabled']
            if enabled and (not self.server.strict_data or account['currency']not in MARKET):raise self.error(409,'自动交易仅支持真实行情模式下的 CNY、HKD、USD 模拟账户')
            if enabled and supplied and old and old['enabled']:raise self.error(409,'请先停止，再修改风险参数')
            has_workspace_data = db.execute('SELECT 1 FROM datasets WHERE tenant_id=? AND currency=? UNION SELECT 1 FROM potential_results r JOIN market_stocks s ON s.market=r.market AND s.symbol=r.symbol WHERE r.tenant_id=? AND s.currency=? LIMIT 1',(user['tenant_id'],account['currency'],user['tenant_id'],account['currency'])).fetchone()
            has_market_directory = db.execute('SELECT 1 FROM market_stocks WHERE market=? AND currency=? LIMIT 1',(MARKET.get(account['currency']),account['currency'])).fetchone()
            if enabled and not has_workspace_data and not has_market_directory:raise self.error(409,'请先同步该市场股票目录或导入至少一只真实股票')
            db.execute('INSERT INTO paper_autopilot(account_id,tenant_id,enabled,config,status,updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(account_id) DO UPDATE SET enabled=excluded.enabled,config=excluded.config,status=excluded.status,updated_at=excluded.updated_at',(identity,user['tenant_id'],int(enabled),json.dumps(config),'waiting'if enabled else'stopped',iso_now()))
            if enabled and old and old['status']=='risk_paused':db.execute('UPDATE paper_autopilot SET high_water=NULL,day=NULL,day_equity=NULL,last_run=0 WHERE account_id=?',(identity,))
            self.event(db,identity,'control','已开启自动模拟交易'if enabled else'已停止自动模拟交易',{'config':config})
            if enabled and not has_workspace_data and has_market_directory:
                self.event(db,identity,'wait','当前工作区暂无已分析股票，后台将自动排队扫描该市场真实资料后再开始评估',{'market':MARKET.get(account['currency'])})
        elif handler.command!='GET':raise self.error(405,'不支持的操作')
        row=db.execute('SELECT * FROM paper_autopilot WHERE account_id=?',(identity,)).fetchone()
        value=dict(row)if row else dict(account_id=identity,enabled=False,config=DEFAULTS,status='stopped',high_water=None,last_run=0)
        value.pop('tenant_id',None);value['enabled']=bool(value['enabled']);value['config']=json.loads(value['config'])if isinstance(value['config'],str)else value['config']
        value['events']=[{**dict(r),'detail':json.loads(r['detail'])}for r in db.execute('SELECT created_at,kind,message,detail FROM paper_auto_events WHERE account_id=? ORDER BY id DESC LIMIT 50',(identity,))]
        with self._ai_lock:
            value['aiStatus']={'pending':len(self._ai_pending),'lastError':self._ai_last_error}
        value['triggerMode']='committed_quote_event';value['fallbackIntervalSeconds']=value['config']['intervalSeconds']
        scan=db.execute("SELECT status,progress,total,failed_count,current_symbol,updated_at FROM potential_jobs WHERE tenant_id=? AND market=? AND kind='auto_scan' ORDER BY created_at DESC LIMIT 1",(user['tenant_id'],MARKET.get(account['currency']))).fetchone()
        value['marketScan']=dict(scan)if scan else None
        market=MARKET.get(account['currency'])
        value['scanCoverage']={'directory':db.execute('SELECT count(*) FROM market_stocks WHERE market=?',(market,)).fetchone()[0],'analyzed':db.execute('SELECT count(*) FROM potential_results WHERE tenant_id=? AND market=?',(user['tenant_id'],market)).fetchone()[0]}
        result=handler.response(200,value)
        if handler.command=='POST':
            self.prepare_wakeup.set();self.wakeup.set();self.server.paper_events.publish(user['tenant_id'],identity)
        return result
    def _async_ai(self, key, operation, ttl=45):
        """Return only fresh results; run slow model calls away from trading locks."""
        now=time.monotonic()
        with self._ai_lock:
            cached=self._ai_results.get(key)
            if cached and now-cached[0] < (ttl if cached[1] is not None else 30):
                return cached[1]
            if key not in self._ai_pending:
                try:
                    self._ai_jobs.put_nowait((key,operation,now))
                    self._ai_pending.add(key)
                except queue.Full:
                    self._ai_last_error={'message':'AI 请求队列已满，等待重试','at':iso_now()}
            if not self._ai_worker_started:
                self._ai_worker_started=True
                for index in range(4):
                    threading.Thread(target=self._ai_work,daemon=True,name='paper-ai-predictions-%d'%index).start()
        return None
    def _ai_work(self):
        while True:
            key,operation,queued_at=self._ai_jobs.get()
            error=None
            try:
                if time.monotonic()-queued_at >= 15:
                    error='AI 请求排队超时，将重新尝试'
                    result=None
                else:
                    result=operation()
            except Exception as exc:
                logger.warning('后台 AI 请求失败 (%s): %s',key[0],exc)
                error='AI 服务请求失败，请检查服务日志'
                result=None
            with self._ai_lock:
                if error:self._ai_last_error={'message':error,'at':iso_now()}
                elif result is not None:self._ai_last_error=None
                self._ai_results[key]=(queued_at,result)
                self._ai_pending.discard(key)
                if len(self._ai_results)>512:
                    oldest=min(self._ai_results,key=lambda k:self._ai_results[k][0])
                    del self._ai_results[oldest]
            self._ai_jobs.task_done()
            if result is not None:self.wakeup.set()
    def ai_signal(self,db,tenant,market,symbol,quote=None,trade_date=None):
        ai=getattr(self.server,'ai',None)
        if not ai:return None
        row=db.execute('SELECT bars FROM datasets WHERE tenant_id=? AND symbol=? ORDER BY imported_at DESC LIMIT 1',(tenant,market+':'+symbol)).fetchone()
        if not row:return None
        try:
            bars=normalize_split_cliffs(json.loads(row['bars']))
            if len(bars)<20:return None
            if quote and trade_date:bars=_intraday_bars(market,bars,quote,trade_date)
            last=bars[-1]
            # Bucket prices conservatively so a material move invalidates old predictions.
            price=float(last.get('close') or 0)
            key=('predict',tenant,market,symbol,last.get('date'),len(bars),round(math.log(price)/0.003) if price>0 else 0)
            return self._async_ai(key,lambda:ai.predict(market,symbol,bars,horizon=5,use_kronos=True,cache_ttl=0))
        except Exception:
            return None
    def market_regime(self,market,db=None,force_eval=False):
        """Evaluate 4-stage index trend & breadth regime from cached 5y benchmark bars + live quotes."""
        ai=getattr(self.server,'ai',None)
        if not force_eval and (not ai or not getattr(ai,'auto_start',False)):
            return {'regime':'unknown','exposureCap':0.0,'scoreBonus':0.0,'turboPosBoost':0.0}
        now_m=time.monotonic()
        cached=getattr(self,'_regime_cache',{}).get(market)
        if not force_eval and cached and now_m-cached[0]<90:
            return cached[1]
        if not hasattr(self,'_regime_cache'):
            self._regime_cache={}
        bench_bars=[]
        quote_chgs=[]
        try:
            from pathlib import Path
            panel_file=Path(__file__).resolve().parent.parent/'runtime'/'ai_models'/'panels'/f'{market}_5y.json'
            if panel_file.exists():
                bench_bars=(json.loads(panel_file.read_text(encoding='utf-8')).get('benchmark') or {}).get('bars') or []
        except Exception:
            bench_bars=[]
        try:
            def _collect_chgs(conn):
                out=[]
                for r in conn.execute('SELECT quote FROM market_quotes WHERE market=? AND error IS NULL AND quote IS NOT NULL LIMIT 800',(market,)):
                    try:
                        c=json.loads(r['quote']).get('changePct')
                        if c is not None:out.append(float(c))
                    except Exception:pass
                return out
            if db is not None:
                quote_chgs=_collect_chgs(db)
            else:
                with self.store.db() as conn:
                    quote_chgs=_collect_chgs(conn)
        except Exception:
            quote_chgs=[]
        info=compute_market_regime(bench_bars,quote_chgs)
        if not force_eval:
            self._regime_cache[market]=(now_m,info)
        return info
    def topk_rankings(self,market):
        ai=getattr(self.server,'ai',None)
        if not ai:return None
        return self._async_ai(('rankings',market),lambda:ai.portfolio_rankings(market,cache_ttl=0))
    def candidates(self,db,tenant,currency,threshold,ai_mode='potential'):
        values=[]
        seen=set()
        mkt=MARKET[currency]
        if ai_mode in ('topk_rotation','ai_fusion','turbo_offense'):
            snap=self.topk_rankings(mkt)
            if snap and snap.get('rankings'):
                limit_n=35 if ai_mode=='topk_rotation' else 28
                for item in snap['rankings']:
                    if len(values)>=limit_n:break
                    row=db.execute('SELECT * FROM market_stocks WHERE market=? AND symbol=?',(mkt,item['symbol'])).fetchone()
                    if not row:continue
                    if mkt=='CN' and re.search(r'ST|退',(row['name'] or '').upper()):continue
                    stock=dict(row);stock['_rank']=item['rank'];stock['_targetWeight']=item.get('targetWeight',0.0);stock['_ensembleScore']=item.get('ensembleScore',0.0)
                    values.append(stock);seen.add((stock['market'],stock['symbol']))
                if ai_mode=='topk_rotation' and values:return values
        for row in db.execute('SELECT s.*,r.result FROM potential_results r JOIN market_stocks s ON s.market=r.market AND s.symbol=r.symbol WHERE r.tenant_id=? AND r.market=? AND s.currency=? AND r.score>=? ORDER BY r.score DESC LIMIT 120',(tenant,mkt,currency,threshold if ai_mode not in ('ai_fusion','turbo_offense') else 0)):
            stock=dict(row)
            if (stock['market'],stock['symbol']) in seen:continue
            if mkt=='CN' and re.search(r'ST|退',(stock['name'] or '').upper()):continue
            result=json.loads(stock.pop('result'));momentum=next((f['score']for f in result.get('factors',[])if f['key']=='momentum'),None)
            if ai_mode in ('ai_fusion','turbo_offense') or (result.get('sufficient')and momentum is not None and momentum>=55):
                values.append(stock);seen.add((stock['market'],stock['symbol']))
            if len(values)>=35:break
        if ai_mode in ('ai_fusion','turbo_offense') and len(values)<38:
            # Also scan full-market live quotes for liquid intraday movers across ALL directory stocks
            hi_chg = 16.5 if ai_mode=='turbo_offense' else 8.5
            for row in db.execute('SELECT s.*,q.quote FROM market_quotes q JOIN market_stocks s ON s.market=q.market AND s.symbol=q.symbol WHERE q.market=? AND q.error IS NULL AND q.quote IS NOT NULL LIMIT 600',(mkt,)):
                if (row['market'],row['symbol']) in seen:continue
                if mkt=='CN' and re.search(r'ST|退',(row['name'] or '').upper()):continue
                try:
                    qd=json.loads(row['quote'])
                    chg=qd.get('changePct')
                    amt=qd.get('amount') or qd.get('volume') or 0
                    if chg is not None and 1.2<=float(chg)<=hi_chg and float(amt)>0:
                        st={k:row[k] for k in ('market','symbol','name','exchange','currency','sector','source')}
                        st['_moverChg']=float(chg)
                        values.append(st);seen.add((st['market'],st['symbol']))
                except Exception:pass
                if len(values)>=42:break
        if ai_mode in ('ai_fusion','turbo_offense') and len(values)<35:
            for row in db.execute('SELECT s.* FROM datasets d JOIN dataset_sources ds ON ds.dataset_id=d.id JOIN market_stocks s ON s.market=ds.market AND s.symbol=ds.symbol WHERE d.tenant_id=? AND d.currency=? ORDER BY d.imported_at DESC LIMIT 30',(tenant,currency)):
                stock=dict(row)
                if (stock['market'],stock['symbol']) not in seen:
                    values.append(stock);seen.add((stock['market'],stock['symbol']))
                if len(values)>=35:break
        return values
    def queue_scan(self,account):
        """Bounded, persistent market sweep; network work stays outside execution."""
        market=MARKET.get(account['currency'])
        if not market:return
        tenant=account['tenant_id']
        with self.store.db()as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM paper_autopilot p JOIN paper_accounts a ON a.id=p.account_id WHERE p.tenant_id=? AND a.currency=? AND p.enabled=1',(tenant,account['currency'])).fetchone():return
            if db.execute("SELECT 1 FROM potential_jobs WHERE tenant_id=? AND market=? AND status IN ('queued','running') AND kind!='sync'",(tenant,market)).fetchone():return
            cutoff=datetime.fromtimestamp(time.time()-6*3600,timezone.utc).isoformat()
            attempted=set()
            for row in db.execute("SELECT symbols FROM potential_jobs WHERE tenant_id=? AND market=? AND kind='auto_scan' AND created_at>?",(tenant,market,cutoff)):
                attempted.update(json.loads(row['symbols']))
            core=set(CORE_PRIORITY.get(market,()))
            rows=db.execute('SELECT s.symbol FROM market_stocks s LEFT JOIN potential_results r ON r.tenant_id=? AND r.market=s.market AND r.symbol=s.symbol WHERE s.market=? AND (r.analyzed_at IS NULL OR r.analyzed_at<?)',(tenant,market,cutoff)).fetchall()
            ordered=sorted(
                (r['symbol'] for r in rows if r['symbol'] not in attempted),
                key=lambda sym:(0 if sym in core else (2 if market=='CN' and sym.startswith('bj') else 1), sym)
            )
            symbols=ordered[:25]
            if not symbols:return
            stamp=iso_now()
            db.execute('INSERT INTO potential_jobs(id,tenant_id,market,kind,status,symbols,total,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',('autoscan_'+uuid.uuid4().hex,tenant,market,'auto_scan','queued',json.dumps(symbols),len(symbols),stamp,stamp))
        if getattr(self.server,'potential',None):self.server.potential.wakeup.set()
    def watches(self):
        values={}
        with self.store.db()as db:
            for account in db.execute('SELECT a.*,p.config FROM paper_accounts a JOIN paper_autopilot p ON p.account_id=a.id WHERE p.enabled=1'):
                cfg=json.loads(account['config'])
                for s in self.candidates(db,account['tenant_id'],account['currency'],cfg['buyScore'],ai_mode=cfg.get('aiMode','potential')):values[(s['market'],s['symbol'])]=s
                for row in db.execute('SELECT s.* FROM paper_positions p JOIN market_stocks s ON p.symbol=s.market||\':\'||s.symbol WHERE p.account_id=? AND p.quantity>0',(account['id'],)):
                    s=dict(row);values[(s['market'],s['symbol'])]=s
            for row in db.execute("SELECT DISTINCT s.* FROM paper_conditional_orders c JOIN market_stocks s ON s.market=c.market AND s.symbol=c.symbol WHERE c.status='open'"):
                s=dict(row);values[(s['market'],s['symbol'])]=s
        return list(values.values())

    def pro_api(self,handler,db,user,path,body):
        tenant=user['tenant_id'];method=handler.command
        m_anal=re.fullmatch(r'/api/paper/accounts/([^/]+)/analytics',path)
        if m_anal and method=='GET':
            acc=db.execute('SELECT * FROM paper_accounts WHERE id=? AND tenant_id=?',(m_anal[1],tenant)).fetchone()
            if not acc:raise self.error(404,'模拟账户不存在')
            ctrl=db.execute('SELECT config FROM paper_autopilot WHERE account_id=?',(acc['id'],)).fetchone()
            ai_m=(json.loads(ctrl['config']).get('aiMode') if ctrl else 'potential')
            ords=[dict(r) for r in db.execute('SELECT symbol,side,quantity,price,fee,filled_at FROM paper_orders WHERE account_id=? ORDER BY rowid ASC',(acc['id'],))]
            exc_rows=[dict(r) for r in db.execute("SELECT symbol,side,mfe_pct,mae_pct,realized_pct,closed_at FROM trade_excursions_log WHERE account_id=? AND venue='paper' ORDER BY id DESC LIMIT 40",(acc['id'],))]
            return handler.response(200,analyze_paper_orders(ords,acc['initial_cash'],aggressive=(ai_m=='turbo_offense'),excursions=exc_rows))

        m_flat=re.fullmatch(r'/api/paper/accounts/([^/]+)/flatten',path)
        if m_flat and method=='POST':
            db.execute('BEGIN IMMEDIATE')
            acc=db.execute('SELECT * FROM paper_accounts WHERE id=? AND tenant_id=?',(m_flat[1],tenant)).fetchone()
            if not acc:raise self.error(404,'模拟账户不存在')
            stamp_iso=iso_now()
            db.execute("UPDATE paper_autopilot SET enabled=0,status='stopped',updated_at=? WHERE account_id=?",(stamp_iso,acc['id']))
            cancelled=db.execute("UPDATE paper_conditional_orders SET status='cancelled',updated_at=? WHERE account_id=? AND status='open'",(stamp_iso,acc['id'])).rowcount
            mkt=MARKET.get(acc['currency']);sess=trading.session(mkt) if mkt else {'canFill':False,'tradeDate':''}
            ctrl=db.execute('SELECT config FROM paper_autopilot WHERE account_id=?',(acc['id'],)).fetchone()
            cfg={**DEFAULTS,**(json.loads(ctrl['config']) if ctrl else {})}
            closed_syms=[];skipped_syms=[]
            for p in db.execute('SELECT * FROM paper_positions WHERE account_id=? AND quantity>0',(acc['id'],)).fetchall():
                if not sess.get('canFill'):
                    skipped_syms.append({'symbol':p['symbol'],'reason':'当前处于休市或非连续交易时段'});continue
                avail=max(0,p['quantity']-trading.locked_quantity(db,acc['id'],p['symbol'],mkt,sess['tradeDate']))
                if avail<=0:
                    skipped_syms.append({'symbol':p['symbol'],'reason':'当日买入 T+1 锁定中'});continue
                if self.fill(db,acc,p['symbol'],'sell',avail,'🚨 一键紧急避险市价全平',cfg,time.time()):
                    closed_syms.append({'symbol':p['symbol'],'quantity':avail})
                else:
                    skipped_syms.append({'symbol':p['symbol'],'reason':'源报价过期或受涨跌停限制'})
            self.event(db,acc['id'],'control',f'🚨 已执行一键紧急避险（停止自动交易、撤单 {cancelled} 笔、平仓 {len(closed_syms)} 只）',{'closed':closed_syms,'skipped':skipped_syms})
            self.server.paper_events.publish(tenant,acc['id'])
            return handler.response(200,{'stoppedAutopilot':True,'cancelledConditionals':cancelled,'closedPositions':closed_syms,'skippedPositions':skipped_syms})

        m_cond=re.fullmatch(r'/api/paper/accounts/([^/]+)/conditional-orders',path)
        if m_cond:
            acc=db.execute('SELECT * FROM paper_accounts WHERE id=? AND tenant_id=?',(m_cond[1],tenant)).fetchone()
            if not acc:raise self.error(404,'模拟账户不存在')
            mkt=MARKET.get(acc['currency'])
            if method=='GET':
                rows=[dict(r) for r in db.execute('SELECT id,market,symbol,order_type,side,quantity,trigger_price,secondary_price,oco_group,status,note,triggered_order_id,created_at,updated_at FROM paper_conditional_orders WHERE account_id=? ORDER BY created_at DESC LIMIT 60',(acc['id'],))]
                return handler.response(200,{'orders':rows})
            if method=='POST':
                raw_sym=str(body.get('symbol') or '').strip()
                sym=raw_sym.split(':',1)[-1] if ':' in raw_sym else raw_sym
                stock=db.execute('SELECT * FROM market_stocks WHERE market=? AND symbol=?',(mkt,sym)).fetchone()
                if not stock:raise self.error(404,f'股票 {sym} 不在当前 {mkt} 市场目录中')
                otype=str(body.get('orderType') or '').strip()
                if otype not in ('limit_buy','stop_buy','take_profit','stop_loss','oco'):
                    raise self.error(400,'条件单类型必须为 limit_buy、stop_buy、take_profit、stop_loss 或 oco')
                qty=int(body.get('quantity') or 0)
                rule=trading.instrument_profile(db,mkt,sym,stock['name'])
                if rule['blockedReason']:raise self.error(409,rule['blockedReason'])
                side_chk='buy' if otype in ('limit_buy','stop_buy') else 'sell'
                try:trading.validate_quantity(rule,side_chk,qty,qty if side_chk=='sell' else 0)
                except ValueError as exc:raise self.error(400,str(exc))
                trig=float(body.get('triggerPrice') or 0)
                if not math.isfinite(trig) or trig<=0:raise self.error(400,'请填写大于 0 的触发价格')
                note_txt=str(body.get('note') or '')[:160]
                stamp_iso=iso_now()
                # Ensure dataset is pre-staged outside DB lock if needed
                full_sym=mkt+':'+sym
                has_ds=db.execute('SELECT 1 FROM datasets WHERE tenant_id=? AND symbol=?',(tenant,full_sym)).fetchone()
                if not has_ds and getattr(self.server,'live',None):
                    try:
                        hist=self.server.live.trading_history(dict(stock))
                        self.server.live.save_dataset(db,tenant,dict(stock),hist)
                    except Exception:pass
                created_ids=[]
                if otype=='oco':
                    sec=float(body.get('secondaryPrice') or 0)
                    if not math.isfinite(sec) or sec<=0 or abs(trig-sec)<1e-6:
                        raise self.error(400,'OCO 双边保护单需同时提供不相等的止盈触发价与止损触发价')
                    tp_p,sl_p=(max(trig,sec),min(trig,sec))
                    oco_grp='oco_'+uuid.uuid4().hex[:16]
                    for sub_t,sub_p,lbl in [('take_profit',tp_p,'OCO 止盈端'),('stop_loss',sl_p,'OCO 止损端')]:
                        cid='pcond_'+uuid.uuid4().hex
                        db.execute('INSERT INTO paper_conditional_orders VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(cid,tenant,acc['id'],mkt,sym,sub_t,'sell',qty,sub_p,None,oco_grp,'open',(note_txt or lbl),None,stamp_iso,stamp_iso))
                        created_ids.append(cid)
                else:
                    cid='pcond_'+uuid.uuid4().hex
                    db.execute('INSERT INTO paper_conditional_orders VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(cid,tenant,acc['id'],mkt,sym,otype,side_chk,qty,trig,None,None,'open',note_txt,None,stamp_iso,stamp_iso))
                    created_ids.append(cid)
                if getattr(self.server,'live',None):self.server.live.quote_wakeup.set()
                self.wakeup.set()
                return handler.response(201,{'ids':created_ids})

        m_cancel=re.fullmatch(r'/api/paper/accounts/([^/]+)/conditional-orders/([^/]+)/cancel',path)
        if m_cancel and method=='POST':
            acc=db.execute('SELECT * FROM paper_accounts WHERE id=? AND tenant_id=?',(m_cancel[1],tenant)).fetchone()
            if not acc:raise self.error(404,'模拟账户不存在')
            row=db.execute('SELECT * FROM paper_conditional_orders WHERE id=? AND account_id=?',(m_cancel[2],acc['id'])).fetchone()
            if not row:raise self.error(404,'条件单不存在')
            stamp_iso=iso_now()
            if row['oco_group']:
                db.execute("UPDATE paper_conditional_orders SET status='cancelled',updated_at=? WHERE account_id=? AND oco_group=? AND status='open'",(stamp_iso,acc['id'],row['oco_group']))
            else:
                db.execute("UPDATE paper_conditional_orders SET status='cancelled',updated_at=? WHERE id=? AND status='open'",(stamp_iso,row['id']))
            return handler.response(200,{'ok':True})
        raise self.error(404,'接口不存在')

    def evaluate_conditionals(self,account_id):
        with self.store.db()as db:
            open_rows=db.execute("SELECT * FROM paper_conditional_orders WHERE account_id=? AND status='open' ORDER BY created_at ASC",(account_id,)).fetchall()
            if not open_rows:return 0
            acc=db.execute('SELECT * FROM paper_accounts WHERE id=?',(account_id,)).fetchone()
            if not acc:return 0
            mkt=MARKET.get(acc['currency'])
            if not mkt or not trading.session(mkt)['canFill']:return 0
            ctrl=db.execute('SELECT config FROM paper_autopilot WHERE account_id=?',(account_id,)).fetchone()
            cfg={**DEFAULTS,**(json.loads(ctrl['config']) if ctrl else {})}
            triggered_n=0
            for c in open_rows:
                cur_st=db.execute('SELECT status FROM paper_conditional_orders WHERE id=?',(c['id'],)).fetchone()
                if not cur_st or cur_st['status']!='open':continue
                q=self.server.live.fresh_quote(db,c['market'],c['symbol'])
                if not q or not q.get('fresh'):continue
                px=float(q['price']);tp=float(c['trigger_price']);ot=c['order_type']
                hit=(ot=='limit_buy' and px<=tp) or (ot=='stop_buy' and px>=tp) or (ot=='take_profit' and px>=tp) or (ot=='stop_loss' and px<=tp)
                if not hit:continue
                full_sym=c['market']+':'+c['symbol']
                label_map={'limit_buy':'低吸限价条件单触发','stop_buy':'突破追入条件单触发','take_profit':'止盈条件单触发','stop_loss':'止损条件单触发'}
                reason=f'🎯 {label_map.get(ot,ot)}（现价 {px:.2f} 触及 {tp:.2f}）'
                if self.fill(db,acc,full_sym,c['side'],int(c['quantity']),reason,cfg,time.time()):
                    last_oid=db.execute('SELECT id FROM paper_orders WHERE account_id=? AND symbol=? ORDER BY rowid DESC LIMIT 1',(account_id,full_sym)).fetchone()
                    stamp_iso=iso_now()
                    db.execute("UPDATE paper_conditional_orders SET status='triggered',triggered_order_id=?,updated_at=? WHERE id=?",(last_oid[0] if last_oid else None,stamp_iso,c['id']))
                    if c['oco_group']:
                        db.execute("UPDATE paper_conditional_orders SET status='cancelled_oco',updated_at=? WHERE account_id=? AND oco_group=? AND id<>? AND status='open'",(stamp_iso,account_id,c['oco_group'],c['id']))
                    triggered_n+=1
            if triggered_n:
                self.server.paper_events.publish(acc['tenant_id'],account_id)
            return triggered_n
    def rotation(self,db,account,candidates,marks,equity,config,day):
        """One conservative replacement, never a claim of expected profit."""
        positions=db.execute('SELECT * FROM paper_positions WHERE account_id=? AND quantity>0',(account['id'],)).fetchall()
        if len(positions)<config['maxPositions']:return None
        held={p['symbol'] for p in positions};market=MARKET[account['currency']]
        ai_mode=config.get('aiMode','potential')
        if ai_mode in ('ai_fusion','hybrid','turbo_offense'):
            rt_cost=_round_trip_cost(market,config)
            weak_ai=[]
            for position in positions:
                symbol=position['symbol'];parts=symbol.split(':',1)
                if len(parts)!=2 or symbol not in marks:continue
                if trading.locked_quantity(db,account['id'],symbol,market,day)>0:continue
                pred=self.ai_signal(db,account['tenant_id'],parts[0],parts[1],quote=marks[symbol],trade_date=day)
                if not pred:continue
                if pred.get('score',50)<config.get('aiBuyScore',55)+4:
                    weak_ai.append((float(pred.get('fusedReturn',0.0)),float(pred.get('score',50.0)),position))
            if not weak_ai:return None
            weak_ret,weak_score,position=min(weak_ai,key=lambda item:item[0])
            cash=db.execute('SELECT cash FROM paper_accounts WHERE id=?',(account['id'],)).fetchone()[0]
            best_pick=None
            for stock in candidates:
                symbol=market+':'+stock['symbol']
                if symbol in held:continue
                quote=self.server.live.fresh_quote(db,market,stock['symbol'])
                if not quote or not quote.get('fresh'):continue
                if ai_mode=='hybrid':
                    rep=db.execute('SELECT result FROM potential_results WHERE tenant_id=? AND market=? AND symbol=?',(account['tenant_id'],market,stock['symbol'])).fetchone()
                    if not rep or directional_outlook(json.loads(rep['result']),quote)['direction']!='up':continue
                if not db.execute('SELECT 1 FROM datasets WHERE tenant_id=? AND symbol=? AND currency=?',(account['tenant_id'],symbol,account['currency'])).fetchone():continue
                rule=trading.instrument_profile(db,market,stock['symbol'],stock['name'])
                if rule['blockedReason']:continue
                pred=self.ai_signal(db,account['tenant_id'],market,stock['symbol'],quote=quote,trade_date=day)
                if not pred or pred.get('direction')!='up' or pred.get('score',0)<config.get('aiBuyScore',55)+4:continue
                cand_ret=float(pred.get('fusedReturn',0.0))
                net_adv=cand_ret-weak_ret-rt_cost
                if net_adv<0.015:continue
                try:estimated_price=trading.fill_price(rule,'buy',quote['price'],config['slippageBps'],quote.get('previousClose'))
                except ValueError:continue
                minimum_value=rule['buyMinimum']*estimated_price
                minimum_cost=minimum_value+trading.fees(rule,'buy',minimum_value,config['feeBps'],day,rule['buyMinimum'])['total']
                # On T+0 same-day cash settlement (CN), sale proceeds release immediately; on T+1/T+2 require existing settled cash
                avail_after=(cash+(position['quantity']*marks[position['symbol']]['price']*0.99 if rule['saleCashSettlementDays']==0 else 0.0))-equity*config['reservePct']/100
                if min(equity*config['maxPositionPct']/100,avail_after)<minimum_cost:continue
                if best_pick is None or net_adv>best_pick[0]:
                    best_pick=(net_adv,symbol,pred.get('score',0),cand_ret)
            if best_pick:
                net_adv,target_sym,target_score,cand_ret=best_pick
                return(position['symbol'],'sell',position['quantity'],'AI 卖弱换强：现有评分 %.1f（预测 %+.2f%%），腾仓换入更强标的 %s（评分 %.1f，预测 %+.2f%%，扣费后净超额 %+.2f%%）'%(weak_score,weak_ret*100,target_sym,target_score,cand_ret*100,net_adv*100))
            return None
        weak=[]
        for position in positions:
            symbol=position['symbol'];parts=symbol.split(':',1)
            report=db.execute('SELECT result FROM potential_results WHERE tenant_id=? AND market=? AND symbol=?',(account['tenant_id'],*parts)).fetchone()
            if not report or symbol not in marks:continue
            result=json.loads(report['result']);outlook=directional_outlook(result,marks[symbol])
            if outlook['direction']!='mixed' or result['score']>=config['buyScore']:continue
            if trading.locked_quantity(db,account['id'],symbol,market,day)>0:continue
            weak.append((result['score'],position))
        if not weak:return None
        score,position=min(weak,key=lambda item:item[0])
        cash=db.execute('SELECT cash FROM paper_accounts WHERE id=?',(account['id'],)).fetchone()[0]
        for stock in candidates:
            symbol=market+':'+stock['symbol']
            if symbol in held:continue
            quote=self.server.live.fresh_quote(db,market,stock['symbol'])
            report=db.execute('SELECT result FROM potential_results WHERE tenant_id=? AND market=? AND symbol=?',(account['tenant_id'],market,stock['symbol'])).fetchone()
            if not quote or not quote.get('fresh') or not report:continue
            result=json.loads(report['result'])
            if result['score']-score<15 or directional_outlook(result,quote)['direction']!='up':continue
            if not db.execute('SELECT 1 FROM datasets WHERE tenant_id=? AND symbol=? AND currency=?',(account['tenant_id'],symbol,account['currency'])).fetchone():continue
            rule=trading.instrument_profile(db,market,stock['symbol'],stock['name'])
            if rule['blockedReason']:continue
            # Replacement must be affordable before sale; unsettled proceeds never fund it.
            estimated_price=trading.fill_price(rule,'buy',quote['price'],config['slippageBps'],quote.get('previousClose'))
            minimum_value=rule['buyMinimum']*estimated_price
            minimum_cost=minimum_value+trading.fees(rule,'buy',minimum_value,config['feeBps'],trading.session(market)['tradeDate'],rule['buyMinimum'])['total']
            if min(equity*config['maxPositionPct']/100,cash-equity*config['reservePct']/100)<minimum_cost:continue
            return(position['symbol'],'sell',position['quantity'],'候选比较换仓：现有评分 %.1f，候选 %s 评分 %.1f，差值至少 15；预留可用资金，不依赖待交收款'%(score,symbol,result['score']))
        return None
    def prepare(self,account,candidates):
        market=MARKET.get(account['currency'])
        if not market:return
        added=False
        for stock in candidates:
            with self.store.db()as db:
                existing=db.execute('SELECT 1 FROM datasets WHERE tenant_id=? AND symbol=?',(account['tenant_id'],stock['market']+':'+stock['symbol'])).fetchone()
            if existing:continue
            try:
                history=self.server.live.trading_history(stock)
                with self.store.db()as db:self.server.live.save_dataset(db,account['tenant_id'],stock,history)
                added=True
            except Exception as exc:
                logger.warning('自动交易历史行情准备失败 %s:%s: %s',stock.get('market'),stock.get('symbol'),exc)
                continue
        if added:
            if getattr(self.server,'live',None):self.server.live.quote_wakeup.set()
            self.quote_committed(market)
    def cycle(self,identity,force=False):
        started=time.perf_counter_ns()
        try:self.evaluate_conditionals(identity)
        except Exception:
            logger.exception('条件单检查失败，账户 %s',identity)
        try:
            result=self._cycle(identity,force)
        except Exception:
            with self.store.db()as db:account=db.execute('SELECT tenant_id FROM paper_accounts WHERE id=?',(identity,)).fetchone()
            if account:self.server.timings.record(account['tenant_id'],'automatic_decision',500,(time.perf_counter_ns()-started)/1000000)
            raise
        if result:
            elapsed=(time.perf_counter_ns()-started)/1000000
            with self.store.db()as db:account=db.execute('SELECT tenant_id FROM paper_accounts WHERE id=?',(identity,)).fetchone()
            self.server.timings.record(account['tenant_id'],'automatic_decision',200,elapsed)
            self.server.paper_events.publish(account['tenant_id'],identity)
        return result
    def _cycle(self,identity,force=False):
        with self.store.db()as db:
            account=db.execute('SELECT * FROM paper_accounts WHERE id=?',(identity,)).fetchone()
            control=db.execute('SELECT * FROM paper_autopilot WHERE account_id=?',(identity,)).fetchone()
            if not account or not control or not control['enabled']:return
            config=json.loads(control['config'])
            if not force and time.time()-control['last_run']<config['intervalSeconds']:return
            pre_market=MARKET[account['currency']]
        regime_info=self.market_regime(pre_market)
        with self.store.db()as db:
            db.execute('PRAGMA busy_timeout=250')
            db.execute('BEGIN IMMEDIATE');control=db.execute('SELECT * FROM paper_autopilot WHERE account_id=?',(identity,)).fetchone()
            if not control['enabled']:return
            config=json.loads(control['config']);stamp=time.time()
            if not force and stamp-control['last_run']<config['intervalSeconds']:return
            db.execute('UPDATE paper_autopilot SET last_run=?,updated_at=? WHERE account_id=?',(stamp,iso_now(),identity))
            market=MARKET[account['currency']];session=trading.session(market)
            if not session['canFill']:
                db.execute("UPDATE paper_autopilot SET status='waiting' WHERE account_id=?",(identity,));self.event(db,identity,'wait','等待常规连续交易时段',{'phase':session['phase']});return True
            pending=trading.settle_cash(db,identity);account=db.execute('SELECT * FROM paper_accounts WHERE id=?',(identity,)).fetchone()
            positions=db.execute('SELECT * FROM paper_positions WHERE account_id=? AND quantity>0',(identity,)).fetchall();equity=account['cash']+pending;marks={};stale=[]
            for p in positions:
                parts=p['symbol'].split(':',1)
                q=self.server.live.fresh_quote(db,*parts)if len(parts)==2 else None
                if not q or not q.get('fresh'):
                    stale.append(p['symbol']);continue
                marks[p['symbol']]=q;equity+=q['price']*p['quantity']
            high=max(control['high_water']or equity,equity);day=session['tradeDate'];baseline=control['day_equity']if control['day']==day else equity
            if not stale:
                db.execute('UPDATE paper_autopilot SET high_water=?,day=?,day_equity=? WHERE account_id=?',(high,day,baseline,identity))
                prev_sn=db.execute('SELECT observed_at,cash,peak_equity FROM paper_equity_snapshots WHERE account_id=? ORDER BY observed_at DESC LIMIT 1',(identity,)).fetchone()
                now_utc=datetime.now(timezone.utc)
                if (not prev_sn) or (now_utc-datetime.fromisoformat(prev_sn['observed_at'])).total_seconds()>=60 or abs(float(prev_sn['cash'])-float(account['cash']))>1e-4:
                    pk_sn=max(equity,float(prev_sn['peak_equity']) if prev_sn else float(account['initial_cash']))
                    dd_sn=max(0.0,1.0-equity/pk_sn) if pk_sn>0 else 0.0
                    mv_sn=sum(marks[p['symbol']]['price']*p['quantity'] for p in positions if p['symbol'] in marks)
                    db.execute('INSERT INTO paper_equity_snapshots VALUES(?,?,?,?,?,?,?)',(identity,now_utc.isoformat(),equity,account['cash'],mv_sn,pk_sn,dd_sn))
            if not stale and ((high and 1-equity/high>=config['maxDrawdownPct']/100)or(baseline and 1-equity/baseline>=config['dailyLossPct']/100)):
                db.execute("UPDATE paper_autopilot SET enabled=0,status='risk_paused' WHERE account_id=?",(identity,));self.event(db,identity,'risk','账户亏损达到风险阈值，自动停止；持仓未强制清仓',{'equity':equity,'highWater':high,'dayEquity':baseline})
                if getattr(self.server,'risk_ops',None):
                    self.server.risk_ops.notify_async(account['tenant_id'],'risk',f'股票账户 {account["name"]} 风控熔断',f'当前权益 {equity:.2f} {account["currency"]} 触及最大回撤/日亏红线，已暂停自动交易。',{'accountId':identity,'equity':equity})
                return True
            count=sum(trading.local_time(market,datetime.fromisoformat(r['created_at'])).date().isoformat()==day for r in db.execute("SELECT created_at FROM paper_auto_events WHERE account_id=? AND kind='filled'",(identity,)))
            decisions=[]
            ai_mode=config.get('aiMode','potential')
            now_iso_ev=iso_now()
            active_macro=db.execute("SELECT * FROM macro_blackout_windows WHERE tenant_id=? AND market_scope IN (?,'STOCK','ALL') AND starts_at<=? AND ends_at>=? ORDER BY created_at DESC LIMIT 1",(account['tenant_id'],market,now_iso_ev,now_iso_ev)).fetchone()
            event_catalyst_map={}
            for ev_r in db.execute('SELECT symbol,impact,title FROM potential_events WHERE tenant_id=? AND market=? AND expires_at>?',(account['tenant_id'],market,now_iso_ev)):
                sym_ev=ev_r['symbol']
                prev_ev=event_catalyst_map.get(sym_ev)
                if prev_ev is None or abs(int(ev_r['impact']))>=abs(prev_ev['impact']):
                    event_catalyst_map[sym_ev]={'impact':int(ev_r['impact']),'title':ev_r['title']}
            for p in positions:
                if p['symbol'] not in marks:continue
                q=marks[p['symbol']];average=p['cost']/p['quantity'];peakrow=db.execute('SELECT peak FROM paper_auto_peaks WHERE account_id=? AND symbol=?',(identity,p['symbol'])).fetchone();peak=max(q['price'],peakrow['peak']if peakrow else average)
                db.execute('INSERT INTO paper_auto_peaks VALUES(?,?,?) ON CONFLICT(account_id,symbol) DO UPDATE SET peak=excluded.peak',(identity,p['symbol'],peak))
                exc_prev=db.execute('SELECT best_price,worst_price FROM paper_position_excursions WHERE account_id=? AND symbol=?',(identity,p['symbol'])).fetchone()
                best_px=max(float(q['price']),float(exc_prev['best_price']) if exc_prev else average)
                worst_px=min(float(q['price']),float(exc_prev['worst_price']) if exc_prev else average)
                db.execute('INSERT INTO paper_position_excursions VALUES(?,?,?,?,?,?) ON CONFLICT(account_id,symbol) DO UPDATE SET best_price=excluded.best_price,worst_price=excluded.worst_price,updated_at=excluded.updated_at',(identity,p['symbol'],average,best_px,worst_px,now_iso_ev))
                gain=q['price']/average-1;peak_gain=peak/average-1;reason=None
                sym_only=p['symbol'].split(':',1)[-1]
                cat_ev=event_catalyst_map.get(sym_only) or event_catalyst_map.get('*')
                if cat_ev and cat_ev['impact']<=-2:
                    reason=f'🚨 突发重大利空避雷冷血清仓（{cat_ev["title"]} · 影响 {cat_ev["impact"]}）'
                eff_stop=config['stopLossPct']/100;eff_trail=config['trailingPct']/100;atr_val=None;raw_pos_bars=None
                if ai_mode in ('ai_fusion','hybrid','topk_rotation','turbo_offense'):
                    ds_bars=db.execute('SELECT bars FROM datasets WHERE tenant_id=? AND symbol=? ORDER BY imported_at DESC LIMIT 1',(account['tenant_id'],p['symbol'])).fetchone()
                    if ds_bars:
                        raw_pos_bars=ds_bars['bars']
                        try:atr_val=_atr_pct(json.loads(raw_pos_bars))
                        except Exception:atr_val=None
                    if atr_val is not None:
                        if ai_mode=='turbo_offense':
                            # Cold-blooded defense: cap max single-stock loss tightly (<=6.5% or 1.8*ATR), tighten trail as profit grows
                            eff_stop=min(eff_stop,0.068,max(0.032,1.8*atr_val))
                            if peak_gain>=0.25:eff_trail=min(eff_trail,max(0.035,1.5*atr_val))
                            elif peak_gain>=0.12:eff_trail=min(eff_trail,max(0.045,1.8*atr_val))
                            else:eff_trail=min(eff_trail*1.2,max(0.05,2.2*atr_val))
                        else:
                            eff_stop=min(eff_stop*1.4,max(eff_stop*0.65,2.2*atr_val))
                            eff_trail=min(eff_trail*1.35,max(eff_trail*0.65,2.5*atr_val))
                scale_row=db.execute('SELECT stage FROM paper_scale_outs WHERE account_id=? AND symbol=?',(identity,p['symbol'])).fetchone()
                scale_stage=scale_row['stage'] if scale_row else 0
                if gain<=-eff_stop:reason=reason or ('触发全攻全守冷血止损（阈值 -%.1f%%）'%(eff_stop*100) if ai_mode=='turbo_offense' else ('触发自适应单股止损（阈值 -%.1f%%）'%(eff_stop*100) if atr_val else '触发单股止损'))
                elif gain>=config['takeProfitPct']/100:reason='触发单股止盈'
                elif q['price']/peak-1<=-eff_trail:reason='触发棘轮移动锁利 / ATR 止损（回撤 -%.1f%%）'%(eff_trail*100) if atr_val else '触发移动止盈 / 止损'
                elif scale_stage>=1 and gain<=0.010:
                    reason='触发半仓止盈后底仓零风险护盾离场（守住 +1.0% 保底利润）'
                elif ai_mode in ('ai_fusion','hybrid','topk_rotation','turbo_offense') and peak_gain>=max(0.038,1.6*(atr_val or 0.024)) and gain<=0.004:
                    reason='触发浮盈保本锁利（曾涨 %+.1f%%，回落至成本保护线冷血离场）'%(peak_gain*100)
                if not reason and market=='CN':
                    bb_pos=detect_cn_broken_board(sym_only,q)
                    if bb_pos['isBrokenBoard']:
                        reason='🚨 A股高位炸板逃生锁利（日内曾冲 %+.1f%% 后回落 -%.1f%%，防天地板闷杀）'%(bb_pos['highGainPct'],bb_pos['pullbackFromHighPct'])
                if not reason and ai_mode=='turbo_offense' and raw_pos_bars:
                    bp=_breakout_profile(market,p['symbol'].split(':',1)[-1],raw_pos_bars,q)
                    if bp['ma10'] and q['price']<bp['ma10']*0.990 and (gain<0.06 or float(q.get('changePct') or 0)<-1.8):
                        reason='全攻全守趋势破位砍仓（现价 %.2f 跌破 10 日均线 %.2f）'%(q['price'],bp['ma10'])
                parts=p['symbol'].split(':',1);report=db.execute('SELECT result FROM potential_results WHERE tenant_id=? AND market=? AND symbol=?',(account['tenant_id'],*parts)).fetchone()
                if ai_mode not in ('ai_fusion','topk_rotation','turbo_offense') and report and directional_outlook(json.loads(report['result']),q)['direction']=='down':reason=reason or'综合与趋势转弱'
                if not reason and ai_mode in ('ai_fusion','hybrid','turbo_offense') and len(parts)==2:
                    ai_pred=self.ai_signal(db,account['tenant_id'],parts[0],parts[1],quote=q,trade_date=day)
                    if ai_pred and (ai_pred.get('direction')=='down' or ai_pred.get('score',50)<=config.get('aiSellScore',45)):
                        reason='AI 动态 K 线信号转弱冷血清仓（评分 %.1f）'%ai_pred.get('score',0)
                if not reason and ai_mode=='topk_rotation' and len(parts)==2:
                    snap=self.topk_rankings(parts[0])
                    if snap and snap.get('rankings'):
                        rank_map={item['symbol']:item['rank'] for item in snap['rankings']}
                        rk=rank_map.get(parts[1])
                        buffer_cut=config['maxPositions']+4
                        if rk is not None and rk>buffer_cut:
                            reason='横截面 Top-K 轮动卖出（当前第 %d 名，跌出前 %d 缓冲带）'%(rk,buffer_cut)
                        elif rk is None and report and directional_outlook(json.loads(report['result']),q)['direction']=='down':
                            reason='非核心池旧持仓趋势转弱，腾出仓位轮动至 Top-K 标的'
                if reason:
                    qty=max(0,p['quantity']-trading.locked_quantity(db,identity,p['symbol'],market,day))
                    if qty:decisions.append((p['symbol'],'sell',qty,reason))
                    else:self.event(db,identity,'skip','卖出信号已触发，但持仓处于次日可卖锁定',{'symbol':p['symbol'],'reason':reason})
                elif ai_mode in ('turbo_offense','ai_fusion','topk_rotation') and scale_stage==0 and gain>=max(0.075,2.2*(atr_val or 0.032)):
                    # Partial Scale-Out: lock 50% profit at Target 1, let remaining 50% run risk-free!
                    avail_q=max(0,p['quantity']-trading.locked_quantity(db,identity,p['symbol'],market,day))
                    st_nm=db.execute('SELECT name FROM market_stocks WHERE market=? AND symbol=?',(parts[0],parts[1])).fetchone() if len(parts)==2 else None
                    rl_s=trading.instrument_profile(db,parts[0],parts[1],st_nm['name'] if st_nm else '') if len(parts)==2 else {'quantityStep':100,'buyMinimum':100}
                    step_s=rl_s['quantityStep'];min_s=rl_s['buyMinimum']
                    half_q=(avail_q//2//step_s)*step_s
                    if half_q>=min_s and (p['quantity']-half_q)>=min_s:
                        decisions.append((p['symbol'],'sell_scale1',half_q,'💰 阶梯分批止盈：浮盈 %+.1f%% 达首目标，先减半仓（%d 股）落袋锁利，留底仓零风险博翻倍主升浪'%(gain*100,half_q)))
            filled_this_cycle=0;skip_stats={'quotePending':0,'outlookWeak':0,'aiFiltered':0,'ruleBlocked':0,'budgetOrLot':0,'corrCluster':0,'brokenBoard':0}
            for symbol,side,quantity,reason in decisions:
                if count>=config['maxDailyTrades']:break
                real_side='sell' if side=='sell_scale1' else side
                if self.fill(db,account,symbol,real_side,quantity,reason,config,stamp):
                    count+=1;filled_this_cycle+=1
                    if side=='sell_scale1':
                        db.execute('INSERT INTO paper_scale_outs VALUES(?,?,1,?) ON CONFLICT(account_id,symbol) DO UPDATE SET stage=1,updated_at=excluded.updated_at',(identity,symbol,iso_now()))
            candidates=self.candidates(db,account['tenant_id'],account['currency'],config['buyScore'],ai_mode=ai_mode)
            if stale:
                self.event(db,identity,'wait','部分持仓报价过期：继续选股与有效持仓卖出，暂停新增买入及账户回撤更新',{'symbols':stale,'candidates':len(candidates),'equity':None})
                db.execute("UPDATE paper_autopilot SET status='waiting' WHERE account_id=?",(identity,))
                return True
            if regime_info['regime']=='unknown':
                self.event(db,identity,'wait','市场基准数据不足：暂停新增买入，继续检查现有持仓风险',{'candidates':len(candidates),'regime':'unknown'})
                db.execute("UPDATE paper_autopilot SET status='waiting' WHERE account_id=?",(identity,))
                return True
            if not decisions and count+2<=config['maxDailyTrades']:
                replacement=self.rotation(db,account,candidates,marks,equity,config,day)
                if replacement and self.fill(db,account,*replacement,config,stamp):
                    count+=1;filled_this_cycle+=1;decisions.append(replacement)
            rt_cost=_round_trip_cost(market,config)
            eff_reserve_pct=min(85.0,max(config['reservePct'],(1.0-regime_info.get('exposureCap',1.0))*100.0)+(15.0 if active_macro else 0.0))
            eff_ai_buy=config.get('aiBuyScore',55)+regime_info.get('scoreBonus',0.0)+(3.0 if active_macro else 0.0)
            ord_hist=[dict(r) for r in db.execute('SELECT symbol,side,quantity,price,fee FROM paper_orders WHERE account_id=? ORDER BY rowid ASC',(identity,))]
            sizing_info=analyze_paper_orders(ord_hist,account['initial_cash'],aggressive=(ai_mode=='turbo_offense'))['sizing']
            streak_mult=float(sizing_info['multiplier'])
            # Floating-profit Pyramiding (全攻全守浮盈顺势加仓) for winning leaders in turbo_offense mode
            if ai_mode=='turbo_offense' and count<config['maxDailyTrades']:
                for p in db.execute('SELECT * FROM paper_positions WHERE account_id=? AND quantity>0',(identity,)).fetchall():
                    if count>=config['maxDailyTrades']:break
                    if p['symbol'] not in marks or any(x[0]==p['symbol'] for x in decisions):continue
                    q_p=marks[p['symbol']];avg_p=p['cost']/p['quantity'];gain_p=q_p['price']/avg_p-1.0
                    if gain_p<0.055:continue
                    cur_val=q_p['price']*p['quantity']
                    max_cap_val=equity*min(0.60,config['maxPositionPct']*1.28/100.0)
                    if cur_val>=max_cap_val*0.92:continue
                    # Only pyramid once since last full exit
                    recent_sides=[r[0] for r in db.execute('SELECT side FROM paper_orders WHERE account_id=? AND symbol=? ORDER BY rowid DESC LIMIT 3',(identity,p['symbol'])).fetchall()]
                    if len(recent_sides)>=2 and recent_sides[0]=='buy' and recent_sides[1]=='buy':continue
                    parts_p=p['symbol'].split(':',1)
                    if len(parts_p)!=2:continue
                    ai_p=self.ai_signal(db,account['tenant_id'],parts_p[0],parts_p[1],quote=q_p,trade_date=day)
                    if not ai_p or ai_p.get('direction')!='up' or ai_p.get('score',0)<eff_ai_buy+4:continue
                    cash_now=db.execute('SELECT cash FROM paper_accounts WHERE id=?',(identity,)).fetchone()[0]
                    add_budget=min(cur_val*0.35,max_cap_val-cur_val,cash_now-equity*eff_reserve_pct/100)
                    st_row=db.execute('SELECT name FROM market_stocks WHERE market=? AND symbol=?',(parts_p[0],parts_p[1])).fetchone()
                    rule_p=trading.instrument_profile(db,parts_p[0],parts_p[1],st_row['name'] if st_row else '')
                    if rule_p['blockedReason']:continue
                    try:est_p=trading.fill_price(rule_p,'buy',q_p['price'],config['slippageBps'],q_p.get('previousClose'))
                    except ValueError:continue
                    step_p=rule_p['quantityStep'];min_p=rule_p['buyMinimum'];lo_p=0;hi_p=max(0,(rule_p['maxQuantity']-min_p)//step_p+1)
                    while lo_p<hi_p:
                        mid_p=(lo_p+hi_p+1)//2;cand_q=min_p+(mid_p-1)*step_p;val_p=cand_q*est_p
                        cost_p=val_p+trading.fees(rule_p,'buy',val_p,config['feeBps'],session['tradeDate'],cand_q)['total']
                        if cost_p<=add_budget:lo_p=mid_p
                        else:hi_p=mid_p-1
                    qty_add=min_p+(lo_p-1)*step_p if lo_p else 0
                    if qty_add and self.fill(db,account,p['symbol'],'buy',qty_add,'⚡ 全攻全守浮盈金字塔加仓（底仓已浮盈 %+.1f%%，AI %.1f 分顺势追击主升浪）'%(gain_p*100,ai_p.get('score',0)),config,stamp):
                        count+=1;filled_this_cycle+=1
            # Rank AI candidates by live intraday net expected return + Mainline Sector Leader Resonance
            sec_board=rank_sector_leaders(db,market,top_n=None) if ai_mode in ('ai_fusion','turbo_offense','topk_rotation') else []
            sec_map={s['sector']:s for s in sec_board}
            ordered_candidates=[]
            for idx_c,stock in enumerate(candidates):
                q_c=self.server.live.fresh_quote(db,stock['market'],stock['symbol'])
                ai_c=self.ai_signal(db,account['tenant_id'],stock['market'],stock['symbol'],quote=q_c,trade_date=day) if (ai_mode in ('ai_fusion','hybrid','turbo_offense') and q_c and q_c.get('fresh')) else None
                bp_c=None
                if ai_mode=='turbo_offense' and q_c and q_c.get('fresh'):
                    ds_c=db.execute('SELECT bars FROM datasets WHERE tenant_id=? AND symbol=? ORDER BY imported_at DESC LIMIT 1',(account['tenant_id'],stock['market']+':'+stock['symbol'])).fetchone()
                    bp_c=_breakout_profile(stock['market'],stock['symbol'],ds_c['bars'] if ds_c else None,q_c)
                sec_info=sec_map.get((stock.get('sector') or '').strip())
                sec_bonus=0.0
                if sec_info:
                    if sec_info['rank']<=2 and sec_info['heatScore']>=65.0:
                        sec_bonus=0.006 if (sec_info['leader'] and sec_info['leader']['symbol']==stock['symbol']) else 0.004
                    elif ai_mode=='turbo_offense' and sec_info['heatScore']<=35.0 and sec_info['upRatio']<0.25:
                        sec_bonus=-0.004
                cat_c=event_catalyst_map.get(stock['symbol']) or event_catalyst_map.get('*')
                if cat_c and cat_c['impact']<=-2:
                    continue
                cat_bonus=(0.005*cat_c['impact']) if (cat_c and cat_c['impact']>=1) else 0.0
                net_edge=((float(ai_c.get('fusedReturn',0.0))-rt_cost) if ai_c else 0.0)+(bp_c['elasticBonus'] if bp_c else 0.0)+(0.005 if (bp_c and bp_c['isBreakout']) else 0.0)+sec_bonus+cat_bonus
                ordered_candidates.append((net_edge,-idx_c,stock,q_c,ai_c,bp_c,sec_info,cat_c))
            if ai_mode in ('ai_fusion','hybrid','turbo_offense'):
                ordered_candidates.sort(key=lambda item:(item[0],item[1]),reverse=True)
            turbo_regime_boost=float(regime_info.get('turboPosBoost',1.0)) if ai_mode=='turbo_offense' else 1.0
            for net_edge,_,stock,q,ai_pred,bp_c,sec_info,cat_c in ordered_candidates:
                if count>=config['maxDailyTrades']:break
                symbol=stock['market']+':'+stock['symbol'];held=db.execute('SELECT quantity FROM paper_positions WHERE account_id=? AND symbol=?',(identity,symbol)).fetchone()
                if held and held['quantity']>0 or any(x[0]==symbol for x in decisions):continue
                if db.execute('SELECT count(*) FROM paper_positions WHERE account_id=? AND quantity>0',(identity,)).fetchone()[0]>=config['maxPositions']:break
                if _exceeds_cluster_cap(db,account['tenant_id'],identity,stock,corr_cap=0.85 if ai_mode=='turbo_offense' else 0.78):skip_stats['corrCluster']+=1;continue
                report=db.execute('SELECT result FROM potential_results WHERE tenant_id=? AND market=? AND symbol=?',(account['tenant_id'],stock['market'],stock['symbol'])).fetchone()
                if not q or not q.get('fresh'):skip_stats['quotePending']+=1;continue
                if market=='CN':
                    bb_chk=detect_cn_broken_board(stock['symbol'],q)
                    if bb_chk['isBrokenBoard'] or bb_chk['isUpperShadowTrap']:
                        skip_stats['brokenBoard']+=1;continue
                buy_reason='综合评分与趋势同时偏强，按当前权益分配仓位'
                size_scale=1.0
                if ai_mode in ('potential','hybrid'):
                    if not report or directional_outlook(json.loads(report['result']),q)['direction']!='up':skip_stats['outlookWeak']+=1;continue
                if ai_mode in ('ai_fusion','hybrid','turbo_offense'):
                    sec_score_boost=2.5 if (sec_info and sec_info['rank']<=2 and sec_info['heatScore']>=65.0) else 0.0
                    cat_score_boost=(2.0*cat_c['impact']) if (cat_c and cat_c['impact']>=1) else 0.0
                    eff_score=(float(ai_pred.get('score',0)) if ai_pred else 0.0)+sec_score_boost+cat_score_boost
                    if not ai_pred or ai_pred.get('direction')!='up' or eff_score<eff_ai_buy:skip_stats['aiFiltered']+=1;continue
                    if ai_mode=='turbo_offense' and bp_c and bp_c['ma10'] and q['price']<bp_c['ma10']*0.995:skip_stats['outlookWeak']+=1;continue
                    size_scale=_conviction_scale(eff_score,turbo=(ai_mode=='turbo_offense'))*turbo_regime_boost
                    sec_tag=f' · 🔥主线[{sec_info["sector"]}#{sec_info["rank"]}]' if sec_score_boost>0 else ''
                    if cat_score_boost>0:
                        sec_tag+=f' · 🎉催化[+{cat_c["impact"]}]'
                    if ai_mode=='turbo_offense':
                        buy_reason='⚡ 全攻全守重拳点火（AI %.1f 分%s%s，扣费净预期 %+.2f%%，仓位系数 %.0f%%）'%(ai_pred.get('score',0),' · 放量突破' if (bp_c and bp_c['isBreakout']) else '',sec_tag,net_edge*100,size_scale*100)
                    elif ai_mode=='hybrid':
                        buy_reason='双确认买入（八维 + AI %.1f 分%s，仓位系数 %.0f%%）'%(ai_pred.get('score',0),sec_tag,size_scale*100)
                    else:
                        buy_reason='AI 实时融合买入（%.1f 分%s，扣费净预期 %+.2f%%，仓位系数 %.0f%%）'%(ai_pred.get('score',0),sec_tag,net_edge*100,size_scale*100)
                cash=db.execute('SELECT cash FROM paper_accounts WHERE id=?',(identity,)).fetchone()[0]
                size_scale=max(0.35,min(1.30,size_scale*streak_mult))
                if streak_mult!=1.0:
                    buy_reason+=f' · {sizing_info["label"]}'
                eff_pos_pct=min(60.0,config['maxPositionPct']*size_scale)
                budget=min(equity*eff_pos_pct/100,cash-equity*eff_reserve_pct/100)
                ds_liq=db.execute('SELECT bars FROM datasets WHERE tenant_id=? AND symbol=? ORDER BY imported_at DESC LIMIT 1',(account['tenant_id'],symbol)).fetchone()
                liq_cap=_liquidity_cap_budget(ds_liq['bars']) if ds_liq else None
                if liq_cap is not None:
                    budget=min(budget,liq_cap)
                if ai_mode=='topk_rotation':
                    rk=stock.get('_rank');tw=stock.get('_targetWeight',0.0)
                    if rk is None or rk>config['maxPositions']:continue
                    investable=equity*(1-eff_reserve_pct/100)
                    if tw>0:budget=min(budget,investable*tw)
                    buy_reason='横截面 Top-K 轮动买入（第 %d 名，集成评分 %.1f，目标权重 %.1f%%）'%(rk,stock.get('_ensembleScore',0),tw*100)
                rule=trading.instrument_profile(db,stock['market'],stock['symbol'],stock['name'])
                if rule['blockedReason']:skip_stats['ruleBlocked']+=1;continue
                try:estimated_price=trading.fill_price(rule,'buy',q['price'],config['slippageBps'],q.get('previousClose'))
                except ValueError:skip_stats['ruleBlocked']+=1;continue
                step=rule['quantityStep'];minimum=rule['buyMinimum'];lo=0;hi=max(0,(rule['maxQuantity']-minimum)//step+1)
                while lo<hi:
                    mid=(lo+hi+1)//2;candidate=minimum+(mid-1)*step;value=candidate*estimated_price
                    cost=value+trading.fees(rule,'buy',value,config['feeBps'],session['tradeDate'],candidate)['total']
                    if cost<=budget:lo=mid
                    else:hi=mid-1
                quantity=minimum+(lo-1)*step if lo else 0
                if not quantity:skip_stats['budgetOrLot']+=1;continue
                if self.fill(db,account,symbol,'buy',quantity,buy_reason,config,stamp):count+=1;filled_this_cycle+=1
            held_count=db.execute('SELECT count(*) FROM paper_positions WHERE account_id=? AND quantity>0',(identity,)).fetchone()[0]
            if filled_this_cycle:summary='本轮已完成 %d 笔自动成交（当前持仓 %d/%d · 大盘 %s）'%(filled_this_cycle,held_count,config['maxPositions'],regime_info['regime'])
            elif held_count>=config['maxPositions']:summary='持仓已达上限（%d/%d），持续监控 ATR 保本止损与 AI 换仓条件'%(held_count,config['maxPositions'])
            elif not candidates:summary='当前暂无达到评分与趋势门槛的候选标的，后台持续扫描中'
            else:summary='已完成本轮风控与选股检查（候选 %d 只，持仓 %d/%d · 大盘 %s）'%(len(candidates),held_count,config['maxPositions'],regime_info['regime'])
            db.execute("UPDATE paper_autopilot SET status='running' WHERE account_id=?",(identity,));self.event(db,identity,'cycle',summary,{'equity':equity,'cash':db.execute('SELECT cash FROM paper_accounts WHERE id=?',(identity,)).fetchone()[0],'candidates':len(candidates),'dailyTrades':count,'regime':regime_info['regime'],'skipStats':skip_stats})
        return True
    def fill(self,db,account,symbol,side,quantity,reason,config,stamp):
        dataset=db.execute('SELECT id FROM datasets WHERE tenant_id=? AND symbol=? AND currency=? ORDER BY imported_at DESC LIMIT 1',(account['tenant_id'],symbol,account['currency'])).fetchone()
        if not dataset:self.event(db,account['id'],'skip','尚未取得完整真实行情资料，跳过下单',{'symbol':symbol});return False
        market,code=symbol.split(':',1);quote=self.server.live.fresh_quote(db,market,code)or{}
        revision=hashlib.sha256(json.dumps([symbol,side,quote.get('asOf'),quote.get('price')]).encode()).hexdigest()
        body={'accountId':account['id'],'datasetId':dataset['id'],'side':side,'quantity':quantity,'feeBps':config['feeBps'],'slippageBps':config['slippageBps'],'idempotencyKey':'auto:'+account['id']+':'+revision}
        db.execute('SAVEPOINT auto_order')
        try:
            status,value=self.execute(db,self.server,{'tenant_id':account['tenant_id']},body,begin=False)
            if value.get('reused'):
                db.execute('RELEASE auto_order');return False
            self.event(db,account['id'],'filled',reason,{'symbol':symbol,'side':side,'quantity':quantity,'order':value});db.execute('RELEASE auto_order')
            fill_px=float(value.get('price') or 0.0)
            if side=='buy' and fill_px>0:
                pos_now=db.execute('SELECT quantity,cost FROM paper_positions WHERE account_id=? AND symbol=?',(account['id'],symbol)).fetchone()
                avg_now=(float(pos_now['cost'])/max(1,int(pos_now['quantity']))) if pos_now else fill_px
                db.execute('INSERT INTO paper_position_excursions VALUES(?,?,?,?,?,?) ON CONFLICT(account_id,symbol) DO UPDATE SET entry_price=excluded.entry_price,best_price=MAX(best_price,excluded.best_price),worst_price=MIN(worst_price,excluded.worst_price),updated_at=excluded.updated_at',(account['id'],symbol,avg_now,fill_px,fill_px,iso_now()))
            if side=='sell':
                rem_pos=db.execute('SELECT quantity FROM paper_positions WHERE account_id=? AND symbol=?',(account['id'],symbol)).fetchone()
                if not rem_pos or rem_pos['quantity']<=0:
                    exc_r=db.execute('SELECT * FROM paper_position_excursions WHERE account_id=? AND symbol=?',(account['id'],symbol)).fetchone()
                    if exc_r and float(exc_r['entry_price'])>0 and fill_px>0:
                        ep=float(exc_r['entry_price']);bp=max(float(exc_r['best_price']),fill_px,ep);wp=min(float(exc_r['worst_price']),fill_px,ep)
                        db.execute('INSERT INTO trade_excursions_log(tenant_id,venue,account_id,symbol,side,entry_price,exit_price,mfe_pct,mae_pct,realized_pct,closed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(account['tenant_id'],'paper',account['id'],symbol,'LONG',ep,fill_px,round((bp/ep-1.0)*100.0,3),round((wp/ep-1.0)*100.0,3),round((fill_px/ep-1.0)*100.0,3),iso_now()))
                    db.execute('DELETE FROM paper_position_excursions WHERE account_id=? AND symbol=?',(account['id'],symbol))
                    db.execute('DELETE FROM paper_scale_outs WHERE account_id=? AND symbol=?',(account['id'],symbol))
            if getattr(self.server,'qmt',None) and account['currency']=='CNY':
                self.server.qmt.mirror_fill_async(account['tenant_id'],account['id'],symbol,side,quantity,value.get('price'),reason)
            if getattr(self.server,'risk_ops',None):
                self.server.risk_ops.notify_async(account['tenant_id'],'fill',f'股票成交：{symbol} {"买入" if side=="buy" else "卖出"} {quantity} 股',f'成交价 {value.get("price")} {account["currency"]} · {reason}',{'accountId':account['id'],'symbol':symbol,'side':side,'quantity':quantity})
            return True
        except Exception as exc:
            db.execute('ROLLBACK TO auto_order');db.execute('RELEASE auto_order');self.event(db,account['id'],'skip','订单未通过交易校验',{'symbol':symbol,'reason':getattr(exc,'message',str(exc))});return False
    def start(self,stop):
        def work():
            last_forced={}
            while not stop.is_set():
                self.wakeup.wait(1);self.wakeup.clear()
                with self.dirty_lock:dirty=self.dirty_markets.copy();self.dirty_markets.clear()
                try:
                    with self.store.db()as db:
                        accounts=[dict(r)for r in db.execute('SELECT p.account_id,a.currency FROM paper_autopilot p JOIN paper_accounts a ON a.id=p.account_id WHERE p.enabled=1')]
                        cond_accs=[r[0] for r in db.execute("SELECT DISTINCT account_id FROM paper_conditional_orders WHERE status='open'").fetchall()]
                    for cid_acc in cond_accs:
                        if stop.is_set():break
                        try:self.evaluate_conditionals(cid_acc)
                        except Exception:
                            logger.exception('条件单后台检查失败，账户 %s',cid_acc)
                    for account in accounts:
                        if stop.is_set():break
                        identity=account['account_id']
                        try:
                            triggered=dirty.get(MARKET.get(account['currency']))
                            now_m=time.monotonic()
                            do_force=triggered is not None and (now_m-last_forced.get(identity,-10)>=2.0)
                            if do_force:last_forced[identity]=now_m
                            if self.cycle(identity,force=do_force) and do_force:
                                with self.store.db()as db:tenant=db.execute('SELECT tenant_id FROM paper_accounts WHERE id=?',(identity,)).fetchone()[0]
                                self.server.timings.record(tenant,'quote_to_decision',200,(time.perf_counter_ns()-triggered)/1000000)
                        except Exception as exc:
                            if 'locked' in str(exc).lower():continue
                            if triggered is not None:
                                with self.store.db()as db:tenant=db.execute('SELECT tenant_id FROM paper_accounts WHERE id=?',(identity,)).fetchone()[0]
                                self.server.timings.record(tenant,'quote_to_decision',500,(time.perf_counter_ns()-triggered)/1000000)
                            with self.store.db()as db:self.event(db,identity,'error','自动检查异常，本轮未完成',{'reason':str(exc)})
                except Exception:
                    logger.exception('自动交易后台调度失败')
        def prepare_work():
            while not stop.is_set():
                self.prepare_wakeup.clear()
                try:
                    with self.store.db()as db:accounts=[dict(r)for r in db.execute('SELECT a.*,p.config FROM paper_accounts a JOIN paper_autopilot p ON p.account_id=a.id WHERE p.enabled=1')]
                    for account in accounts:
                        if stop.is_set():break
                        self.queue_scan(account)
                        cfg=json.loads(account['config'])
                        with self.store.db()as db:candidates=self.candidates(db,account['tenant_id'],account['currency'],cfg['buyScore'],ai_mode=cfg.get('aiMode','potential'))
                        self.prepare(account,candidates)
                except Exception:
                    logger.exception('自动交易资料准备失败')
                self.prepare_wakeup.wait(4)
        threading.Thread(target=work,daemon=True).start()
        threading.Thread(target=prepare_work,daemon=True).start()
