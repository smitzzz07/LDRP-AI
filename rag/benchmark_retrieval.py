"""Measure local retrieval only. Run with python -m rag.benchmark_retrieval."""

import argparse
import ctypes
import json
import math
import re
import statistics
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from pathlib import Path
from time import perf_counter, process_time
from unittest.mock import patch

from dotenv import load_dotenv

from rag import performance, retriever
from rag.conversation import prepare_message, query_route
from rag.knowledge_evidence import detect_gap
from rag.knowledge_pipeline import Enrichment
from rag.knowledge_store import KnowledgeStore


CASES = {
    "MCA fees in LDRP": r"99,000|fee regulatory committee",
    "MBA admission procedure": r"CMAT|ACPC|counsell?ing|registration",
    "Computer Engineering HOD": r"head of department|\bHOD\b",
    "LDRP placement details": r"recruit|placed|placements?|\bLPA\b",
    "Hostel fees": r"\bhostel\b",
    "Academic calendar": r"holidays?|academic calendar|vacation",
    "Explain Python": "",
    "Hi": "",
}
STAGES = {
    "keyword_score": "keyword_ms", "source_relevance_boost": "ranking_metadata_ms",
    "make_candidate": "rerank_candidates_ms", "build_context": "context_ms",
    "detect_query_intent": "retrieval_intent_ms",
}


def summary(values):
    ordered = sorted(values)
    return {"mean": round(statistics.mean(values), 3), "median": round(statistics.median(values), 3),
            "p95": round(ordered[math.ceil(len(ordered) * .95) - 1], 3)} if values else {}


def memory_mib():
    if not hasattr(ctypes, "windll"):
        return {}
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("peak", "working", "peak_pool", "pool", "peak_nonpaged",
                                                 "nonpaged", "page", "peak_page")]

    counters = Counters()
    counters.size = ctypes.sizeof(counters)
    process = ctypes.windll.kernel32.GetCurrentProcess
    process.restype = wintypes.HANDLE
    measure = ctypes.windll.psapi.GetProcessMemoryInfo
    measure.argtypes = (wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD)
    if measure(process(), ctypes.byref(counters), counters.size):
        return {"working_set": round(counters.working / 2**20, 1), "peak_working_set": round(counters.peak / 2**20, 1)}
    return {}


def timed(function, stage):
    @wraps(function)
    def run(*args, **kwargs):
        with performance.measure(stage):
            return function(*args, **kwargs)
    return run


def probe(service, message):
    phases = {}
    token = performance._active.set(phases)
    start = perf_counter()
    try:
        with performance.measure("preprocess_ms"):
            question, casual = prepare_message(message)
        with performance.measure("intent_ms"):
            gap = detect_gap(question) if not casual else None
            local = not casual and (gap or query_route(question) == "institutional")
        if not local:
            return {"route": "casual" if casual else "general", "ids": [], "anchor": None, "phases": phases}
        with performance.measure("snapshot_ms"):
            knowledge = service.snapshot(retriever.get_knowledge_base())
        with performance.measure("metadata_ms"):
            rows = service.covered_rows(gap, knowledge) if gap else []
        evidence = None
        if not rows and (not gap or gap.category != "fees"):
            evidence = retriever.prepare_institutional(question, knowledge)
            with performance.measure("metadata_ms"):
                rows = service.covered_rows(gap, knowledge, evidence.get("evidence", []) if evidence else []) if gap else []
        audit_rows = rows or (evidence or {}).get("evidence", [])
        ids = [row.get("chunk_id") for row in rows] if rows else [item["chunk_id"] for item in (evidence or {}).get("sources", [])]
        anchor = any(re.search(CASES[message], row["text"], re.I) for row in audit_rows)
        return {"route": "local", "ids": ids, "anchor": anchor, "verified": bool(rows), "phases": phases}
    finally:
        phases["total_ms"] = (perf_counter() - start) * 1000
        performance._active.reset(token)


def main():
    load_dotenv(retriever.BASE_DIR / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=12)
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory, patch.multiple(retriever, **{
        name: timed(getattr(retriever, name), stage) for name, stage in STAGES.items()
    }):
        service = Enrichment(KnowledgeStore(Path(directory) / "bench.db"))
        print("Benchmark loaded", flush=True)
        cold = probe(service, "MBA admission procedure")
        cpu = process_time()
        wall = perf_counter()
        warm = {case: [probe(service, case) for _ in range(arguments.rounds)] for case in CASES}
        wall = (perf_counter() - wall) * 1000
        cpu = (process_time() - cpu) * 1000
        local = [item for samples in warm.values() for item in samples if item["route"] == "local"]
        phases = {key: summary([item["phases"][key] for item in local if key in item["phases"]])
                  for key in sorted({key for item in local for key in item["phases"] if key.endswith("_ms")})}
        samples = [case for case in CASES if warm[case][0]["route"] == "local"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            started = perf_counter()
            concurrent = list(pool.map(lambda text: probe(service, text), samples * 4))
            concurrent_wall = (perf_counter() - started) * 1000
        result = {"cold": cold, "warm": phases, "per_case": {case: {
            **{key: val for key, val in items[0].items() if key != "phases"},
            "latency": summary([item["phases"]["total_ms"] for item in items]),
        } for case, items in warm.items()}, "cpu_ms": round(cpu, 2), "wall_ms": round(wall, 2),
            "working_set_mib": memory_mib(), "concurrent": {"requests": len(concurrent), "wall_ms": round(concurrent_wall, 2),
                                                           **summary([item["phases"]["total_ms"] for item in concurrent])}}
        result["caches"] = {name: dict(Counter(item["phases"][name] for item in local if name in item["phases"]))
                            for name in ("retrieval_cache", "query_embedding_cache")}
        result["cache_hit_latency"] = summary([item["phases"]["total_ms"] for item in local
                                                if item["phases"].get("retrieval_cache") == "hit"])
        from rag.embedding_model import _queries

        top = {}
        with patch.object(retriever._plans, "capacity", 0), patch.object(_queries, "capacity", 0):
            started = process_time()
            uncached = [probe(service, case) for case in CASES for _ in range(arguments.rounds)]
            result["uncached_cpu_ms"] = round((process_time() - started) * 1000, 2)
            uncached = [item for item in uncached if item["route"] == "local"]
            result["uncached"] = {key: summary([item["phases"][key] for item in uncached if key in item["phases"]])
                                 for key in sorted({key for item in uncached for key in item["phases"] if key.endswith("_ms")})}
            for k in (3, 5, 10):
                inputs = ("MBA admission procedure", "Computer Engineering HOD", "LDRP placement details",
                          "Hostel fees", "Academic calendar")
                with patch.object(retriever, "TOP_K", k):
                    plans = [probe(service, query) for query in inputs]
                top[k] = {"anchors": sum(item["anchor"] for item in plans), "sources": sum(len(item["ids"]) for item in plans),
                          "latency": summary([item["phases"]["total_ms"] for item in plans])}
        result["top_k"] = top
        data = json.dumps(result, indent=2)
        if arguments.output:
            arguments.output.write_text(data, encoding="utf-8")
        print(data)


if __name__ == "__main__":
    main()
