import asyncio
from datetime import datetime, timezone
import logging
from pathlib import Path
import socket
import threading
import time
import pytest

from app.models.raw_event import RawEvent
from app.receiver.consumer import RawEventQueueConsumer, normalize_raw_event, parse_source_timezone
from app.receiver.metrics import ReceiverMetrics
from app.receiver.protocol import DEFAULT_MAX_UDP_PAYLOAD_BYTES, SyslogUDPProtocol
from app.receiver.server import SyslogReceiverServer, expected_min_rcvbuf_readback
from app.services.cisco_parser import CiscoNormalizer
from app.services.juniper_parser import JuniperNormalizer
from tools import udp_buffer_benchmark as bench


def send_udp_datagram(payload: bytes, port: int, host: str = "127.0.0.1") -> None:
    """Hàm phụ trợ gửi datagram UDP trong kiểm thử."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(payload, (host, port))
    finally:
        sock.close()


@pytest.fixture
async def receiver_server():
    """Khởi tạo và giải phóng SyslogReceiverServer trên port động (port=0)."""
    server = SyslogReceiverServer(host="127.0.0.1", port=0, queue_size=1000)
    await server.start()
    try:
        yield server
    finally:
        await server.stop()


class TestUDPIngestion:
    """Bộ kiểm thử đơn vị cho Module M1 - Syslog UDP Ingestion (BE1 - N42-13)."""

    async def test_tc_ing_001_valid_rfc3164(self, receiver_server: SyslogReceiverServer):
        """TC-ING-001: Tiếp nhận Syslog UDP RFC 3164 chuẩn xác."""
        payload = (
            b"<134>Nov 06 15:00:00 sw-core-01 %LINK-3-UPDOWN: " b"Interface GigabitEthernet0/1, changed state to down"
        )
        send_udp_datagram(payload, receiver_server.bound_port)

        event: RawEvent = await asyncio.wait_for(receiver_server.queue.get(), timeout=2.0)

        assert event.payload == payload
        assert event.source_ip == "127.0.0.1"
        assert event.channel == "udp"
        assert event.received_at.tzinfo == timezone.utc
        assert receiver_server.metrics.udp_received_total == 1
        assert receiver_server.metrics.udp_dropped_empty == 0

    async def test_tc_ing_002_empty_payload_dropped(self, receiver_server: SyslogReceiverServer):
        """TC-ING-002: Kiểm tra biên dưới - Datagram 0 byte (BVA-01) bị drop, không crash."""
        assert receiver_server.protocol is not None

        # Kiểm tra logic xử lý datagram rỗng tại Protocol
        receiver_server.protocol.datagram_received(b"", ("127.0.0.1", 5514))

        assert receiver_server.queue.empty() is True
        assert receiver_server.metrics.udp_received_total == 1
        assert receiver_server.metrics.udp_dropped_empty == 1
        assert receiver_server.is_running is True

        # Gửi datagram rỗng qua mạng thật (kể cả trên Windows ProactorEventLoop) xác nhận nhận & drop đúng
        send_udp_datagram(b"", receiver_server.bound_port)
        deadline = asyncio.get_running_loop().time() + 1.0
        while receiver_server.metrics.udp_received_total < 2 and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.01)

        assert receiver_server.is_running is True
        assert receiver_server.queue.empty() is True
        assert receiver_server.metrics.udp_received_total == 2
        assert receiver_server.metrics.udp_dropped_empty == 2
        assert receiver_server.metrics.udp_enqueued_total == 0

    async def test_n42_35_empty_datagram_then_valid_syslog_over_real_udp_socket(
        self, receiver_server: SyslogReceiverServer
    ):
        """N42-35: Gửi b'' rồi Cisco IOS XR qua socket UDP thật -> 2 nhận, 1 drop rỗng, 1 enqueued."""
        ios_xr_msg = (
            b"LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
            b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
        )
        send_udp_datagram(b"", receiver_server.bound_port)
        send_udp_datagram(ios_xr_msg, receiver_server.bound_port)

        raw_ev: RawEvent = await asyncio.wait_for(receiver_server.queue.get(), timeout=2.0)
        assert raw_ev.payload == ios_xr_msg
        assert receiver_server.queue.empty() is True

        parsed = normalize_raw_event(raw_ev)
        assert parsed.vendor == "cisco"
        assert parsed.parse_status == "parsed"

        snap = receiver_server.metrics.snapshot()
        assert snap["udp_received_total"] == 2
        assert snap["udp_dropped_empty"] == 1
        assert snap["udp_enqueued_total"] == 1
        assert snap["udp_queue_full_drops"] == 0
        assert snap["udp_errors"] == 0

    async def test_n42_35_fastapi_lifespan_counts_empty_udp_datagram(self, monkeypatch):
        """N42-35: FastAPI lifespan với cấu hình mặc định nhận và đếm đúng datagram UDP 0 byte."""
        from app.main import app

        monkeypatch.setenv("N42_UDP_PORT", "0")
        monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")

        valid_syslog = (
            b"LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
            b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
        )
        async with app.router.lifespan_context(app):
            receiver = app.state.syslog_receiver
            send_udp_datagram(b"", receiver.bound_port)
            send_udp_datagram(valid_syslog, receiver.bound_port)

            raw_ev: RawEvent = await asyncio.wait_for(receiver.queue.get(), timeout=2.0)
            assert raw_ev.payload == valid_syslog
            assert receiver.metrics.udp_received_total == 2
            assert receiver.metrics.udp_dropped_empty == 1
            assert receiver.metrics.udp_enqueued_total == 1

    async def test_tc_ing_003_single_byte_payload(self, receiver_server: SyslogReceiverServer):
        """TC-ING-003: Kiểm tra biên 1 byte - Ký tự cực tiểu được tiếp nhận an toàn."""
        payload = b"X"
        send_udp_datagram(payload, receiver_server.bound_port)

        event: RawEvent = await asyncio.wait_for(receiver_server.queue.get(), timeout=2.0)

        assert event.payload == payload
        assert event.channel == "udp"
        assert receiver_server.metrics.udp_received_total == 1
        assert receiver_server.metrics.udp_dropped_empty == 0

    async def test_tc_ing_004_max_buffer_8192(self, receiver_server: SyslogReceiverServer):
        """TC-ING-004: Kiểm tra biên tối đa bộ đệm 8192 bytes được lưu trọn vẹn."""
        header = b"<134>Nov 06 15:00:00 sw-test %SYS-5-CONFIG: "
        padding = b"A" * (8192 - len(header))
        payload = header + padding
        assert len(payload) == 8192

        send_udp_datagram(payload, receiver_server.bound_port)

        event: RawEvent = await asyncio.wait_for(receiver_server.queue.get(), timeout=2.0)

        assert len(event.payload) == 8192
        assert event.payload == payload
        assert event.payload_truncated is False
        assert event.original_payload_size is None
        assert receiver_server.metrics.udp_truncated_total == 0

    async def test_tc_ing_005_oversized_8193_truncated_with_metadata(
        self, receiver_server: SyslogReceiverServer, caplog
    ):
        """TC-ING-005: Gói 8193 bytes (B+1) bị cắt về 8192 bytes, gắn cờ payload_truncated và không parse nhầm."""
        header = b"<134>Nov 06 15:00:00 sw-test %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down "
        payload = header + (b"A" * (8193 - len(header)))
        assert len(payload) == 8193

        with caplog.at_level(logging.WARNING, logger="app.receiver.protocol"):
            send_udp_datagram(payload, receiver_server.bound_port)
            event: RawEvent = await asyncio.wait_for(receiver_server.queue.get(), timeout=2.0)

        assert len(event.payload) == DEFAULT_MAX_UDP_PAYLOAD_BYTES
        assert event.payload == payload[:DEFAULT_MAX_UDP_PAYLOAD_BYTES]
        assert event.payload_truncated is True
        assert event.original_payload_size == 8193
        assert receiver_server.metrics.udp_received_total == 1
        assert receiver_server.metrics.udp_enqueued_total == 1
        assert receiver_server.metrics.udp_truncated_total == 1
        assert any("original_bytes=8193" in rec.message for rec in caplog.records)

        # Đảm bảo tầng parser không diễn giải phần bị cắt như bản ghi hợp lệ
        parsed = CiscoNormalizer().parse(event)
        assert parsed.parse_status == "fallback"
        assert parsed.parse_error == "payload_truncated"

    async def test_tc_ing_006_valid_rfc5424(self, receiver_server: SyslogReceiverServer):
        """TC-ING-006: Tiếp nhận Syslog định dạng RFC 5424 (Structured Syslog)."""
        payload = (
            b"<165>1 2026-11-06T15:05:00.123Z router-edge-01 rsyslogd 1234 ID47 "
            b'[exampleSDID@32473 iut="3" eventSource="Application"] BOMAn application event'
        )
        send_udp_datagram(payload, receiver_server.bound_port)

        event: RawEvent = await asyncio.wait_for(receiver_server.queue.get(), timeout=2.0)

        assert event.payload == payload
        assert event.channel == "udp"

    async def test_tc_ing_014_burst_500_packets(self, receiver_server: SyslogReceiverServer):
        """TC-ING-014: Kiểm tra khả năng chịu tải burst 500 gói trong thời gian ngắn."""
        total_packets = 500
        for i in range(total_packets):
            payload = f"<134>Nov 06 15:00:00 sw-burst %TEST-5-BURST: Packet {i}".encode("utf-8")
            send_udp_datagram(payload, receiver_server.bound_port)

        received_events = []
        for _ in range(total_packets):
            event = await asyncio.wait_for(receiver_server.queue.get(), timeout=5.0)
            received_events.append(event)

        assert len(received_events) == total_packets
        assert receiver_server.metrics.udp_received_total == total_packets
        assert receiver_server.metrics.udp_queue_full_drops == 0

    async def test_tc_ing_015_unicode_vietnamese(self, receiver_server: SyslogReceiverServer):
        """TC-ING-015: Tiếp nhận ký tự Unicode Tiếng Việt trong Syslog message."""
        log_text = "<134>Nov 06 15:15:00 thiet-bi-hcm %USER-5-LOGIN: Nguoi dung QuanTri dang nhap thanh cong"
        payload = log_text.encode("utf-8")

        send_udp_datagram(payload, receiver_server.bound_port)

        event: RawEvent = await asyncio.wait_for(receiver_server.queue.get(), timeout=2.0)

        assert event.payload.decode("utf-8") == log_text

    async def test_queue_full_handling(self):
        """Kiểm tra chính sách khi hàng đợi đầy (QueueFull) - Drop an toàn và tăng counter."""
        small_queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=3)
        metrics = ReceiverMetrics()
        server = SyslogReceiverServer(
            host="127.0.0.1",
            port=0,
            queue=small_queue,
            metrics=metrics,
        )
        await server.start()
        try:
            # Lấp đầy 3 chỗ của queue trước, sau đó gửi tiếp 2 gói để kiểm tra chính xác QueueFull
            for i in range(3):
                send_udp_datagram(f"packet-{i}".encode(), server.bound_port)
            deadline = asyncio.get_running_loop().time() + 1.0
            while small_queue.qsize() < 3 and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.01)

            for i in range(3, 5):
                send_udp_datagram(f"packet-{i}".encode(), server.bound_port)
            await asyncio.sleep(0.05)

            assert small_queue.qsize() == 3
            assert metrics.udp_received_total == 5
            assert metrics.udp_queue_full_drops == 2
            assert metrics.udp_handoff_drops == 0
        finally:
            await server.stop()

    async def test_server_lifecycle(self):
        """Kiểm tra vòng đời server: start -> is_running -> stop."""
        server = SyslogReceiverServer(host="127.0.0.1", port=0)
        assert server.is_running is False

        await server.start()
        assert server.is_running is True

        await server.stop()
        assert server.is_running is False

    async def test_so_rcvbuf_configured_minimum_4mb(self, receiver_server: SyslogReceiverServer):
        """Kiểm tra cấu hình SO_RCVBUF tối thiểu 4MB (DoD N42-13, NFR-03 & TDD v2 Mục 2.1)."""
        assert receiver_server.so_rcvbuf == 4 * 1024 * 1024
        assert receiver_server.rcvbuf_size is not None
        # Trên Windows: đạt trọn vẹn 4MB (4194304). Trên Linux CI runner: chạm trần rmem_max của OS (2097152).
        assert receiver_server.rcvbuf_size >= 2 * 1024 * 1024

    async def test_fastapi_lifespan_manages_udp_receiver(self, monkeypatch):
        """Kiểm tra FastAPI Lifespan tự động khởi động và giải phóng UDP Receiver (DoD N42-13)."""
        from app.main import app

        # Sử dụng port động (port=0) để tránh xung đột cổng 5514 trong môi trường kiểm thử
        monkeypatch.setenv("N42_UDP_PORT", "0")
        monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")

        async with app.router.lifespan_context(app):
            assert hasattr(app.state, "syslog_receiver")
            receiver = app.state.syslog_receiver
            assert receiver is not None
            assert receiver.is_running is True
            assert receiver.bound_port > 0

            # Gửi gói tin thử nghiệm qua socket vừa được Lifespan mở
            payload = b"<134>Nov 06 15:00:00 lifespan-host %SYS-5-TEST: Lifespan verification"
            send_udp_datagram(payload, receiver.bound_port)

            event: RawEvent = await asyncio.wait_for(receiver.queue.get(), timeout=2.0)
            assert event.payload == payload
            assert event.source_ip == "127.0.0.1"

        # Khi thoát lifespan context, socket phải được đóng an toàn (Graceful Shutdown)
        assert receiver.is_running is False

    async def test_metrics_track_enqueued_and_reset(self, receiver_server: SyslogReceiverServer):
        """N42-32: Kiểm tra udp_enqueued_total tách bạch với dropped_empty và queue_full_drops."""
        payload = b"<134>Nov 06 15:00:00 sw-01 %SYS-5-TEST: enqueue metric"
        assert receiver_server.protocol is not None

        receiver_server.protocol.datagram_received(b"", ("127.0.0.1", 5514))
        receiver_server.protocol.datagram_received(payload, ("127.0.0.1", 5514))

        snap = receiver_server.metrics.snapshot()
        assert snap["udp_received_total"] == 2
        assert snap["udp_enqueued_total"] == 1
        assert snap["udp_dropped_empty"] == 1
        assert snap["udp_queue_full_drops"] == 0

        status = receiver_server.status_snapshot()
        assert status["queue_depth"] == 1
        assert status["requested_so_rcvbuf"] == receiver_server.so_rcvbuf

        receiver_server.metrics.reset()
        assert all(val == 0 for val in receiver_server.metrics.snapshot().values())

    def test_server_validates_positive_config(self):
        """N42-32: Từ chối cấu hình queue_size <= 0, so_rcvbuf < 0 hoặc max_payload_bytes <= 0."""
        with pytest.raises(ValueError, match="queue_size"):
            SyslogReceiverServer(host="127.0.0.1", port=0, queue_size=0)
        with pytest.raises(ValueError, match="so_rcvbuf"):
            SyslogReceiverServer(host="127.0.0.1", port=0, so_rcvbuf=-1)
        with pytest.raises(ValueError, match="max_payload_bytes"):
            SyslogReceiverServer(host="127.0.0.1", port=0, max_payload_bytes=0)

    async def test_fastapi_lifespan_reads_max_payload_bytes_env(self, monkeypatch):
        """N42-32: FastAPI Lifespan đọc cấu hình N42_UDP_MAX_PAYLOAD_BYTES từ env."""
        from app.main import app

        monkeypatch.setenv("N42_UDP_PORT", "0")
        monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
        monkeypatch.setenv("N42_UDP_MAX_PAYLOAD_BYTES", "4096")

        async with app.router.lifespan_context(app):
            receiver = app.state.syslog_receiver
            assert receiver.max_payload_bytes == 4096
            assert receiver.status_snapshot()["max_payload_bytes"] == 4096

    async def test_server_warns_when_os_caps_rcvbuf(self, monkeypatch, caplog):
        """N42-32: Ghi nhận WARNING khi kernel cấp SO_RCVBUF thấp hơn ngưỡng kỳ vọng."""
        requested = 8 * 1024 * 1024
        server = SyslogReceiverServer(host="127.0.0.1", port=0, so_rcvbuf=requested)
        capped_value = expected_min_rcvbuf_readback(requested) // 2
        monkeypatch.setattr(SyslogReceiverServer, "rcvbuf_size", property(lambda self: capped_value))

        with caplog.at_level(logging.WARNING, logger="app.receiver.server"):
            await server.start()
        try:
            assert any("OS capped SO_RCVBUF" in rec.message for rec in caplog.records)
        finally:
            await server.stop()

    async def test_fastapi_lifespan_reads_udp_buffer_and_queue_env(self, monkeypatch):
        """N42-32: FastAPI Lifespan nhận N42_UDP_SO_RCVBUF và N42_UDP_QUEUE_SIZE từ env."""
        from app.main import app

        monkeypatch.setenv("N42_UDP_PORT", "0")
        monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
        monkeypatch.setenv("N42_UDP_SO_RCVBUF", "1048576")
        monkeypatch.setenv("N42_UDP_QUEUE_SIZE", "2500")

        async with app.router.lifespan_context(app):
            receiver = app.state.syslog_receiver
            assert receiver.so_rcvbuf == 1048576
            assert receiver.queue_size == 2500
            assert receiver.queue.maxsize == 2500

    async def test_fastapi_lifespan_rejects_invalid_udp_buffer_env(self, monkeypatch):
        """N42-32: Báo ValueError rõ ràng nếu N42_UDP_SO_RCVBUF không hợp lệ."""
        from app.main import app

        monkeypatch.setenv("N42_UDP_PORT", "0")
        monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
        monkeypatch.setenv("N42_UDP_SO_RCVBUF", "-1")

        with pytest.raises(ValueError, match="N42_UDP_SO_RCVBUF"):
            async with app.router.lifespan_context(app):
                pass

    def test_benchmark_reconcile_and_snmp_parser(self, tmp_path: Path):
        """N42-32: Kiểm tra đối soát ID thiếu/trùng và đọc bộ đếm /proc/net/snmp."""
        summary = bench.reconcile_received_ids(5, [0, 1, 1, 3, 4], unparsed_count=0)
        assert summary.unique_ids_received == 4
        assert summary.missing_ids_count == 1
        assert summary.duplicate_ids_count == 1

        snmp_file = tmp_path / "snmp"
        snmp_file.write_text(
            "Ip: Forwarding DefaultTTL\nIp: 1 64\n"
            "Udp: InDatagrams NoPorts InErrors OutDatagrams RcvbufErrors\n"
            "Udp: 1000 2 5 900 3\n",
            encoding="ascii",
        )
        counters = bench.read_linux_udp_snmp_counters(snmp_file)
        assert counters is not None
        assert counters["InDatagrams"] == 1000
        assert counters["RcvbufErrors"] == 3
        assert counters["InErrors"] == 5

    async def test_benchmark_single_run_end_to_end(self):
        """N42-32: Chạy thử benchmark cỡ nhỏ và kiểm tra báo cáo Markdown."""
        result = await bench.run_single_benchmark(
            label="Test-256K",
            so_rcvbuf=262144,
            queue_size=500,
            count=25,
            rate_pps=0,
            payload_bytes=0,
            consumer_delay_ms=0.0,
            drain_timeout_sec=1.5,
        )
        assert result.sent_count == 25
        assert result.send_errors == 0
        assert result.udp_received_total == 25
        assert result.udp_enqueued_total == 25
        assert result.missing_ids_count == 0
        assert result.duplicate_ids_count == 0

        report = bench.format_markdown_report([result], count=25, payload_bytes=0)
        assert "Test-256K" in report
        assert "Requested `SO_RCVBUF`" in report

    async def test_truncated_small_threshold_never_parsed_as_full(self):
        """Mục 1 (N42-32): Dù max_payload_bytes < 2048, gói bị cắt vẫn không được parse nhầm."""
        server = SyslogReceiverServer(host="127.0.0.1", port=0, max_payload_bytes=120)
        await server.start()
        try:
            cisco_msg = (
                b"LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
                b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down " + b"X" * 100
            )
            send_udp_datagram(cisco_msg, server.bound_port)
            ev = await asyncio.wait_for(server.queue.get(), timeout=2.0)

            assert len(ev.payload) == 120
            assert ev.payload_truncated is True

            cisco = CiscoNormalizer()
            juniper = JuniperNormalizer()
            assert cisco.can_parse(ev) is False
            assert juniper.can_parse(ev) is False

            parsed_cisco = cisco.parse(ev)
            assert parsed_cisco.parse_status == "fallback"
            assert parsed_cisco.parse_error == "payload_truncated"

            parsed_juniper = juniper.parse(ev)
            assert parsed_juniper.parse_status == "fallback"
            assert parsed_juniper.parse_error == "payload_truncated"

            parsed_pipeline = normalize_raw_event(ev)
            assert parsed_pipeline.parse_status == "fallback"
            assert parsed_pipeline.parse_error == "payload_truncated"
        finally:
            await server.stop()

    async def test_udp_queue_consumer_normalizes_and_invokes_handler(self):
        """Mục 2 (N42-32): RawEventQueueConsumer rút queue, chuẩn hóa Cisco IOS XR và gọi handler."""
        server = SyslogReceiverServer(host="127.0.0.1", port=0)
        handled = []

        async def _collect(raw, event):
            handled.append((raw, event))

        consumer = RawEventQueueConsumer(queue=server.queue, handler=_collect)
        await server.start()
        await consumer.start()
        try:
            ios_xr_down = (
                b"LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
                b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
            )
            send_udp_datagram(ios_xr_down, server.bound_port)

            deadline = asyncio.get_running_loop().time() + 2.0
            while not handled and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.02)

            assert len(handled) == 1
            raw_ev, alert_ev = handled[0]
            assert raw_ev.channel == "udp"
            assert alert_ev.vendor == "cisco"
            assert alert_ev.parse_status == "parsed"
            assert getattr(alert_ev, "interface", None) == "TenGigE0/1/0/4"
            assert getattr(alert_ev, "state", None) == "DOWN"
            assert consumer.metrics.snapshot() == {
                "consumed_total": 1,
                "parsed_total": 1,
                "fallback_total": 0,
                "handler_errors": 0,
            }
        finally:
            await consumer.stop()
            await server.stop()

    async def test_fastapi_lifespan_enables_udp_log_consumer(self, monkeypatch, caplog):
        """Mục 2 (N42-32): FastAPI Lifespan bật N42_ENABLE_UDP_CONSUMER để log bản tin N42-72."""
        from app.main import app

        monkeypatch.setenv("N42_UDP_PORT", "0")
        monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
        monkeypatch.setenv("N42_ENABLE_UDP_CONSUMER", "true")

        with caplog.at_level(logging.INFO, logger="app.receiver.consumer"):
            async with app.router.lifespan_context(app):
                receiver = app.state.syslog_receiver
                consumer = app.state.udp_consumer
                assert app.state.udp_queue is receiver.queue
                assert consumer.is_running is True

                ios_xr_up = (
                    b"LC/0/1/CPU0:Nov 13 09:07:10.120 +07: ifmgr[193]: "
                    b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Up"
                )
                send_udp_datagram(ios_xr_up, receiver.bound_port)

                deadline = asyncio.get_running_loop().time() + 2.0
                while consumer.metrics.consumed_total < 1 and asyncio.get_running_loop().time() < deadline:
                    await asyncio.sleep(0.02)

                assert consumer.metrics.consumed_total == 1
                assert any("UDP event consumed" in rec.message and "state=UP" in rec.message for rec in caplog.records)

            assert consumer.is_running is False

    def test_consumer_fallback_preserves_null_pri_for_cisco_and_juniper_errors(self):
        """Review fix: Log Cisco/Juniper lỗi timestamp giữ facility=None, severity=None (không bịa 1, 6)."""
        rec_at = datetime(2026, 11, 13, 10, 0, 0, tzinfo=timezone.utc)
        ios_xr_bad_ts = RawEvent(
            payload=(
                b"LC/0/1/CPU0:Nov 31 09:06:45.781 +07: ifmgr[193]: "
                b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
            ),
            source_ip="10.10.1.1",
            received_at=rec_at,
            channel="udp",
        )
        ev_cisco = normalize_raw_event(ios_xr_bad_ts)
        assert ev_cisco.parse_status == "fallback"
        assert ev_cisco.parse_error == "invalid_timestamp"
        assert ev_cisco.facility is None
        assert ev_cisco.severity is None

        juniper_bad_ts = RawEvent(
            payload=b"Nov 31 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: ifName ge-3/2/4",
            source_ip="10.10.1.2",
            received_at=rec_at,
            channel="udp",
        )
        ev_juniper = normalize_raw_event(juniper_bad_ts)
        assert ev_juniper.parse_status == "fallback"
        assert ev_juniper.parse_error == "invalid_timestamp"
        assert ev_juniper.facility is None
        assert ev_juniper.severity is None

        juniper_ifalias_cisco_marker = RawEvent(
            payload=(
                b"Nov 31 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: "
                b"ifAlias %IP-4-DUPADDR: peer, ifOperStatus down(2), ifName ge-0/0/1"
            ),
            source_ip="10.10.1.2",
            received_at=rec_at,
            channel="udp",
        )
        ev_juniper_ifalias = normalize_raw_event(juniper_ifalias_cisco_marker)
        assert ev_juniper_ifalias.parse_status == "fallback"
        assert ev_juniper_ifalias.parse_error == "invalid_timestamp"
        assert ev_juniper_ifalias.facility is None
        assert ev_juniper_ifalias.severity is None

        juniper_corrupted_tag_and_ifalias = RawEvent(
            payload=(
                b"Nov 31 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %\x14AEMON-4-SNMP_TRAP_LINK_DOWN: "
                b"ifAlias %IP-4-DUPADDR: peer, ifOperStatus down(2), ifName ge-0/0/1"
            ),
            source_ip="10.10.1.2",
            received_at=rec_at,
            channel="udp",
        )
        ev_juniper_fuzz = normalize_raw_event(juniper_corrupted_tag_and_ifalias)
        assert ev_juniper_fuzz.parse_status == "fallback"
        assert ev_juniper_fuzz.facility is None
        assert ev_juniper_fuzz.severity is None

    def test_consumer_applies_source_timezone_for_offsetless_logs(self):
        """Review fix: Áp dụng source_timezone (+07:00 và Asia/Ho_Chi_Minh) cho bản tin thiếu offset."""
        rec_at = datetime(2026, 11, 5, 0, 0, 0, tzinfo=timezone.utc)
        juniper_no_tz = RawEvent(
            payload=(
                b"Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: "
                b"%DAEMON-4-SNMP_TRAP_LINK_DOWN: SNMP_TRAP_LINK_DOWN: ifIndex 548, "
                b"ifAdminStatus up(1), ifOperStatus down(2), ifName ge-3/2/4"
            ),
            source_ip="10.10.1.2",
            received_at=rec_at,
            channel="udp",
        )
        for tz_token in ("+07:00", "Asia/Ho_Chi_Minh", "Asia/Bangkok"):
            tz_vn = parse_source_timezone(tz_token)
            ev = normalize_raw_event(juniper_no_tz, source_timezone=tz_vn)
            assert ev.parse_status == "parsed"
            assert ev.event_timestamp == datetime(2026, 11, 4, 16, 55, 38, 522000, tzinfo=timezone.utc)

    async def test_protocol_missing_addr_fallback_and_log_sanitization(self, receiver_server, caplog):
        """Review fix: addr rỗng dùng '0.0.0.0' không làm crash parser và log escape CR/LF."""
        assert receiver_server.protocol is not None
        receiver_server.protocol.datagram_received(b"line1\r\nline2", None)  # type: ignore[arg-type]
        raw_ev = await asyncio.wait_for(receiver_server.queue.get(), timeout=1.0)
        assert raw_ev.source_ip == "0.0.0.0"

        parsed = normalize_raw_event(raw_ev)
        assert parsed.source_ip == "0.0.0.0"

        with caplog.at_level(logging.INFO, logger="app.receiver.consumer"):
            RawEventQueueConsumer._log_event(raw_ev, parsed)
        log_msgs = [rec.message for rec in caplog.records if "UDP event consumed" in rec.message]
        assert len(log_msgs) == 1
        assert "\r" not in log_msgs[0]
        assert "\n" not in log_msgs[0]
        assert "\\r\\n" in log_msgs[0]

    async def test_server_and_main_validate_bool_port_and_zero_rcvbuf(self, monkeypatch):
        """Review fix: Chặn bool trên SyslogReceiverServer, cho phép N42_UDP_SO_RCVBUF=0 và check port."""
        from app.main import app

        with pytest.raises(ValueError, match="queue_size"):
            SyslogReceiverServer(host="127.0.0.1", port=0, queue_size=True)
        with pytest.raises(ValueError, match="so_rcvbuf"):
            SyslogReceiverServer(host="127.0.0.1", port=0, so_rcvbuf=True)
        with pytest.raises(ValueError, match="max_payload_bytes"):
            SyslogReceiverServer(host="127.0.0.1", port=0, max_payload_bytes=True)

        monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
        monkeypatch.setenv("N42_UDP_PORT", "0")
        monkeypatch.setenv("N42_UDP_SO_RCVBUF", "0")
        monkeypatch.setenv("N42_SOURCE_TIMEZONE", "+07:00")
        monkeypatch.setenv("N42_ENABLE_UDP_CONSUMER", "true")

        async with app.router.lifespan_context(app):
            assert app.state.syslog_receiver.so_rcvbuf == 0
            assert app.state.udp_consumer.source_timezone == parse_source_timezone("+07:00")

        monkeypatch.setenv("N42_UDP_PORT", "99999")
        with pytest.raises(ValueError, match="N42_UDP_PORT"):
            async with app.router.lifespan_context(app):
                pass

    async def test_benchmark_slow_consumer_does_not_timeout(self):
        """Review fix: Consumer chậm không nổ TimeoutError khi tổng thời gian vượt 5.1s."""
        result = await bench.run_single_benchmark(
            label="Slow-Consumer",
            so_rcvbuf=262144,
            queue_size=200,
            count=60,
            rate_pps=0,
            payload_bytes=0,
            consumer_delay_ms=100.0,
            drain_timeout_sec=0.1,
        )
        assert result.sent_count == 60
        assert result.udp_received_total == 60
        assert result.udp_enqueued_total == 60
        assert result.missing_ids_count == 0

    def test_benchmark_cli_validation_and_zero_sent_exit_code(self):
        """Review fix: CLI từ chối tham số âm/NaN (rc=2) và báo lỗi khi sent_count=0 (rc=1)."""
        assert bench.main(["--count", "5", "--drain-timeout", "-1"]) == 2
        assert bench.main(["--count", "5", "--consumer-delay-ms", "nan"]) == 2
        assert bench.main(["--count", "5", "--payload-bytes", "-5"]) == 2
        assert bench.main(["--count", "5", "--payload-bytes", "70000", "--buffers", "262144"]) == 1

    def test_configure_app_logging_attaches_info_handler_when_missing(self, monkeypatch):
        """Đảm bảo logger 'app' có handler INFO khi chạy độc lập dưới Uvicorn."""
        from app.main import _configure_app_logging

        root_logger = logging.getLogger()
        app_logger = logging.getLogger("app")
        old_root_handlers = list(root_logger.handlers)
        old_app_handlers = list(app_logger.handlers)
        old_app_level = app_logger.level
        old_propagate = app_logger.propagate

        try:
            root_logger.handlers = []
            app_logger.handlers = []
            app_logger.setLevel(logging.NOTSET)
            app_logger.propagate = True

            _configure_app_logging()

            assert app_logger.level == logging.INFO
            assert len(app_logger.handlers) == 1
            assert app_logger.propagate is False
        finally:
            root_logger.handlers = old_root_handlers
            app_logger.handlers = old_app_handlers
            app_logger.setLevel(old_app_level)
            app_logger.propagate = old_propagate

    async def test_benchmark_reconciles_ids_accurately_when_send_fails_mid_burst(self, monkeypatch):
        """TL review fix: Lỗi gửi ở gói giữa không làm sai unique_ids_received / missing_ids_count."""
        summary = bench.reconcile_received_ids(
            4,
            [0, 2, 4, 5, 1],
            unparsed_count=0,
            expected_ids=[0, 2, 4, 5],
        )
        assert summary.unique_ids_received == 4
        assert summary.missing_ids_count == 0
        assert summary.duplicate_ids_count == 0
        assert summary.unparsed_payloads == 1

        real_sendto = socket.socket.sendto
        call_index = 0

        def flaky_sendto(self_sock, data, address):
            nonlocal call_index
            if b"run=b262144 " in data:
                idx = call_index
                call_index += 1
                if idx in (1, 3):
                    raise OSError("simulated send failure")
            return real_sendto(self_sock, data, address)

        monkeypatch.setattr(socket.socket, "sendto", flaky_sendto)

        result = await bench.run_single_benchmark(
            label="Flaky-Sender",
            so_rcvbuf=262144,
            queue_size=200,
            count=6,
            rate_pps=0,
            payload_bytes=0,
            consumer_delay_ms=0.0,
            drain_timeout_sec=1.0,
        )
        assert result.sent_count == 4
        assert result.send_errors == 2
        assert result.udp_received_total == 4
        assert result.unique_ids_received == 4
        assert result.missing_ids_count == 0
        assert result.duplicate_ids_count == 0
        assert result.unparsed_payloads == 0

    async def test_benchmark_read_pause_validation_and_os_buffer_overflow(self, monkeypatch):
        """TL review fix: Tùy chọn --read-pause-ms kiểm chứng tràn SO_RCVBUF tầng OS và validate tham số."""
        assert bench.main(["--count", "5", "--read-pause-ms", "-1"]) == 2
        assert bench.main(["--count", "5", "--read-pause-ms", "nan"]) == 2

        result = await bench.run_single_benchmark(
            label="Small-Buf-Overflow",
            so_rcvbuf=32768,
            queue_size=1000,
            count=400,
            rate_pps=0,
            payload_bytes=1024,
            consumer_delay_ms=0.0,
            drain_timeout_sec=1.0,
            read_pause_ms=150.0,
        )
        assert result.read_pause_ms == 150.0
        assert result.sent_count == 400
        assert result.estimated_pre_app_drops > 0
        assert result.udp_queue_full_drops == 0
        assert result.missing_ids_count == result.estimated_pre_app_drops

        pause_calls = []

        class _FakePauseTransport:
            def pause_reading(self):
                pause_calls.append("pause")

            def resume_reading(self):
                pause_calls.append("resume")

        class _FakeServer:
            transport = _FakePauseTransport()
            bound_port = 5514

        monkeypatch.setattr(bench, "_send_burst_sync", lambda *args: ([0, 1], 0))
        sent_ids, errors = await bench._run_sender_with_optional_read_pause(
            server=_FakeServer(),  # type: ignore[arg-type]
            run_id="r",
            count=2,
            rate_pps=0,
            payload_bytes=0,
            read_pause_ms=10.0,
        )
        assert sent_ids == [0, 1]
        assert errors == 0
        assert pause_calls == ["pause", "resume"]

    async def test_start_cancelled_or_timed_out_cleans_selector_thread_and_socket(self, monkeypatch):
        """Kiểm tra hủy hoặc timeout start() không làm rò rỉ thread selector hay socket UDP."""
        for delay in (0.0, 0.001):
            server = SyslogReceiverServer(host="127.0.0.1", port=0)
            task = asyncio.create_task(server.start())
            if delay > 0:
                await asyncio.sleep(delay)
            else:
                await asyncio.sleep(0)
            task.cancel()
            cancelled = False
            try:
                await task
            except asyncio.CancelledError:
                cancelled = True
            else:
                await server.stop()

            assert server.is_running is False
            if cancelled:
                assert server.transport is None
                assert server.protocol is None
            else:
                assert server.transport is None or server.transport.is_closing()
            assert server._selector_thread is None
            assert not any(t.name.startswith("syslog-udp-selector-") and t.is_alive() for t in threading.enumerate())

        import app.receiver.server as server_mod

        # Hủy cưỡng bức ngay khi thread selector đang mở endpoint (bật nhánh selector thread trên mọi OS)
        started_gate = threading.Event()
        release_gate = threading.Event()
        orig_create_ep = asyncio.SelectorEventLoop.create_datagram_endpoint

        async def _gated_endpoint(loop_self, *args, **kwargs):
            started_gate.set()
            await asyncio.to_thread(release_gate.wait, 1.0)
            return await orig_create_ep(loop_self, *args, **kwargs)

        monkeypatch.setattr(server_mod, "_is_proactor_loop", lambda _loop: True)
        monkeypatch.setattr(asyncio.SelectorEventLoop, "create_datagram_endpoint", _gated_endpoint)
        server_cancel = SyslogReceiverServer(host="127.0.0.1", port=0)
        cancel_task = asyncio.create_task(server_cancel.start())
        await asyncio.to_thread(started_gate.wait, 2.0)
        cancel_task.cancel()
        release_gate.set()
        with pytest.raises(asyncio.CancelledError):
            await cancel_task

        assert server_cancel.is_running is False
        assert server_cancel.transport is None
        assert server_cancel.protocol is None
        assert server_cancel._selector_thread is None
        assert not any(t.name.startswith("syslog-udp-selector-") and t.is_alive() for t in threading.enumerate())

        gate = threading.Event()

        async def _slow_endpoint(*args, **kwargs):
            await asyncio.to_thread(gate.wait, 0.2)
            raise RuntimeError("unreached")

        monkeypatch.setattr(server_mod, "_SELECTOR_STARTUP_TIMEOUT_SEC", 0.05)
        monkeypatch.setattr(asyncio.SelectorEventLoop, "create_datagram_endpoint", _slow_endpoint)

        server_timeout = SyslogReceiverServer(host="127.0.0.1", port=0)
        try:
            with pytest.raises(TimeoutError):
                await server_timeout.start()
        finally:
            gate.set()

        assert server_timeout.is_running is False
        assert server_timeout.transport is None
        assert server_timeout._selector_thread is None
        assert not any(t.name.startswith("syslog-udp-selector-") and t.is_alive() for t in threading.enumerate())

    async def test_metrics_reset_mid_burst_isolates_stale_enqueue_callbacks(self):
        """Kiểm tra reset() giữa burst không để callback cũ cộng dồn lệch udp_received_total."""
        q: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=10)
        metrics = ReceiverMetrics()
        proto = SyslogUDPProtocol(queue=q, metrics=metrics)
        old_epoch = metrics.begin_datagram()
        metrics.reset()
        proto.enqueue_event(
            RawEvent(
                payload=b"stale-packet",
                source_ip="127.0.0.1",
                received_at=datetime.now(timezone.utc),
                channel="udp",
            ),
            epoch=old_epoch,
        )
        assert q.qsize() == 1
        assert metrics.snapshot()["udp_enqueued_total"] == 0

        server = SyslogReceiverServer(host="127.0.0.1", port=0, queue_size=100)
        await server.start()
        try:
            for i in range(100):
                send_udp_datagram(f"pre-{i}".encode(), server.bound_port)
            await asyncio.sleep(0)
            server.metrics.reset()
            for i in range(100):
                send_udp_datagram(f"post-{i}".encode(), server.bound_port)
            await asyncio.sleep(0.05)

            snap = server.metrics.snapshot()
            processed = (
                snap["udp_enqueued_total"]
                + snap["udp_queue_full_drops"]
                + snap["udp_handoff_drops"]
                + snap["udp_dropped_empty"]
            )
            assert processed <= snap["udp_received_total"]
        finally:
            await server.stop()

    async def test_protocol_transport_uses_threadsafe_proxy_when_running_on_proactor(
        self, receiver_server: SyslogReceiverServer
    ):
        """Kiểm tra server.protocol.transport dùng chung proxy an toàn đa luồng trên ProactorEventLoop."""
        assert receiver_server.protocol is not None
        assert receiver_server.protocol.transport is receiver_server.transport

        assert receiver_server.protocol.transport is not None
        receiver_server.protocol.transport.pause_reading()
        receiver_server.protocol.transport.resume_reading()
        receiver_server.protocol.transport.sendto(b"proxy-check", ("127.0.0.1", receiver_server.bound_port))

        ev = await asyncio.wait_for(receiver_server.queue.get(), timeout=2.0)
        assert ev.payload == b"proxy-check"

    async def test_concurrent_start_calls_only_spawn_one_selector_thread(self):
        """Kiểm tra gọi start() đồng thời không tạo 2 thread selector hay rò rỉ thread."""
        server = SyslogReceiverServer(host="127.0.0.1", port=0)
        await asyncio.gather(server.start(), server.start())
        try:
            selector_threads = [
                t for t in threading.enumerate() if t.name.startswith("syslog-udp-selector-") and t.is_alive()
            ]
            assert len(selector_threads) <= 1
            assert server.is_running is True
        finally:
            await server.stop()

        assert server.is_running is False
        assert not any(t.name.startswith("syslog-udp-selector-") and t.is_alive() for t in threading.enumerate())

    async def test_start_cleans_up_when_rcvbuf_readback_fails(self, monkeypatch):
        """Kiểm tra nếu đọc rcvbuf_size lỗi trong start() vẫn đóng transport và dừng thread."""
        server = SyslogReceiverServer(host="127.0.0.1", port=0)

        def _boom(_self):
            raise OSError("simulated getsockopt failure")

        monkeypatch.setattr(SyslogReceiverServer, "rcvbuf_size", property(_boom))
        with pytest.raises(OSError, match="simulated getsockopt failure"):
            await server.start()

        assert server.is_running is False
        assert server.transport is None
        assert server.protocol is None
        assert not any(t.name.startswith("syslog-udp-selector-") and t.is_alive() for t in threading.enumerate())

    async def test_main_lifespan_cleans_udp_receiver_when_subsequent_config_fails(self, monkeypatch):
        """Kiểm tra lỗi cấu hình sau receiver.start() trong lifespan vẫn dừng receiver sạch sẽ."""
        from app.main import app

        monkeypatch.setattr("app.main.bootstrap_rules_from_environment", lambda: False)
        monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
        monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
        monkeypatch.setenv("N42_UDP_PORT", "0")
        monkeypatch.setenv("N42_ENABLE_UDP_CONSUMER", "true")
        monkeypatch.setenv("N42_ENABLE_BATCH_WRITER", "true")
        monkeypatch.setenv("N42_DATABASE_DSN", "postgresql://user:pass@127.0.0.1:5432/db")

        with pytest.raises(ValueError, match="N42_ENABLE_UDP_CONSUMER"):
            async with app.router.lifespan_context(app):
                pass

        assert app.state.syslog_receiver.is_running is False
        assert not any(t.name.startswith("syslog-udp-selector-") and t.is_alive() for t in threading.enumerate())

    async def test_handoff_buffer_bounded_when_main_loop_stalled(self, monkeypatch):
        """TL review: queue_size=2, tạm dừng main loop 150ms, gửi 32 gói -> không tích tụ callback/buffer."""
        import app.receiver.server as server_mod

        monkeypatch.setattr(server_mod, "_is_proactor_loop", lambda _loop: True)
        loop = asyncio.get_running_loop()
        scheduled_flushes = 0
        orig_call_soon_threadsafe = loop.call_soon_threadsafe

        def _spy_call_soon_threadsafe(callback, *args, **kwargs):
            nonlocal scheduled_flushes
            if getattr(callback, "__name__", "") == "flush":
                scheduled_flushes += 1
            return orig_call_soon_threadsafe(callback, *args, **kwargs)

        monkeypatch.setattr(loop, "call_soon_threadsafe", _spy_call_soon_threadsafe)

        server = SyslogReceiverServer(host="127.0.0.1", port=0, queue_size=2)
        await server.start()
        try:
            bridge = server._handoff_bridge
            assert bridge is not None

            for i in range(32):
                send_udp_datagram(f"<134>Nov 06 15:00:00 sw-01 %TEST-5-BURST: msg-{i}".encode(), server.bound_port)

            # Tạm dừng event loop chính 150ms để mô phỏng downstream/main loop bị chậm
            time.sleep(0.15)
            deadline = time.monotonic() + 1.0
            while server.metrics.udp_received_total < 32 and time.monotonic() < deadline:
                time.sleep(0.01)

            assert server.queue.qsize() == 0
            assert bridge.pending_count == 2
            assert scheduled_flushes == 1

            # Cho event loop chính chạy lại để xả phần tử đã giữ trong buffer trung gian
            await asyncio.sleep(0.05)

            snap = server.metrics.snapshot()
            assert server.queue.qsize() == 2
            assert bridge.pending_count == 0
            assert bridge.flush_scheduled is False
            assert snap["udp_received_total"] == 32
            assert snap["udp_enqueued_total"] == 2
            assert snap["udp_handoff_drops"] == 30
            assert snap["udp_queue_full_drops"] == 0
            assert snap["udp_errors"] == 0

            # Rút queue và kiểm tra nhận tiếp b"" + gói hợp lệ vẫn hoạt động chuẩn
            for _ in range(2):
                server.queue.get_nowait()

            valid_after = (
                b"LC/0/1/CPU0:Nov 13 09:06:45.781 +07: ifmgr[193]: "
                b"%PKT_INFRA-LINK-3-UPDOWN : Interface TenGigE0/1/0/4, changed state to Down"
            )
            send_udp_datagram(b"", server.bound_port)
            send_udp_datagram(valid_after, server.bound_port)
            ev = await asyncio.wait_for(server.queue.get(), timeout=2.0)
            assert ev.payload == valid_after
            snap_after = server.metrics.snapshot()
            assert snap_after["udp_received_total"] == 34
            assert snap_after["udp_dropped_empty"] == 1
            assert snap_after["udp_enqueued_total"] == 3
        finally:
            await server.stop()

    async def test_handoff_bridge_releases_resources_on_exception_and_restart(self, monkeypatch):
        """TL review: Giải phóng buffer & cờ flush khi callback lỗi, stop hoặc restart server."""
        import app.receiver.server as server_mod

        monkeypatch.setattr(server_mod, "_is_proactor_loop", lambda _loop: True)
        server = SyslogReceiverServer(host="127.0.0.1", port=0, queue_size=3)
        await server.start()
        try:
            bridge = server._handoff_bridge
            assert bridge is not None
            assert server.protocol is not None

            orig_enqueue = server.protocol.enqueue_event
            raised_once = False

            def _flaky_enqueue(event, *, epoch=None):
                nonlocal raised_once
                if not raised_once:
                    raised_once = True
                    raise RuntimeError("simulated flush error")
                return orig_enqueue(event, epoch=epoch)

            monkeypatch.setattr(server.protocol, "enqueue_event", _flaky_enqueue)
            now_utc = datetime.now(timezone.utc)
            epoch = server.metrics.generation
            for payload in (b"will-fail", b"valid-1", b"valid-2"):
                bridge._pending.append(
                    (
                        RawEvent(
                            payload=payload,
                            source_ip="127.0.0.1",
                            received_at=now_utc,
                            channel="udp",
                        ),
                        epoch,
                    )
                )

            bridge.flush()

            assert bridge.pending_count == 0
            assert bridge.flush_scheduled is False
            snap_flush = server.metrics.snapshot()
            assert snap_flush["udp_errors"] == 1
            assert snap_flush["udp_enqueued_total"] == 2
            assert (await asyncio.wait_for(server.queue.get(), timeout=1.0)).payload == b"valid-1"
            assert (await asyncio.wait_for(server.queue.get(), timeout=1.0)).payload == b"valid-2"

            # Gửi gói tiếp theo sau exception vẫn chạy bình thường
            send_udp_datagram(b"after-error", server.bound_port)
            ev = await asyncio.wait_for(server.queue.get(), timeout=2.0)
            assert ev.payload == b"after-error"

            # Gửi dồn trong khi main loop tạm dừng rồi stop() phải giải phóng hết buffer trung gian
            for i in range(8):
                send_udp_datagram(f"stop-drop-{i}".encode(), server.bound_port)
            time.sleep(0.05)
        finally:
            await server.stop()

        assert bridge.pending_count == 0
        assert bridge.flush_scheduled is False

        # Restart trên cùng instance phải tạo cầu nối mới sạch và nhận bình thường
        server.metrics.reset()
        await server.start()
        try:
            send_udp_datagram(b"", server.bound_port)
            send_udp_datagram(b"after-restart", server.bound_port)
            ev_restart = await asyncio.wait_for(server.queue.get(), timeout=2.0)
            assert ev_restart.payload == b"after-restart"
            snap = server.metrics.snapshot()
            assert snap["udp_received_total"] == 2
            assert snap["udp_dropped_empty"] == 1
            assert snap["udp_enqueued_total"] == 1
        finally:
            await server.stop()

    async def test_stop_mid_burst_preserves_exact_metrics_accounting(self, monkeypatch):
        """Kiểm tra 10 vòng stop() ngay giữa burst 100 gói không làm hụt tổng đối soát metrics."""
        import app.receiver.server as server_mod

        monkeypatch.setattr(server_mod, "_is_proactor_loop", lambda _loop: True)

        for _ in range(10):
            srv = SyslogReceiverServer(host="127.0.0.1", port=0, queue_size=10)
            await srv.start()
            try:
                for i in range(100):
                    send_udp_datagram(f"burst-{i}".encode(), srv.bound_port)
            finally:
                await srv.stop()

            snap = srv.metrics.snapshot()
            accounted = (
                snap["udp_enqueued_total"]
                + snap["udp_queue_full_drops"]
                + snap["udp_handoff_drops"]
                + snap["udp_dropped_empty"]
                + snap["udp_errors"]
            )
            assert accounted == snap["udp_received_total"]
            assert srv._handoff_bridge is None

    async def test_benchmark_report_includes_udp_handoff_drops(self):
        """Kiểm tra BenchmarkRunResult và báo cáo Markdown xuất trường udp_handoff_drops."""
        result = await bench.run_single_benchmark(
            label="Handoff-Report",
            so_rcvbuf=262144,
            queue_size=100,
            count=10,
            rate_pps=0,
            payload_bytes=0,
            consumer_delay_ms=0.0,
            drain_timeout_sec=1.0,
        )
        assert result.udp_handoff_drops == 0
        report = bench.format_markdown_report([result], count=10, payload_bytes=0)
        assert "Loại cầu nối" in report
        assert "udp_handoff_drops" in report
