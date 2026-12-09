"""Bounded process-local caches for public query work."""

import os
import re
from collections import OrderedDict
from concurrent.futures import Future
from hashlib import sha256
from threading import Lock
from time import monotonic

from rag.performance import record


_PRIVATE = re.compile(r"\b(?:my|mine|our|password|otp|secret|roll number|private|api key|access token|account)\b|@", re.I)


def public_query_key(question):
    if not question or len(question) > 1200 or "\n" in question or _PRIVATE.search(question):
        return None
    # Preserve spelling and punctuation used by exact course-code selectors.
    normalized = " ".join(question.lower().split())
    return sha256(normalized.encode("utf-8")).digest()


def setting(name, default, maximum):
    try:
        return min(maximum, max(0, int(os.getenv(name, default))))
    except ValueError:
        return default


class RetrievalCache:
    def __init__(self, label, capacity, ttl):
        self.label, self.capacity, self.ttl = label, capacity, ttl
        self.entries = OrderedDict()
        self.in_flight = {}
        self.lock = Lock()

    def compute(self, key, factory, *, cache_if=None):
        if key is None or not self.capacity or not self.ttl:
            record(self.label, "bypass")
            return factory()
        with self.lock:
            entry = self.entries.pop(key, None)
            if entry is not None and entry[0] > monotonic():
                self.entries[key] = entry
                record(self.label, "hit")
                return entry[1]
            future = self.in_flight.get(key)
            owner = future is None
            if owner:
                future = self.in_flight[key] = Future()
        if not owner:
            record(self.label, "coalesced")
            return future.result()
        record(self.label, "miss")
        try:
            value = factory()
            if cache_if is None or cache_if(value):
                with self.lock:
                    self.entries[key] = (monotonic() + self.ttl, value)
                    while len(self.entries) > self.capacity:
                        self.entries.popitem(last=False)
            future.set_result(value)
            return value
        except BaseException as error:
            future.set_exception(error)
            raise
        finally:
            with self.lock:
                self.in_flight.pop(key, None)
