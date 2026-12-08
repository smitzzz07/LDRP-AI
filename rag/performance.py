import logging
from collections import Counter, deque
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from threading import Lock
from time import perf_counter


logger = logging.getLogger("uvicorn.error")
_active = ContextVar("chat_metrics", default=None)
_counts = Counter()
_recent = deque(maxlen=200)
_lock = Lock()


def chat_operations():
    with _lock:
        return dict(_counts), list(reversed(_recent))


def record(name, value):
    measurements = _active.get()
    if measurements is not None:
        measurements[name] = value


@contextmanager
def measure(name):
    start = perf_counter()
    try:
        yield
    finally:
        measurements = _active.get()
        if measurements is not None:
            measurements[name] = round(measurements.get(name, 0) + (perf_counter() - start) * 1000, 2)


@contextmanager
def request_metrics(started=None):
    if started is None:
        started = perf_counter()
    values = {"route": "unknown", "cache": "bypass", "status": "cancelled"}
    token = _active.set(values)
    try:
        yield
    finally:
        values["total_ms"] = round((perf_counter() - started) * 1000, 2)
        _active.reset(token)
        with _lock:
            _counts[values["status"]] += 1
            _recent.append({
                "time": datetime.now(timezone.utc).isoformat(),
                **{name: values[name] for name in ("route", "cache", "status", "total_ms")},
            })
            completed = _counts["ok"] + _counts["error"]
            error_rate = _counts["error"] / completed if completed else 0
        logger.info("chat_performance %s error_rate=%.4f", values, error_rate)


class RequestClock:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope["ldrp_started"] = perf_counter()
        await self.app(scope, receive, send)
