"""Daily-bar, long-only research simulator. All prices originate in imported data."""
import csv
import io
import math
from datetime import date
from statistics import mean, pstdev
import trading_rules as trading


def number(value, name, lower, upper, integer=False):
    if isinstance(value, bool):
        raise ValueError(name + ' 必须为数字')
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(name + ' 必须为数字') from None
    if not math.isfinite(result) or not lower <= result <= upper or (integer and result != int(result)):
        raise ValueError(name + ' 超出允许范围')
    return int(result) if integer else result


def parse_csv(raw):
    reader = csv.DictReader(io.StringIO(raw.lstrip('\ufeff')))
    if reader.fieldnames != ['date', 'open', 'high', 'low', 'close', 'volume']:
        raise ValueError('CSV 表头必须为 date,open,high,low,close,volume')
    bars = []
    previous = ''
    for row in reader:
        if len(bars) >= 20000:
            raise ValueError('单次导入最多 20000 根日线')
        try:
            if set(row) != {'date', 'open', 'high', 'low', 'close', 'volume'}:
                raise ValueError('列数不符合表头')
            day = row['date']
            if date.fromisoformat(day).isoformat() != day or day <= previous:
                raise ValueError('日期必须为 YYYY-MM-DD、递增且不重复')
            bar = {'date': day}
            for key in ('open', 'high', 'low', 'close'):
                bar[key] = number(row[key], key, 0.000001, 10000000)
            bar['volume'] = number(row['volume'], 'volume', 0, 1e15, True)
            if not bar['low'] <= min(bar['open'], bar['close']) <= max(bar['open'], bar['close']) <= bar['high']:
                raise ValueError('OHLC 价格关系非法')
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError('第 %s 行：%s' % (len(bars) + 2, exc)) from None
        bars.append(bar)
        previous = day
    if len(bars) < 2:
        raise ValueError('至少需要两根有效日线')
    return bars


def parameters(raw):
    if not isinstance(raw, dict):
        raise ValueError('parameters 必须为对象')
    p = {}
    strategy = raw.get('strategy', 'sma')
    if strategy not in ('sma', 'buy_hold', 'ai_fusion', 'ai_lgbm'):
        raise ValueError('策略必须为 sma、buy_hold、ai_fusion 或 ai_lgbm')
    defaults = {'initialCash': 100000, 'fast': 5, 'slow': 20, 'feeBps': 3, 'slippageBps': 5,
        'maxPositionPct': 80, 'stopLossPct': 10, 'maxDrawdownPct': 20, 'lotSize': 1, 'settlementDays': 0, 'annualDays': 252}
    bounds = {'initialCash': (100, 1e9), 'fast': (2, 250), 'slow': (3, 500), 'feeBps': (0, 1000),
        'slippageBps': (0, 1000), 'maxPositionPct': (1, 100), 'stopLossPct': (1, 100),
        'maxDrawdownPct': (1, 100), 'lotSize': (1, 10000), 'settlementDays': (0, 1), 'annualDays': (1, 366)}
    integer = {'fast', 'slow', 'lotSize', 'settlementDays', 'annualDays'}
    if strategy in ('ai_fusion', 'ai_lgbm'):
        default_ai_thresh = 0.002 if strategy == 'ai_lgbm' else 0.008
        defaults.update({'aiBuyThreshold': default_ai_thresh, 'aiSellThreshold': -default_ai_thresh, 'aiLgbmWeight': 0.6, 'aiHorizon': 5})
        bounds.update({'aiBuyThreshold': (-0.1, 0.2), 'aiSellThreshold': (-0.2, 0.1), 'aiLgbmWeight': (0.0, 1.0), 'aiHorizon': (1, 20)})
        integer.add('aiHorizon')
    for name, default in defaults.items():
        p[name] = number(raw.get(name, default), name, *bounds[name], integer=name in integer)
    if p['fast'] >= p['slow']:
        raise ValueError('短均线周期必须小于长均线周期')
    if strategy in ('ai_fusion', 'ai_lgbm') and p['aiSellThreshold'] >= p['aiBuyThreshold']:
        raise ValueError('AI 卖出阈值必须小于买入阈值')
    p['strategy'] = strategy
    return p


