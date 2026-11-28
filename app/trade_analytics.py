"""Realized PnL attribution, Half-Kelly optimal sizing, Anti-Martingale shields, and MFE/MAE Trade Doctor."""
import math


def compute_kelly_sizing(wins_count, total_count, payoff_ratio, aggressive=False):
    """Bayesian-shrunk Fractional (Half) Kelly Criterion position sizing engine.

    Blends observed win rate W and payoff ratio R with prior (W0=0.50, R0=1.45, weight=5 trades)
    so small samples never produce erratic allocations while proven positive expectancy scales up smoothly.
    """
    prior_n = 5.0
    w_prior = 0.50
    r_prior = 1.45
    if total_count <= 0 or payoff_ratio is None or payoff_ratio <= 0:
        return {
            'fullKellyPct': 15.5,
            'halfKellyPct': 7.75,
            'kellyMultiplier': 1.0,
            'kellyLabel': '先验基准凯利 1.00x',
        }
    w_eff = (wins_count + prior_n * w_prior) / (total_count + prior_n)
    r_eff = (min(5.0, payoff_ratio) * total_count + prior_n * r_prior) / (total_count + prior_n)
    full_kelly = w_eff - (1.0 - w_eff) / max(0.2, r_eff)
    half_kelly = 0.5 * full_kelly
    # Baseline neutral half_kelly is ~0.0775 (when W=0.50, R=1.45 -> full=0.155, half=0.0775)
    if half_kelly <= 0:
        mult = 0.50
        lbl = f'负期望凯利收缩 0.50x (f*={half_kelly*100:.1f}%)'
    else:
        cap = 1.35 if aggressive else 1.25
        mult = max(0.55, min(cap, 0.72 + (half_kelly / 0.0775) * 0.28))
        lbl = f'半凯利最优 {mult:.2f}x (Half-f*={half_kelly*100:.1f}%)'
    return {
        'fullKellyPct': round(full_kelly * 100.0, 2),
        'halfKellyPct': round(half_kelly * 100.0, 2),
        'kellyMultiplier': round(mult, 3),
        'kellyLabel': lbl,
    }


def _streak_multiplier(outcomes, kelly_info=None, aggressive=False):
    """Combine Anti-Martingale consecutive-loss shield with Half-Kelly optimal geometric growth sizing."""
    k_mult = float((kelly_info or {}).get('kellyMultiplier', 1.0))
    k_lbl = (kelly_info or {}).get('kellyLabel', '标准火力 1.00x')
    if not outcomes:
        return {
            'multiplier': 1.0,
            'winStreak': 0,
            'lossStreak': 0,
            'regime': 'normal',
            'label': '标准火力 1.00x',
            **(kelly_info or {}),
        }
    win_streak = 0
    loss_streak = 0
    for pnl in reversed(outcomes):
        if pnl > 0:
            if loss_streak > 0:
                break
            win_streak += 1
        elif pnl < 0:
            if win_streak > 0:
                break
            loss_streak += 1
    use_kelly = len(outcomes) >= 5
    if loss_streak >= 3:
        eff = round(min(0.45, k_mult) if use_kelly else 0.45, 3)
        return {'multiplier': eff, 'winStreak': 0, 'lossStreak': loss_streak, 'regime': 'cold_shield', 'label': f'连亏 {loss_streak} 笔护盾缩仓 {eff:.2f}x', **(kelly_info or {})}
    if loss_streak == 2:
        eff = round(min(0.65, k_mult) if use_kelly else 0.65, 3)
        return {'multiplier': eff, 'winStreak': 0, 'lossStreak': 2, 'regime': 'caution_shield', 'label': f'连亏 2 笔防守缩仓 {eff:.2f}x', **(kelly_info or {})}
    if win_streak >= 2:
        streak_boost = 1.15 if aggressive else 1.05
        eff = round(min(1.38 if aggressive else 1.25, max(streak_boost, k_mult * 1.06)), 3) if use_kelly else streak_boost
        lbl = f'连胜 {win_streak} 笔 + {k_lbl} → {eff:.2f}x' if use_kelly else f'连胜 {win_streak} 笔顺风加码 {eff:.2f}x'
        return {'multiplier': eff, 'winStreak': win_streak, 'lossStreak': 0, 'regime': 'hot_hand', 'label': lbl, **(kelly_info or {})}
    eff = round(k_mult if use_kelly else 1.0, 3)
    return {'multiplier': eff, 'winStreak': win_streak, 'lossStreak': loss_streak, 'regime': 'normal', 'label': k_lbl if use_kelly else '标准火力 1.00x', **(kelly_info or {})}


