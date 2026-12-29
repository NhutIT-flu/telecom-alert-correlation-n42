"""Pipeline readiness & ingestion counters endpoint (N42-111 · FR-12 · NFR-08 · TC-HLT-001..004)."""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.api.ingest import ingest_metrics as default_ingest_metrics, ingest_queue as default_ingest_queue
from app.pipeline.contracts import ingress_raw, ingress_route

router = APIRouter(tags=["Health"])

_ALLOWED_ERROR_FIELDS = ("type", "stage", "code")
_DISPATCHER_METADATA: Dict[str, Any] = {
    "mode": "separate_process",
    "component": "correlation",
    "probe_command": "python -m app.workers.rule_health",
    "measured_in_api_process": False,
}


def _sanitize_last_error(last_error: Any) -> Optional[Dict[str, Any]]:
    """Allowlist last_error fields so secrets, DSNs, or stack traces are never exposed (TC-HLT-003)."""
    if not isinstance(last_error, dict):
        return None
    sanitized: Dict[str, Any] = {}
    for key in _ALLOWED_ERROR_FIELDS:
        value = last_error.get(key)
        if value is None or isinstance(value, (str, int, bool)):
            sanitized[key] = value
    return sanitized or None


def _file_tailer_metrics_snapshot(file_tailer: Any) -> Dict[str, int]:
    metrics = getattr(file_tailer, "metrics", None)
    if metrics is None:
        return {}
    return {
        "total_lines_read": int(getattr(metrics, "total_lines_read", 0)),
        "lines_forwarded": int(getattr(metrics, "lines_forwarded", 0)),
        "total_bytes_read": int(getattr(metrics, "total_bytes_read", 0)),
        "incomplete_lines_buffered": int(getattr(metrics, "incomplete_lines_buffered", 0)),
        "rotations_detected": int(getattr(metrics, "rotations_detected", 0)),
        "dropped_lines": int(getattr(metrics, "dropped_lines", 0)),
        "oversized_lines_dropped": int(getattr(metrics, "oversized_lines_dropped", 0)),
        "backpressure_pauses": int(getattr(metrics, "backpressure_pauses", 0)),
        "open_failures": int(getattr(metrics, "open_failures", 0)),
    }


def _count_pending_from_queue(
    active_queue: Any,
    *,
    file_tailer_enabled: bool,
    receiver: Any,
) -> Dict[str, int]:
    """Đếm số mục đang chờ theo đúng tuyến khi NormalizationRuntime không bật."""
    if hasattr(active_queue, "pending_by_route_snapshot"):
        counts = active_queue.pending_by_route_snapshot()
    else:
        counts = {"udp": 0, "rest": 0, "file_import": 0, "file_tailer": 0}
        raw_items = list(getattr(active_queue, "_queue", ()))
        for item in raw_items:
            route = ingress_route(item)
            if route == "file_tailer" and not file_tailer_enabled and ingress_raw(item).channel == "file":
                route = "file_import"
            counts[route] = counts.get(route, 0) + 1
    if receiver is not None and getattr(receiver, "queue", None) is not active_queue:
        counts["udp"] = counts.get("udp", 0) + int(receiver.queue.qsize())
    return counts


