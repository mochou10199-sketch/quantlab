#!/usr/bin/env python3
"""Standalone XtQuant (MiniQMT) HTTP Bridge for QuantLab.

Run this script on the Windows machine where 迅投极速交易终端 (MiniQMT) is logged in:
  python miniqmt_bridge.py --qmt-path "D:\\迅投极速交易终端\\userdata_mini" --account 88888888 --token YOUR_SECRET_TOKEN --port 58888

Or run in local dry-run verification mode on any OS (including macOS):
  python3 tools/miniqmt_bridge.py --dry-run --account 88888888 --token YOUR_SECRET_TOKEN --port 58888
"""
import argparse
import hmac
import json
import random
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse


def to_qmt_code(symbol):
    """Normalize QuantLab CN symbol (sh600519 / 600519.SH / 600519) -> 600519.SH."""
    s = str(symbol or '').strip().upper()
    if ':' in s:
        s = s.split(':', 1)[-1]
    if s.endswith(('.SH', '.SZ', '.BJ')):
        return s
    if s.startswith('SH') and len(s) == 8:
        return s[2:] + '.SH'
    if s.startswith('SZ') and len(s) == 8:
        return s[2:] + '.SZ'
    if s.startswith('BJ') and len(s) == 8:
        return s[2:] + '.BJ'
    if len(s) == 6 and s.isdigit():
        if s.startswith(('6', '5')):
            return s + '.SH'
        if s.startswith(('0', '3', '1')):
            return s + '.SZ'
        return s + '.BJ'
    return s


class DryRunAdapter:
    """In-memory MiniQMT simulator for testing bridge connectivity & order routing without Windows."""
    def __init__(self, account_id):
        self.account_id = str(account_id)
        self.cash = 500000.0
        self.positions = {}
        self.orders = []
        self._seq = 10000

    def status(self):
        mkt_val = sum(p['marketValue'] for p in self.positions.values())
        return {
            'connected': True,
            'dryRun': True,
            'accountId': self.account_id,
            'cash': round(self.cash, 2),
            'frozenCash': 0.0,
            'marketValue': round(mkt_val, 2),
            'totalAsset': round(self.cash + mkt_val, 2),
            'positions': list(self.positions.values()),
            'orders': self.orders[-50:][::-1],
        }

    def place_order(self, stock_code, side, quantity, price_mode, price, remark=''):
        q_code = to_qmt_code(stock_code)
        qty = int(quantity)
        px = float(price or 10.0)
        if side == 'BUY':
            cost = qty * px
            if cost > self.cash:
                raise RuntimeError(f'仿真可用资金不足（需 {cost:.2f}，可用 {self.cash:.2f}）')
            self.cash -= cost
            pos = self.positions.get(q_code) or {'stockCode': q_code, 'volume': 0, 'canUseVolume': 0, 'openPrice': px, 'marketValue': 0.0}
            tot_v = pos['volume'] + qty
            pos['openPrice'] = round((pos['openPrice'] * pos['volume'] + px * qty) / max(1, tot_v), 4)
            pos['volume'] = tot_v
            pos['marketValue'] = round(tot_v * px, 2)
            self.positions[q_code] = pos
        else:
            pos = self.positions.get(q_code)
            if not pos or pos['volume'] < qty:
                raise RuntimeError(f'{q_code} 可卖持仓不足')
            pos['volume'] -= qty
            pos['canUseVolume'] = max(0, pos['canUseVolume'] - qty)
            pos['marketValue'] = round(pos['volume'] * px, 2)
            self.cash += qty * px
            if pos['volume'] <= 0:
                self.positions.pop(q_code, None)
        self._seq += 1
        oid = str(self._seq)
        rec = {
            'orderId': oid,
            'stockCode': q_code,
            'side': side,
            'quantity': qty,
            'priceMode': price_mode,
            'price': px,
            'status': 'FILLED_DRY_RUN',
            'remark': remark[:24],
            'createdAt': datetime.now(timezone.utc).isoformat(),
        }
        self.orders.append(rec)
        return rec


