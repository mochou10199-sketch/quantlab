import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'app'))
from auto_trader import AutoTrader


class AsyncPredictionTests(unittest.TestCase):
    def test_slow_prediction_does_not_block_and_result_is_reused(self):
        trader = AutoTrader(type("Server", (), {"store": None})(), None, None)
        started, release = threading.Event(), threading.Event()
        def slow():
            started.set()
            release.wait(3)
            return {'direction': 'up', 'score': 70}
        before = time.monotonic()
        self.assertIsNone(trader._async_ai(('test',), slow))
        self.assertLess(time.monotonic() - before, 0.5)
        self.assertTrue(started.wait(1))
        self.assertIsNone(trader._async_ai(('test',), slow))
        release.set()
        trader._ai_jobs.join()
        self.assertEqual(trader._async_ai(('test',), slow)['score'], 70)

    def test_slow_request_does_not_block_other_predictions(self):
        trader = AutoTrader(type('Server', (), {'store': None})(), None, None)
        started, release, other_done = threading.Event(), threading.Event(), threading.Event()
        def slow():
            started.set();release.wait(3);return {'score': 60}
        self.assertIsNone(trader._async_ai(('slow',), slow))
        self.assertTrue(started.wait(1))
        self.assertIsNone(trader._async_ai(('other',), lambda: other_done.set() or {'score': 70}))
        self.assertTrue(other_done.wait(1))
        release.set();trader._ai_jobs.join()
        self.assertEqual(trader._async_ai(('other',), lambda: None)['score'], 70)

    def test_failure_returns_no_signal_and_is_not_immediately_retried(self):
        trader = AutoTrader(type("Server", (), {"store": None})(), None, None)
        calls = []
        def fail():
            calls.append(1)
            raise RuntimeError('model unavailable')
        self.assertIsNone(trader._async_ai(('bad',), fail))
        trader._ai_jobs.join()
        self.assertIsNone(trader._async_ai(('bad',), fail))
        self.assertEqual(len(calls), 1)

if __name__ == '__main__':
    unittest.main()

class SafetyGuardTests(unittest.TestCase):
    def test_missing_benchmark_is_unknown(self):
        from auto_trader import compute_market_regime
        result = compute_market_regime([], [1, 2, 3, 4, 5])
        self.assertEqual(result['regime'], 'unknown')
        self.assertEqual(result['exposureCap'], 0.0)

    def test_quote_older_than_90_seconds_is_not_fresh(self):
        import json
        from datetime import datetime, timedelta, timezone
        from live_data import LiveData
        now = datetime.now(timezone.utc)
        class DB:
            def execute(self, *args):
                class Result:
                    def fetchone(self):
                        return {'quote': json.dumps({'asOf': (now-timedelta(seconds=91)).isoformat(),
                                                    'fetchedAt': now.isoformat()}),
                                'error': None, 'attempted_at': now.isoformat()}
                return Result()
        live = object.__new__(LiveData)
        for market in ('CN', 'HK', 'US'):
            self.assertFalse(live.fresh_quote(DB(), market, 'test')['fresh'])
