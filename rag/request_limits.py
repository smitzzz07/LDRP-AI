"""Bound authenticated inference and upload bursts per backend worker."""

from collections import OrderedDict
from threading import Lock
from time import monotonic

from fastapi import HTTPException

from rag.retrieval_cache import setting


class RequestLimits:
    def __init__(self):
        self.windows = OrderedDict()
        self.lock = Lock()

    def check(self, user_id, lane):
        limit = setting(f"LDRP_{lane.upper()}_PER_MINUTE", 6 if lane == "upload" else 24, 600)
        if not limit:
            return
        now = monotonic()
        key = (user_id, lane)
        with self.lock:
            while self.windows and next(iter(self.windows.values()))[0] <= now:
                self.windows.popitem(last=False)
            expires, count = self.windows.get(key, (now + 60, 0))
            if count >= limit:
                raise HTTPException(429, "Too many requests. Please try again shortly.",
                                    headers={"Retry-After": str(max(1, int(expires - now) + 1))})
            self.windows[key] = (expires, count + 1)
            while len(self.windows) > 8192:
                self.windows.popitem(last=False)


request_limits = RequestLimits()