def diagnose_excursions(rows):
    """MFE (Maximum Favorable Excursion) & MAE (Maximum Adverse Excursion) Trade Doctor post-mortem."""
    if not rows:
        return {
            'sampleCount': 0,
            'avgMfePct': None,
            'avgMaePct': None,
            'profitCaptureRatio': None,
            'regretGivebackCount': 0,
            'whipsawStopCount': 0,
            'diagnosis': '尚无完整平仓极值样本；持仓平仓后将自动生成 MFE/MAE 利润回吐与洗盘诊断处方。',
            'recent': [],
        }
    mfes = [max(0.0, float(r['mfe_pct'])) for r in rows]
    maes = [min(0.0, float(r['mae_pct'])) for r in rows]
    reals = [float(r['realized_pct']) for r in rows]
    n = len(rows)
    avg_mfe = sum(mfes) / n
    avg_mae = sum(maes) / n

    captures = [reals[i] / mfes[i] for i in range(n) if mfes[i] >= 1.5 and reals[i] > 0]
    cap_ratio = (sum(captures) / len(captures)) if captures else None
    # Regret giveback: trade reached >= +4% MFE yet closed <= +0.5% (rode a rollercoaster back down!)
    regret_cnt = sum(1 for i in range(n) if mfes[i] >= 4.0 and reals[i] <= 0.5)
    # Whipsaw stop: trade suffered deep MAE <= -4.5% and closed at a loss
    whipsaw_cnt = sum(1 for i in range(n) if maes[i] <= -4.5 and reals[i] < 0)

    advice = []
    if regret_cnt >= max(1, n // 4) or (cap_ratio is not None and cap_ratio < 0.45):
        advice.append(f'🩺 利润回吐偏高（{regret_cnt}/{n} 笔曾涨超 +4% 却坐过山车回落）：建议开启「阶梯减半仓锁利」并在浮盈达 +3% 后及时点击「🛡️保本」或收紧移动止盈倍数。')
    if whipsaw_cnt >= max(1, n // 3) or avg_mae <= -4.2:
        advice.append(f'🩺 逆向扛单偏深（平均最大浮亏 MAE {avg_mae:.2f}%）：建议将开仓信号分上调 2~3 分，或启用盘口 L2 买墙 OBI 共振过滤假突破。')
    if not advice:
        advice.append(f'✅ 极值控制健康：平均最大顺向浮盈 +{avg_mfe:.2f}% / 平均最大逆向回撤 {avg_mae:.2f}%，止盈锁利与截断亏损节奏优良。')

    return {
        'sampleCount': n,
        'avgMfePct': round(avg_mfe, 2),
        'avgMaePct': round(avg_mae, 2),
        'profitCaptureRatio': round(cap_ratio, 3) if cap_ratio is not None else None,
        'regretGivebackCount': regret_cnt,
        'whipsawStopCount': whipsaw_cnt,
        'diagnosis': ' '.join(advice),
        'recent': [
            {
                'symbol': r['symbol'],
                'side': r['side'],
                'mfePct': round(float(r['mfe_pct']), 2),
                'maePct': round(float(r['mae_pct']), 2),
                'realizedPct': round(float(r['realized_pct']), 2),
                'closedAt': r['closed_at'],
            }
            for r in rows[:12]
        ],
    }


def analyze_paper_orders(orders_chronological, initial_cash=100000.0, aggressive=False, excursions=None):
    """FIFO round-trip attribution for spot/equity paper accounts."""
    lots = {}
    closed_pnls = []
    total_fees = 0.0
    gross_turnover = 0.0

    for o in orders_chronological:
        sym = o['symbol']
        side = o['side']
        qty = float(o['quantity'] or 0)
        price = float(o['price'] or 0)
        fee = float(o['fee'] or 0)
        if qty <= 0 or price <= 0:
            continue
        total_fees += fee
        gross_turnover += qty * price
        if side == 'buy':
            unit_cost = (qty * price + fee) / qty
            lots.setdefault(sym, []).append([qty, unit_cost])
        elif side == 'sell':
            unit_proceed = (qty * price - fee) / qty
            rem = qty
            realized = 0.0
            matched = 0.0
            book = lots.get(sym, [])
            while rem > 1e-9 and book:
                take = min(rem, book[0][0])
                realized += take * (unit_proceed - book[0][1])
                matched += take
                book[0][0] -= take
                rem -= take
                if book[0][0] <= 1e-9:
                    book.pop(0)
            if matched > 0:
                closed_pnls.append(realized)

    res = _summarize_pnls(closed_pnls, total_fees, gross_turnover, initial_cash, aggressive=aggressive)
    if excursions is not None:
        res['tradeDoctor'] = diagnose_excursions(excursions)
    return res


def analyze_futures_orders(orders_chronological, initial_balance=10000.0, excursions=None):
    """Attribution for USDⓈ-M Perpetual Futures orders (LONG vs SHORT + Half-Kelly + MFE/MAE)."""
    closed_pnls = []
    long_pnls = []
    short_pnls = []
    total_fees = 0.0
    gross_turnover = 0.0

    for o in orders_chronological:
        qty = float(o.get('quantity') or 0)
        price = float(o.get('price') or 0)
        fee = float(o.get('fee') or 0)
        total_fees += fee
        gross_turnover += qty * price
        if o.get('reduce_only'):
            net_pnl = float(o.get('realized_pnl') or 0.0) - fee
            closed_pnls.append(net_pnl)
            if o.get('position_side') == 'LONG':
                long_pnls.append(net_pnl)
            elif o.get('position_side') == 'SHORT':
                short_pnls.append(net_pnl)

    base = _summarize_pnls(closed_pnls, total_fees, gross_turnover, initial_balance, aggressive=True)
    base['longTrades'] = len(long_pnls)
    base['longWinRate'] = round(sum(1 for x in long_pnls if x > 0) / len(long_pnls), 4) if long_pnls else None
    base['longNetPnl'] = round(sum(long_pnls), 2)
    base['shortTrades'] = len(short_pnls)
    base['shortWinRate'] = round(sum(1 for x in short_pnls if x > 0) / len(short_pnls), 4) if short_pnls else None
    base['shortNetPnl'] = round(sum(short_pnls), 2)
    if excursions is not None:
        base['tradeDoctor'] = diagnose_excursions(excursions)
    return base


def _summarize_pnls(closed_pnls, total_fees, gross_turnover, base_capital, aggressive=False):
    wins = [x for x in closed_pnls if x > 0]
    losses = [x for x in closed_pnls if x < 0]
    n = len(closed_pnls)
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 1e-9 else (99.9 if gross_profit > 0 else None)
    win_rate = (len(wins) / n) if n > 0 else None
    avg_win = (gross_profit / len(wins)) if wins else 0.0
    avg_loss = (-gross_loss / len(losses)) if losses else 0.0
    payoff_ratio = (avg_win / abs(avg_loss)) if avg_loss < -1e-9 else (2.0 if gross_profit > 0 else None)
    expectancy = (sum(closed_pnls) / n) if n > 0 else 0.0

    max_win_streak = 0
    max_loss_streak = 0
    cur_w = 0
    cur_l = 0
    for p in closed_pnls:
        if p > 0:
            cur_w += 1
            cur_l = 0
            max_win_streak = max(max_win_streak, cur_w)
        elif p < 0:
            cur_l += 1
            cur_w = 0
            max_loss_streak = max(max_loss_streak, cur_l)

    kelly_info = compute_kelly_sizing(len(wins), n, payoff_ratio, aggressive=aggressive)
    streak_info = _streak_multiplier(closed_pnls, kelly_info=kelly_info, aggressive=aggressive)
    return {
        'closedTrades': n,
        'winCount': len(wins),
        'lossCount': len(losses),
        'winRate': round(win_rate, 4) if win_rate is not None else None,
        'profitFactor': round(min(99.9, profit_factor), 2) if (profit_factor is not None and math.isfinite(profit_factor)) else None,
        'payoffRatio': round(payoff_ratio, 2) if payoff_ratio is not None else None,
        'avgWin': round(avg_win, 2),
        'avgLoss': round(avg_loss, 2),
        'expectancy': round(expectancy, 2),
        'realizedNetPnl': round(sum(closed_pnls), 2),
        'totalFees': round(total_fees, 2),
        'feeDragPct': round((total_fees / max(1.0, base_capital)) * 100.0, 3),
        'grossTurnover': round(gross_turnover, 2),
        'maxWinStreak': max_win_streak,
        'maxLossStreak': max_loss_streak,
        'sizing': streak_info,
    }
