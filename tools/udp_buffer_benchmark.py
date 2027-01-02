# -*- coding: utf-8 -*-
"""Công cụ đo kiểm và đối soát bộ đệm nhận Syslog UDP (N42-32 - BE1).

Dùng để chạy đo Trước/Sau với các mức SO_RCVBUF và queue_size khác nhau trên lab Linux
(hoặc kiểm tra cục bộ trên Windows), đối soát ID gửi/nhận, phân biệt mất ở tầng OS
với loại do đầy hàng đợi và xuất bảng kết quả Markdown/JSON.
"""

import argparse
import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import socket
import sys
import time
from typing import Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.receiver.server import (  # noqa: E402
    DEFAULT_QUEUE_SIZE,
    DEFAULT_SO_RCVBUF,
    SyslogReceiverServer,
    expected_min_rcvbuf_readback,
)

SEQ_PATTERN = re.compile(rb"run=(\S+)\s+seq=(\d+)\s+ts_ns=(\d+)")
PROC_RMEM_MAX = Path("/proc/sys/net/core/rmem_max")
PROC_RMEM_DEFAULT = Path("/proc/sys/net/core/rmem_default")
PROC_NET_SNMP = Path("/proc/net/snmp")


@dataclass(frozen=True)
class ReconcileSummary:
    """Kết quả đối soát ID gửi/nhận của một lượt đo."""

    unique_ids_received: int
    missing_ids_count: int
    duplicate_ids_count: int
    unparsed_payloads: int


@dataclass
class BenchmarkRunResult:
    """Số liệu tổng hợp cho một cấu hình đo (N42-32)."""

    label: str
    platform: str
    rmem_max: Optional[int]
    rmem_default: Optional[int]
    requested_so_rcvbuf: int
    actual_so_rcvbuf: Optional[int]
    expected_min_readback: int
    buffer_capped_by_os: bool
    queue_size: int
    queue_max_depth: int
    rate_target_pps: int
    read_pause_ms: float
    sent_count: int
    send_errors: int
    udp_received_total: int
    udp_enqueued_total: int
    udp_truncated_total: int
    udp_queue_full_drops: int
    udp_handoff_drops: int
    udp_dropped_empty: int
    udp_errors: int
    udp_socket_errors: int
    estimated_pre_app_drops: int
    os_rcvbuf_errors_delta: Optional[int]
    os_in_errors_delta: Optional[int]
    unique_ids_received: int
    missing_ids_count: int
    duplicate_ids_count: int
    unparsed_payloads: int
    elapsed_sec: float
    throughput_pps: float
    cpu_time_sec: float
    latency_p50_ms: Optional[float]
    latency_p95_ms: Optional[float]
    latency_max_ms: Optional[float]


