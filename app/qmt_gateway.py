"""QuantLab A-Share MiniQMT (XtQuant) Remote Execution Gateway & Autopilot Mirror.

Connects QuantLab (macOS/Linux/Windows) to `tools/miniqmt_bridge.py` running alongside
the broker's Windows MiniQMT terminal, with:
- SQLCipher encrypted credential storage + masked tokens in all responses
- Board-aware A-share lot validation (100 shares main/ChiNext, 200 shares STAR 688xxx)
- Explicit `CONFIRM` safety gate for live broker orders
- Non-blocking automatic mirroring from CNY Autopilot (`turbo_offense` / `ai_fusion`) fills.
"""
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone


def iso_now():
    return datetime.now(timezone.utc).isoformat()


def mask_token(tok):
    tok = str(tok or '')
    return f'***...{tok[-4:]}' if len(tok) >= 4 else '***'


def validate_cn_lot(symbol, side, quantity):
    s = str(symbol or '').upper().split(':')[-1]
    qty = int(quantity)
    if qty <= 0:
        raise ValueError('委托股数必须大于 0')
    if side == 'BUY':
        if s.startswith(('SH688', '688')):
            if qty < 200:
                raise ValueError('科创板买入申报数量不得低于 200 股')
        elif qty % 100 != 0:
            raise ValueError('主板/创业板买入申报数量必须为 100 股整数倍')
    return qty