def _build_receive_and_routes(
    request: Request,
    pending_by_route: Dict[str, int],
) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    receiver = getattr(request.app.state, "syslog_receiver", None)
    file_tailer = getattr(request.app.state, "file_tailer", None)
    batch_writer = getattr(request.app.state, "batch_writer", None)
    http_metrics = getattr(request.app.state, "ingest_metrics", default_ingest_metrics)

    udp_counters = receiver.metrics.snapshot() if receiver is not None else None
    rest_counters = http_metrics.snapshot() if http_metrics is not None else {}
    tailer_counters = _file_tailer_metrics_snapshot(file_tailer) if file_tailer is not None else None

    # Chỉ cộng các datagram thực sự bị từ chối/rớt; không cộng lỗi socket/lỗi kết nối (udp_socket_errors, udp_errors).
    udp_rejected = (
        udp_counters["udp_dropped_empty"]
        + udp_counters["udp_queue_full_drops"]
        + udp_counters["udp_handoff_drops"]
        + udp_counters["udp_rejected_unregistered_ip"]
        + udp_counters["udp_rejected_disabled_device"]
        if udp_counters is not None
        else 0
    )
    rest_rejected = (
        rest_counters.get("ingest_queue_full_total", 0)
        + rest_counters.get("ingest_rejected_payload_too_large_total", 0)
        + rest_counters.get("ingest_rejected_unavailable_total", 0)
        + rest_counters.get("ingest_rejected_rate_limited_total", 0)
        + rest_counters.get("ingest_rejected_auth_total", 0)
        + rest_counters.get("ingest_rejected_validation_total", 0)
    )
    import_lines_rejected = rest_counters.get("import_lines_failed_total", 0)
    import_requests_rejected = rest_counters.get("import_requests_rejected_total", 0)
    # FileTailerMetrics.dropped_lines đã bao gồm oversized_lines_dropped (chỉ tính 1 lần mỗi dòng).
    tailer_rejected = tailer_counters["dropped_lines"] if tailer_counters is not None else 0
    tailer_oversized_dropped = tailer_counters["oversized_lines_dropped"] if tailer_counters is not None else 0

    receive_layer: Dict[str, Any] = {
        "udp": udp_counters,
        "rest": {
            "ingest_requests_total": rest_counters.get("ingest_requests_total", 0),
            "ingest_accepted_total": rest_counters.get("ingest_accepted_total", 0),
            "ingest_queue_full_total": rest_counters.get("ingest_queue_full_total", 0),
            "ingest_rejected_payload_too_large_total": rest_counters.get("ingest_rejected_payload_too_large_total", 0),
            "ingest_rejected_unavailable_total": rest_counters.get("ingest_rejected_unavailable_total", 0),
            "ingest_rejected_rate_limited_total": rest_counters.get("ingest_rejected_rate_limited_total", 0),
            "ingest_rejected_auth_total": rest_counters.get("ingest_rejected_auth_total", 0),
            "ingest_rejected_validation_total": rest_counters.get("ingest_rejected_validation_total", 0),
        },
        "file_import": {
            "import_requests_total": rest_counters.get("import_requests_total", 0),
            "import_requests_rejected_total": import_requests_rejected,
            "import_rejected_rate_limited_total": rest_counters.get("import_rejected_rate_limited_total", 0),
            "import_lines_total": rest_counters.get("import_lines_total", 0),
            "import_lines_accepted_total": rest_counters.get("import_lines_accepted_total", 0),
            "import_lines_failed_total": import_lines_rejected,
        },
        "file_tailer": tailer_counters,
    }

    routes: Dict[str, Any] = {
        "udp": {
            "enabled": receiver is not None,
            "accepted": udp_counters["udp_enqueued_total"] if udp_counters is not None else 0,
            "pending": int(pending_by_route.get("udp", 0)),
            "rejected": udp_rejected,
            "socket_errors": udp_counters.get("udp_socket_errors", 0) if udp_counters is not None else 0,
            "processing_errors": udp_counters.get("udp_errors", 0) if udp_counters is not None else 0,
        },
        "rest": {
            "enabled": True,
            "accepted": rest_counters.get("ingest_accepted_total", 0),
            "pending": int(pending_by_route.get("rest", 0)),
            "rejected": rest_rejected,
        },
        "file_import": {
            "enabled": True,
            "accepted": rest_counters.get("import_lines_accepted_total", 0),
            "pending": int(pending_by_route.get("file_import", 0)),
            "rejected": import_lines_rejected + import_requests_rejected,
            "rejected_lines": import_lines_rejected,
            "rejected_requests": import_requests_rejected,
        },
        "file_tailer": {
            "enabled": file_tailer is not None,
            "accepted": tailer_counters["lines_forwarded"] if tailer_counters is not None else 0,
            "pending": int(pending_by_route.get("file_tailer", 0)),
            "rejected": tailer_rejected,
            "oversized_lines_dropped": tailer_oversized_dropped,
        },
    }

    components: Dict[str, Any] = {
        "udp_receiver": {
            "enabled": receiver is not None,
            "status": ("running" if receiver.is_running else "stopped") if receiver is not None else "disabled",
        },
        "file_tailer": {
            "enabled": file_tailer is not None,
            "status": ("running" if file_tailer.is_running else "stopped") if file_tailer is not None else "disabled",
        },
        "batch_writer": {
            "enabled": batch_writer is not None,
            "status": (
                ("running" if getattr(batch_writer, "is_running", False) else "stopped")
                if batch_writer is not None
                else "disabled"
            ),
        },
    }

    return receive_layer, routes, components


