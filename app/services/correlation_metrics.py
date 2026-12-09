"""Bounded worker metrics and a point-in-time read of durable scope totals."""

import bisect
import os
import time
from collections import Counter
from pathlib import Path

BUCKET_SECONDS = (0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0)


def process_memory():
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class MemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("page_faults", wintypes.DWORD),
                ("peak_rss", ctypes.c_size_t),
                ("rss", ctypes.c_size_t),
                *[
                    (name, ctypes.c_size_t)
                    for name in ("peak_paged", "paged", "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")
                ],
            ]

        counters = MemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        read = kernel32.K32GetProcessMemoryInfo
        read.argtypes = (wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD)
        read.restype = wintypes.BOOL
        if read(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return {"rss_bytes": counters.rss, "peak_rss_bytes": counters.peak_rss}
    elif Path("/proc/self/status").is_file():
        names = {"VmRSS": "rss_bytes", "VmHWM": "peak_rss_bytes"}
        return {
            names[label]: int(value.split()[0]) * 1024
            for line in Path("/proc/self/status").read_text().splitlines()
            for label, _, value in [line.partition(":")]
            if label in names
        }
    return {"rss_bytes": None, "peak_rss_bytes": None}


class CorrelationMetrics:
    def __init__(self):
        self.counts = Counter()
        self.revision_errors = Counter()
        self.batch_buckets = [0] * (len(BUCKET_SECONDS) + 1)
        self.batch_max_seconds = 0.0
        self.started = time.monotonic()
        self.cpu_started = time.process_time()
        self.thread_cpu_seconds = 0.0

    def error(self, rule_id):
        key = rule_id or "engine"
        if key not in self.revision_errors and len(self.revision_errors) >= 64:
            key = "other"
        self.revision_errors[key] += 1

    def batch(self, duration):
        self.batch_buckets[bisect.bisect_left(BUCKET_SECONDS, duration)] += 1
        self.batch_max_seconds = max(self.batch_max_seconds, duration)

    def snapshot(self, store, worker):
        with store.connection, store.connection.cursor() as cursor:
            cursor.execute(
                """SELECT
                     (SELECT jsonb_build_object('input',count(*),
                         'processed',count(*) FILTER (WHERE correlation_status='processed'),
                         'pending',count(*) FILTER (WHERE correlation_status='pending'),
                         'failed',count(*) FILTER (WHERE correlation_status='failed'),
                         'oldest_pending_seconds',
                          EXTRACT(EPOCH FROM statement_timestamp()-min(received_at)
                             FILTER (WHERE correlation_status='pending')))
                      FROM events WHERE correlation_scope=%s AND normalization_status IN ('success','partial')),
                     (SELECT jsonb_build_object('groups',count(*),
                         'observations',COALESCE(sum(jsonb_array_length(state_payload->'observations')),0),
                         'payload_bytes',COALESCE(sum(pg_column_size(state_payload)),0))
                      FROM rule_group_states WHERE correlation_scope=%s),
                     (SELECT jsonb_build_object('status',status,'inflight',details ? 'inflight',
                         'failure_code',details->'inflight'->>'failure_code')
                      FROM pipeline_runtime_status WHERE component='correlation' AND correlation_scope=%s),
                     pg_database_size(current_database())""",
                (store.scope, store.scope, store.scope),
            )
            source, checkpoint, health, database_bytes = cursor.fetchone()
        elapsed = time.monotonic() - self.started
        return {
            "scope": store.scope,
            "elapsed_seconds": elapsed,
            "worker": dict(self.counts),
            "rates_since_worker_start": {
                "evaluated_attempts_per_second": self.counts["events_evaluated_attempts"] / elapsed,
                "committed_per_second": self.counts["events_committed"] / elapsed,
            },
            "revision_errors": dict(self.revision_errors),
            "committed_batch_seconds": {
                "upper_bounds": BUCKET_SECONDS,
                "counts_including_overflow": self.batch_buckets.copy(),
                "max": self.batch_max_seconds,
            },
            "durable": source,
            "runtime": health,
            "cache": worker.cache_stats(),
            "checkpoint": checkpoint,
            "database_bytes": database_bytes,
            "process_cpu_seconds": time.process_time() - self.cpu_started,
            "poll_thread_cpu_seconds": self.thread_cpu_seconds,
            **process_memory(),
        }
