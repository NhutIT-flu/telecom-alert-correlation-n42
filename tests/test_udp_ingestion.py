import asyncio
from datetime import timezone
import logging
from pathlib import Path
import socket
import pytest

from app.models.raw_event import RawEvent
from app.receiver.metrics import ReceiverMetrics
from app.receiver.server import SyslogReceiverServer, expected_min_rcvbuf_readback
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

        # Gửi datagram rỗng qua mạng xác nhận server không sập
        send_udp_datagram(b"", receiver_server.bound_port)
        await asyncio.sleep(0.05)
        assert receiver_server.is_running is True
        assert receiver_server.queue.empty() is True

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
            # Gửi 5 gói vào queue có dung lượng tối đa 3
            for i in range(5):
                send_udp_datagram(f"packet-{i}".encode(), server.bound_port)

            await asyncio.sleep(0.05)

            assert small_queue.qsize() == 3
            assert metrics.udp_received_total == 5
            assert metrics.udp_queue_full_drops == 2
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
        """N42-32: Từ chối cấu hình queue_size <= 0 hoặc so_rcvbuf < 0."""
        with pytest.raises(ValueError, match="queue_size"):
            SyslogReceiverServer(host="127.0.0.1", port=0, queue_size=0)
        with pytest.raises(ValueError, match="so_rcvbuf"):
            SyslogReceiverServer(host="127.0.0.1", port=0, so_rcvbuf=-1)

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
        monkeypatch.setenv("N42_UDP_SO_RCVBUF", "0")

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
