"""Standard-library client and lifecycle manager for the local QuantLab AI model service."""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV_PYTHON = ROOT / '.venv-ai' / 'bin' / 'python'
SERVICE_SCRIPT = ROOT / 'ai_model' / 'service.py'


class AIUnavailable(Exception):
    pass


class AIClient:
    def __init__(self, port=None, auto_start=False):
        self.port = int(port or os.environ.get('QUANTLAB_AI_PORT', '8770'))
        self.base_url = os.environ.get('QUANTLAB_AI_URL', f'http://127.0.0.1:{self.port}').rstrip('/')
        self.auto_start = auto_start and os.environ.get('QUANTLAB_AI_DISABLE') != '1'
        self._proc = None
        self._lock = threading.Lock()
        self._cache = {}  # (market, symbol, last_date, last_close, use_kronos, horizon, weight) -> (ts, data)
        if self.auto_start:
            threading.Thread(target=self._background_boot, daemon=True).start()

    def _background_boot(self):
        try:
            self.ensure_running(wait_seconds=8.0)
        except Exception:
            pass

    def _request(self, method, path, body=None, timeout=15.0):
        data = json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None
        headers = {'Content-Type': 'application/json'} if data is not None else {}
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            try:
                err = json.loads(exc.read().decode('utf-8')).get('error', str(exc))
            except Exception:
                err = str(exc)
            raise AIUnavailable(err) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AIUnavailable(f'本地 AI 模型服务未连接（{exc}）') from None

    def is_alive(self):
        try:
            code, _ = self._request('GET', '/health', timeout=1.5)
            return code == 200
        except AIUnavailable:
            return False

    def ensure_running(self, wait_seconds=10.0):
        if self.is_alive():
            return True
        if not self.auto_start:
            return False
        with self._lock:
            if self.is_alive():
                return True
            if not VENV_PYTHON.exists() or not SERVICE_SCRIPT.exists():
                return False
            if self._proc is None or self._proc.poll() is not None:
                log_dir = ROOT / 'runtime'
                log_dir.mkdir(parents=True, exist_ok=True)
                log_file = open(log_dir / 'ai_service.log', 'a')
                cmd = [str(VENV_PYTHON), str(SERVICE_SCRIPT), '--port', str(self.port)]
                if (ROOT / 'runtime' / 'ai_models' / 'hf' / 'hub').exists():
                    cmd.append('--preload-kronos')
                self._proc = subprocess.Popen(
                    cmd,
                    cwd=str(ROOT),
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                )
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if self.is_alive():
                return True
            time.sleep(0.3)
        return self.is_alive()

    def stop(self):
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=3)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
            self._proc = None

    def status(self):
        if not self.is_alive() and self.auto_start:
            self.ensure_running(wait_seconds=3.0)
        try:
            _, data = self._request('GET', '/health', timeout=3.0)
            data['available'] = True
            data['endpoint'] = self.base_url
            return data
        except AIUnavailable as exc:
            return {
                'available': False,
                'endpoint': self.base_url,
                'error': str(exc),
                'venvReady': VENV_PYTHON.exists(),
                'kronos': {'loaded': False, 'modelId': 'NeoQuasar/Kronos-small'},
                'lgbm': {'markets': {'CN': {'trained': False}, 'HK': {'trained': False}, 'US': {'trained': False}}, 'training': {'running': False}},
            }

    def predict(self, market, symbol, bars, horizon=5, use_kronos=True, lgbm_weight=0.6, buy_threshold=0.008, sell_threshold=-0.008, cache_ttl=120, move_tolerance=0.004):
        if not bars:
            raise AIUnavailable('缺少历史日线，无法执行 AI 推理')
        last = bars[-1]
        cur_close = float(last.get('close') or 0.0)
        key = (market.upper(), symbol, last.get('date'), len(bars), bool(use_kronos), int(horizon), round(float(lgbm_weight), 2))
        now_t = time.monotonic()
        cached = self._cache.get(key)
        if cached and now_t - cached[0] < cache_ttl:
            prev_close = cached[1]
            if prev_close > 0 and abs(cur_close - prev_close) / prev_close < move_tolerance:
                return cached[2]
        self.ensure_running(wait_seconds=6.0)
        _, data = self._request('POST', '/predict', {
            'market': market,
            'symbol': symbol,
            'bars': bars,
            'horizon': horizon,
            'useKronos': use_kronos,
            'lgbmWeight': lgbm_weight,
            'buyThreshold': buy_threshold,
            'sellThreshold': sell_threshold,
        }, timeout=60.0)
        self._cache[key] = (now_t, cur_close, data)
        if len(self._cache) > 512:
            oldest = min(self._cache.items(), key=lambda item: item[1][0])[0]
            self._cache.pop(oldest, None)
        return data

    def backtest_signals(self, market, bars, horizon=5, use_kronos=True, lgbm_weight=0.6, buy_threshold=0.008, sell_threshold=-0.008, kronos_stride=5):
        self.ensure_running(wait_seconds=6.0)
        _, data = self._request('POST', '/backtest-signals', {
            'market': market,
            'bars': bars,
            'horizon': horizon,
            'useKronos': use_kronos,
            'lgbmWeight': lgbm_weight,
            'buyThreshold': buy_threshold,
            'sellThreshold': sell_threshold,
            'kronosStride': kronos_stride,
        }, timeout=180.0)
        return data

    def train(self, market='ALL', horizon=5):
        self.ensure_running(wait_seconds=6.0)
        _, data = self._request('POST', '/train', {'market': market, 'horizon': horizon}, timeout=10.0)
        return data

    def train_status(self):
        try:
            _, data = self._request('GET', '/train/status', timeout=3.0)
            return data
        except AIUnavailable as exc:
            return {'running': False, 'stage': 'unavailable', 'error': str(exc)}

    def portfolio_backtest(self, params):
        self.ensure_running(wait_seconds=6.0)
        _, data = self._request('POST', '/portfolio/backtest', params, timeout=300.0)
        return data

    def portfolio_rankings(self, market, cache_ttl=60):
        market = market.upper()
        key = ('__rankings__', market)
        now_t = time.monotonic()
        cached = self._cache.get(key)
        if cached and now_t - cached[0] < cache_ttl:
            return cached[1]
        self.ensure_running(wait_seconds=4.0)
        _, data = self._request('GET', f'/portfolio/rankings?market={market}', timeout=15.0)
        self._cache[key] = (now_t, data)
        return data