def _read_proc_int(path: Path) -> Optional[int]:
    try:
        return int(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def read_linux_udp_snmp_counters(snmp_path: Path = PROC_NET_SNMP) -> Optional[Dict[str, int]]:
    """Đọc các bộ đếm UDP từ /proc/net/snmp trên Linux (nếu khả dụng)."""
    try:
        lines = snmp_path.read_text(encoding="ascii").splitlines()
    except OSError:
        return None

    for idx in range(len(lines) - 1):
        if lines[idx].startswith("Udp:") and lines[idx + 1].startswith("Udp:"):
            headers = lines[idx].split()[1:]
            values = lines[idx + 1].split()[1:]
            if len(headers) != len(values):
                return None
            parsed: Dict[str, int] = {}
            for key, val in zip(headers, values):
                try:
                    parsed[key] = int(val)
                except ValueError:
                    continue
            return parsed
    return None


def parse_buffers_arg(raw: str) -> List[int]:
    """Parse danh sách kích thước buffer (bytes) phân tách bởi dấu phẩy."""
    values: List[int] = []
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        val = int(item)
        if val <= 0:
            raise ValueError(f"Kích thước buffer phải lớn hơn 0: {val}")
        values.append(val)
    if not values:
        raise ValueError("Danh sách --buffers không được rỗng")
    return values


def build_tagged_syslog(run_id: str, seq_id: int, ts_ns: int, payload_bytes: int = 0) -> bytes:
    """Tạo gói Syslog RFC 3164 giả lập có nhúng run_id, seq_id và ts_ns để đối soát."""
    base = (
        f"<134>Nov 06 15:00:00 lab-rtr-01 %PKT_INFRA-LINK-3-UPDOWN: run={run_id} seq={seq_id} ts_ns={ts_ns}"
    ).encode("ascii")
    if payload_bytes > len(base) + 1:
        padding_len = payload_bytes - len(base) - 1
        return base + b" " + (b"X" * padding_len)
    return base


def reconcile_received_ids(
    expected_count: int,
    observed_ids: List[int],
    unparsed_count: int = 0,
    expected_ids: Optional[Iterable[int]] = None,
) -> ReconcileSummary:
    """Đối soát danh sách seq_id đã nhận với tập expected_ids (hoặc [0, expected_count) nếu không truyền)."""
    valid_ids = set(expected_ids) if expected_ids is not None else None
    seen = set()
    duplicates = 0
    unexpected = 0
    for seq_id in observed_ids:
        is_expected = (seq_id in valid_ids) if valid_ids is not None else (0 <= seq_id < expected_count)
        if is_expected:
            if seq_id in seen:
                duplicates += 1
            else:
                seen.add(seq_id)
        else:
            unexpected += 1

    total_expected = len(valid_ids) if valid_ids is not None else expected_count
    missing = max(0, total_expected - len(seen))
    return ReconcileSummary(
        unique_ids_received=len(seen),
        missing_ids_count=missing,
        duplicate_ids_count=duplicates,
        unparsed_payloads=unparsed_count + unexpected,
    )


def _percentile(sorted_values: List[float], ratio: float) -> Optional[float]:
    if not sorted_values:
        return None
    idx = min(len(sorted_values) - 1, max(0, int(round((len(sorted_values) - 1) * ratio))))
    return round(sorted_values[idx], 3)


def _send_burst_sync(
    host: str,
    port: int,
    run_id: str,
    count: int,
    rate_pps: int,
    payload_bytes: int,
) -> Tuple[List[int], int]:
    """Gửi tuần tự count gói UDP có gắn seq_id từ socket sender và trả về danh sách ID gửi thành công."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
        except OSError:
            pass

        target = (host, port)
        sent_ids: List[int] = []
        errors = 0
        start = time.perf_counter()
        interval = (1.0 / rate_pps) if rate_pps > 0 else 0.0

        for seq_id in range(count):
            payload = build_tagged_syslog(
                run_id=run_id,
                seq_id=seq_id,
                ts_ns=time.time_ns(),
                payload_bytes=payload_bytes,
            )
            try:
                sock.sendto(payload, target)
                sent_ids.append(seq_id)
            except OSError:
                errors += 1

            if interval > 0.0:
                target_elapsed = (seq_id + 1) * interval
                sleep_sec = target_elapsed - (time.perf_counter() - start)
                if sleep_sec > 0.001:
                    time.sleep(sleep_sec)

        return sent_ids, errors
    finally:
        sock.close()


def validate_benchmark_options(
    *,
    queue_size: int,
    count: int,
    rate_pps: int,
    payload_bytes: int,
    consumer_delay_ms: float,
    drain_timeout_sec: float,
    read_pause_ms: float = 0.0,
) -> None:
    """Kiểm tra tính hợp lệ của toàn bộ tham số đo (chặn số âm, bool, NaN, Inf)."""
    for name, val, min_val in (
        ("queue-size", queue_size, 1),
        ("count", count, 1),
        ("rate", rate_pps, 0),
        ("payload-bytes", payload_bytes, 0),
    ):
        if type(val) is not int or val < min_val:
            raise ValueError(f"{name} phải là số nguyên >= {min_val}, nhận được: {val!r}")

    for name, val in (
        ("consumer-delay-ms", consumer_delay_ms),
        ("drain-timeout", drain_timeout_sec),
        ("read-pause-ms", read_pause_ms),
    ):
        if isinstance(val, bool) or not math.isfinite(val) or val < 0.0:
            raise ValueError(f"{name} phải là số hữu hạn >= 0, nhận được: {val!r}")


async def _run_sender_with_optional_read_pause(
    *,
    server: SyslogReceiverServer,
    run_id: str,
    count: int,
    rate_pps: int,
    payload_bytes: int,
    read_pause_ms: float,
) -> Tuple[List[int], int]:
    """Chạy sender trên thread nền, tùy chọn tạm dừng đọc socket để dồn gói vào SO_RCVBUF của OS."""
    loop = asyncio.get_running_loop()
    if read_pause_ms <= 0.0 or server.transport is None:
        return await loop.run_in_executor(
            None,
            _send_burst_sync,
            "127.0.0.1",
            server.bound_port,
            run_id,
            count,
            rate_pps,
            payload_bytes,
        )

    pause_sec = read_pause_ms / 1000.0
    transport = server.transport
    paused = False
    try:
        transport.pause_reading()
        paused = True
    except NotImplementedError:
        paused = False

    send_future = loop.run_in_executor(
        None,
        _send_burst_sync,
        "127.0.0.1",
        server.bound_port,
        run_id,
        count,
        rate_pps,
        payload_bytes,
    )

    if paused:
        try:
            await asyncio.sleep(pause_sec)
        finally:
            transport.resume_reading()
    else:
        # Windows ProactorEventLoop chưa hỗ trợ pause_reading(); tạm giữ loop ngắn để OS dồn SO_RCVBUF.
        time.sleep(pause_sec)

    return await send_future


async def run_single_benchmark(
    *,
    label: str,
    so_rcvbuf: int,
    queue_size: int,
    count: int,
    rate_pps: int,
    payload_bytes: int,
    consumer_delay_ms: float,
    drain_timeout_sec: float,
    read_pause_ms: float = 0.0,
) -> BenchmarkRunResult:
    """Chạy một lượt đo hoàn chỉnh với một mức SO_RCVBUF xác định."""
    validate_benchmark_options(
        queue_size=queue_size,
        count=count,
        rate_pps=rate_pps,
        payload_bytes=payload_bytes,
        consumer_delay_ms=consumer_delay_ms,
        drain_timeout_sec=drain_timeout_sec,
        read_pause_ms=read_pause_ms,
    )
    run_id = f"b{so_rcvbuf}"
    rmem_max = _read_proc_int(PROC_RMEM_MAX)
    rmem_default = _read_proc_int(PROC_RMEM_DEFAULT)
    snmp_before = read_linux_udp_snmp_counters()

    server = SyslogReceiverServer(
        host="127.0.0.1",
        port=0,
        queue_size=queue_size,
        so_rcvbuf=so_rcvbuf,
    )
    await server.start()

    observed_ids: List[int] = []
    latencies_ms: List[float] = []
    unparsed = 0
    queue_max_depth = 0
    sending_done = asyncio.Event()
    delay_sec = max(0.0, consumer_delay_ms / 1000.0)

    async def _consume() -> None:
        nonlocal unparsed, queue_max_depth
        while not (sending_done.is_set() and server.queue.empty()):
            current_depth = server.queue.qsize()
            if current_depth > queue_max_depth:
                queue_max_depth = current_depth
            try:
                event = await asyncio.wait_for(server.queue.get(), timeout=0.05)
            except asyncio.TimeoutError:
                continue

            match = SEQ_PATTERN.search(event.payload)
            if match and match.group(1).decode("ascii", errors="ignore") == run_id:
                observed_ids.append(int(match.group(2)))
                sent_ns = int(match.group(3))
                recv_ns = int(event.received_at.timestamp() * 1_000_000_000)
                latencies_ms.append(max(0.0, (recv_ns - sent_ns) / 1_000_000.0))
            else:
                unparsed += 1

            if delay_sec > 0:
                await asyncio.sleep(delay_sec)

    consumer_task = asyncio.create_task(_consume())
    try:
        wall_start = time.perf_counter()
        cpu_start = time.process_time()

        sent_ids, send_errors = await _run_sender_with_optional_read_pause(
            server=server,
            run_id=run_id,
            count=count,
            rate_pps=rate_pps,
            payload_bytes=payload_bytes,
            read_pause_ms=read_pause_ms,
        )
        sent_count = len(sent_ids)

        # Chờ datagram cuối kịp vào event loop và hoàn tất đẩy sang queue trước khi báo xong gửi
        deadline = time.perf_counter() + drain_timeout_sec
        last_total = -1
        stable_ticks = 0
        while time.perf_counter() < deadline:
            snap = server.metrics.snapshot()
            cur_received = snap["udp_received_total"]
            # Đối soát datagram đã nhận: chỉ tính datagram đi qua begin_datagram(), KHÔNG cộng udp_socket_errors.
            cur_processed = (
                snap["udp_enqueued_total"]
                + snap["udp_queue_full_drops"]
                + snap["udp_handoff_drops"]
                + snap["udp_dropped_empty"]
                + snap["udp_rejected_unregistered_ip"]
                + snap["udp_rejected_disabled_device"]
                + snap["udp_errors"]
            )
            if cur_received >= sent_count and cur_processed >= cur_received:
                break
            if cur_received == last_total and cur_processed >= cur_received:
                stable_ticks += 1
                if stable_ticks >= 4:
                    break
            else:
                stable_ticks = 0
                last_total = cur_received
            await asyncio.sleep(0.05)

        sending_done.set()
        pending_items = server.queue.qsize() + 1
        consumer_wait_timeout = max(5.0, drain_timeout_sec + pending_items * delay_sec + 5.0)
        await asyncio.wait_for(consumer_task, timeout=consumer_wait_timeout)

        elapsed = max(time.perf_counter() - wall_start, 1e-6)
        cpu_elapsed = max(0.0, time.process_time() - cpu_start)
        actual_rcvbuf = server.rcvbuf_size
        expected_min = expected_min_rcvbuf_readback(so_rcvbuf)
        capped = actual_rcvbuf is not None and actual_rcvbuf < expected_min
        snap = server.metrics.snapshot()
    finally:
        if not consumer_task.done():
            consumer_task.cancel()
            try:
                await consumer_task
            except asyncio.CancelledError:
                pass
        await server.stop()

    snmp_after = read_linux_udp_snmp_counters()
    os_rcvbuf_delta: Optional[int] = None
    os_in_delta: Optional[int] = None
    if snmp_before is not None and snmp_after is not None:
        if "RcvbufErrors" in snmp_before and "RcvbufErrors" in snmp_after:
            os_rcvbuf_delta = max(0, snmp_after["RcvbufErrors"] - snmp_before["RcvbufErrors"])
        if "InErrors" in snmp_before and "InErrors" in snmp_after:
            os_in_delta = max(0, snmp_after["InErrors"] - snmp_before["InErrors"])

    reconcile = reconcile_received_ids(sent_count, observed_ids, unparsed_count=unparsed, expected_ids=sent_ids)
    latencies_ms.sort()

    # Phân biệt mất trước bộ nhận với loại do queue đầy hoặc lỗi dữ liệu tại protocol
    pre_app_drops = max(0, sent_count - snap["udp_received_total"])

    return BenchmarkRunResult(
        label=label,
        platform=sys.platform,
        rmem_max=rmem_max,
        rmem_default=rmem_default,
        requested_so_rcvbuf=so_rcvbuf,
        actual_so_rcvbuf=actual_rcvbuf,
        expected_min_readback=expected_min,
        buffer_capped_by_os=capped,
        queue_size=queue_size,
        queue_max_depth=queue_max_depth,
        rate_target_pps=rate_pps,
        read_pause_ms=read_pause_ms,
        sent_count=sent_count,
        send_errors=send_errors,
        udp_received_total=snap["udp_received_total"],
        udp_enqueued_total=snap["udp_enqueued_total"],
        udp_truncated_total=snap["udp_truncated_total"],
        udp_queue_full_drops=snap["udp_queue_full_drops"],
        udp_handoff_drops=snap["udp_handoff_drops"],
        udp_dropped_empty=snap["udp_dropped_empty"],
        udp_errors=snap["udp_errors"],
        udp_socket_errors=snap["udp_socket_errors"],
        estimated_pre_app_drops=pre_app_drops,
        os_rcvbuf_errors_delta=os_rcvbuf_delta,
        os_in_errors_delta=os_in_delta,
        unique_ids_received=reconcile.unique_ids_received,
        missing_ids_count=reconcile.missing_ids_count,
        duplicate_ids_count=reconcile.duplicate_ids_count,
        unparsed_payloads=reconcile.unparsed_payloads,
        elapsed_sec=round(elapsed, 4),
        throughput_pps=round(sent_count / elapsed, 2),
        cpu_time_sec=round(cpu_elapsed, 4),
        latency_p50_ms=_percentile(latencies_ms, 0.50),
        latency_p95_ms=_percentile(latencies_ms, 0.95),
        latency_max_ms=round(latencies_ms[-1], 3) if latencies_ms else None,
    )


def format_markdown_report(
    results: List[BenchmarkRunResult],
    *,
    count: int,
    payload_bytes: int,
    read_pause_ms: float = 0.0,
) -> str:
    """Tạo bảng so sánh Markdown sẵn sàng gắn vào báo cáo/Jira N42-32."""
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    header_cols = [
        "Cấu hình",
        "Requested `SO_RCVBUF`",
        "Actual `SO_RCVBUF`",
        "`rmem_max`",
        "Gửi",
        "Lỗi gửi",
        "App nhận",
        "Vào queue",
        "Rớt trước app (OS)",
        "`RcvbufErrors` Δ",
        "Loại do queue",
        "Loại cầu nối",
        "Lỗi xử lý",
        "Lỗi socket",
        "Thiếu ID",
        "Trùng ID",
        "Queue max",
        "p95 (ms)",
        "CPU (s)",
    ]
    align_cols = ["---"] + ["---:"] * (len(header_cols) - 1)
    pause_note = f" | **Tạm dừng đọc socket (`--read-pause-ms`):** {read_pause_ms:.1f} ms" if read_pause_ms > 0 else ""
    lines = [
        "# Báo cáo đo và điều chỉnh bộ đệm UDP (N42-32)",
        "",
        f"- **Thời điểm chạy:** {now_utc}",
        f"- **Platform:** `{sys.platform}`",
        (
            f"- **Số gói mỗi lượt:** {count} | **Kích thước payload mục tiêu:** "
            f"{payload_bytes or 'mặc định (~95 bytes)'}{pause_note}"
        ),
        "",
        "| " + " | ".join(header_cols) + " |",
        "| " + " | ".join(align_cols) + " |",
    ]
    for r in results:
        rmem = str(r.rmem_max) if r.rmem_max is not None else "N/A"
        actual = str(r.actual_so_rcvbuf) if r.actual_so_rcvbuf is not None else "N/A"
        os_err = str(r.os_rcvbuf_errors_delta) if r.os_rcvbuf_errors_delta is not None else "N/A"
        p95 = f"{r.latency_p95_ms:.3f}" if r.latency_p95_ms is not None else "N/A"
        lines.append(
            f"| {r.label} | {r.requested_so_rcvbuf} | {actual} | {rmem} | "
            f"{r.sent_count} | {r.send_errors} | {r.udp_received_total} | {r.udp_enqueued_total} | "
            f"{r.estimated_pre_app_drops} | {os_err} | {r.udp_queue_full_drops} | "
            f"{r.udp_handoff_drops} | {r.udp_errors} | {r.udp_socket_errors} | "
            f"{r.missing_ids_count} | {r.duplicate_ids_count} | {r.queue_max_depth} | "
            f"{p95} | {r.cpu_time_sec:.4f} |"
        )
    lines.extend(
        [
            "",
            "## Giới hạn quan sát của phép đo",
            (
                "- Phép đo mặc định chạy qua loopback `127.0.0.1` trong cùng tiến trình để đối soát `seq_id` và "
                "độ trễ; khi đo nghiệm thu trên lab Linux cần chạy giữa sender tách biệt "
                "(hoặc `tools/generator.py` / router ảo `N42-72`) và receiver."
            ),
            (
                "- `RcvbufErrors Δ` trên `/proc/net/snmp` là bộ đếm toàn host Linux, "
                "có thể bị ảnh hưởng nếu có tiến trình UDP khác chạy song song."
            ),
            (
                "- `estimated_pre_app_drops = sent_count - udp_received_total` (mất trước khi vào `DatagramProtocol`), "
                "tách biệt với `udp_queue_full_drops` (loại do đầy hàng đợi `asyncio.Queue`) và "
                "`udp_handoff_drops` (loại tại cầu nối trung gian trên Windows khi loop chính chậm)."
            ),
            (
                "- `udp_socket_errors` (từ `error_received`/`connection_lost`) được hiển thị riêng ở cột "
                "`Lỗi socket` và không cộng vào số liệu đối soát datagram "
                "(`udp_received_total == udp_enqueued_total + drops/rejects + udp_errors`)."
            ),
        ]
    )
    return "\n".join(lines) + "\n"


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Đo kiểm và đối soát bộ đệm UDP cho N42-32.")
    parser.add_argument(
        "--buffers",
        default=f"262144,{DEFAULT_SO_RCVBUF},8388608",
        help="Danh sách SO_RCVBUF (bytes) cách nhau bởi dấu phẩy (mặc định: 256KiB,4MiB,8MiB).",
    )
    parser.add_argument("--queue-size", type=int, default=DEFAULT_QUEUE_SIZE, help="Kích thước queue receiver.")
    parser.add_argument("--count", type=int, default=2000, help="Số gói gửi mỗi lượt đo.")
    parser.add_argument("--rate", type=int, default=0, help="Tốc độ mục tiêu (pps). 0 = burst tối đa.")
    parser.add_argument("--payload-bytes", type=int, default=0, help="Độ dài tối thiểu của payload (0 = mặc định).")
    parser.add_argument("--consumer-delay-ms", type=float, default=0.0, help="Độ trễ giả lập ở consumer (ms).")
    parser.add_argument(
        "--read-pause-ms",
        type=float,
        default=0.0,
        help="Tạm dừng đọc socket khi phát burst (ms) để kiểm chứng tràn SO_RCVBUF ở tầng OS.",
    )
    parser.add_argument("--drain-timeout", type=float, default=1.5, help="Thời gian chờ hút gói cuối (giây).")
    parser.add_argument("--output-md", type=Path, default=None, help="Đường dẫn lưu báo cáo Markdown.")
    parser.add_argument("--output-json", type=Path, default=None, help="Đường dẫn lưu số liệu JSON.")
    return parser


async def _async_main(args: argparse.Namespace) -> int:
    buffers = parse_buffers_arg(args.buffers)
    validate_benchmark_options(
        queue_size=args.queue_size,
        count=args.count,
        rate_pps=args.rate,
        payload_bytes=args.payload_bytes,
        consumer_delay_ms=args.consumer_delay_ms,
        drain_timeout_sec=args.drain_timeout,
        read_pause_ms=args.read_pause_ms,
    )

    results: List[BenchmarkRunResult] = []
    for idx, buf_size in enumerate(buffers, start=1):
        res = await run_single_benchmark(
            label=f"Run-{idx} ({buf_size // 1024} KiB)",
            so_rcvbuf=buf_size,
            queue_size=args.queue_size,
            count=args.count,
            rate_pps=args.rate,
            payload_bytes=args.payload_bytes,
            consumer_delay_ms=args.consumer_delay_ms,
            drain_timeout_sec=args.drain_timeout,
            read_pause_ms=args.read_pause_ms,
        )
        results.append(res)

    md_report = format_markdown_report(
        results,
        count=args.count,
        payload_bytes=args.payload_bytes,
        read_pause_ms=args.read_pause_ms,
    )
    print(md_report)

    if args.output_md:
        args.output_md.parent.mkdir(parents=True, exist_ok=True)
        args.output_md.write_text(md_report, encoding="utf-8")
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "platform": sys.platform,
            "count": args.count,
            "rate_pps": args.rate,
            "queue_size": args.queue_size,
            "read_pause_ms": args.read_pause_ms,
            "runs": [asdict(r) for r in results],
        }
        args.output_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    if any(r.sent_count == 0 for r in results):
        print("Lỗi: Toàn bộ gói tin gửi thất bại (sent_count=0); kiểm tra payload-bytes hoặc socket.", file=sys.stderr)
        return 1
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        parse_buffers_arg(args.buffers)
        validate_benchmark_options(
            queue_size=args.queue_size,
            count=args.count,
            rate_pps=args.rate,
            payload_bytes=args.payload_bytes,
            consumer_delay_ms=args.consumer_delay_ms,
            drain_timeout_sec=args.drain_timeout,
            read_pause_ms=args.read_pause_ms,
        )
        return asyncio.run(_async_main(args))
    except ValueError as err:
        print(f"Tham số không hợp lệ: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