@router.get("/pipeline/health")
async def pipeline_health(request: Request):
    runtime = getattr(request.app.state, "normalization_runtime", None)
    if runtime is None:
        receiver = getattr(request.app.state, "syslog_receiver", None)
        file_tailer = getattr(request.app.state, "file_tailer", None)
        batch_writer = getattr(request.app.state, "batch_writer", None)
        active_queue = getattr(request.app.state, "ingest_queue", default_ingest_queue)
        queue_depth = active_queue.qsize()
        queue_maxsize = active_queue.maxsize
        ingest_queue_full = queue_maxsize > 0 and queue_depth >= queue_maxsize
        udp_separate = receiver is not None and getattr(receiver, "queue", None) is not active_queue
        udp_queue_depth = receiver.queue.qsize() if udp_separate else 0
        udp_queue_maxsize = receiver.queue.maxsize if udp_separate else 0
        udp_queue_full = udp_separate and udp_queue_maxsize > 0 and udp_queue_depth >= udp_queue_maxsize
        queue_full = ingest_queue_full or udp_queue_full
        effective_depth = queue_depth + udp_queue_depth
        effective_maxsize = queue_maxsize + udp_queue_maxsize
        pending_by_route = _count_pending_from_queue(
            active_queue,
            file_tailer_enabled=file_tailer is not None,
            receiver=receiver,
        )
        receive_layer, routes, components = _build_receive_and_routes(request, pending_by_route)
        components["normalization_runtime"] = {"enabled": False, "status": "disabled"}

        unready_reasons: List[str] = ["NORMALIZATION_DISABLED"]
        if (receiver is not None and not receiver.is_running) or (
            file_tailer is not None and not file_tailer.is_running
        ):
            unready_reasons.append("PRODUCER_UNHEALTHY")
        if batch_writer is not None and not getattr(batch_writer, "is_running", False):
            unready_reasons.append("BATCH_WRITER_STOPPED")
        if queue_full:
            unready_reasons.append("QUEUE_FULL")

        total_pending = sum(pending_by_route.values())
        payload = {
            "state": "disabled",
            "ready": False,
            "unready_reasons": unready_reasons,
            "components": components,
            "layers": {
                "receive": receive_layer,
                "queue": {
                    "depth": effective_depth,
                    "maxsize": effective_maxsize,
                    "pending": total_pending,
                    "full": queue_full,
                    "utilization_pct": (
                        round((effective_depth / effective_maxsize) * 100.0, 2) if effective_maxsize > 0 else 0.0
                    ),
                },
                "raw": None,
                "event": None,
                "dispatcher": dict(_DISPATCHER_METADATA),
            },
            "routes": routes,
        }
        return JSONResponse(payload, status_code=503)

    snapshot = dict(runtime.snapshot())
    snapshot["last_error"] = _sanitize_last_error(snapshot.get("last_error"))

    queue_depth = int(snapshot.get("queue_depth", 0))
    queue_maxsize = int(snapshot.get("queue_maxsize", getattr(runtime.queue, "maxsize", 0)))
    pending_uncommitted = int(snapshot.get("pending_uncommitted", queue_depth))
    pending_by_route = snapshot.get("pending_by_route") or {}
    queue_full = queue_maxsize > 0 and queue_depth >= queue_maxsize

    registry = snapshot.get("device_registry")
    registry_healthy = registry is None or registry.get("status") == "fresh"
    producers_alive = bool(snapshot.get("producers_alive", True))
    recovery_complete = bool(snapshot.get("recovery_complete", True))

    unready_reasons = []
    runtime_state = str(snapshot.get("state", "unknown"))
    effective_runtime_status = runtime_state
    if runtime_state != "running":
        unready_reasons.append(f"NORMALIZATION_{runtime_state.upper()}")
    elif not recovery_complete:
        unready_reasons.append("NORMALIZATION_STARTING")
        effective_runtime_status = "starting"
        snapshot["state"] = "starting"
    if not registry_healthy:
        unready_reasons.append("DEVICE_REGISTRY_STALE")
    if not producers_alive:
        unready_reasons.append("PRODUCER_UNHEALTHY")
    if queue_full:
        unready_reasons.append("QUEUE_FULL")

    ready = len(unready_reasons) == 0
    if not ready and snapshot["state"] == "running":
        snapshot["state"] = "degraded"

    receive_layer, routes, components = _build_receive_and_routes(request, pending_by_route)
    components["normalization_runtime"] = {"enabled": True, "status": effective_runtime_status}
    if registry is not None:
        components["device_registry"] = {"enabled": True, "status": registry.get("status", "unknown")}

    normalized_success = int(snapshot.get("normalized_success", 0))
    normalized_partial = int(snapshot.get("normalized_partial", 0))
    normalized_failed = int(snapshot.get("normalized_failed", 0))

    snapshot["ready"] = ready
    snapshot["unready_reasons"] = unready_reasons
    snapshot["components"] = components
    snapshot["layers"] = {
        "receive": receive_layer,
        "queue": {
            "depth": queue_depth,
            "maxsize": queue_maxsize,
            "pending": pending_uncommitted,
            "full": queue_full,
            "utilization_pct": round((queue_depth / queue_maxsize) * 100.0, 2) if queue_maxsize > 0 else 0.0,
        },
        "raw": {
            "committed": int(snapshot.get("raw_committed", 0)),
            "shutdown_uncommitted": int(snapshot.get("shutdown_uncommitted", 0)),
        },
        "event": {
            "normalized_success": normalized_success,
            "normalized_partial": normalized_partial,
            "normalized_failed": normalized_failed,
            "persisted_total": normalized_success + normalized_partial,
            "db_retries": int(snapshot.get("db_retries", 0)),
        },
        "dispatcher": dict(_DISPATCHER_METADATA),
    }
    snapshot["routes"] = routes

    return JSONResponse(snapshot, status_code=200 if ready else 503)
