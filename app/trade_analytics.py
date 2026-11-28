"""Realized PnL attribution, Profit Factor, Expectancy, and Anti-Martingale dynamic position sizing."""
import math


def _streak_multiplier(outcomes, aggressive=False):
    """Compute Anti-Martingale dynamic sizing multiplier from chronological closed trade PnLs.

    - Consecutive losses >= 3 -> 0.45x (shield capital during whipsaw regimes)
    - Consecutive losses == 2 -> 0.65x
    - Consecutive wins >= 2   -> 1.15x if aggressive else 1.05x (press hot hand)
    - Default                 -> 1.00x
    """
    if not outcomes:
        return {'multiplier': 1.0, 'winStreak': 0, 'lossStreak': 0, 'regime': 'normal', 'label': '标准火力 1.00x'}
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
    if loss_streak >= 3:
        return {'multiplier': 0.45, 'winStreak': 0, 'lossStreak': loss_streak, 'regime': 'cold_shield', 'label': f'连亏 {loss_streak} 笔保护缩仓 0.45x'}
    if loss_streak == 2:
        return {'multiplier': 0.65, 'winStreak': 0, 'lossStreak': 2, 'regime': 'caution_shield', 'label': '连亏 2 笔防守缩仓 0.65x'}
    if win_streak >= 2:
        mult = 1.15 if aggressive else 1.05
        return {'multiplier': mult, 'winStreak': win_streak, 'lossStreak': 0, 'regime': 'hot_hand', 'label': f'连胜 {win_streak} 笔顺风加码 {mult:.2f}x'}
    return {'multiplier': 1.0, 'winStreak': win_streak, 'lossStreak': loss_streak, 'regime': 'normal', 'label': '标准火力 1.00x'}


def analyze_paper_orders(orders_chronological, initial_cash=100000.0, aggressive=False):
    """FIFO round-trip attribution for spot/equity paper accounts."""
    lots = {}  # symbol -> list of [qty, unit_cost_incl_fee]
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

    return _summarize_pnls(closed_pnls, total_fees, gross_turnover, initial_cash, aggressive=aggressive)


def analyze_futures_orders(orders_chronological, initial_balance=10000.0):
    """Attribution for USDⓈ-M Perpetual Futures orders (LONG vs SHORT breakdown)."""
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
    payoff_ratio = (avg_win / abs(avg_loss)) if avg_loss < -1e-9 else None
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

    streak_info = _streak_multiplier(closed_pnls, aggressive=aggressive)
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
