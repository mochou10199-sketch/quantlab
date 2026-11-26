"""Bounded, tenant-isolated local latency measurements; never exchange latency."""
import math
import threading
from collections import defaultdict, deque
from settings import QUOTE_INTERVAL_SECONDS

class Latencies:
    def __init__(self):
        self.lock = threading.Lock()
        self.samples = defaultdict(lambda: deque(maxlen=500))

    def record(self, tenant, operation, status, milliseconds):
        with self.lock:
            self.samples[(tenant, operation, 'success' if status < 400 else 'rejected')].append(milliseconds)

    def summary(self, tenant):
        with self.lock:
            rows = [(operation, outcome, list(values)) for (owner, operation, outcome), values in self.samples.items() if owner == tenant]
        result = []
        for operation, outcome, values in rows:
            ordered = sorted(values)
            percentile = lambda fraction: round(ordered[max(0, math.ceil(len(ordered)*fraction)-1)], 3)
            result.append(dict(operation=operation, outcome=outcome, count=len(values), lastMs=round(values[-1],3), p50Ms=percentile(.5), p95Ms=percentile(.95), p99Ms=percentile(.99)))
        return dict(scope='local_processing', unit='ms', sampleLimit=500, measurements=result,
                    quoteIntervalSeconds=QUOTE_INTERVAL_SECONDS, guaranteedExchangeLatency=False,
                    note='HTTP 耗时包含鉴权、校验、序列化和成功事务提交，不含网络传输。自动决策耗时包含本地检查与提交，不含行情源到达和日线准备；拒绝订单单独统计，不能作为成交性能。')