class XtQuantAdapter:
    """Real Windows MiniQMT XtQuantTrader wrapper with 3s reconnect safety & callback tracking."""
    def __init__(self, qmt_path, account_id, session_id=None):
        from xtquant.xttrader import XtQuantTrader, XtQuantTraderCallback
        from xtquant.xttype import StockAccount
        from xtquant import xtconstant

        self.xtconstant = xtconstant
        self.qmt_path = qmt_path
        self.account_id = str(account_id)
        self.session_id = session_id or random.randint(100000, 999999)
        self.last_connect_ts = 0.0
        self._lock = threading.Lock()
        self.events = []

        outer = self

        class BridgeCallback(XtQuantTraderCallback):
            def on_disconnected(self):
                outer.connected = False

            def on_stock_order(self, order):
                outer.events.append({'type': 'order', 'code': order.stock_code, 'orderId': order.order_id, 'status': order.order_status})
                outer.events = outer.events[-100:]

            def on_order_error(self, order_error):
                outer.events.append({'type': 'error', 'orderId': order_error.order_id, 'error': order_error.error_msg})
                outer.events = outer.events[-100:]

        self.acc = StockAccount(self.account_id, 'STOCK')
        self.trader = XtQuantTrader(self.qmt_path, self.session_id)
        self.trader.register_callback(BridgeCallback())
        self.trader.start()
        self.connected = False
        self._ensure_connected()

    def _ensure_connected(self):
        with self._lock:
            if self.connected:
                return True
            # Respect MiniQMT >=3s session reconnect interval
            elapsed = time.time() - self.last_connect_ts
            if elapsed < 3.2:
                time.sleep(3.2 - elapsed)
            self.last_connect_ts = time.time()
            res = self.trader.connect()
            if res == 0:
                self.trader.subscribe(self.acc)
                self.connected = True
                return True
            return False

    def status(self):
        ok = self._ensure_connected()
        if not ok:
            raise RuntimeError('未能连接本地 MiniQMT 客户端，请确认迅投极简版已启动并登录资金账号')
        asset = self.trader.query_stock_asset(self.acc)
        pos_list = self.trader.query_stock_positions(self.acc) or []
        ord_list = self.trader.query_stock_orders(self.acc, False) or []
        return {
            'connected': True,
            'dryRun': False,
            'accountId': self.account_id,
            'cash': round(float(getattr(asset, 'cash', 0.0)), 2),
            'frozenCash': round(float(getattr(asset, 'frozen_cash', 0.0)), 2),
            'marketValue': round(float(getattr(asset, 'market_value', 0.0)), 2),
            'totalAsset': round(float(getattr(asset, 'total_asset', 0.0)), 2),
            'positions': [
                {
                    'stockCode': p.stock_code,
                    'volume': int(p.volume),
                    'canUseVolume': int(p.can_use_volume),
                    'openPrice': round(float(p.open_price), 4),
                    'marketValue': round(float(p.market_value), 2),
                }
                for p in pos_list if int(getattr(p, 'volume', 0)) > 0
            ],
            'orders': [
                {
                    'orderId': str(o.order_id),
                    'stockCode': o.stock_code,
                    'side': 'BUY' if o.order_type == self.xtconstant.STOCK_BUY else 'SELL',
                    'quantity': int(o.order_volume),
                    'tradedVolume': int(o.traded_volume),
                    'price': round(float(o.price), 4),
                    'status': int(o.order_status),
                    'remark': getattr(o, 'order_remark', ''),
                }
                for o in ord_list[-50:][::-1]
            ],
        }

    def place_order(self, stock_code, side, quantity, price_mode, price, remark=''):
        if not self._ensure_connected():
            raise RuntimeError('MiniQMT 未连接，拒绝报单')
        q_code = to_qmt_code(stock_code)
        order_type = self.xtconstant.STOCK_BUY if side == 'BUY' else self.xtconstant.STOCK_SELL
        if price_mode == 'limit' and float(price or 0) > 0:
            p_type = self.xtconstant.FIX_PRICE
            px = float(price)
        else:
            p_type = self.xtconstant.LATEST_PRICE
            px = 0.0
        # Truncate remark <= 23 ASCII/UTF-8 bytes safely to avoid MiniQMT remark truncation issue
        safe_remark = (remark or 'quantlab')[:12]
        oid = self.trader.order_stock(self.acc, q_code, order_type, int(quantity), p_type, px, 'quantlab', safe_remark)
        if oid is None or int(oid) <= 0:
            raise RuntimeError(f'MiniQMT 报单返回失败码 ({oid})，请检查涨跌停、可卖股数或交易时段')
        return {
            'orderId': str(oid),
            'stockCode': q_code,
            'side': side,
            'quantity': int(quantity),
            'priceMode': price_mode,
            'price': px,
            'status': 'SUBMITTED',
            'remark': safe_remark,
            'createdAt': datetime.now(timezone.utc).isoformat(),
        }


def make_bridge_server(adapter, token, host='0.0.0.0', port=58888):
    class BridgeHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _json(self, code, payload):
            raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self):
            supplied = self.headers.get('X-QMT-Token', '')
            if not token or not hmac.compare_digest(supplied, token):
                self._json(401, {'error': 'MiniQMT Bridge 认证令牌无效'})
                return False
            return True

        def do_GET(self):
            if not self._check_auth():
                return
            p = urlparse(self.path).path
            if p in ('/health', '/status'):
                try:
                    self._json(200, adapter.status())
                except Exception as exc:
                    self._json(503, {'connected': False, 'error': str(exc)})
                return
            self._json(404, {'error': 'Not found'})

        def do_POST(self):
            if not self._check_auth():
                return
            p = urlparse(self.path).path
            if p == '/order':
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(length) or b'{}')
                    res = adapter.place_order(
                        stock_code=body['symbol'],
                        side=str(body['side']).upper(),
                        quantity=int(body['quantity']),
                        price_mode=body.get('priceMode', 'latest'),
                        price=float(body.get('price') or 0.0),
                        remark=str(body.get('remark') or 'QL'),
                    )
                    self._json(201, res)
                except Exception as exc:
                    self._json(400, {'error': str(exc)})
                return
            self._json(404, {'error': 'Not found'})

    return ThreadingHTTPServer((host, port), BridgeHandler)


def main():
    parser = argparse.ArgumentParser(description='QuantLab 迅投 MiniQMT 远程实盘桥接服务')
    parser.add_argument('--qmt-path', default=r'D:\迅投极速交易终端\userdata_mini', help='Windows MiniQMT userdata_mini 路径')
    parser.add_argument('--account', required=True, help='A 股资金账号')
    parser.add_argument('--token', required=True, help='QuantLab 连接认证密钥（至少 8 位）')
    parser.add_argument('--host', default='0.0.0.0')
    parser.add_argument('--port', type=int, default=58888)
    parser.add_argument('--dry-run', action='store_true', help='无 Windows QMT 环境时启用内存仿真验证')
    args = parser.parse_args()

    adapter = DryRunAdapter(args.account) if args.dry_run else XtQuantAdapter(args.qmt_path, args.account)
    srv = make_bridge_server(adapter, args.token, host=args.host, port=args.port)
    mode_str = 'DRY-RUN 仿真桥接' if args.dry_run else f'实盘 XtQuant ({args.qmt_path})'
    print(f'[MiniQMT Bridge] 已启动 ({mode_str}) -> http://{args.host}:{args.port} | 账号 {args.account}', flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == '__main__':
    main()
