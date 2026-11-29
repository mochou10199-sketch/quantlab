"""QuantLab Institutional Risk Ops, Multi-Channel Webhook Alerts, Portfolio Stress Test & TWAP Smart Execution.

Provides:
1. 7x24h Webhook Alert Center (Feishu / DingTalk / WeCom / Telegram / Generic JSON) with masked secrets & delivery logs
2. Portfolio Extreme Crash & Liquidation Buffer Stress Tester (Spot + Leveraged Perpetual Futures)
3. TWAP / Dynamic Slippage-Protected Sliced Execution Engine across Paper Stocks, MiniQMT, and Binance Futures.
"""
import hashlib
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

import trading_rules as trading
from futures_engine import FUTURES_UNIVERSE, round_step
from qmt_gateway import validate_cn_lot

ALERT_CHANNELS = {'feishu', 'dingtalk', 'wecom', 'telegram', 'webhook'}
ALERT_CATEGORIES = {'fill', 'risk', 'squeeze', 'reconcile', 'system'}

STRESS_SCENARIOS = {
    'flash_crash_10': {
        'id': 'flash_crash_10',
        'label': '全市场闪崩 -10%（股票 -10% / 加密合约 -12%）',
        'stockShock': -0.10,
        'cryptoShock': -0.12,
        'volMultiplier': 2.0,
    },
    'black_swan_20': {
        'id': 'black_swan_20',
        'label': '流动性黑天鹅 -20%（股票跌停潮 -15% / 加密合约 -22%）',
        'stockShock': -0.15,
        'cryptoShock': -0.22,
        'volMultiplier': 3.0,
    },
    'short_squeeze_15': {
        'id': 'short_squeeze_15',
        'label': '极端逼空暴涨 +15%（检验空头爆仓风险与多头进攻弹性）',
        'stockShock': 0.12,
        'cryptoShock': 0.15,
        'volMultiplier': 1.8,
    },
}


def iso_now():
    return datetime.now(timezone.utc).isoformat()


def mask_webhook_url(url):
    u = str(url or '').strip()
    try:
        p = urllib.parse.urlparse(u)
        tail = u[-4:] if len(u) >= 8 else '***'
        return f'{p.scheme}://{p.netloc}/***{tail}'
    except Exception:
        return '***'


def validate_webhook_url(url):
    u = str(url or '').strip()
    parsed = urllib.parse.urlparse(u)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('Webhook 地址必须以 http:// 或 https:// 开头')
    host = (parsed.hostname or '').lower()
    if host.startswith('169.254.') or host in ('metadata.google.internal', '0.0.0.0'):
        raise ValueError('禁止使用内网元数据地址作为 Webhook 目标')
    return u


def format_channel_payload(channel, category, title, message, detail=None):
    header = f'⚡【QuantLab 战情中心 · {category.upper()}】{title}'
    full_text = f'{header}\n{message}'
    if channel == 'feishu':
        return {'msg_type': 'text', 'content': {'text': full_text}}
    if channel in ('dingtalk', 'wecom'):
        return {'msgtype': 'text', 'text': {'content': full_text}}
    if channel == 'telegram':
        return {'text': full_text}
    return {
        'source': 'QuantLab',
        'category': category,
        'title': title,
        'message': message,
        'detail': detail or {},
        'timestamp': iso_now(),
    }


