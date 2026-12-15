"""BGP rule-only acceptance load; source time and certified coverage are simulated."""

import argparse
import ctypes
import hashlib
import json
import os
import platform
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from time import perf_counter, process_time

from app.handlers.bgp_peer_down import BgpPeerDownHandler
from app.services.bgp_runtime import BgpRuntime
from tests.test_bgp_peer_down_core import BASE, GROUP, context, event


def peak_rss_bytes():
    if os.name != "nt":
        import resource

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)

    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("faults", ctypes.c_ulong)] + [
            (key, ctypes.c_size_t)
            for key in ("peak", "working", "peak_paged", "paged", "peak_nonpaged", "nonpaged", "page", "peak_page")
        ]

    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    if not ctypes.windll.psapi.GetProcessMemoryInfo(
        ctypes.c_void_p(kernel.GetCurrentProcess()), ctypes.byref(counters), counters.cb
    ):
        raise OSError("cannot measure process peak working set")
    return counters.peak


def scenario(pattern, recovery_after, *, sessions=1000, cycles=10):
    """Merge all sessions in source order; events precede timers at equal time."""
    if pattern not in ("steady", "burst") or recovery_after not in (29, 30, 31):
        raise ValueError("unsupported acceptance scenario")
    wall, cpu = perf_counter(), process_time()
    runtime = BgpRuntime(BgpPeerDownHandler())
    contexts, states, work = [], [], []
    for index in range(sessions):
        peer = f"10.{index // 256}.{index % 256}.1"
        values = tuple((key, peer if key == "peer_ip" else value) for key, value in GROUP.values)
        ctx = replace(context(0), group_key=replace(GROUP, values=values))
        contexts.append(ctx)
        states.append(runtime.handler.initialize(ctx))
        for cycle in range(cycles):
            start = cycle * 60 + (index * 20 / sessions if pattern == "steady" else 0)
            for offset, signal, slot in ((0, "DOWN", 1), (10, "DOWN", 2), (recovery_after, "ESTABLISHED", 3)):
                incoming = event(start + offset, signal, index * cycles * 3 + cycle * 3 + slot)
                incoming = incoming.model_copy(update={"fields": dict(incoming.fields, peer_ip=peer)})
                work.append((incoming.event_time, 0, index, slot, incoming))
                if slot == 2:
                    work.append((incoming.event_time, 0, index, slot, incoming))  # Exact delivery retry.
            work.append((BASE + timedelta(seconds=start + 30), 1, index, 0, None))
    work.sort(key=lambda item: item[:4])
    counts = {key: 0 for key in ("activations", "recoveries", "observations", "delivery_retries", "timers", "rebuilds")}
    seen, activation_keys = set(), set()
    max_refs = max_waiting = 0
    waiting = 0
    for instant, priority, index, _, incoming in work:
        before = states[index]
        ctx = replace(contexts[index], source_cutoff=instant, now_utc=instant)
        execution = runtime.evaluate(before, ctx, event=incoming, clock_verified=True)
        assert execution.evaluation_status == "READY", execution.reason_code
        assert not execution.correction
        states[index] = execution.state
        waiting += (execution.state.phase == "WAITING") - (before.phase == "WAITING")
        max_waiting = max(max_waiting, waiting)
        max_refs = max(max_refs, len(execution.state.observations) + len(execution.state.supporting_reasons))
        if priority:
            counts["timers"] += 1
        else:
            key = (incoming.event_id, incoming.received_at)
            if key in seen:
                counts["delivery_retries"] += 1
                assert not execution.facts
            else:
                seen.add(key)
                counts["observations"] += 1
        for fact in execution.facts:
            if fact.decision == "ACTIVATE" and fact.role == "trigger":
                assert fact.effective_at == execution.state.started_at + timedelta(seconds=30)
                key = (index, fact.effective_at)
                assert key not in activation_keys
                activation_keys.add(key)
                counts["activations"] += 1
                assert len(fact.evidence) == 2
            elif fact.decision == "RECOVER":
                assert incoming is not None and fact.effective_at == incoming.event_time
                counts["recoveries"] += 1
    expected = sessions * cycles if recovery_after == 31 else 0
    assert counts["activations"] == counts["recoveries"] == expected
    assert counts["observations"] == sessions * cycles * 3
    assert counts["delivery_retries"] == counts["timers"] == sessions * cycles
    assert all(state.phase == "ESTABLISHED" and state.deadline is None for state in states)
    assert all(state.qualified_episode_count == (cycles if expected else 0) for state in states)
    assert all(state.down_report_count == 2 for state in states)
    assert waiting == 0 and max_waiting == sessions
    # Every final checkpoint must survive typed serialization without losing its facts.
    assert all(type(state).model_validate_json(state.model_dump_json()) == state for state in states)
    return dict(
        pattern=pattern,
        recovery_after_seconds=recovery_after,
        sessions=sessions,
        source_seconds=cycles * 60,
        expected_activations=expected,
        **counts,
        false_positives=0,
        false_negatives=0,
        pending_candidates=waiting,
        maximum_waiting_candidates=max_waiting,
        maximum_cached_refs_per_group=max_refs,
        wall_seconds=round(perf_counter() - wall, 3),
        cpu_seconds=round(process_time() - cpu, 3),
        process_peak_rss_bytes=peak_rss_bytes(),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("docs/evidence/N42-65/bgp-load-py312.json"))
    args = parser.parse_args()
    results = []
    for pattern in ("steady", "burst"):
        for boundary in (29, 30, 31):
            result = scenario(pattern, boundary)
            results.append(result)
            print(json.dumps(result), flush=True)
    files = ("app/handlers/bgp_peer_down.py", "app/services/bgp_runtime.py", __file__)
    report = {
        "scope": "offline real rule/runtime; normalized events and simulated certified coverage; no DB/parser/UI SLA",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "source_sha256": {str(file): hashlib.sha256(Path(file).read_bytes()).hexdigest() for file in files},
        "results": results,
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
