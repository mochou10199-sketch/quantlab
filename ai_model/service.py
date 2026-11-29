#!/usr/bin/env python3
"""Local HTTP microservice for QuantLab AI strategy models (Kronos-small + LightGBM Alpha158)."""
import argparse
import json
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from urllib.parse import parse_qs, urlparse

from fusion import FusionEngine
from kronos_engine import KronosEngine
from lgbm_engine import LGBMAlphaEngine
from portfolio import load_saved_rankings, run_walk_forward_portfolio


class AIServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, kronos, lgbm, fusion):
        super().__init__(address, AIHandler)
        self.kronos = kronos
        self.lgbm = lgbm
        self.fusion = fusion
        self.train_lock = threading.Lock()


class AIHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, payload):
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        length = int(self.headers.get('Content-Length', '0'))
        if length <= 0 or length > 20_000_000:
            return {}
        return json.loads(self.rfile.read(length).decode('utf-8'))

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path == '/health':
            ranks = {}
            for m in ('CN', 'HK', 'US'):
                rk = load_saved_rankings(m)
                ranks[m] = {'ready': bool(rk), 'asOfDate': rk.get('asOfDate') if rk else None, 'generatedAt': rk.get('generatedAt') if rk else None}
            return self._send(200, {
                'status': 'ok',
                'kronos': self.server.kronos.status(),
                'lgbm': self.server.lgbm.status(),
                'gru': self.server.fusion.gru.status() if getattr(self.server.fusion, 'gru', None) else {},
                'rankings': ranks,
            })
        if path == '/train/status':
            return self._send(200, self.server.lgbm.train_state)
        if path == '/portfolio/rankings':
            market = (query.get('market', ['CN'])[0] or 'CN').upper()
            if market not in ('CN', 'HK', 'US'):
                return self._send(400, {'error': '市场必须为 CN、HK 或 US'})
            data = load_saved_rankings(market)
            if not data:
                return self._send(404, {'error': f'{market} 尚未生成横截面排名，请先运行一次组合回测'})
            return self._send(200, data)
        self._send(404, {'error': 'Not found'})

    def do_POST(self):
        try:
            body = self._body()
            if self.path == '/predict':
                res = self.server.fusion.predict(
                    market=body.get('market', 'CN'),
                    symbol=body.get('symbol', ''),
                    bars=body.get('bars') or [],
                    horizon=int(body.get('horizon', 5)),
                    use_kronos=bool(body.get('useKronos', True)),
                    lgbm_weight=float(body.get('lgbmWeight', 0.6)),
                    buy_threshold=float(body.get('buyThreshold', 0.008)),
                    sell_threshold=float(body.get('sellThreshold', -0.008)),
                )
                return self._send(200, res)
            if self.path == '/portfolio/backtest':
                res = run_walk_forward_portfolio(
                    market=str(body.get('market', 'CN')).upper(),
                    top_k=int(body.get('topK', 8)),
                    n_drop=int(body.get('nDrop', 2)),
                    rebalance_days=int(body.get('rebalanceDays', 15)),
                    horizon=int(body.get('horizon', 5)),
                    weighting=str(body.get('weighting', 'inv_vol')),
                    use_gru=bool(body.get('useGru', True)),
                    neutralize=bool(body.get('neutralize', True)),
                    fee_bps=float(body.get('feeBps', 3.0)),
                    slippage_bps=float(body.get('slippageBps', 5.0)),
                    step_days=int(body.get('stepDays', 120)),
                    refresh_data=bool(body.get('refreshData', False)),
                    fundamentals_map=body.get('fundamentalsMap'),
                )
                return self._send(200, res)
            if self.path == '/backtest-signals':
                res = self.server.fusion.backtest_signals(
                    market=body.get('market', 'CN'),
                    bars=body.get('bars') or [],
                    horizon=int(body.get('horizon', 5)),
                    use_kronos=bool(body.get('useKronos', True)),
                    lgbm_weight=float(body.get('lgbmWeight', 0.6)),
                    buy_threshold=float(body.get('buyThreshold', 0.008)),
                    sell_threshold=float(body.get('sellThreshold', -0.008)),
                    kronos_stride=int(body.get('kronosStride', 5)),
                )
                return self._send(200, res)
            if self.path == '/train':
                target = str(body.get('market', 'ALL')).upper()
                markets = ['CN', 'HK', 'US'] if target == 'ALL' else [target]
                for m in markets:
                    if m not in ('CN', 'HK', 'US'):
                        return self._send(400, {'error': '市场必须为 CN、HK、US 或 ALL'})
                if self.server.lgbm.train_state.get('running'):
                    return self._send(409, {'error': '已有训练任务正在运行'})

                def _run():
                    with self.server.train_lock:
                        st = self.server.lgbm.train_state
                        st.update(running=True, market=target, stage='准备开始训练...', progress=0, total=len(markets), error=None, updatedAt=datetime.now(timezone.utc).isoformat())
                        try:
                            for idx, m in enumerate(markets):
                                def cb(stage, done, total, _m=m, _idx=idx):
                                    st.update(market=_m, stage=f'[{_idx+1}/{len(markets)}] {stage}', progress=done, total=total, updatedAt=datetime.now(timezone.utc).isoformat())
                                self.server.lgbm.train_market(m, horizon=int(body.get('horizon', 5)), progress_cb=cb)
                            st.update(running=False, stage='训练完成', error=None, updatedAt=datetime.now(timezone.utc).isoformat())
                        except Exception as exc:
                            st.update(running=False, stage='训练失败', error=str(exc), updatedAt=datetime.now(timezone.utc).isoformat())

                threading.Thread(target=_run, daemon=True).start()
                return self._send(202, {'accepted': True, 'markets': markets})
            self._send(404, {'error': 'Not found'})
        except ValueError as exc:
            self._send(400, {'error': str(exc)})
        except Exception as exc:
            self._send(500, {'error': str(exc)})