class RiskOpsService:
    def __init__(self, server, error_cls):
        self.server = server
        self.store = server.store
        self.error = error_cls
        self.twap_wakeup = threading.Event()

    # -------------------- 1. Multi-Channel Webhook Alerts --------------------
    def dispatch_alert(self, tenant, category, title, message, detail=None, webhook_id=None, force=False):
        with self.store.db() as db:
            if webhook_id:
                hooks = db.execute(
                    'SELECT * FROM alert_webhooks WHERE tenant_id=? AND id=?',
                    (tenant, webhook_id),
                ).fetchall()
            else:
                hooks = db.execute(
                    'SELECT * FROM alert_webhooks WHERE tenant_id=? AND enabled=1',
                    (tenant,),
                ).fetchall()

        results = []
        for h in hooks:
            events = json.loads(h['events_json'] or '[]')
            if not force and not webhook_id and events and category not in events and 'all' not in events:
                continue
            payload = format_channel_payload(h['channel'], category, title, message, detail=detail)
            data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            req = urllib.request.Request(
                h['url_encrypted'],
                data=data,
                method='POST',
                headers={'Content-Type': 'application/json; charset=utf-8', 'User-Agent': 'QuantLab-AlertBot/1.0'},
            )
            status_str = 'sent'
            try:
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    code = getattr(resp, 'status', 200)
                    if code >= 400:
                        status_str = f'http_{code}'
            except Exception as exc:
                status_str = f'failed: {str(exc)[:80]}'
            with self.store.db() as db:
                db.execute(
                    'INSERT INTO alert_deliveries(tenant_id,webhook_id,category,title,message,status,created_at) VALUES(?,?,?,?,?,?,?)',
                    (tenant, h['id'], category, title[:120], message[:500], status_str, iso_now()),
                )
            results.append({'webhookId': h['id'], 'name': h['name'], 'channel': h['channel'], 'status': status_str})
        return results

    def notify_async(self, tenant, category, title, message, detail=None):
        def _worker():
            try:
                self.dispatch_alert(tenant, category, title, message, detail=detail)
            except Exception:
                pass
        threading.Thread(target=_worker, daemon=True, name='quantlab-alert').start()

    # -------------------- 2. Portfolio Stress Tester --------------------
    def run_stress_test(self, db, tenant, scenario_key='flash_crash_10', custom_shock_pct=None):
        if scenario_key == 'custom' and custom_shock_pct is not None:
            s_val = max(-0.50, min(0.50, float(custom_shock_pct) / 100.0))
            scen = {
                'id': 'custom',
                'label': f'自定义冲击情景（股票 {s_val*100:+.1f}% / 合约 {s_val*120:+.1f}%）',
                'stockShock': s_val,
                'cryptoShock': max(-0.65, min(0.65, s_val * 1.2)),
                'volMultiplier': 2.0 if abs(s_val) >= 0.08 else 1.3,
            }
        else:
            scen = STRESS_SCENARIOS.get(scenario_key) or STRESS_SCENARIOS['flash_crash_10']

        spot_results = []
        total_spot_before = 0.0
        total_spot_after = 0.0
        for acc in db.execute('SELECT * FROM paper_accounts WHERE tenant_id=? ORDER BY created_at DESC', (tenant,)).fetchall():
            pos_rows = db.execute('SELECT symbol,quantity,cost FROM paper_positions WHERE account_id=? AND quantity>0', (acc['id'],)).fetchall()
            mkt_val = 0.0
            shocked_val = 0.0
            for pr in pos_rows:
                parts = pr['symbol'].split(':', 1)
                q = self.server.live.fresh_quote(db, *parts) if (len(parts) == 2 and getattr(self.server, 'live', None)) else None
                px = float(q['price']) if (q and q.get('price')) else (float(pr['cost']) / max(1, int(pr['quantity'])))
                cur_v = px * int(pr['quantity'])
                mkt_val += cur_v
                shocked_val += cur_v * (1.0 + scen['stockShock'])
            eq_before = float(acc['cash']) + mkt_val
            eq_after = max(0.0, float(acc['cash']) + shocked_val)
            total_spot_before += eq_before
            total_spot_after += eq_after
            spot_results.append({
                'accountId': acc['id'],
                'name': acc['name'],
                'currency': acc['currency'],
                'positionsCount': len(pos_rows),
                'equityBefore': round(eq_before, 2),
                'equityAfter': round(eq_after, 2),
                'pnlImpact': round(eq_after - eq_before, 2),
                'impactPct': round((eq_after / max(1.0, eq_before) - 1.0) * 100.0, 2),
            })

        futures_results = []
        at_risk_positions = []
        total_fut_before = 0.0
        total_fut_after = 0.0
        live_map = {}
        if getattr(self.server, 'futures', None):
            try:
                live_map = self.server.futures.client.public_market_map(cache_ttl=10.0)
            except Exception:
                live_map = {}
            for fr in db.execute('SELECT * FROM futures_accounts WHERE tenant_id=? ORDER BY created_at DESC', (tenant,)).fetchall():
                sn = self.server.futures._account_snapshot(db, fr, live_map=live_map)
                eq_before = float(sn['equity'])
                shock_delta_pnl = 0.0
                liq_count = 0
                pos_impacts = []
                for p in sn['positions']:
                    mk = float(p['markPrice'])
                    shock_mk = max(1e-8, mk * (1.0 + scen['cryptoShock']))
                    is_long = p['side'] == 'LONG'
                    liq_px = float(p['liquidationPrice'])
                    dist_to_liq_pct = abs(mk - liq_px) / max(1e-8, mk) * 100.0
                    would_liq = (is_long and shock_mk <= liq_px) or ((not is_long) and shock_mk >= liq_px)
                    mult = 1.0 if is_long else -1.0
                    cur_upnl = float(p['unrealizedPnl'])
                    new_upnl = (shock_mk - float(p['entry_price'])) * float(p['quantity']) * mult
                    if would_liq:
                        liq_count += 1
                        # Cap position loss at used margin + maintenance buffer under isolated shock estimate
                        new_upnl = max(-float(p['margin']) * 1.02, new_upnl)
                    delta = new_upnl - cur_upnl
                    shock_delta_pnl += delta
                    item = {
                        'accountId': sn['id'],
                        'accountName': sn['name'],
                        'symbol': p['symbol'],
                        'side': p['side'],
                        'leverage': p['leverage'],
                        'markPrice': mk,
                        'shockedPrice': round(shock_mk, 4),
                        'liquidationPrice': liq_px,
                        'distanceToLiqPct': round(dist_to_liq_pct, 2),
                        'wouldLiquidate': bool(would_liq),
                        'pnlImpact': round(delta, 2),
                    }
                    pos_impacts.append(item)
                    if would_liq or dist_to_liq_pct <= abs(scen['cryptoShock']) * 130.0:
                        at_risk_positions.append(item)
                eq_after = max(0.0, eq_before + shock_delta_pnl)
                total_fut_before += eq_before
                total_fut_after += eq_after
                futures_results.append({
                    'accountId': sn['id'],
                    'name': sn['name'],
                    'mode': sn['mode'],
                    'leverage': sn['leverage'],
                    'equityBefore': round(eq_before, 2),
                    'equityAfter': round(eq_after, 2),
                    'pnlImpact': round(eq_after - eq_before, 2),
                    'impactPct': round((eq_after / max(1.0, eq_before) - 1.0) * 100.0, 2),
                    'liquidatedPositions': liq_count,
                    'positions': pos_impacts,
                })

        recommendations = []
        if any(x['wouldLiquidate'] for x in at_risk_positions):
            recommendations.append('🚨 检测到极端冲击下存在强平爆仓仓位！建议立即点击持仓行「减半」或下调合约杠杆至 5x 以内，并为浮盈单挂上「🛡️保本」护盾。')
        elif at_risk_positions:
            recommendations.append('⚠️ 部分高倍合约强平缓冲垫不足 15%，建议开启 OCO 止损保护单或预留至少 20% 可用保证金。')
        if total_spot_before > 0 and (total_spot_after / total_spot_before - 1.0) <= -0.09:
            recommendations.append('📉 股票满仓暴露较高：若大盘牛熊温度计转入「震荡/熊市防守」，建议保留 30%+ 现金安全垫或为重仓龙头设置条件止损单。')
        if not recommendations:
            recommendations.append('✅ 当前全账户强平缓冲充足、仓位回撤可控，可安心维持全攻全守策略运行。')

        return {
            'scenario': scen,
            'availableScenarios': list(STRESS_SCENARIOS.values()),
            'spotSummary': {
                'equityBefore': round(total_spot_before, 2),
                'equityAfter': round(total_spot_after, 2),
                'pnlImpact': round(total_spot_after - total_spot_before, 2),
                'accounts': spot_results,
            },
            'futuresSummary': {
                'equityBefore': round(total_fut_before, 2),
                'equityAfter': round(total_fut_after, 2),
                'pnlImpact': round(total_fut_after - total_fut_before, 2),
                'accounts': futures_results,
                'atRiskPositions': at_risk_positions,
            },
            'recommendations': recommendations,
            'evaluatedAt': iso_now(),
        }

    # -------------------- 3. TWAP & Slippage-Protected Execution --------------------
    def _reference_price(self, db, venue, account_id, symbol):
        if venue == 'futures':
            live_map = self.server.futures.client.public_market_map(cache_ttl=3.0)
            tk = live_map.get(symbol.upper())
            if not tk or tk['markPrice'] <= 0:
                raise self.error(503, f'未能获取 {symbol} 最新合约标记价')
            return float(tk['markPrice'])
        if venue == 'paper':
            acc = db.execute('SELECT currency FROM paper_accounts WHERE id=?', (account_id,)).fetchone()
            mkt = {'CNY': 'CN', 'HKD': 'HK', 'USD': 'US'}.get(acc['currency'] if acc else '')
            code = symbol.split(':', 1)[-1]
            q = self.server.live.fresh_quote(db, mkt, code) if mkt else None
            if not q or not q.get('price'):
                raise self.error(503, f'未能获取 {mkt}:{code} 有效实时报价，无法启动 TWAP 拆单')
            return float(q['price'])
        if venue == 'qmt':
            code = symbol.split(':', 1)[-1].split('.')[0]
            if len(code) == 6 and code.isdigit():
                code = ('sh' if code.startswith(('6', '5')) else ('sz' if code.startswith(('0', '3', '1')) else 'bj')) + code
            q = self.server.live.fresh_quote(db, 'CN', code.lower())
            return float(q['price']) if (q and q.get('price')) else 0.0
        return 0.0

    def step_due_plans(self, force=False):
        now_ts = time.time()
        with self.store.db() as db:
            if force:
                plans = db.execute("SELECT * FROM twap_plans WHERE status IN ('active','paused_slippage') ORDER BY created_at ASC").fetchall()
            else:
                plans = db.execute("SELECT * FROM twap_plans WHERE status IN ('active','paused_slippage') AND next_run_at<=? ORDER BY created_at ASC", (now_ts,)).fetchall()
        executed = 0
        for p in plans:
            try:
                if self._execute_single_slice(dict(p)):
                    executed += 1
            except Exception:
                pass
        return executed

    def _execute_single_slice(self, plan):
        pid = plan['id']
        tenant = plan['tenant_id']
        venue = plan['venue']
        rem_slices = max(1, int(plan['slices_total']) - int(plan['slices_done']))
        rem_qty = float(plan['total_quantity']) - float(plan['filled_quantity'])
        if rem_qty <= 1e-9 or int(plan['slices_done']) >= int(plan['slices_total']):
            with self.store.db() as db:
                db.execute("UPDATE twap_plans SET status='completed',updated_at=? WHERE id=?", (iso_now(), pid))
            return False

        with self.store.db() as db:
            cur_px = 0.0
            try:
                cur_px = self._reference_price(db, venue, plan['account_id'], plan['symbol'])
            except Exception:
                cur_px = float(plan['reference_price'] or 0.0)

        ref_px = float(plan['reference_price'] or 0.0)
        is_buy = plan['action'] in ('buy', 'BUY', 'OPEN_LONG', 'ADD_LONG')
        if ref_px > 0 and cur_px > 0:
            adverse_bps = ((cur_px / ref_px - 1.0) if is_buy else (1.0 - cur_px / ref_px)) * 10000.0
            if adverse_bps > float(plan['max_slippage_bps']):
                note = f'盘口滑点保护暂停：现价 {cur_px} 偏离基准价 {ref_px} 达 +{adverse_bps:.1f} bps（上限 {plan["max_slippage_bps"]:.0f} bps）'
                with self.store.db() as db:
                    db.execute(
                        "UPDATE twap_plans SET status='paused_slippage',next_run_at=?,last_note=?,updated_at=? WHERE id=?",
                        (time.time() + float(plan['interval_seconds']), note, iso_now(), pid),
                    )
                return False

        slice_num = int(plan['slices_done']) + 1
        total_slices = int(plan['slices_total'])

        if venue == 'futures':
            sym = plan['symbol'].upper()
            spec = FUTURES_UNIVERSE[sym]
            # For futures OPEN/ADD, total_quantity stores total margin USDT; for CLOSE, stores quantity
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                f_row = db.execute('SELECT * FROM futures_accounts WHERE id=? AND tenant_id=?', (plan['account_id'], tenant)).fetchone()
                if not f_row:
                    db.execute("UPDATE twap_plans SET status='cancelled',last_note='账户不存在',updated_at=? WHERE id=?", (iso_now(), pid))
                    return False
                confirm_tok = 'CONFIRM' if f_row['mode'] == 'mainnet' else None
                slice_val = rem_qty if rem_slices == 1 else round(rem_qty / rem_slices, 4)
                if plan['action'] == 'CLOSE':
                    pos = db.execute('SELECT quantity,margin FROM futures_positions WHERE account_id=? AND symbol=?', (f_row['id'], sym)).fetchone()
                    if not pos or pos['quantity'] <= 0:
                        db.execute("UPDATE twap_plans SET status='completed',last_note='持仓已全部平完',updated_at=? WHERE id=?", (iso_now(), pid))
                        return False
                    if rem_slices == 1:
                        res = self.server.futures.execute_order(db, tenant, f_row, sym, 'CLOSE', reason=f'⏱️ TWAP 算法拆单平仓 ({slice_num}/{total_slices})', confirm=confirm_tok)
                    else:
                        res = self.server.futures.execute_order(db, tenant, f_row, sym, 'REDUCE_HALF', reason=f'⏱️ TWAP 算法拆单减仓 ({slice_num}/{total_slices})', confirm=confirm_tok)
                else:
                    res = self.server.futures.execute_order(
                        db, tenant, f_row, sym, plan['action'],
                        margin_usdt=max(5.0, slice_val),
                        leverage=plan['leverage'] or f_row['leverage'],
                        reason=f'⏱️ TWAP 算法拆单建仓 ({slice_num}/{total_slices} · 滑点保护 ≤{plan["max_slippage_bps"]:.0f}bps)',
                        confirm=confirm_tok,
                    )
                new_filled = round(float(plan['filled_quantity']) + slice_val, 6)
                done = slice_num >= total_slices or new_filled >= float(plan['total_quantity']) - 1e-6
                db.execute(
                    'UPDATE twap_plans SET filled_quantity=?,slices_done=?,status=?,next_run_at=?,last_note=?,updated_at=? WHERE id=?',
                    (new_filled, slice_num, 'completed' if done else 'active', time.time() + float(plan['interval_seconds']), f'第 {slice_num}/{total_slices} 笔成交 @ {res.get("price")}', iso_now(), pid),
                )
                self.server.futures._notify(tenant, f_row['id'])
            return True

        if venue == 'paper':
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                acc = db.execute('SELECT * FROM paper_accounts WHERE id=? AND tenant_id=?', (plan['account_id'], tenant)).fetchone()
                if not acc:
                    db.execute("UPDATE twap_plans SET status='cancelled',updated_at=? WHERE id=?", (iso_now(), pid))
                    return False
                mkt = {'CNY': 'CN', 'HKD': 'HK', 'USD': 'US'}[acc['currency']]
                code = plan['symbol'].split(':', 1)[-1]
                full_sym = f'{mkt}:{code}'
                st = db.execute('SELECT * FROM market_stocks WHERE market=? AND symbol=?', (mkt, code)).fetchone()
                rule = trading.instrument_profile(db, mkt, code, st['name'] if st else '')
                step = int(rule['quantityStep'])
                min_q = int(rule['buyMinimum'])
                if rem_slices == 1:
                    slice_q = int(rem_qty)
                else:
                    raw_q = int(rem_qty // rem_slices // step) * step
                    slice_q = max(min_q, raw_q) if rem_qty >= min_q else int(rem_qty)
                ctrl = db.execute('SELECT config FROM paper_autopilot WHERE account_id=?', (acc['id'],)).fetchone()
                from auto_trader import DEFAULTS as AUTO_DEFAULTS
                cfg = {**AUTO_DEFAULTS, **(json.loads(ctrl['config']) if ctrl else {})}
                ok = self.server.autopilot.fill(
                    db, acc, full_sym, plan['action'], slice_q,
                    f'⏱️ TWAP 算法拆单 ({slice_num}/{total_slices} · 限滑点 ≤{plan["max_slippage_bps"]:.0f}bps)',
                    cfg, time.time(),
                )
                if not ok:
                    db.execute(
                        'UPDATE twap_plans SET next_run_at=?,last_note=?,updated_at=? WHERE id=?',
                        (time.time() + float(plan['interval_seconds']), '等待连续交易时段或有效源报价', iso_now(), pid),
                    )
                    return False
                new_filled = float(plan['filled_quantity']) + slice_q
                done = slice_num >= total_slices or new_filled >= float(plan['total_quantity'])
                db.execute(
                    'UPDATE twap_plans SET filled_quantity=?,slices_done=?,status=?,next_run_at=?,last_note=?,updated_at=? WHERE id=?',
                    (new_filled, slice_num, 'completed' if done else 'active', time.time() + float(plan['interval_seconds']), f'第 {slice_num}/{total_slices} 笔已成交 {slice_q} 股', iso_now(), pid),
                )
                self.server.paper_events.publish(tenant, acc['id'])
            return True

        if venue == 'qmt':
            with self.store.db() as db:
                _, cfg = self.server.qmt._credential(db, tenant, plan['account_id'])
            step = 100
            slice_q = int(rem_qty) if rem_slices == 1 else max(100, int(rem_qty // rem_slices // step) * step)
            if plan['symbol'].upper().startswith(('SH688', '688')) and plan['action'].upper() == 'BUY' and slice_q < 200:
                slice_q = min(int(rem_qty), 200)
            limit_px = round(cur_px * (1.0 + float(plan['max_slippage_bps']) / 10000.0 if is_buy else 1.0 - float(plan['max_slippage_bps']) / 10000.0), 2) if cur_px > 0 else 0.0
            res = self.server.qmt._bridge_call(cfg, 'POST', '/order', {
                'symbol': plan['symbol'],
                'side': plan['action'].upper(),
                'quantity': slice_q,
                'priceMode': 'limit' if limit_px > 0 else 'latest',
                'price': limit_px,
                'remark': f'TWAP_{slice_num}_{total_slices}',
            })
            with self.store.db() as db:
                new_filled = float(plan['filled_quantity']) + slice_q
                done = slice_num >= total_slices or new_filled >= float(plan['total_quantity'])
                db.execute(
                    'UPDATE twap_plans SET filled_quantity=?,slices_done=?,status=?,next_run_at=?,last_note=?,updated_at=? WHERE id=?',
                    (new_filled, slice_num, 'completed' if done else 'active', time.time() + float(plan['interval_seconds']), f'QMT 子单 {res.get("orderId")} 已报 ({slice_q}股)', iso_now(), pid),
                )
            return True
        return False

    # -------------------- HTTP API Router --------------------
    def api(self, handler, db, user, path, body):
        tenant = user['tenant_id']
        method = handler.command

        if path == '/api/alerts/webhooks':
            if method == 'GET':
                rows = db.execute('SELECT * FROM alert_webhooks WHERE tenant_id=? ORDER BY created_at DESC', (tenant,)).fetchall()
                logs = db.execute('SELECT id,webhook_id,category,title,message,status,created_at FROM alert_deliveries WHERE tenant_id=? ORDER BY id DESC LIMIT 30', (tenant,)).fetchall()
                return handler.response(200, {
                    'webhooks': [
                        {
                            'id': r['id'],
                            'name': r['name'],
                            'channel': r['channel'],
                            'urlMasked': mask_webhook_url(r['url_encrypted']),
                            'events': json.loads(r['events_json'] or '[]'),
                            'enabled': bool(r['enabled']),
                            'createdAt': r['created_at'],
                        }
                        for r in rows
                    ],
                    'deliveries': [dict(l) for l in logs],
                })
            if method == 'POST':
                name = str(body.get('name') or '手机战情群机器人').strip()
                channel = str(body.get('channel') or 'feishu').strip().lower()
                raw_url = str(body.get('url') or '').strip()
                events = body.get('events') if isinstance(body.get('events'), list) else ['fill', 'risk', 'squeeze', 'reconcile']
                if not 1 <= len(name) <= 60 or channel not in ALERT_CHANNELS:
                    raise self.error(400, '告警渠道必须为 feishu、dingtalk、wecom、telegram 或 webhook')
                try:
                    clean_url = validate_webhook_url(raw_url)
                except ValueError as exc:
                    raise self.error(400, str(exc))
                clean_events = [str(e) for e in events if str(e) in ALERT_CATEGORIES or str(e) == 'all'] or ['fill', 'risk', 'squeeze']
                wid = 'whk_' + uuid.uuid4().hex
                stamp = iso_now()
                db.execute(
                    'INSERT INTO alert_webhooks VALUES(?,?,?,?,?,?,?,?,?)',
                    (wid, tenant, name, channel, clean_url, json.dumps(clean_events), 1, stamp, stamp),
                )
                return handler.response(201, {
                    'id': wid,
                    'name': name,
                    'channel': channel,
                    'urlMasked': mask_webhook_url(clean_url),
                    'events': clean_events,
                    'enabled': True,
                })

        m_wh_del = re.fullmatch(r'/api/alerts/webhooks/([^/]+)/delete', path)
        if m_wh_del and method == 'POST':
            db.execute('DELETE FROM alert_webhooks WHERE id=? AND tenant_id=?', (m_wh_del[1], tenant))
            return handler.response(200, {'ok': True})

        if path == '/api/alerts/test' and method == 'POST':
            wid = body.get('webhookId')
            res = self.dispatch_alert(
                tenant, 'system', '7×24h 战情哨兵连通性验证',
                'QuantLab 全攻全守实盘/合约监控已就绪：重仓点火、逼空狙击、半仓止盈与回撤熔断将实时推送至此终端。',
                webhook_id=wid, force=True,
            )
            return handler.response(200, {'results': res})

        if path == '/api/risk/stress-test':
            if method == 'GET':
                return handler.response(200, self.run_stress_test(db, tenant, 'flash_crash_10'))
            if method == 'POST':
                scen = str(body.get('scenario') or 'flash_crash_10')
                shock = body.get('customShockPct')
                return handler.response(200, self.run_stress_test(db, tenant, scen, custom_shock_pct=shock))

        if path == '/api/execution/twap':
            if method == 'GET':
                rows = [dict(r) for r in db.execute('SELECT * FROM twap_plans WHERE tenant_id=? ORDER BY created_at DESC LIMIT 40', (tenant,)).fetchall()]
                for r in rows:
                    r.pop('tenant_id', None)
                return handler.response(200, {'plans': rows})
            if method == 'POST':
                venue = str(body.get('venue') or 'futures').strip().lower()
                if venue not in ('paper', 'futures', 'qmt'):
                    raise self.error(400, 'TWAP 交易通道必须为 paper、futures 或 qmt')
                acc_id = str(body.get('accountId') or '').strip()
                symbol = str(body.get('symbol') or '').strip()
                action = str(body.get('action') or '').strip()
                slices = max(2, min(20, int(body.get('slices') or 4)))
                interval_s = max(1, min(300, int(body.get('intervalSeconds') or 10)))
                max_slip = max(5.0, min(500.0, float(body.get('maxSlippageBps') or 25.0)))
                tot_qty = float(body.get('totalQuantity') or 0.0)
                if tot_qty <= 0 or not symbol:
                    raise self.error(400, '请提供有效的标的与总拆单数量/总保证金')

                lev = None
                if venue == 'futures':
                    symbol = symbol.upper()
                    if symbol not in FUTURES_UNIVERSE:
                        raise self.error(400, f'不支持的合约标的：{symbol}')
                    action = action.upper()
                    if action not in ('OPEN_LONG', 'OPEN_SHORT', 'CLOSE'):
                        raise self.error(400, '合约 TWAP 动作需为 OPEN_LONG、OPEN_SHORT 或 CLOSE')
                    f_row = db.execute('SELECT * FROM futures_accounts WHERE id=? AND tenant_id=?', (acc_id, tenant)).fetchone()
                    if not f_row:
                        raise self.error(404, '合约账户不存在')
                    if f_row['mode'] == 'mainnet' and body.get('confirm') != 'CONFIRM':
                        raise self.error(409, '实盘主网启动 TWAP 算法拆单需输入 CONFIRM 确认')
                    lev = int(body.get('leverage') or f_row['leverage'] or 5)
                    if action != 'CLOSE' and tot_qty / slices < 5.0:
                        raise self.error(400, '合约每笔 TWAP 子单保证金不得低于 5 USDT')
                elif venue == 'paper':
                    acc = db.execute('SELECT * FROM paper_accounts WHERE id=? AND tenant_id=?', (acc_id, tenant)).fetchone()
                    if not acc:
                        raise self.error(404, '股票模拟账户不存在')
                    action = action.lower()
                    if action not in ('buy', 'sell'):
                        raise self.error(400, '股票 TWAP 动作需为 buy 或 sell')
                    mkt = {'CNY': 'CN', 'HKD': 'HK', 'USD': 'US'}[acc['currency']]
                    code = symbol.split(':', 1)[-1]
                    st = db.execute('SELECT * FROM market_stocks WHERE market=? AND symbol=?', (mkt, code)).fetchone()
                    if not st:
                        raise self.error(404, f'{code} 不在 {mkt} 市场目录中')
                    full_sym = f'{mkt}:{code}'
                    if not db.execute('SELECT 1 FROM datasets WHERE tenant_id=? AND symbol=?', (tenant, full_sym)).fetchone() and getattr(self.server, 'live', None):
                        try:
                            hist = self.server.live.trading_history(dict(st))
                            self.server.live.save_dataset(db, tenant, dict(st), hist)
                        except Exception:
                            pass
                elif venue == 'qmt':
                    cred_row, _ = self.server.qmt._credential(db, tenant, acc_id)
                    if cred_row['mode'] == 'live' and body.get('confirm') != 'CONFIRM':
                        raise self.error(409, 'A 股实盘启动 TWAP 拆单前必须输入 CONFIRM')
                    action = action.upper()
                    if action not in ('BUY', 'SELL'):
                        raise self.error(400, 'QMT TWAP 动作需为 BUY 或 SELL')
                    validate_cn_lot(symbol, action, int(tot_qty))

                ref_px = self._reference_price(db, venue, acc_id, symbol)
                tid = 'twap_' + uuid.uuid4().hex
                stamp = iso_now()
                db.execute(
                    'INSERT INTO twap_plans VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (tid, tenant, venue, acc_id, symbol, action, tot_qty, 0.0, slices, 0, interval_s, max_slip, ref_px, lev, 'active', 0.0, 'TWAP 计划已创建，准备执行首笔子单', stamp, stamp),
                )
                self.twap_wakeup.set()
                row = dict(db.execute('SELECT * FROM twap_plans WHERE id=?', (tid,)).fetchone())
                row.pop('tenant_id', None)
                return handler.response(201, row)

        m_tw_cancel = re.fullmatch(r'/api/execution/twap/([^/]+)/cancel', path)
        if m_tw_cancel and method == 'POST':
            db.execute("UPDATE twap_plans SET status='cancelled',last_note='用户手动终止剩余拆单',updated_at=? WHERE id=? AND tenant_id=? AND status IN ('active','paused_slippage')", (iso_now(), m_tw_cancel[1], tenant))
            return handler.response(200, {'ok': True})

        if path == '/api/risk/macro-shield':
            now_iso = iso_now()
            if method == 'GET':
                rows = [dict(r) for r in db.execute('SELECT * FROM macro_blackout_windows WHERE tenant_id=? ORDER BY ends_at DESC LIMIT 30', (tenant,)).fetchall()]
                for r in rows:
                    r.pop('tenant_id', None)
                    r['active'] = bool(r['starts_at'] <= now_iso <= r['ends_at'])
                return handler.response(200, {'windows': rows})
            if method == 'POST':
                title = str(body.get('title') or '美联储议息 / CPI 防插针窗口').strip()[:80]
                scope = str(body.get('marketScope') or 'ALL').upper()
                if scope not in ('ALL', 'CRYPTO', 'STOCK', 'CN', 'HK', 'US'):
                    raise self.error(400, '作用域必须为 ALL、CRYPTO、STOCK、CN、HK 或 US')
                dur_mins = max(5, min(4320, int(body.get('durationMinutes') or 120)))
                from datetime import timedelta
                start_dt = datetime.fromisoformat(body['startsAt']) if body.get('startsAt') else datetime.now(timezone.utc)
                end_dt = datetime.fromisoformat(body['endsAt']) if body.get('endsAt') else (start_dt + timedelta(minutes=dur_mins))
                if end_dt <= start_dt:
                    raise self.error(400, '护盾结束时间必须晚于开始时间')
                auto_be = 1 if bool(body.get('autoBreakeven', True)) else 0
                lev_cap = max(1, min(20, int(body.get('maxLeverageCap') or 3)))
                mid = 'mblk_' + uuid.uuid4().hex
                db.execute(
                    'INSERT INTO macro_blackout_windows VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (mid, tenant, title, scope, str(body.get('severity') or 'high'), start_dt.isoformat(), end_dt.isoformat(), auto_be, lev_cap, str(body.get('note') or '')[:160], now_iso),
                )
                return handler.response(201, {
                    'id': mid,
                    'title': title,
                    'marketScope': scope,
                    'startsAt': start_dt.isoformat(),
                    'endsAt': end_dt.isoformat(),
                    'maxLeverageCap': lev_cap,
                    'autoBreakeven': bool(auto_be),
                    'active': True,
                })

        m_blk_del = re.fullmatch(r'/api/risk/macro-shield/([^/]+)/delete', path)
        if m_blk_del and method == 'POST':
            db.execute('DELETE FROM macro_blackout_windows WHERE id=? AND tenant_id=?', (m_blk_del[1], tenant))
            return handler.response(200, {'ok': True})

        if path == '/api/risk/capital-compass' and method == 'GET':
            return handler.response(200, self.compute_capital_compass(db, tenant))

        if path == '/api/optimize/walk-forward' and method == 'POST':
            return handler.response(200, self.run_walk_forward_optimizer(db, tenant, body))

        if path == '/api/optimize/apply' and method == 'POST':
            venue = str(body.get('venue') or 'futures').lower()
            acc_id = str(body.get('accountId') or '').strip()
            params = body.get('params') if isinstance(body.get('params'), dict) else {}
            if venue == 'futures':
                row = db.execute('SELECT * FROM futures_accounts WHERE id=? AND tenant_id=?', (acc_id, tenant)).fetchone()
                if not row:
                    raise self.error(404, '合约账户不存在')
                from futures_engine import FUTURES_DEFAULTS, FUTURES_LIMITS
                merged = {**FUTURES_DEFAULTS, **json.loads(row['config_json'] or '{}')}
                for k in ('entryScore', 'stopLossRoePct', 'atrStopMult', 'trailingMult'):
                    if k in params and k in FUTURES_LIMITS:
                        lo, hi = FUTURES_LIMITS[k]
                        merged[k] = max(lo, min(hi, float(params[k])))
                db.execute('UPDATE futures_accounts SET config_json=?,updated_at=? WHERE id=?', (json.dumps(merged), iso_now(), acc_id))
                return handler.response(200, {'applied': True, 'venue': 'futures', 'accountId': acc_id, 'config': merged})
            if venue == 'stock':
                acc = db.execute('SELECT * FROM paper_accounts WHERE id=? AND tenant_id=?', (acc_id, tenant)).fetchone()
                if not acc:
                    raise self.error(404, '股票模拟账户不存在')
                from auto_trader import DEFAULTS as AUTO_DEFAULTS
                old = db.execute('SELECT * FROM paper_autopilot WHERE account_id=?', (acc_id,)).fetchone()
                merged = {**AUTO_DEFAULTS, **(json.loads(old['config']) if old else {})}
                for k in ('stopLossPct', 'trailingPct', 'maxPositionPct', 'buyScore', 'aiBuyScore'):
                    if k in params:
                        merged[k] = float(params[k])
                db.execute(
                    'INSERT INTO paper_autopilot(account_id,tenant_id,enabled,config,status,updated_at) VALUES(?,?,0,?,?,?) ON CONFLICT(account_id) DO UPDATE SET config=excluded.config,updated_at=excluded.updated_at',
                    (acc_id, tenant, json.dumps(merged), 'stopped', iso_now()),
                )
                return handler.response(200, {'applied': True, 'venue': 'stock', 'accountId': acc_id, 'config': merged})
            raise self.error(400, '不支持的目标通道')

        if path == '/api/arena/leaderboard' and method == 'GET':
            return handler.response(200, self.arena_leaderboard(db, tenant))

        if path == '/api/arena/spawn-pods' and method == 'POST':
            db.execute('BEGIN IMMEDIATE')
            return handler.response(201, self.spawn_arena_pods(db, tenant, body))

        if path == '/api/arena/rebalance' and method == 'POST':
            db.execute('BEGIN IMMEDIATE')
            return handler.response(200, self.rebalance_arena_bandit(db, tenant))

        if path == '/api/security/backups':
            if method == 'GET':
                return handler.response(200, self.list_encrypted_backups())
            if method == 'POST':
                self.store.throttle('encrypted-backup:' + user['id'], 10)
                return handler.response(201, self.create_encrypted_backup(db))

        raise self.error(404, '风控与智能执行接口不存在')

    # -------------------- 4. Walk-Forward Anti-Overfitting Optimizer --------------------
    def run_walk_forward_optimizer(self, db, tenant, body):
        venue = str(body.get('venue') or 'futures').lower()
        if venue == 'futures':
            from futures_engine import FUTURES_UNIVERSE, simulate_futures_backtest
            symbol = str(body.get('symbol') or 'BTCUSDT').upper()
            if symbol not in FUTURES_UNIVERSE:
                raise self.error(400, f'不支持的合约标的：{symbol}')
            interval = str(body.get('interval') or '1h')
            if interval not in ('5m', '15m', '1h', '4h', '1d'):
                interval = '1h'
            lev = max(1, min(30, int(body.get('leverage') or 5)))
            bars = body.get('bars') if isinstance(body.get('bars'), list) else self.server.futures.client.klines(symbol, interval=interval, limit=360, cache_ttl=30.0)
            if len(bars) < 120:
                raise self.error(409, '历史 K 线不足 120 根，无法执行 70/30 Walk-Forward 样本外防过拟合寻优')
            split = max(65, int(len(bars) * 0.70))
            is_bars = bars[:split]
            # Pad 35 warmup bars before OOS window so causal indicators have history without leaking future labels
            oos_bars = bars[max(0, split - 35):]

            grid = [
                {'entryScore': sc, 'stopLossRoePct': sl, 'atrStopMult': am, 'trailingMult': round(am + 0.3, 1)}
                for sc in (60.0, 65.0, 70.0)
                for sl in (4.5, 6.5, 9.0)
                for am in (1.3, 1.7, 2.2)
            ]
            scored = []
            for cand in grid:
                is_res = simulate_futures_backtest(symbol, is_bars, leverage=lev, initial_balance=10000.0, config=cand)
                if is_res['liquidations'] > 0:
                    continue
                calmar = is_res['totalReturnPct'] / max(3.0, is_res['maxDrawdownPct'])
                scored.append((calmar, is_res['totalReturnPct'], cand, is_res))
            if not scored:
                raise self.error(409, '当前杠杆在训练期内均触发强平，请调低杠杆后再寻优')
            scored.sort(key=lambda x: (x[0], x[1]), reverse=True)

            leaderboard = []
            for calmar_is, _, cand, is_res in scored[:5]:
                oos_res = simulate_futures_backtest(symbol, oos_bars, leverage=lev, initial_balance=10000.0, config=cand)
                leaderboard.append({
                    'params': cand,
                    'inSampleReturnPct': is_res['totalReturnPct'],
                    'inSampleDrawdownPct': is_res['maxDrawdownPct'],
                    'inSampleCalmar': round(calmar_is, 2),
                    'outOfSampleReturnPct': oos_res['totalReturnPct'],
                    'outOfSampleDrawdownPct': oos_res['maxDrawdownPct'],
                    'outOfSampleLiquidations': oos_res['liquidations'],
                })
            # Pick candidate among top-3 IS winners with strongest risk-adjusted OOS survival
            best = max(leaderboard[:3], key=lambda item: item['outOfSampleReturnPct'] - item['outOfSampleDrawdownPct'] * 0.6 - item['outOfSampleLiquidations'] * 50.0)
            overfit_status = 'HEALTHY' if best['outOfSampleReturnPct'] >= 0 and best['outOfSampleLiquidations'] == 0 else ('CAUTION' if best['outOfSampleReturnPct'] > -5.0 else 'OVERFIT_WARNING')
            return {
                'venue': 'futures',
                'symbol': symbol,
                'interval': interval,
                'leverage': lev,
                'inSampleBars': len(is_bars),
                'outOfSampleBars': len(bars) - split,
                'overfitStatus': overfit_status,
                'recommended': best,
                'leaderboard': leaderboard,
            }

        if venue == 'stock':
            from quant import backtest
            ds_id = str(body.get('datasetId') or '').strip()
            row = db.execute('SELECT * FROM datasets WHERE id=? AND tenant_id=?', (ds_id, tenant)).fetchone()
            if not row:
                raise self.error(404, '请先选择一个有效股票日线数据集')
            bars = json.loads(row['bars'])
            if len(bars) < 90:
                raise self.error(409, '股票日线不足 90 根，无法执行 70/30 样本外寻优')
            split = int(len(bars) * 0.70)
            is_bars = bars[:split]
            oos_bars = bars[max(0, split - 35):]
            grid = [
                {'strategy': 'sma', 'fast': f, 'slow': s, 'stopLossPct': sl, 'maxPositionPct': 85}
                for f in (5, 8, 12)
                for s in (20, 30, 45)
                if f < s
                for sl in (6, 8, 11)
            ]
            scored = []
            for cand in grid:
                try:
                    rep = backtest(is_bars, cand)
                    m = rep['metrics']
                    calmar = (m['totalReturn'] * 100.0) / max(2.5, m['maxDrawdown'] * 100.0)
                    scored.append((calmar, m['totalReturn'], cand, m))
                except Exception:
                    continue
            scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
            leaderboard = []
            for cal_is, _, cand, m_is in scored[:5]:
                rep_oos = backtest(oos_bars, cand)
                m_oos = rep_oos['metrics']
                leaderboard.append({
                    'params': cand,
                    'inSampleReturnPct': round(m_is['totalReturn'] * 100.0, 2),
                    'inSampleDrawdownPct': round(m_is['maxDrawdown'] * 100.0, 2),
                    'inSampleCalmar': round(cal_is, 2),
                    'outOfSampleReturnPct': round(m_oos['totalReturn'] * 100.0, 2),
                    'outOfSampleDrawdownPct': round(m_oos['maxDrawdown'] * 100.0, 2),
                })
            best = max(leaderboard[:3], key=lambda item: item['outOfSampleReturnPct'] - item['outOfSampleDrawdownPct'] * 0.5)
            overfit_status = 'HEALTHY' if best['outOfSampleReturnPct'] >= 0 else 'CAUTION'
            return {
                'venue': 'stock',
                'datasetId': ds_id,
                'symbol': row['symbol'],
                'inSampleBars': len(is_bars),
                'outOfSampleBars': len(bars) - split,
                'overfitStatus': overfit_status,
                'recommended': best,
                'leaderboard': leaderboard,
            }
        raise self.error(400, '寻优目标通道必须为 futures 或 stock')

    # -------------------- 5. Cross-Asset Capital Compass & Holding Correlation Matrix --------------------
    def compute_capital_compass(self, db, tenant):
        from auto_trader import _pearson_dict, _return_map_from_bars, rank_sector_leaders
        regime_scores = {'super_bull': 92.0, 'bull': 72.0, 'caution': 42.0, 'defensive': 18.0}
        battlefields = []
        for m, label in (('CN', 'A 股（沪深京）'), ('HK', '港股（HKEX）'), ('US', '美股（NYSE/NASDAQ）')):
            reg = self.server.autopilot.market_regime(m, db=db, force_eval=True) if getattr(self.server, 'autopilot', None) else {'regime': 'bull'}
            secs = rank_sector_leaders(db, m, top_n=1)
            top_heat = secs[0]['heatScore'] if secs else 55.0
            sc = round(0.68 * regime_scores.get(reg.get('regime', 'bull'), 65.0) + 0.32 * top_heat, 1)
            battlefields.append({
                'market': m,
                'name': label,
                'regime': reg.get('regime', 'bull'),
                'topSector': secs[0]['sector'] if secs else None,
                'attractivenessScore': sc,
            })

        # Crypto battlefield score (Directional + Delta-Neutral Carry)
        crypto_score = 70.0
        crypto_mode = '多空双向滚仓 + 费率收租'
        if getattr(self.server, 'futures', None):
            try:
                f_map = self.server.futures.client.public_market_map(cache_ttl=10.0)
                from futures_engine import scan_funding_carry
                carries = scan_funding_carry(f_map)
                best_apr = carries[0]['annualizedYieldPct'] if carries else 10.0
                btc_chg = abs(float((f_map.get('BTCUSDT') or {}).get('changePct') or 1.5))
                crypto_score = min(96.0, round(62.0 + min(20.0, best_apr * 0.45) + min(14.0, btc_chg * 2.5), 1))
                if best_apr >= 22.0 and btc_chg < 1.5:
                    crypto_mode = f'⚖️ 横盘高息收租期（最优年化 +{best_apr:.1f}%）'
                elif btc_chg >= 2.5:
                    crypto_mode = f'🔥 高波动趋势爆发期（BTC 24h {btc_chg:.1f}%）'
            except Exception:
                pass
        battlefields.append({
            'market': 'CRYPTO',
            'name': '币安 U 本位永续（多空 + 套利）',
            'regime': crypto_mode,
            'topSector': 'USDⓈ-M 衍生品',
            'attractivenessScore': crypto_score,
        })

        tot_pow = sum(max(10.0, b['attractivenessScore']) ** 1.6 for b in battlefields)
        for b in battlefields:
            b['recommendedWeightPct'] = round(((max(10.0, b['attractivenessScore']) ** 1.6) / max(1e-9, tot_pow)) * 100.0, 1)
        battlefields.sort(key=lambda x: x['recommendedWeightPct'], reverse=True)

        # Cross-Portfolio Holding Correlation Matrix (across Spot & Futures open positions)
        ret_series = {}  # label -> {date: return}
        for p in db.execute(
            'SELECT p.symbol FROM paper_positions p JOIN paper_accounts a ON a.id=p.account_id WHERE a.tenant_id=? AND p.quantity>0 LIMIT 8',
            (tenant,),
        ).fetchall():
            sym = p['symbol']
            ds = db.execute('SELECT bars FROM datasets WHERE tenant_id=? AND symbol=? ORDER BY imported_at DESC LIMIT 1', (tenant, sym)).fetchone()
            if ds:
                rmap = _return_map_from_bars(ds['bars'], window=40)
                if len(rmap) >= 12:
                    ret_series[sym] = rmap

        if getattr(self.server, 'futures', None) and len(ret_series) < 10:
            for fp in db.execute(
                'SELECT DISTINCT p.symbol, p.side FROM futures_positions p JOIN futures_accounts a ON a.id=p.account_id WHERE a.tenant_id=? AND p.quantity>0 LIMIT 5',
                (tenant,),
            ).fetchall():
                fsym = fp['symbol']
                sign = 1.0 if fp['side'] == 'LONG' else -1.0
                try:
                    fbars = self.server.futures.client.klines(fsym, interval='1d', limit=42, cache_ttl=120.0)
                    fmap = _return_map_from_bars(fbars, window=40)
                    if len(fmap) >= 12:
                        ret_series[f'PERP:{fsym}({fp["side"][0]})'] = {d: v * sign for d, v in fmap.items()}
                except Exception:
                    pass

        labels = list(ret_series.keys())[:8]
        matrix = []
        high_corr_pairs = []
        off_diag = []
        for i, la in enumerate(labels):
            row_vals = []
            for j, lb in enumerate(labels):
                if i == j:
                    row_vals.append(1.0)
                else:
                    c = _pearson_dict(ret_series[la], ret_series[lb], min_overlap=10)
                    c_val = round(float(c), 2) if c is not None else 0.0
                    row_vals.append(c_val)
                    if i < j:
                        off_diag.append(abs(c_val))
                        if c_val >= 0.72:
                            high_corr_pairs.append({'pair': f'{la} ↔ {lb}', 'correlation': c_val})
            matrix.append({'symbol': la, 'correlations': row_vals})

        avg_corr = (sum(off_diag) / len(off_diag)) if off_diag else 0.0
        div_score = round(max(10.0, min(99.0, (1.0 - avg_corr) * 100.0)), 1)
        top_bf = battlefields[0]
        weak_bf = battlefields[-1]
        advice = f'🧭 肥田重耕建议：当前资金性价比最高战场为「{top_bf["name"]}」（推荐配比 {top_bf["recommendedWeightPct"]}%）；「{weak_bf["name"]}」处于相对弱势（建议压缩至 {weak_bf["recommendedWeightPct"]}% 以内或切入市场中性收租）。'
        if high_corr_pairs:
            advice += f' ⚠️ 检测到 {len(high_corr_pairs)} 组高相关同涨同跌持仓（如 {high_corr_pairs[0]["pair"]} r={high_corr_pairs[0]["correlation"]}），注意分散单一因子暴露。'

        return {
            'battlefields': battlefields,
            'correlationMatrix': {
                'labels': labels,
                'rows': matrix,
                'diversificationScore': div_score,
                'highCorrelationAlerts': high_corr_pairs,
            },
            'compassAdvice': advice,
            'evaluatedAt': iso_now(),
        }

    # -------------------- 6. Multi-Strategy Bandit Arena & Auto-Allocator --------------------
    def arena_leaderboard(self, db, tenant):
        from trade_analytics import analyze_paper_orders
        pods = []
        for acc in db.execute('SELECT * FROM paper_accounts WHERE tenant_id=? ORDER BY created_at ASC', (tenant,)).fetchall():
            pos_rows = db.execute('SELECT symbol,quantity,cost FROM paper_positions WHERE account_id=? AND quantity>0', (acc['id'],)).fetchall()
            mkt_val = 0.0
            for pr in pos_rows:
                parts = pr['symbol'].split(':', 1)
                q = self.server.live.fresh_quote(db, *parts) if (len(parts) == 2 and getattr(self.server, 'live', None)) else None
                px = float(q['price']) if (q and q.get('price')) else (float(pr['cost']) / max(1, int(pr['quantity'])))
                mkt_val += px * int(pr['quantity'])
            eq = float(acc['cash']) + mkt_val
            init_c = max(1.0, float(acc['initial_cash']))
            ret_pct = (eq / init_c - 1.0) * 100.0
            dd_row = db.execute('SELECT max(drawdown) FROM paper_equity_snapshots WHERE account_id=?', (acc['id'],)).fetchone()
            snap_dd = float(dd_row[0] or 0.0) * 100.0 if dd_row and dd_row[0] is not None else 0.0
            max_dd_pct = max(snap_dd, max(0.0, -ret_pct))
            ords = [dict(r) for r in db.execute('SELECT symbol,side,quantity,price,fee,filled_at FROM paper_orders WHERE account_id=? ORDER BY rowid ASC', (acc['id'],)).fetchall()]
            ana = analyze_paper_orders(ords, init_c)
            win_rate = ana.get('winRate')
            ctrl = db.execute('SELECT enabled,status,config FROM paper_autopilot WHERE account_id=?', (acc['id'],)).fetchone()
            cfg = json.loads(ctrl['config']) if ctrl and ctrl['config'] else {}
            ai_mode = cfg.get('aiMode', 'potential')
            calmar = (ret_pct / max(2.5, max_dd_pct)) + ((float(win_rate) - 0.5) * 6.0 if win_rate is not None else 0.0)
            pods.append({
                'accountId': acc['id'],
                'venue': 'paper',
                'name': acc['name'],
                'currency': acc['currency'],
                'strategyLabel': ai_mode,
                'autopilotEnabled': bool(ctrl and ctrl['enabled']),
                'equity': round(eq, 2),
                'returnPct': round(ret_pct, 2),
                'maxDrawdownPct': round(max_dd_pct, 2),
                'winRate': round(float(win_rate), 4) if win_rate is not None else None,
                'profitFactor': ana.get('profitFactor'),
                'currentMaxPosPct': float(cfg.get('maxPositionPct', 20.0)),
                'banditScale': float(cfg.get('banditScale', 1.0)),
                'calmarScore': round(calmar, 3),
            })

        if getattr(self.server, 'futures', None):
            try:
                live_map = self.server.futures.client.public_market_map(cache_ttl=10.0)
            except Exception:
                live_map = {}
            for fr in db.execute('SELECT * FROM futures_accounts WHERE tenant_id=? ORDER BY created_at ASC', (tenant,)).fetchall():
                sn = self.server.futures._account_snapshot(db, fr, live_map=live_map)
                ret_pct = float(sn['totalReturnPct'])
                dd_row = db.execute('SELECT max(drawdown) FROM futures_equity_snapshots WHERE account_id=?', (fr['id'],)).fetchone()
                snap_dd = float(dd_row[0] or 0.0) * 100.0 if dd_row and dd_row[0] is not None else 0.0
                max_dd_pct = max(snap_dd, max(0.0, -ret_pct))
                win_rate = sn['analytics'].get('winRate')
                calmar = (ret_pct / max(3.0, max_dd_pct)) + ((float(win_rate) - 0.5) * 6.0 if win_rate is not None else 0.0)
                fcfg = sn.get('config') or {}
                pods.append({
                    'accountId': sn['id'],
                    'venue': 'futures',
                    'name': sn['name'],
                    'currency': 'USDT',
                    'strategyLabel': f'perp_{sn["leverage"]}x',
                    'autopilotEnabled': bool(sn['autopilotEnabled']),
                    'equity': sn['equity'],
                    'returnPct': round(ret_pct, 2),
                    'maxDrawdownPct': round(max_dd_pct, 2),
                    'winRate': round(float(win_rate), 4) if win_rate is not None else None,
                    'profitFactor': sn['analytics'].get('profitFactor'),
                    'currentMaxPosPct': float(fcfg.get('marginPct', 35.0)),
                    'banditScale': float(fcfg.get('banditScale', 1.0)),
                    'calmarScore': round(calmar, 3),
                })

        if pods:
            exps = [math.exp(max(-3.5, min(3.5, p['calmarScore'] / 2.0))) for p in pods]
            tot_e = sum(exps) or 1.0
            eq_w = 100.0 / len(pods)
            for p, ex in zip(pods, exps):
                bw = (ex / tot_e) * 100.0
                p['banditWeightPct'] = round(bw, 1)
                ratio = bw / max(1e-6, eq_w)
                rec_scale = round(max(0.65, min(1.35, ratio ** 0.55)), 2)
                p['recommendedScale'] = rec_scale
                p['tier'] = 'CHAMPION' if rec_scale >= 1.12 else ('THROTTLED' if rec_scale <= 0.88 else 'CORE')
            pods.sort(key=lambda x: (x['calmarScore'], x['returnPct']), reverse=True)
            for idx, p in enumerate(pods, 1):
                p['rank'] = idx

        summary = (
            f'当前共 {len(pods)} 支策略战队同台竞技；头名「{pods[0]["name"]}」夏普/卡玛分 {pods[0]["calmarScore"]:+.2f}，Bandit 推荐火力系数 {pods[0]["recommendedScale"]}x。'
            if pods else '尚未创建赛马战队；可点击一键组建 3 支差异化 AI 战队同场竞技。'
        )
        return {
            'podCount': len(pods),
            'pods': pods,
            'summary': summary,
            'evaluatedAt': iso_now(),
        }

    def spawn_arena_pods(self, db, tenant, body):
        from auto_trader import DEFAULTS as AUTO_DEFAULTS
        currency = str(body.get('currency') or 'CNY').upper()
        if currency not in ('CNY', 'HKD', 'USD'):
            raise self.error(400, '赛马场账户币种需为 CNY、HKD 或 USD')
        init_cash = max(1000.0, min(1e9, float(body.get('initialCash') or 100000.0)))
        auto_start = bool(body.get('autoStart', False))
        presets = [
            ('⚡ 赛马战队A · 全攻全守龙头', {**AUTO_DEFAULTS, 'aiMode': 'turbo_offense', 'maxPositionPct': 35, 'baseMaxPositionPct': 35, 'maxPositions': 3, 'stopLossPct': 7, 'trailingPct': 8, 'takeProfitPct': 120, 'reservePct': 10}),
            ('🧠 赛马战队B · 三模共振波段', {**AUTO_DEFAULTS, 'aiMode': 'ai_fusion', 'maxPositionPct': 25, 'baseMaxPositionPct': 25, 'maxPositions': 4, 'stopLossPct': 7.5, 'trailingPct': 9, 'takeProfitPct': 35, 'reservePct': 15}),
            ('🏛️ 赛马战队C · 迷你幻方轮动', {**AUTO_DEFAULTS, 'aiMode': 'topk_rotation', 'maxPositionPct': 20, 'baseMaxPositionPct': 20, 'maxPositions': 6, 'stopLossPct': 8, 'trailingPct': 10, 'takeProfitPct': 30, 'reservePct': 18}),
        ]
        existing_names = {r['name'] for r in db.execute('SELECT name FROM paper_accounts WHERE tenant_id=? AND currency=?', (tenant, currency)).fetchall()}
        created = []
        stamp = iso_now()
        for base_name, cfg in presets:
            name = base_name if base_name not in existing_names else f'{base_name} #{uuid.uuid4().hex[:4]}'
            aid = 'paper_' + uuid.uuid4().hex[:12]
            db.execute('INSERT INTO paper_accounts VALUES (?,?,?,?,?,?,?)', (aid, tenant, name, currency, init_cash, init_cash, stamp))
            db.execute('INSERT INTO paper_equity_snapshots VALUES (?,?,?,?,?,?,?)', (aid, stamp, init_cash, init_cash, 0.0, init_cash, 0.0))
            db.execute(
                'INSERT INTO paper_autopilot(account_id,tenant_id,enabled,config,status,updated_at) VALUES (?,?,?,?,?,?)',
                (aid, tenant, 1 if auto_start else 0, json.dumps(cfg), 'running' if auto_start else 'stopped', stamp),
            )
            created.append({'accountId': aid, 'name': name, 'currency': currency, 'aiMode': cfg['aiMode'], 'initialCash': init_cash})
        if auto_start and getattr(self.server, 'autopilot', None):
            self.server.autopilot.wakeup.set()
        return {'created': created, 'leaderboard': self.arena_leaderboard(db, tenant)}

    def rebalance_arena_bandit(self, db, tenant):
        from auto_trader import DEFAULTS as AUTO_DEFAULTS
        from futures_engine import FUTURES_DEFAULTS
        board = self.arena_leaderboard(db, tenant)
        adjustments = []
        stamp = iso_now()
        for pod in board['pods']:
            scale = float(pod['recommendedScale'])
            aid = pod['accountId']
            if pod['venue'] == 'paper':
                ctrl = db.execute('SELECT * FROM paper_autopilot WHERE account_id=?', (aid,)).fetchone()
                cfg = {**AUTO_DEFAULTS, **(json.loads(ctrl['config']) if ctrl and ctrl['config'] else {})}
                base_p = float(cfg.get('baseMaxPositionPct') or cfg.get('maxPositionPct', 20.0))
                new_p = round(max(6.0, min(55.0, base_p * scale)), 1)
                cfg['baseMaxPositionPct'] = base_p
                cfg['maxPositionPct'] = new_p
                cfg['banditScale'] = scale
                en = int(ctrl['enabled']) if ctrl else 0
                st = ctrl['status'] if ctrl else 'stopped'
                db.execute(
                    'INSERT INTO paper_autopilot(account_id,tenant_id,enabled,config,status,updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(account_id) DO UPDATE SET config=excluded.config,updated_at=excluded.updated_at',
                    (aid, tenant, en, json.dumps(cfg), st, stamp),
                )
                adjustments.append({'accountId': aid, 'name': pod['name'], 'venue': 'paper', 'tier': pod['tier'], 'scale': scale, 'newMaxPositionPct': new_p})
            elif pod['venue'] == 'futures':
                frow = db.execute('SELECT * FROM futures_accounts WHERE id=? AND tenant_id=?', (aid, tenant)).fetchone()
                if not frow:
                    continue
                fcfg = {**FUTURES_DEFAULTS, **json.loads(frow['config_json'] or '{}')}
                base_m = float(fcfg.get('baseMarginPct') or fcfg.get('marginPct', 35.0))
                new_m = round(max(8.0, min(55.0, base_m * scale)), 1)
                fcfg['baseMarginPct'] = base_m
                fcfg['marginPct'] = new_m
                fcfg['banditScale'] = scale
                db.execute('UPDATE futures_accounts SET config_json=?,updated_at=? WHERE id=?', (json.dumps(fcfg), stamp, aid))
                adjustments.append({'accountId': aid, 'name': pod['name'], 'venue': 'futures', 'tier': pod['tier'], 'scale': scale, 'newMarginPct': new_m})
        return {
            'rebalancedCount': len(adjustments),
            'adjustments': adjustments,
            'leaderboard': self.arena_leaderboard(db, tenant),
        }

    # -------------------- 7. SQLCipher Encrypted Ledger Hot-Backup --------------------
    def _backup_dir(self):
        import os
        bdir = self.store.security.path.parent / 'backups'
        bdir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(bdir, 0o700)
        except Exception:
            pass
        return bdir

    def list_encrypted_backups(self):
        bdir = self._backup_dir()
        files = sorted(bdir.glob('quant_backup_*.db'), key=lambda p: p.stat().st_mtime, reverse=True)
        items = []
        for f in files[:15]:
            st = f.stat()
            items.append({
                'filename': f.name,
                'sizeBytes': st.st_size,
                'createdAt': datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                'algorithm': 'AES-256-CBC',
                'integrity': 'HMAC-SHA512 per page',
            })
        return {'backups': items, 'retentionLimit': 10}

    def create_encrypted_backup(self, db=None):
        import os
        if db is not None:
            try:
                db.commit()
            except Exception:
                pass
        bdir = self._backup_dir()
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '_' + uuid.uuid4().hex[:6]
        fname = f'quant_backup_{stamp}.db'
        target = bdir / fname
        src_conn = self.store.security.connect()
        try:
            src_conn.isolation_level = None
            quoted_target = str(target).replace("'", "''")
            try:
                src_conn.execute(f"VACUUM INTO '{quoted_target}'")
            except Exception:
                key_hex = self.store.security._key.hex()
                src_conn.execute(f"ATTACH DATABASE '{quoted_target}' AS backup_db KEY \"x'{key_hex}'\"")
                try:
                    src_conn.execute("SELECT sqlcipher_export('backup_db')")
                finally:
                    src_conn.execute("DETACH DATABASE backup_db")
        finally:
            src_conn.close()

        os.chmod(target, 0o600)
        raw_bytes = target.read_bytes()
        if raw_bytes[:16] == b'SQLite format 3\x00':
            target.unlink(missing_ok=True)
            raise RuntimeError('安全阻断：备份文件未加密，已立即销毁')
        verify = self.store.security.check(target)
        digest = hashlib.sha256(raw_bytes).hexdigest()

        # Prune older backups beyond latest 10
        all_files = sorted(bdir.glob('quant_backup_*.db'), key=lambda p: p.stat().st_mtime, reverse=True)
        for old_f in all_files[10:]:
            try:
                old_f.unlink()
            except Exception:
                pass

        return {
            'filename': fname,
            'sizeBytes': len(raw_bytes),
            'sha256': digest,
            'encrypted': bool(verify.get('encrypted')),
            'algorithm': verify.get('algorithm', 'AES-256-CBC'),
            'integrity': verify.get('integrity', 'HMAC-SHA512 per page'),
            'cipherVersion': verify.get('cipherVersion'),
            'check': verify.get('check', 'passed'),
            'createdAt': iso_now(),
        }

    def start(self, stop_event):
        def loop():
            while not stop_event.is_set():
                self.twap_wakeup.wait(2.0)
                self.twap_wakeup.clear()
                if stop_event.is_set():
                    break
                try:
                    self.step_due_plans()
                except Exception:
                    pass
        threading.Thread(target=loop, daemon=True, name='twap-executor').start()
