"""Measure bounded LinkFlap cache allocations and pure window evaluation latency.

Run with ``python -m tools.benchmark_link_flap_engine``. This excludes DB,
ingress, normalization, scheduling, alert commits and UI delivery.
"""

import argparse
import gc
import json
import platform
import statistics
import time
import tracemalloc
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.services.sliding_window import GroupKey, Observation, evaluate_link_flap_window
from app.workers.correlation import Checkpoint, CorrelationWorker

T0 = datetime(2026, 12, 7, tzinfo=timezone.utc)


def percentile(values: list[int], fraction: float) -> int:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(len(ordered) * fraction + 0.999999) - 1))]


def measure(*, groups: int, observations_per_group: int, iterations: int) -> dict[str, object]:
    if groups < 1000 or observations_per_group < 2 or iterations < 100:
        raise ValueError("measure at least 1,000 groups, 2 observations per group and 100 evaluations")
    worker = CorrelationWorker(None, max_cache_groups=groups)
    samples: list[dict[str, int]] = []
    sample_counts = sorted({0, groups // 10, groups // 2, groups})
    gc.collect()
    tracemalloc.start()
    baseline_bytes = tracemalloc.get_traced_memory()[0]
    samples.append({"groups": 0, "observations": 0, "traced_bytes": 0})
    for group_number in range(1, groups + 1):
        group = GroupKey("interface_link_flap", 1, "1", "live", UUID(int=group_number), "Gi0/0")
        observations = tuple(
            Observation(
                group,
                UUID(int=group_number * (observations_per_group + 1) + index),
                T0 + timedelta(seconds=index),
                "UP" if index % 2 == 0 else "DOWN",
                T0 + timedelta(seconds=index + 1),
            )
            for index in range(observations_per_group)
        )
        worker._publish_cache(group, Checkpoint(1, observations, True))
        if group_number in sample_counts:
            gc.collect()
            current_bytes = tracemalloc.get_traced_memory()[0]
            samples.append(
                {
                    "groups": group_number,
                    "observations": worker.cache_stats()["observations"],
                    "traced_bytes": current_bytes - baseline_bytes,
                }
            )
    tracemalloc.stop()

    last_checkpoint = worker.cache[group]
    window = list(last_checkpoint.observations)
    as_of = window[-1].event_time

    def evaluate() -> None:
        evaluate_link_flap_window(
            window,
            group_key=group,
            as_of=as_of,
            window_seconds=60,
            min_transitions=5,
            history_complete=True,
        )

    for _ in range(100):
        evaluate()
    latencies: list[int] = []
    start = time.perf_counter_ns()
    for _ in range(iterations):
        before = time.perf_counter_ns()
        evaluate()
        latencies.append(time.perf_counter_ns() - before)
    elapsed_seconds = (time.perf_counter_ns() - start) / 1_000_000_000
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "groups": groups,
        "observations_per_group": observations_per_group,
        "cache": worker.cache_stats(),
        "memory_samples": samples,
        "window_evaluation": {
            "iterations": iterations,
            "p50_us": round(statistics.median(latencies) / 1000, 2),
            "p95_us": round(percentile(latencies, 0.95) / 1000, 2),
            "p99_us": round(percentile(latencies, 0.99) / 1000, 2),
            "throughput_per_second": round(iterations / elapsed_seconds, 2),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--groups", type=int, default=1000)
    parser.add_argument("--observations-per-group", type=int, default=122)
    parser.add_argument("--iterations", type=int, default=2000)
    args = parser.parse_args()
    print(json.dumps(measure(**vars(args)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