def main():
    parser = argparse.ArgumentParser(description='QuantLab AI Strategy Model Service')
    parser.add_argument('--port', type=int, default=8770)
    parser.add_argument('--preload-kronos', action='store_true')
    parser.add_argument('--train-all', action='store_true', help='Train CN/HK/US LightGBM models and exit')
    args = parser.parse_args()

    kronos = KronosEngine()
    lgbm = LGBMAlphaEngine()
    fusion = FusionEngine(kronos, lgbm)

    if args.train_all:
        for m in ('CN', 'HK', 'US'):
            print(f'=== Training {m} LightGBM (Alpha158) ===', flush=True)
            t0 = time.time()
            meta = lgbm.train_market(m)
            print(f'{m} done in {time.time()-t0:.1f}s: symbols={meta["symbolCount"]}, train={meta["trainSamples"]}, val={meta["valSamples"]}, OOS={meta["oosMetrics"]}', flush=True)
        return

    if args.preload_kronos:
        kronos.ensure_loaded()

    server = AIServer(('127.0.0.1', args.port), kronos, lgbm, fusion)
    stop_sched = threading.Event()

    def _auto_refresh_rankings():
        # Periodically keep daily full-market models + Top-K rankings + 5y index benchmarks fresh
        while not stop_sched.wait(1800):
            for m in ('CN', 'HK', 'US'):
                if stop_sched.is_set():
                    break
                try:
                    rk = load_saved_rankings(m)
                    needs_full = not rk or rk.get('universeScope') != 'full_market'
                    if rk and rk.get('generatedAt') and not needs_full:
                        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(rk['generatedAt'])).total_seconds() / 3600.0
                        if age_h < 20.0:
                            continue
                    with server.train_lock:
                        try:
                            from full_market import sync_full_market_klines
                            sync_full_market_klines(m, bars_count=145, refresh=not needs_full)
                        except Exception:
                            pass
                        lgbm.train_market(m, horizon=5)
                        run_walk_forward_portfolio(market=m, top_k=8, n_drop=2, rebalance_days=15, use_gru=True, neutralize=True, refresh_data=True)
                except Exception:
                    pass

    threading.Thread(target=_auto_refresh_rankings, daemon=True).start()
    print(f'QuantLab AI 模型服务已启动：http://127.0.0.1:{args.port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_sched.set()
        server.server_close()


if __name__ == '__main__':
    main()
