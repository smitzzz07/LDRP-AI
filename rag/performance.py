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


def chat_quality():
    with _lock:
        sample = [row for row in _recent if row["route"] != "pdf_upload"]
    stages = {
        name: {
            "samples": len(values),
            "mean_ms": round(sum(values) / len(values), 2),
            "p95_ms": values[max(0, (95 * len(values) + 99) // 100 - 1)],
        }
        for name in ("total_ms", "retrieval_ms", "llm_ms", "first_token_ms", "web_ms")
        if (values := sorted(row[name] for row in sample if name in row))
    }
    cached = [row for row in sample if row["cache"] in {"miss", "hit", "coalesced"}]
    fallbacks = [row for row in sample if row.get("fallback")]
    return {
        "samples": len(sample), "latency": stages,
        "cache_hit_rate": round(sum(row["cache"] != "miss" for row in cached) / len(cached), 4) if cached else None,
        "fallback_answer_rate": round(sum(row.get("resolution") == "answered" for row in fallbacks) / len(fallbacks), 4) if fallbacks else None,
    }


def current_route():
    return (_active.get() or {}).get("route", "unknown")


def current_provider():
    values = _active.get() or {}
    return values.get("provider") or values.get("search_provider")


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
                **{name: values[name] for name in (
                    "route", "task", "cache", "search_cache", "status", "total_ms", "retrieval_ms", "llm_ms",
                    "first_token_ms", "web_ms", "fallback", "resolution", "provider", "generation_failure",
                ) if name in values},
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
