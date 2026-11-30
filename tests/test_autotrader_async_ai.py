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