def backtest(bars, raw, rule=None, ai_signals=None):
    p = parameters(raw)
    if rule:
        if rule['blockedReason']:raise ValueError(rule['blockedReason'])
        p['lotSize']=rule['quantityStep']
        p['settlementDays']=1 if rule['market']=='CN' else 0
    if len(bars) <= p['slow'] and p['strategy'] == 'sma':
        raise ValueError('行情数量必须大于长均线周期')
    if p['strategy'] in ('ai_fusion', 'ai_lgbm'):
        if not ai_signals or len(ai_signals.get('signals') or []) != len(bars):
            raise ValueError('缺少有效的 AI 模型逐日信号，请确认本地 AI 模型服务已启动并完成对应市场训练')
    cash, qty, cost, peak = p['initialCash'], 0, 0, p['initialCash']
    pending, locked, entry_index = None, False, -1
    trades, curve, profits = [], [], []
    blocked, credits = [], []
    prefix = [0.0]
    fee_rate, slip = p['feeBps'] / 10000, p['slippageBps'] / 10000
    for i, bar in enumerate(bars):
        prefix.append(prefix[-1] + bar['close'])
        matured=[c for c in credits if c[0]<=i]
        cash+=sum(c[1] for c in matured);credits=[c for c in credits if c[0]>i]
        executable=True
        if rule and pending and bar['volume']>0:
            try:
                if rule['market']=='CN' and i<5:raise ValueError('样本开端无法核验新股或除权状态，跳过前五根执行日线')
                trading.fill_price(rule,pending[0],bar['open'],p['slippageBps'],bars[i-1]['close'] if i else None)
            except ValueError as error:
                executable=False;blocked.append(dict(date=bar['date'],side=pending[0],reason=str(error)))
        if pending and bar['volume'] > 0 and executable:
            side, reason, signal_date = pending
            if side == 'buy' and qty == 0 and not locked:
                price = trading.fill_price(rule,side,bar['open'],p['slippageBps'],bars[i-1]['close']) if rule else bar['open'] * (1 + slip)
                # Position cap is calculated from known opening equity; never use this bar's close.
                budget = min(cash, cash * p['maxPositionPct'] / 100)
                units = int(budget / (price * (1 + fee_rate)) / p['lotSize']) * p['lotSize']
                if rule:
                    units=min(units,rule['maxQuantity'])
                    while units and units*price+trading.fees(rule,side,units*price,p['feeBps'],bar['date'],units)['total']>budget:units-=p['lotSize']
                    if units<rule['buyMinimum']:units=0
                if units:
                    fee = trading.fees(rule,side,units*price,p['feeBps'],bar['date'],units)['total'] if rule else units * price * fee_rate
                    cash -= units * price + fee
                    qty, cost, entry_index = units, units * price + fee, i
                    trades.append(dict(date=bar['date'], signalDate=signal_date, side='buy', quantity=qty, price=price, fee=fee, reason=reason))
                pending = None
            elif side == 'sell' and qty and i - entry_index >= p['settlementDays']:
                price = trading.fill_price(rule,side,bar['open'],p['slippageBps'],bars[i-1]['close']) if rule else bar['open'] * (1 - slip)
                fee = trading.fees(rule,side,qty*price,p['feeBps'],bar['date'],qty)['total'] if rule else qty * price * fee_rate
                proceeds = qty * price - fee
                profit = proceeds - cost
                if rule and rule['saleCashSettlementDays']:credits.append((i+rule['saleCashSettlementDays'],proceeds))
                else:cash += proceeds
                trades.append(dict(date=bar['date'], signalDate=signal_date, side='sell', quantity=qty, price=price, fee=fee, pnl=profit, reason=reason))
                profits.append(profit)
                qty, cost, pending = 0, 0, None
        unsettled=sum(c[1] for c in credits)
        equity = cash + unsettled + qty * bar['close']
        peak = max(peak, equity)
        dd = (peak - equity) / peak
        curve.append(dict(date=bar['date'], equity=equity, benchmark=p['initialCash'] * bar['close'] / bars[0]['close'], drawdown=dd, cash=cash, quantity=qty,unsettledCash=unsettled))
        if dd >= p['maxDrawdownPct'] / 100:
            locked = True
            if qty:
                pending = ('sell', '回撤熔断', bar['date'])
        elif qty and bar['close'] <= (cost / qty) * (1 - p['stopLossPct'] / 100):
            pending = ('sell', '收盘止损信号', bar['date'])
        elif not pending:
            if p['strategy'] in ('ai_fusion', 'ai_lgbm'):
                sig = ai_signals['signals'][i]
                if sig == 'buy' and not qty and not locked:
                    pending = ('buy', 'AI 模型做多信号', bar['date'])
                elif sig == 'sell' and qty:
                    pending = ('sell', 'AI 模型离场信号', bar['date'])
                continue
            if p['strategy'] == 'buy_hold':
                want = True
            elif i + 1 >= p['slow']:
                fast = (prefix[i + 1] - prefix[i + 1 - p['fast']]) / p['fast']
                slow = (prefix[i + 1] - prefix[i + 1 - p['slow']]) / p['slow']
                want = fast > slow
            else:
                continue
            if want and not qty and not locked:
                pending = ('buy', '策略做多信号', bar['date'])
            elif not want and qty:
                pending = ('sell', '策略离场信号', bar['date'])
    returns = [curve[i]['equity'] / curve[i - 1]['equity'] - 1 for i in range(1, len(curve))]
    deviation = pstdev(returns) if returns else 0
    final = curve[-1]['equity']
    ai_meta = None
    if p['strategy'] in ('ai_fusion', 'ai_lgbm') and ai_signals:
        ai_meta = {k: v for k, v in ai_signals.items() if k not in ('signals', 'scores')}
    report = {'parameters': p, 'metrics': {
        'initialCash': p['initialCash'], 'finalEquity': final, 'totalReturn': final / p['initialCash'] - 1,
        'benchmarkReturn': bars[-1]['close'] / bars[0]['close'] - 1,
        'maxDrawdown': max(x['drawdown'] for x in curve),
        'sharpe': mean(returns) / deviation * math.sqrt(p['annualDays']) if deviation else None,
        'tradeCount': len(trades), 'closedTrades': len(profits),
        'winRate': sum(x > 0 for x in profits) / len(profits) if profits else None,
        'fees': sum(t['fee'] for t in trades), 'openQuantity': qty, 'riskHalted': locked},
        'curve': curve, 'trades': trades, 'unfilledSignal': pending, 'tradingRules':rule,'blockedExecutions':blocked,
        'methodology': ('AI 策略（Kronos-small + LightGBM Alpha158）严格按收盘时点仅使用历史日线生成信号，下一有成交量日线开盘执行，无未来函数；样本外验证指标不构成实盘收益保证。' if ai_meta else '') + ('市场规则按服务器识别的板块应用；涨停买入/跌停卖出边界保守跳过，滑点不能越过涨跌停；A股数量与次日可卖强制生效，卖方印花税计入。港美股卖出资金按后续有数据的交易日线延后释放（交收近似），无完整费用、IPO、除权和盘口状态；不推断排队成交。' if rule else '')+'日线收盘生成信号，下一有成交量日线开盘按滑点成交；仅做多，无杠杆。期末持仓按收盘价估值，不强制平仓。止损按收盘触发而非盘中成交。基准为首日收盘买入持有且不计费用。未建模盘口排队、部分成交和企业行动；未启用市场规则的离线研究采用自定义手数及持有间隔。'}
    if ai_meta is not None:
        report['aiMeta'] = ai_meta
    return report