class QMTGateway:
    def __init__(self, server, error_cls):
        self.server = server
        self.store = server.store
        self.error = error_cls

    def _credential(self, db, tenant, credential_id):
        row = db.execute(
            "SELECT * FROM broker_credentials WHERE id=? AND tenant_id=? AND provider='miniqmt'",
            (credential_id, tenant),
        ).fetchone()
        if not row:
            raise self.error(404, '未找到对应的 MiniQMT 桥接配置')
        return row, json.loads(row['config_json'])

    def _bridge_call(self, cfg, method, path, body=None, timeout=5.0):
        base = str(cfg['bridgeUrl']).rstrip('/')
        parsed = urllib.parse.urlparse(base)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            raise self.error(400, 'MiniQMT 桥接地址格式非法')
        data = json.dumps(body).encode('utf-8') if body is not None else None
        headers = {
            'Content-Type': 'application/json',
            'X-QMT-Token': cfg['authToken'],
            'User-Agent': 'QuantLab-QMTGateway/1.0',
        }
        req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode('utf-8')
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode('utf-8', errors='replace')
            try:
                err_msg = json.loads(detail).get('error') or detail
            except Exception:
                err_msg = detail
            raise self.error(exc.code if 400 <= exc.code < 500 else 502, f'MiniQMT 网关响应错误：{err_msg}')
        except Exception as exc:
            raise self.error(503, f'无法连接 MiniQMT 桥接端 ({base})：{exc}')

    def mirror_fill_async(self, tenant, paper_account_id, symbol, side, quantity, price, reason):
        """Non-blocking mirror of CNY Autopilot fills to bound MiniQMT live/sim terminal."""
        def _send():
            try:
                with self.store.db() as db:
                    bind = db.execute(
                        'SELECT * FROM qmt_mirror_bindings WHERE account_id=? AND tenant_id=? AND enabled=1',
                        (paper_account_id, tenant),
                    ).fetchone()
                    if not bind:
                        return
                    _, cfg = self._credential(db, tenant, bind['credential_id'])
                code = symbol.split(':', 1)[-1]
                scaled = int(round((quantity * float(bind['scale_ratio'])) / 100.0) * 100)
                if code.upper().startswith('SH688') and side.lower() == 'buy' and scaled < 200:
                    scaled = 200 if quantity * float(bind['scale_ratio']) >= 150 else 0
                if scaled <= 0:
                    return
                res = self._bridge_call(
                    cfg, 'POST', '/order',
                    {
                        'symbol': code,
                        'side': side.upper(),
                        'quantity': scaled,
                        'priceMode': bind['price_mode'],
                        'price': float(price or 0.0),
                        'remark': 'QLAuto',
                    },
                    timeout=5.0,
                )
                with self.store.db() as db:
                    self.server.autopilot.event(
                        db, paper_account_id, 'filled',
                        f'MiniQMT 实盘跟单已同步提交：{code} {side.upper()} {scaled} 股（委托号 {res.get("orderId")}）',
                        {'symbol': symbol, 'qmtOrder': res},
                    )
            except Exception as exc:
                try:
                    with self.store.db() as db:
                        self.server.autopilot.event(
                            db, paper_account_id, 'error',
                            f'MiniQMT 自动跟单推送失败：{getattr(exc, "message", str(exc))}',
                            {'symbol': symbol},
                        )
                except Exception:
                    if getattr(self.server, 'risk_ops', None):
                        self.server.risk_ops.notify_async(tenant, 'reconcile', f'MiniQMT 自动跟单异常 ({symbol})', str(exc))

        threading.Thread(target=_send, daemon=True, name='qmt-mirror').start()

    def reconcile_account(self, db, tenant, account_id, credential_id, auto_heal=False, confirm=None):
        """Compare CNY Paper Account positions (scaled by mirror ratio) against live/sim MiniQMT broker holdings."""
        acc = db.execute('SELECT * FROM paper_accounts WHERE id=? AND tenant_id=?', (account_id, tenant)).fetchone()
        if not acc or acc['currency'] != 'CNY':
            raise self.error(400, '仅支持对账当前工作区下的 A 股（CNY）账户')
        cred_row, cfg = self._credential(db, tenant, credential_id)
        if auto_heal and cred_row['mode'] == 'live' and confirm != 'CONFIRM':
            raise self.error(409, '实盘模式下执行一键对账补单必须输入 CONFIRM 确认')

        bind = db.execute('SELECT * FROM qmt_mirror_bindings WHERE account_id=? AND tenant_id=?', (account_id, tenant)).fetchone()
        scale = float(bind['scale_ratio']) if bind else 1.0
        price_mode = bind['price_mode'] if bind else 'latest'

        broker_status = self._bridge_call(cfg, 'GET', '/status', timeout=6.0)
        broker_pos_map = {}
        for bp in (broker_status.get('positions') or []):
            raw_c = str(bp.get('stockCode') or '').upper()
            num = raw_c.split('.')[0]
            if raw_c.endswith('.SH') or num.startswith(('6', '5')):
                norm = 'sh' + num[-6:]
            elif raw_c.endswith('.SZ') or num.startswith(('0', '3', '1')):
                norm = 'sz' + num[-6:]
            else:
                norm = 'bj' + num[-6:]
            broker_pos_map[norm] = {
                'stockCode': raw_c,
                'volume': int(bp.get('volume') or 0),
                'canUseVolume': int(bp.get('canUseVolume') if bp.get('canUseVolume') is not None else (bp.get('volume') or 0)),
                'openPrice': float(bp.get('openPrice') or 0.0),
            }

        paper_pos_map = {}
        for pr in db.execute('SELECT symbol,quantity,cost FROM paper_positions WHERE account_id=? AND quantity>0', (account_id,)).fetchall():
            code = pr['symbol'].split(':', 1)[-1].lower()
            scaled = int(round((int(pr['quantity']) * scale) / 100.0) * 100)
            if code.startswith('sh688') and 0 < scaled < 200:
                scaled = 200 if int(pr['quantity']) * scale >= 150 else 0
            paper_pos_map[code] = {'paperQty': int(pr['quantity']), 'targetQty': scaled, 'avgCost': round(float(pr['cost']) / max(1, int(pr['quantity'])), 4)}

        all_codes = sorted(set(paper_pos_map.keys()) | set(broker_pos_map.keys()))
        diffs = []
        healed_orders = []
        for code in all_codes:
            p_info = paper_pos_map.get(code) or {'paperQty': 0, 'targetQty': 0, 'avgCost': 0.0}
            b_info = broker_pos_map.get(code) or {'stockCode': code.upper(), 'volume': 0, 'canUseVolume': 0, 'openPrice': 0.0}
            delta = p_info['targetQty'] - b_info['volume']
            if delta == 0:
                st = 'SYNCED'
            elif delta > 0:
                st = 'DRIFT_SHORT'
            else:
                st = 'DRIFT_EXCESS'
            item = {
                'symbol': code,
                'paperQty': p_info['paperQty'],
                'targetBrokerQty': p_info['targetQty'],
                'actualBrokerQty': b_info['volume'],
                'canUseVolume': b_info['canUseVolume'],
                'deltaQty': delta,
                'status': st,
            }
            if auto_heal and delta != 0:
                q_live = self.server.live.fresh_quote(db, 'CN', code) if getattr(self.server, 'live', None) else None
                ref_px = float(q_live['price']) if (q_live and q_live.get('price')) else (b_info['openPrice'] or p_info['avgCost'] or 10.0)
                if delta > 0:
                    heal_q = (delta // 100) * 100
                    if code.startswith('sh688') and heal_q < 200:
                        heal_q = 200 if delta >= 150 else 0
                    if heal_q >= 100:
                        res = self._bridge_call(cfg, 'POST', '/order', {'symbol': code, 'side': 'BUY', 'quantity': heal_q, 'priceMode': price_mode, 'price': ref_px, 'remark': 'QLReconcile'})
                        healed_orders.append({'symbol': code, 'side': 'BUY', 'quantity': heal_q, 'orderId': res.get('orderId')})
                        item['healedQty'] = heal_q
                else:
                    sell_need = abs(delta)
                    sell_avail = min(sell_need, b_info['canUseVolume'])
                    heal_q = (sell_avail // 100) * 100 if sell_avail != b_info['volume'] else sell_avail
                    if heal_q > 0:
                        res = self._bridge_call(cfg, 'POST', '/order', {'symbol': code, 'side': 'SELL', 'quantity': heal_q, 'priceMode': price_mode, 'price': ref_px, 'remark': 'QLReconcile'})
                        healed_orders.append({'symbol': code, 'side': 'SELL', 'quantity': heal_q, 'orderId': res.get('orderId')})
                        item['healedQty'] = -heal_q
                    else:
                        item['healSkippedReason'] = '实盘 T+1 冻结暂不可卖'
            diffs.append(item)

        drift_count = sum(1 for d in diffs if d['status'] != 'SYNCED')
        return {
            'accountId': account_id,
            'credentialId': credential_id,
            'scaleRatio': scale,
            'inSync': drift_count == 0,
            'driftCount': drift_count,
            'items': diffs,
            'healedOrders': healed_orders,
            'checkedAt': iso_now(),
        }

    def api(self, handler, db, user, path, body):
        tenant = user['tenant_id']
        method = handler.command

        if path == '/api/qmt/credentials':
            if method == 'GET':
                rows = db.execute(
                    "SELECT id,name,mode,config_json,created_at FROM broker_credentials WHERE tenant_id=? AND provider='miniqmt' ORDER BY created_at DESC",
                    (tenant,),
                ).fetchall()
                items = []
                for r in rows:
                    c = json.loads(r['config_json'])
                    items.append({
                        'id': r['id'],
                        'name': r['name'],
                        'mode': r['mode'],
                        'bridgeUrl': c.get('bridgeUrl'),
                        'accountId': c.get('accountId'),
                        'tokenMasked': mask_token(c.get('authToken', '')),
                        'createdAt': r['created_at'],
                    })
                return handler.response(200, {'credentials': items})

            if method == 'POST':
                name = str(body.get('name') or 'A 股 MiniQMT 终端').strip()
                mode = str(body.get('mode') or 'sim').strip().lower()
                bridge_url = str(body.get('bridgeUrl') or '').strip()
                account_id = str(body.get('accountId') or '').strip()
                auth_token = str(body.get('authToken') or '').strip()
                if not 1 <= len(name) <= 60 or mode not in ('sim', 'live'):
                    raise self.error(400, '终端名称或模式（sim / live）非法')
                if not re.match(r'^https?://[^\s/]+', bridge_url):
                    raise self.error(400, '请填写合法的桥接地址（如 http://192.168.1.88:58888）')
                if not 4 <= len(account_id) <= 32 or len(auth_token) < 6:
                    raise self.error(400, '请填写有效的资金账号与至少 6 位连接密钥')
                cid = 'qcred_' + uuid.uuid4().hex
                stamp = iso_now()
                db.execute(
                    'INSERT INTO broker_credentials VALUES(?,?,?,?,?,?,?,?)',
                    (cid, tenant, 'miniqmt', name, mode, json.dumps({'bridgeUrl': bridge_url, 'accountId': account_id, 'authToken': auth_token}), stamp, stamp),
                )
                return handler.response(201, {
                    'id': cid,
                    'name': name,
                    'mode': mode,
                    'bridgeUrl': bridge_url,
                    'accountId': account_id,
                    'tokenMasked': mask_token(auth_token),
                })

        if path == '/api/qmt/status' and method == 'GET':
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(handler.path).query)
            cid = (q.get('credentialId', [''])[0] or '').strip()
            if not cid:
                raise self.error(400, '请指定 credentialId')
            row, cfg = self._credential(db, tenant, cid)
            status = self._bridge_call(cfg, 'GET', '/status', timeout=5.0)
            return handler.response(200, {'credentialId': cid, 'name': row['name'], 'mode': row['mode'], 'bridgeUrl': cfg['bridgeUrl'], 'broker': status})

        if path == '/api/qmt/order' and method == 'POST':
            cid = str(body.get('credentialId') or '').strip()
            row, cfg = self._credential(db, tenant, cid)
            if row['mode'] == 'live' and body.get('confirm') != 'CONFIRM':
                raise self.error(409, 'A 股实盘委托受安全锁保护：请输入 CONFIRM 确认后再发送报单')
            symbol = str(body.get('symbol') or '').strip()
            side = str(body.get('side') or '').upper()
            if side not in ('BUY', 'SELL') or not symbol:
                raise self.error(400, '请提供有效的股票代码与买卖方向（BUY / SELL）')
            try:
                qty = validate_cn_lot(symbol, side, body.get('quantity', 0))
            except ValueError as exc:
                raise self.error(400, str(exc))
            price_mode = str(body.get('priceMode') or 'latest')
            if price_mode not in ('latest', 'limit'):
                raise self.error(400, '报价方式必须为 latest（最新价）或 limit（限价）')
            price = float(body.get('price') or 0.0)
            if price_mode == 'limit' and price <= 0:
                raise self.error(400, '限价单必须指定大于 0 的委托价格')
            res = self._bridge_call(cfg, 'POST', '/order', {'symbol': symbol, 'side': side, 'quantity': qty, 'priceMode': price_mode, 'price': price, 'remark': 'QLManual'})
            return handler.response(201, res)

        if path == '/api/qmt/bindings':
            if method == 'GET':
                rows = db.execute('SELECT * FROM qmt_mirror_bindings WHERE tenant_id=?', (tenant,)).fetchall()
                return handler.response(200, {'bindings': [
                    {'accountId': r['account_id'], 'credentialId': r['credential_id'], 'enabled': bool(r['enabled']), 'scaleRatio': r['scale_ratio'], 'priceMode': r['price_mode'], 'updatedAt': r['updated_at']}
                    for r in rows
                ]})
            if method == 'POST':
                acc_id = str(body.get('accountId') or '').strip()
                cid = str(body.get('credentialId') or '').strip()
                enabled = bool(body.get('enabled'))
                scale = float(body.get('scaleRatio') or 1.0)
                price_mode = str(body.get('priceMode') or 'latest')
                acc = db.execute('SELECT * FROM paper_accounts WHERE id=? AND tenant_id=?', (acc_id, tenant)).fetchone()
                if not acc or acc['currency'] != 'CNY':
                    raise self.error(400, '仅支持绑定当前工作区下的 A 股（CNY）账户')
                cred_row, _ = self._credential(db, tenant, cid)
                if cred_row['mode'] == 'live' and enabled and body.get('confirm') != 'CONFIRM':
                    raise self.error(409, '开启 A 股实盘自动跟单前，必须输入 CONFIRM 确认')
                if not 0.05 <= scale <= 10.0 or price_mode not in ('latest', 'limit'):
                    raise self.error(400, '跟单比例（0.05~10.0）或报价方式非法')
                stamp = iso_now()
                db.execute(
                    'INSERT INTO qmt_mirror_bindings VALUES(?,?,?,?,?,?,?) ON CONFLICT(account_id) DO UPDATE SET credential_id=excluded.credential_id,enabled=excluded.enabled,scale_ratio=excluded.scale_ratio,price_mode=excluded.price_mode,updated_at=excluded.updated_at',
                    (acc_id, tenant, cid, int(enabled), scale, price_mode, stamp),
                )
                return handler.response(200, {'accountId': acc_id, 'credentialId': cid, 'enabled': enabled, 'scaleRatio': scale, 'priceMode': price_mode})

        if path == '/api/qmt/reconcile':
            if method == 'GET':
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(handler.path).query)
                acc_id = (q.get('accountId', [''])[0] or '').strip()
                cid = (q.get('credentialId', [''])[0] or '').strip()
                if not acc_id or not cid:
                    raise self.error(400, '请同时提供 accountId 与 credentialId')
                return handler.response(200, self.reconcile_account(db, tenant, acc_id, cid, auto_heal=False))
            if method == 'POST':
                acc_id = str(body.get('accountId') or '').strip()
                cid = str(body.get('credentialId') or '').strip()
                auto_heal = bool(body.get('autoHeal', True))
                if not acc_id or not cid:
                    raise self.error(400, '请同时提供 accountId 与 credentialId')
                return handler.response(200, self.reconcile_account(db, tenant, acc_id, cid, auto_heal=auto_heal, confirm=body.get('confirm')))

        raise self.error(404, 'QMT 网关接口不存在')
