"""Unit tests cho File Watcher / File Tailer (Module M1 - BE1 - N42-22).

Bao phủ các bước:
- Bước 1: Khởi tạo cấu hình và Chống Path Traversal (TC-SEC-006).
- Bước 2: Bộ đệm dòng dở dang (Line Buffering & Incomplete Lines).
- Bước 3: Cơ chế xoay tệp (Log Rotation Support) — đảm bảo thứ tự, số lượng và không phát lại dòng cũ.
- Bước 4: Cơ chế thử lại & Chịu lỗi (Retry Policy khi tệp chưa sẵn sàng).
- Bước 5: Giới hạn bộ nhớ trước enqueue (Chunked Read, max_line_length, Backpressure/Drop theo NFR-08).
- Bước 6: Tích hợp vòng đời FastAPI Lifespan & E2E Batch Import (FR-03, TC-ING-011).
"""

import asyncio
import os
from pathlib import Path
import time

from fastapi.testclient import TestClient
import pytest

from app.api.ingest import ingest_queue
from app.main import app
from app.models.raw_event import RawEvent
from app.receiver.file_tailer import FileTailer, FileTailerConfig, FileTailerMetrics


class TestFileTailerStep1To6:
    """Bộ kiểm thử toàn diện cho các Bước 1 đến 6 của ticket N42-22."""

    # --------------------------------------------------------------------------
    # BƯỚC 1: Cấu hình an toàn & Chống Path Traversal (TC-SEC-006)
    # --------------------------------------------------------------------------

    def test_step1_path_traversal_relative_rejected(self, tmp_path: Path) -> None:
        """Kiểm tra từ chối đường dẫn chứa ký tự điều hướng '..' (TC-SEC-006)."""
        malicious_path = "../../../etc/passwd"
        with pytest.raises(ValueError, match="Path traversal detected"):
            FileTailerConfig(file_path=malicious_path)

    def test_step1_path_traversal_outside_allowed_dir_rejected(self, tmp_path: Path) -> None:
        """Kiểm tra từ chối tệp nằm ngoài thư mục lab được phép."""
        allowed_dir = tmp_path / "lab_logs"
        allowed_dir.mkdir()

        outside_file = tmp_path / "secret.log"
        outside_file.write_text("secret log data\n", encoding="utf-8")

        with pytest.raises(ValueError, match="Path traversal detected"):
            FileTailerConfig(
                file_path="../secret.log",
                allowed_dir=allowed_dir,
            )

    def test_step1_valid_lab_path_accepted(self, tmp_path: Path) -> None:
        """Kiểm tra cấu hình hợp lệ bên trong thư mục lab."""
        lab_dir = tmp_path / "lab_logs"
        lab_dir.mkdir()
        valid_file = lab_dir / "cisco_router.log"
        valid_file.write_text("initial log\n", encoding="utf-8")

        config = FileTailerConfig(file_path="cisco_router.log", allowed_dir=lab_dir)
        assert config.file_path == valid_file.resolve()
        assert config.allowed_dir == lab_dir.resolve()
        assert config.rotation_mode == "rename"

    def test_step1_default_rotation_mode_is_rename_and_invalid_rejected(self, tmp_path: Path) -> None:
        """Chốt mặc định rotation_mode='rename' và từ chối giá trị cấu hình không hợp lệ."""
        log_file = tmp_path / "mode_check.log"
        cfg = FileTailerConfig(file_path=log_file)
        assert cfg.rotation_mode == "rename"

        with pytest.raises(ValueError, match="rotation_mode không hợp lệ"):
            FileTailerConfig(file_path=log_file, rotation_mode="invalid_mode")  # type: ignore[arg-type]

        with pytest.raises(ValueError, match="overflow_policy không hợp lệ"):
            FileTailerConfig(file_path=log_file, overflow_policy="invalid_policy")  # type: ignore[arg-type]

        with pytest.raises(ValueError, match="rotation_naming không hợp lệ"):
            FileTailerConfig(file_path=log_file, rotation_naming="invalid_naming")  # type: ignore[arg-type]

    def test_step1_rejects_invalid_poll_interval_source_ip_and_encoding(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Từ chối NaN/Inf/âm cho poll_interval, source_ip sai, encoding sai và env poll_interval lỗi."""
        log_file = tmp_path / "validate.log"

        for bad_poll in (-0.1, float("nan"), float("inf"), float("-inf")):
            with pytest.raises(ValueError, match="poll_interval"):
                FileTailerConfig(file_path=log_file, poll_interval=bad_poll)

        for bad_ip in ("not-an-ip", "192.168.1.999", "   "):
            with pytest.raises(ValueError, match="source_ip"):
                FileTailerConfig(file_path=log_file, source_ip=bad_ip)

        cfg_ipv6 = FileTailerConfig(file_path=log_file, source_ip=" 2001:0db8:0000:0000:0000:0000:0000:0001 ")
        assert cfg_ipv6.source_ip == "2001:db8::1"

        with pytest.raises(ValueError, match="encoding"):
            FileTailerConfig(file_path=log_file, encoding="invalid-codec-xyz")

        monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
        monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "true")
        monkeypatch.setenv("N42_FILE_TAILER_PATH", str(log_file))
        monkeypatch.setenv("N42_FILE_TAILER_POLL_INTERVAL", "abc")
        with pytest.raises(ValueError, match="N42_FILE_TAILER_POLL_INTERVAL"):
            with TestClient(app):
                pass

    # --------------------------------------------------------------------------
    # BƯỚC 2: Xử lý bộ đệm dòng dở dang (Incomplete Line Buffering)
    # --------------------------------------------------------------------------

    def test_step2_incomplete_line_buffering(self, tmp_path: Path) -> None:
        """Kiểm tra chỉ đẩy dòng hoàn chỉnh, giữ dòng dở dang cho tới khi có ký tự xuống dòng."""
        log_file = tmp_path / "device.log"
        log_file.write_bytes(b"")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        with open(log_file, "ab") as f:
            f.write(b"Line 1: Cisco Link Up\nLine 2: Cisco Port Flap")

        events1 = tailer.read_available()
        assert len(events1) == 1
        assert events1[0].payload == b"Line 1: Cisco Link Up"
        assert events1[0].channel == "file"
        assert tailer.line_buffer == b"Line 2: Cisco Port Flap"
        assert queue.qsize() == 1

        with open(log_file, "ab") as f:
            f.write(b" - Resolved\n")

        events2 = tailer.read_available()
        assert len(events2) == 1
        assert events2[0].payload == b"Line 2: Cisco Port Flap - Resolved"
        assert tailer.line_buffer == b""
        assert queue.qsize() == 2

        with open(log_file, "ab") as f:
            f.write(b"Line 3: Windows CRLF\r\n")

        events3 = tailer.read_available()
        assert len(events3) == 1
        assert events3[0].payload == b"Line 3: Windows CRLF"
        assert tailer.line_buffer == b""

        tailer.close()

    def test_step2_crlf_exact_max_line_length_split_and_internal_cr_preserved(self, tmp_path: Path) -> None:
        """Kiểm tra dòng dài đúng max_line_length tách CRLF qua 2 chunk không drop nhầm và giữ \\r nội dòng."""
        log_file = tmp_path / "crlf_edge.log"
        log_file.write_bytes(b"ABCDEFGH\r\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(
            file_path=log_file,
            from_beginning=True,
            max_line_length=8,
            read_chunk_size=9,
            max_bytes_per_poll=9,
        )
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        # Lượt 1 đọc 9 byte "ABCDEFGH\\r" — chưa đủ \\n nhưng phần nội dung thực tế mới là 8 byte (== max_line_length)
        events1 = tailer.read_available()
        assert events1 == []
        assert metrics.oversized_lines_dropped == 0
        assert tailer.line_buffer == b"ABCDEFGH\r"

        # Lượt 2 đọc nốt byte "\\n" còn lại và phát đúng dòng 8 byte
        events2 = tailer.read_available()
        assert len(events2) == 1
        assert events2[0].payload == b"ABCDEFGH"
        assert metrics.oversized_lines_dropped == 0
        assert metrics.dropped_lines == 0

        # Kiểm tra \\r nằm giữa dòng được bảo toàn, chỉ bỏ đúng \\r cuối trước \\n
        with open(log_file, "ab") as f:
            f.write(b"ab\rcd\r\n")

        events3 = tailer.read_available()
        assert len(events3) == 1
        assert events3[0].payload == b"ab\rcd"

        tailer.close()

    # --------------------------------------------------------------------------
    # BƯỚC 3: Cơ chế xoay tệp (Log Rotation Support)
    # --------------------------------------------------------------------------

    def test_step3_log_rotation_truncated_shorter_new_file(self, tmp_path: Path) -> None:
        """Kiểm tra xoay tệp kiểu truncate khi tệp mới ngắn hơn offset cũ, không phát lại dòng cũ."""
        log_file = tmp_path / "app.log"
        old_lines = [
            b"Old Line 1 - padding to make initial offset much longer\n",
            b"Old Line 2 - padding to make initial offset much longer\n",
            b"Old Line 3 - padding to make initial offset much longer\n",
        ]
        log_file.write_bytes(b"".join(old_lines))

        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=True, rotation_mode="rename_or_truncate")
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        initial_events = tailer.read_available()
        assert [e.payload for e in initial_events] == [line.rstrip(b"\n") for line in old_lines]
        assert tailer.current_offset == sum(len(line) for line in old_lines)
        assert metrics.rotations_detected == 0

        # Mô phỏng copytruncate: tệp mới ngắn hơn hẳn offset cũ (12 bytes < 171 bytes)
        log_file.write_bytes(b"New 1\nNew 2\n")

        new_events = tailer.read_available()
        assert [e.payload for e in new_events] == [b"New 1", b"New 2"]
        assert metrics.rotations_detected == 1

        # Xác nhận thứ tự và tổng số lượng trong queue không bị lặp dòng cũ
        all_queued = [queue.get_nowait().payload for _ in range(queue.qsize())]
        assert len(all_queued) == 5
        assert all_queued[-2:] == [b"New 1", b"New 2"]

        tailer.close()

    def test_step3_log_rotation_renamed_shorter_new_file_preserves_order(self, tmp_path: Path) -> None:
        """Kiểm tra rename rotation khi handle đang mở và tệp mới ngắn hơn offset cũ.

        Đảm bảo: đọc vét đúng phần còn lại của tệp cũ, chuyển sang tệp mới ở offset 0,
        giữ đúng thứ tự, đúng số lượng và KHÔNG phát lại dòng cũ.
        """
        log_file = tmp_path / "rotating.log"
        initial_content = (
            b"Old Line 1 - long syslog payload before rotation happened\n"
            b"Old Line 2 - long syslog payload before rotation happened\n"
        )
        log_file.write_bytes(initial_content)

        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        events1 = tailer.read_available()
        assert [e.payload for e in events1] == [
            b"Old Line 1 - long syslog payload before rotation happened",
            b"Old Line 2 - long syslog payload before rotation happened",
        ]
        old_offset = tailer.current_offset
        assert old_offset == len(initial_content)

        # Ghi thêm dòng sát lúc xoay vào tệp cũ (chưa đọc) rồi rename KHI TAILER VẪN ĐANG MỞ
        with open(log_file, "ab") as f:
            f.write(b"Old Line 3 - trailing before rotate\n")

        rotated_backup = tmp_path / "rotating.log.1"
        log_file.rename(rotated_backup)

        # Tạo tệp mới ngắn hơn hẳn old_offset (12 bytes < 116 bytes)
        log_file.write_bytes(b"New 1\nNew 2\n")

        events2 = tailer.read_available()
        assert metrics.rotations_detected == 1
        assert [e.payload for e in events2] == [
            b"Old Line 3 - trailing before rotate",
            b"New 1",
            b"New 2",
        ]

        # Kiểm tra toàn bộ thứ tự và số lượng trong queue (đúng 5 dòng, không lặp Old 1/2)
        all_queued = [queue.get_nowait().payload for _ in range(queue.qsize())]
        assert all_queued == [
            b"Old Line 1 - long syslog payload before rotation happened",
            b"Old Line 2 - long syslog payload before rotation happened",
            b"Old Line 3 - trailing before rotate",
            b"New 1",
            b"New 2",
        ]

        tailer.close()

    def test_step3_rotation_does_not_emit_incomplete_trailing_line(self, tmp_path: Path) -> None:
        """Khi tệp cũ xoay đi mà vẫn còn dòng dở (chưa có \\n), tuyệt đối không phát dòng dở cho parser."""
        log_file = tmp_path / "incomplete_rotate.log"
        log_file.write_bytes(b"Old complete 1\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        assert [e.payload for e in tailer.read_available()] == [b"Old complete 1"]

        # Ghi thêm 1 dòng hoàn chỉnh và 1 dòng dở dang chưa có \n trước khi xoay tệp
        with open(log_file, "ab") as f:
            f.write(b"Old complete 2\nIncomplete half line")

        log_file.rename(tmp_path / "incomplete_rotate.log.1")
        log_file.write_bytes(b"New clean line\n")

        events_after = tailer.read_available()
        assert metrics.rotations_detected == 1
        assert [e.payload for e in events_after] == [b"Old complete 2", b"New clean line"]
        assert tailer.line_buffer == b""
        assert metrics.dropped_lines == 1

        all_queued = [queue.get_nowait().payload for _ in range(queue.qsize())]
        assert all_queued == [b"Old complete 1", b"Old complete 2", b"New clean line"]

        tailer.close()

    def test_step3_rotation_drain_respects_max_bytes_per_poll_and_backpressure(self, tmp_path: Path) -> None:
        """Khi vét tệp cũ lúc rotation, vẫn phải tuân thủ max_bytes_per_poll và backpressure."""
        log_file = tmp_path / "bounded_rotate.log"
        log_file.write_bytes(b"Init 1\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=2)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(
            file_path=log_file,
            from_beginning=True,
            read_chunk_size=16,
            max_bytes_per_poll=32,
            overflow_policy="backpressure",
        )
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        assert [e.payload for e in tailer.read_available()] == [b"Init 1"]
        queue.get_nowait()

        # Ghi 4 dòng (~68 byte > max_bytes_per_poll=32) vào tệp cũ rồi xoay sang tệp mới
        with open(log_file, "ab") as f:
            f.write(b"Old tail line A!\nOld tail line B!\nOld tail line C!\nOld tail line D!\n")

        log_file.rename(tmp_path / "bounded_rotate.log.1")
        log_file.write_bytes(b"New line 1\n")

        collected = []
        # Mỗi lượt poll không được đọc vượt quá max_bytes_per_poll (32 byte) và không vượt sức chứa queue
        for _ in range(10):
            bytes_before = metrics.total_bytes_read
            batch = tailer.read_available()
            assert metrics.total_bytes_read - bytes_before <= 32
            assert queue.qsize() <= 2
            collected.extend(e.payload for e in batch)
            while not queue.empty():
                queue.get_nowait()
            if metrics.rotations_detected == 1 and len(collected) == 5:
                break

        assert metrics.rotations_detected == 1
        assert collected == [
            b"Old tail line A!",
            b"Old tail line B!",
            b"Old tail line C!",
            b"Old tail line D!",
            b"New line 1",
        ]

        tailer.close()

    def test_step3_rotation_with_from_beginning_false_reads_new_file_from_zero(self, tmp_path: Path) -> None:
        """Ở chế độ production (from_beginning=False), tệp mới sau rotation vẫn phải đọc từ byte 0."""
        log_file = tmp_path / "prod_rotate.log"
        log_file.write_bytes(b"Pre-existing old log\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=False)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        # Lần mở đầu: nhảy tới cuối tệp nên bỏ qua Pre-existing old log
        assert tailer.read_available() == []

        # Xoay tệp sang tệp mới đã có sẵn 2 dòng mới
        log_file.rename(tmp_path / "prod_rotate.log.1")
        log_file.write_bytes(b"Rotated new 1\nRotated new 2\n")

        events = tailer.read_available()
        assert metrics.rotations_detected == 1
        assert [e.payload for e in events] == [b"Rotated new 1", b"Rotated new 2"]

        tailer.close()

    def test_step3_mtime_change_without_rotation_does_not_replay(self, tmp_path: Path) -> None:
        """Chỉ đổi mtime trên cùng inode và cùng kích thước KHÔNG được kích hoạt rotation hay phát lại dòng cũ."""
        log_file = tmp_path / "mtime_only.log"
        log_file.write_bytes(b"Line A\nLine B\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        assert [e.payload for e in tailer.read_available()] == [b"Line A", b"Line B"]
        assert queue.qsize() == 2

        # Chỉ cập nhật mtime mà không thay đổi nội dung hay kích thước
        now_ns = time.time_ns() + 5_000_000_000
        os.utime(log_file, ns=(now_ns, now_ns))

        assert tailer.read_available() == []
        assert metrics.rotations_detected == 0
        assert queue.qsize() == 2

        tailer.close()

    def test_step3_eof_startup_skips_trailing_incomplete_fragment(self, tmp_path: Path) -> None:
        """Ở chế độ mặc định (from_beginning=False), phần nối tiếp của dòng dang dở lúc mở ở EOF không được phát lẻ."""
        log_file = tmp_path / "eof_boundary.log"
        log_file.write_bytes(b"Old line 1\nOld incomplete prefix")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=False)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        assert tailer.read_available() == []

        # Ghi nốt phần đuôi của dòng có sẵn trước khi khởi động, kèm 1 dòng mới hoàn chỉnh
        with open(log_file, "ab") as f:
            f.write(b" rest_of_old_line\nNew complete 1\n")

        events = tailer.read_available()
        assert [e.payload for e in events] == [b"New complete 1"]
        assert queue.qsize() == 1
        assert queue.get_nowait().payload == b"New complete 1"

        tailer.close()

    def test_step3_id_reconciliation_across_rename_rotation(self, tmp_path: Path) -> None:
        """Đối soát ID liên tục qua xoay tệp kiểu rename: không trùng, không sót, đúng thứ tự."""
        log_file = tmp_path / "id_reconcile.log"
        log_file.write_bytes(b"ID=001\nID=002\nID=003\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=True, rotation_mode="rename")
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        assert [e.payload for e in tailer.read_available()] == [b"ID=001", b"ID=002", b"ID=003"]

        with open(log_file, "ab") as f:
            f.write(b"ID=004\nID=005\n")

        log_file.rename(tmp_path / "id_reconcile.log.1")
        log_file.write_bytes(b"ID=006\nID=007\nID=008\nID=009\nID=010\n")

        tailer.read_available()
        assert metrics.rotations_detected == 1

        received_ids = [queue.get_nowait().payload for _ in range(queue.qsize())]
        expected_ids = [f"ID={i:03d}".encode("utf-8") for i in range(1, 11)]
        assert received_ids == expected_ids
        assert metrics.total_lines_read == 10
        assert metrics.lines_forwarded == 10
        assert metrics.dropped_lines == 0

        tailer.close()

    def test_step3_truncate_and_fast_rewrite_larger_than_old_offset_keeps_first_lines(self, tmp_path: Path) -> None:
        """Khi tệp bị truncate về 0 và ghi đè nhanh vượt old_offset giữa 2 lượt poll, vẫn phát hiện và đọc từ đầu."""
        log_file = tmp_path / "fast_truncate.log"
        log_file.write_bytes(b"ID=001\nID=002\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=True, rotation_mode="rename_or_truncate")
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        assert [e.payload for e in tailer.read_available()] == [b"ID=001", b"ID=002"]
        assert tailer.current_offset == 14

        # Truncate và ghi đè ngay lập tức 3 dòng (21 byte >= 14 byte old_offset) giữa hai lượt poll
        log_file.write_bytes(b"ID=003\nID=004\nID=005\n")

        events = tailer.read_available()
        assert metrics.rotations_detected == 1
        assert [e.payload for e in events] == [b"ID=003", b"ID=004", b"ID=005"]

        received_ids = [queue.get_nowait().payload for _ in range(queue.qsize())]
        assert received_ids == [b"ID=001", b"ID=002", b"ID=003", b"ID=004", b"ID=005"]

        tailer.close()

    def test_step3_double_rotation_while_queue_full_logrotate_style_no_poll_between(
        self,
        tmp_path: Path,
    ) -> None:
        """Xoay 2 lần liên tiếp kiểu logrotate lúc queue đầy (không gọi poll ở giữa) vẫn giữ đủ tệp trung gian."""
        log_file = tmp_path / "app.log"
        # Tệp xoay cũ có sẵn trước lúc khởi động không được phép đọc lại
        ancient_file = tmp_path / "app.log.9"
        ancient_file.write_bytes(b"ANCIENT_OLD_LINE\n")

        log_file.write_bytes(b"ID=001\nID=002\nID=003\nID=004\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=2)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, allowed_dir=tmp_path, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        # Đọc 2 dòng đầu làm đầy queue (tệp 1 còn lại ID=003, ID=004 chưa đọc)
        first_batch = tailer.read_available()
        assert [e.payload for e in first_batch] == [b"ID=001", b"ID=002"]
        assert queue.full()

        # Xoay lần 1 kiểu logrotate: app.log -> app.log.1, tạo tệp 2 mới
        log_file.rename(tmp_path / "app.log.1")
        log_file.write_bytes(b"ID=005\nID=006\nID=007\n")

        # Xoay lần 2 liên tiếp khi queue VẪN ĐẦY và chưa có poll ở giữa:
        # app.log.1 -> app.log.2, app.log -> app.log.1, tạo tệp 3 mới
        (tmp_path / "app.log.1").rename(tmp_path / "app.log.2")
        log_file.rename(tmp_path / "app.log.1")
        log_file.write_bytes(b"ID=008\nID=009\n")

        # Kiểm tra lúc queue đầy: read_available phát hiện rotation nhưng tạm dừng đúng chỗ
        assert tailer.read_available() == []

        collected = [queue.get_nowait().payload for _ in range(queue.qsize())]
        for _ in range(10):
            tailer.read_available()
            while not queue.empty():
                collected.append(queue.get_nowait().payload)
            if len(collected) == 9 and metrics.rotations_detected == 2:
                break

        assert collected == [f"ID={i:03d}".encode("utf-8") for i in range(1, 10)]
        assert b"ANCIENT_OLD_LINE" not in collected
        assert metrics.rotations_detected == 2
        assert metrics.dropped_lines == 0

        tailer.close()

    def test_step3_double_rotation_while_queue_full_sequential_names_and_partial_lines(
        self,
        tmp_path: Path,
    ) -> None:
        """Xoay 2 lần đặt tên tăng dần (.1, .2) và có dòng dở cuối tệp xoay khi queue đầy."""
        log_file = tmp_path / "seq.log"
        log_file.write_bytes(b"ID=001\nID=002\nID=003\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=2)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, allowed_dir=tmp_path, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        assert [e.payload for e in tailer.read_available()] == [b"ID=001", b"ID=002"]
        assert queue.full()

        # Tệp 1 thêm dòng dở trước khi đổi sang .1
        with open(log_file, "ab") as f:
            f.write(b"BROKEN_HALF_1")
        log_file.rename(tmp_path / "seq.log.1")

        # Tệp 2 có dòng hoàn chỉnh + dòng dở trước khi đổi sang .2
        log_file.write_bytes(b"ID=004\nID=005\nBROKEN_HALF_2")
        log_file.rename(tmp_path / "seq.log.2")

        # Tệp 3 hiện hành
        log_file.write_bytes(b"ID=006\nID=007\n")

        collected = [queue.get_nowait().payload for _ in range(queue.qsize())]
        for _ in range(10):
            tailer.read_available()
            while not queue.empty():
                collected.append(queue.get_nowait().payload)
            if len(collected) == 7 and metrics.rotations_detected == 2:
                break

        assert collected == [f"ID={i:03d}".encode("utf-8") for i in range(1, 8)]
        assert metrics.rotations_detected == 2
        # Chỉ 2 đoạn dở dang bị loại bỏ, không mất dòng hoàn chỉnh nào
        assert metrics.dropped_lines == 2

        tailer.close()

    def test_step3_triple_rotation_across_polls_while_queue_full_even_if_backup_unlinked(
        self,
        tmp_path: Path,
    ) -> None:
        """Xoay nhiều lần qua các lượt poll khi queue đầy kể cả khi tệp backup trung gian bị xóa sau đó."""
        log_file = tmp_path / "unlink_mid.log"
        log_file.write_bytes(b"ID=001\nID=002\nID=003\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=2)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, allowed_dir=tmp_path, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        assert [e.payload for e in tailer.read_available()] == [b"ID=001", b"ID=002"]

        # Xoay 1 -> poll khi queue đầy để giữ handle tệp 2
        backup1 = tmp_path / "unlink_mid.log.1"
        log_file.rename(backup1)
        log_file.write_bytes(b"ID=004\nID=005\n")
        assert tailer.read_available() == []

        # Xóa tệp backup 1 cũ rồi xoay tiếp tệp 2 sang .1 và tạo tệp 3 -> poll khi queue vẫn đầy
        backup1.unlink()
        log_file.rename(backup1)
        log_file.write_bytes(b"ID=006\nID=007\n")
        assert tailer.read_available() == []

        # Xóa tệp backup lần nữa (nhờ handle đã giữ nên vẫn đọc được!) và tạo tệp 4
        backup1.unlink()
        log_file.rename(backup1)
        log_file.write_bytes(b"ID=008\nID=009\n")

        collected = [queue.get_nowait().payload for _ in range(queue.qsize())]
        for _ in range(12):
            tailer.read_available()
            while not queue.empty():
                collected.append(queue.get_nowait().payload)
            if len(collected) == 9 and metrics.rotations_detected == 3:
                break

        assert collected == [f"ID={i:03d}".encode("utf-8") for i in range(1, 10)]
        assert metrics.rotations_detected == 3
        assert metrics.dropped_lines == 0

        tailer.close()

    def test_step3_max_pending_rotations_overflow_counts_dropped_lines(self, tmp_path: Path) -> None:
        """Khi số tệp xoay chờ vượt max_pending_rotations, phải loại cũ nhất và ghi nhận dropped_lines > 0."""
        log_file = tmp_path / "cap_rot.log"
        log_file.write_bytes(b"ID=001\nID=002\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=1)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(
            file_path=log_file,
            allowed_dir=tmp_path,
            from_beginning=True,
            max_pending_rotations=1,
        )
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        # Làm đầy queue bằng ID=001 (tệp 1 còn ID=002)
        assert [e.payload for e in tailer.read_available()] == [b"ID=001"]

        # Xoay 3 lần liên tiếp trong khi max_pending_rotations=1 -> phân đoạn trung gian phải bị loại có đếm drop
        log_file.rename(tmp_path / "cap_rot.log.1")
        log_file.write_bytes(b"ID=003\nID=004\n")
        assert tailer.read_available() == []

        (tmp_path / "cap_rot.log.1").rename(tmp_path / "cap_rot.log.2")
        log_file.rename(tmp_path / "cap_rot.log.1")
        log_file.write_bytes(b"ID=005\nID=006\n")
        assert tailer.read_available() == []

        assert metrics.dropped_lines >= 2

        collected = [queue.get_nowait().payload]
        for _ in range(8):
            tailer.read_available()
            while not queue.empty():
                collected.append(queue.get_nowait().payload)

        assert b"ID=005" in collected and b"ID=006" in collected
        tailer.close()

    def test_step3_ignores_summary_and_non_rotation_sidecar_files(self, tmp_path: Path) -> None:
        """Chỉ nhận diện tệp xoay hậu tố số dương <target>.<N>; bỏ qua .summary, .json, .tmp, .0 và tệp khác."""
        log_file = tmp_path / "app.log"
        log_file.write_bytes(b"ID=001\nID=002\n")

        # Tệp phụ tồn tại trước lúc khởi động và cả sau lúc xoay đều không được phép đọc
        (tmp_path / "app.log.summary").write_bytes(b"SUMMARY_BEFORE\n")
        (tmp_path / "app.log.0").write_bytes(b"ZERO_SUFFIX\n")
        (tmp_path / "app-1.log").write_bytes(b"DASH_STEM\n")
        (tmp_path / "app.1.log").write_bytes(b"MID_INDEX\n")
        (tmp_path / "other.log").write_bytes(b"OTHER_FILE\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=1)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, allowed_dir=tmp_path, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        assert [e.payload for e in tailer.read_available()] == [b"ID=001"]

        # Tạo thêm tệp .summary/.json/.tmp sau khi tailer đang chạy và xoay tệp 2 lần lúc queue đầy
        (tmp_path / "app.log.summary").write_bytes(b"SUMMARY_AFTER\n")
        (tmp_path / "app.log.json").write_bytes(b'{"summary": 1}\n')
        (tmp_path / "app.log.tmp").write_bytes(b"TEMP_ARTIFACT\n")

        log_file.rename(tmp_path / "app.log.1")
        log_file.write_bytes(b"ID=003\n")
        (tmp_path / "app.log.1").rename(tmp_path / "app.log.2")
        log_file.rename(tmp_path / "app.log.1")
        log_file.write_bytes(b"ID=004\n")

        collected = [queue.get_nowait().payload]
        for _ in range(10):
            tailer.read_available()
            while not queue.empty():
                collected.append(queue.get_nowait().payload)
            if len(collected) == 4 and metrics.rotations_detected == 2:
                break

        assert collected == [b"ID=001", b"ID=002", b"ID=003", b"ID=004"]
        assert metrics.rotations_detected == 2
        assert metrics.dropped_lines == 0

        tailer.close()

    def test_step3_multi_rotation_skewed_mtime_preserves_exact_id_order(self, tmp_path: Path) -> None:
        """Khi các tệp xoay bị lệch mtime, thứ tự chuyển tiếp vẫn phải theo chỉ số xoay chứ không theo mtime."""
        log_file = tmp_path / "skew.log"
        ancient_file = tmp_path / "skew.log.9"
        ancient_file.write_bytes(b"ANCIENT_PREEXISTING\n")
        log_file.write_bytes(b"ID=001\nID=002\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=1)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, allowed_dir=tmp_path, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        assert [e.payload for e in tailer.read_available()] == [b"ID=001"]

        # Xoay 3 lần liên tiếp khi queue đầy:
        # skew.log.3 (File 1), skew.log.2 (File 2), skew.log.1 (File 3), skew.log (File 4)
        log_file.rename(tmp_path / "skew.log.1")
        log_file.write_bytes(b"ID=003\nID=004\n")

        (tmp_path / "skew.log.1").rename(tmp_path / "skew.log.2")
        log_file.rename(tmp_path / "skew.log.1")
        log_file.write_bytes(b"ID=005\nID=006\n")

        (tmp_path / "skew.log.2").rename(tmp_path / "skew.log.3")
        (tmp_path / "skew.log.1").rename(tmp_path / "skew.log.2")
        log_file.rename(tmp_path / "skew.log.1")
        log_file.write_bytes(b"ID=007\nID=008\n")

        # Cố tình làm lệch mtime: mtime(skew.log.2) > mtime(skew.log.1) và chạm mtime của skew.log.9 cũ
        base_ns = time.time_ns()
        os.utime(tmp_path / "skew.log.1", ns=(base_ns - 10_000_000_000, base_ns - 10_000_000_000))
        os.utime(tmp_path / "skew.log.2", ns=(base_ns + 20_000_000_000, base_ns + 20_000_000_000))
        os.utime(ancient_file, ns=(base_ns + 30_000_000_000, base_ns + 30_000_000_000))

        collected = [queue.get_nowait().payload]
        for _ in range(15):
            tailer.read_available()
            while not queue.empty():
                collected.append(queue.get_nowait().payload)
            if len(collected) == 8 and metrics.rotations_detected == 3:
                break

        assert collected == [f"ID={i:03d}".encode("utf-8") for i in range(1, 9)]
        assert b"ANCIENT_PREEXISTING" not in collected
        assert metrics.rotations_detected == 3
        assert metrics.dropped_lines == 0

        tailer.close()

    def test_step3_ignores_non_contiguous_stray_numeric_file_created_at_runtime(self, tmp_path: Path) -> None:
        """Kiểm tra tệp số lẻ không liên tiếp (.99) tạo sau khi chạy không bị đọc nhầm hoặc rò handle."""
        log_file = tmp_path / "rot.log"
        log_file.write_bytes(b"ID=001\nID=002\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=1)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        first = tailer.read_available()
        assert [e.payload for e in first] == [b"ID=001"]
        assert queue.full()

        # Xoay 2 lần trong lúc queue đầy -> tạo rot.log.2 và rot.log.1 hợp lệ
        log_file.rename(tmp_path / "rot.log.1")
        log_file.write_bytes(b"ID=003\nID=004\n")

        (tmp_path / "rot.log.1").rename(tmp_path / "rot.log.2")
        log_file.rename(tmp_path / "rot.log.1")
        log_file.write_bytes(b"ID=005\nID=006\n")

        # Tạo thêm tệp số nhảy cóc sau khi đã mở file
        stray_file = tmp_path / "rot.log.99"
        stray_file.write_bytes(b"STRAY_NON_CONTIGUOUS\n")

        assert tailer.read_available() == []

        collected = [queue.get_nowait().payload]
        for _ in range(15):
            tailer.read_available()
            while not queue.empty():
                collected.append(queue.get_nowait().payload)
            if len(collected) == 6 and metrics.rotations_detected == 2:
                break

        assert collected == [f"ID={i:03d}".encode("utf-8") for i in range(1, 7)]
        assert b"STRAY_NON_CONTIGUOUS" not in collected
        assert metrics.rotations_detected == 2
        assert metrics.dropped_lines == 0

        tailer.close()
        # Xác nhận handle tới tệp .99 không bị giữ lại (có thể xóa sạch trên Windows)
        stray_file.unlink()

    def test_step3_sequential_rotation_reads_dot2_when_anchor_dot1_unlinked_before_poll(self, tmp_path: Path) -> None:
        """Ở chế độ đặt tên tăng dần, nếu tệp mốc .1 bị dọn trước lượt poll thì vẫn không được bỏ qua .2."""
        log_file = tmp_path / "seq_prune.log"
        log_file.write_bytes(b"F0_LINE1\nF0_LINE2\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=1)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, allowed_dir=tmp_path, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        assert [e.payload for e in tailer.read_available()] == [b"F0_LINE1"]
        assert queue.full()

        # Xoay 2 lần đặt tên tăng dần (.1 rồi .2), sau đó xóa mất tệp mốc .1 trước lượt poll
        log_file.rename(tmp_path / "seq_prune.log.1")
        log_file.write_bytes(b"F1_LINE1\nF1_LINE2\n")
        log_file.rename(tmp_path / "seq_prune.log.2")
        log_file.write_bytes(b"F2_LINE1\n")
        (tmp_path / "seq_prune.log.1").unlink()

        assert tailer.read_available() == []

        collected = [queue.get_nowait().payload]
        for _ in range(12):
            tailer.read_available()
            while not queue.empty():
                collected.append(queue.get_nowait().payload)
            if len(collected) == 5 and metrics.rotations_detected == 2:
                break

        assert collected == [b"F0_LINE1", b"F0_LINE2", b"F1_LINE1", b"F1_LINE2", b"F2_LINE1"]
        assert metrics.rotations_detected == 2
        assert metrics.dropped_lines == 0

        tailer.close()

    def test_step3_logrotate_naming_does_not_read_unexpected_dot2_when_anchor_is_dot1(self, tmp_path: Path) -> None:
        """Khi chốt rotation_naming='logrotate', sự xuất hiện .2 lúc anchor là .1 không bị nhận nhầm là mới hơn."""
        log_file = tmp_path / "strict_rot.log"
        log_file.write_bytes(b"F0_LINE1\nF0_LINE2\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=1)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(
            file_path=log_file,
            allowed_dir=tmp_path,
            from_beginning=True,
            rotation_naming="logrotate",
        )
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        assert [e.payload for e in tailer.read_available()] == [b"F0_LINE1"]

        log_file.rename(tmp_path / "strict_rot.log.1")
        (tmp_path / "strict_rot.log.2").write_bytes(b"UNRELATED_OLD_DOT2\n")
        log_file.write_bytes(b"F1_LINE1\n")

        collected = [queue.get_nowait().payload]
        for _ in range(8):
            tailer.read_available()
            while not queue.empty():
                collected.append(queue.get_nowait().payload)

        assert collected == [b"F0_LINE1", b"F0_LINE2", b"F1_LINE1"]
        assert b"UNRELATED_OLD_DOT2" not in collected
        tailer.close()

    @pytest.mark.asyncio
    async def test_step3_start_before_files_appear_snapshots_preexisting_archive_at_first_open(
        self, tmp_path: Path
    ) -> None:
        """start() lúc thư mục trống rồi mới chép cả .1 cũ + file mới trước open_file vẫn không đọc nhầm .1 -> .2."""
        log_file = tmp_path / "late_copy.log"
        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(
            file_path=log_file,
            allowed_dir=tmp_path,
            poll_interval=0.2,
            from_beginning=True,
        )
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        await tailer.start()
        assert queue.empty()

        # Chép cả archive cũ (.1) và file chính sau khi start() nhưng trước lần mở file đầu tiên
        (tmp_path / "late_copy.log.1").write_bytes(b"OLD_ARCHIVE_SHOULD_NOT_BE_READ\n")
        log_file.write_bytes(b"F0_LINE1\n")

        assert tailer.read_available() != []

        # Xoay file chính: archive cũ bị đẩy sang .2, file chính sang .1
        (tmp_path / "late_copy.log.1").rename(tmp_path / "late_copy.log.2")
        log_file.rename(tmp_path / "late_copy.log.1")
        log_file.write_bytes(b"F1_LINE1\n")

        tailer.read_available()
        await tailer.stop()

        collected = []
        while not queue.empty():
            collected.append(queue.get_nowait().payload)

        assert collected == [b"F0_LINE1", b"F1_LINE1"]
        assert b"OLD_ARCHIVE_SHOULD_NOT_BE_READ" not in collected

    # --------------------------------------------------------------------------
    # BƯỚC 4: Cơ chế thử lại khi tệp chưa sẵn sàng (Retry Policy)
    # --------------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_step4_file_not_found_retry(self, tmp_path: Path) -> None:
        """Kiểm tra cơ chế thử lại khi tệp chưa tồn tại lúc khởi động."""
        log_file = tmp_path / "delayed.log"
        assert not log_file.exists()

        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, poll_interval=0.05, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        await tailer.start()
        assert tailer.is_running is True

        await asyncio.sleep(0.12)
        assert metrics.open_failures >= 1
        assert queue.empty()

        log_file.write_bytes(b"Delayed Line 1\nDelayed Line 2\n")

        await asyncio.sleep(0.15)
        assert queue.qsize() == 2
        event1 = queue.get_nowait()
        assert event1.payload == b"Delayed Line 1"
        assert event1.channel == "file"

        await tailer.stop()
        assert tailer.is_running is False

    @pytest.mark.asyncio
    async def test_step4_from_beginning_false_reads_initial_lines_of_file_created_after_start(
        self, tmp_path: Path
    ) -> None:
        """Với from_beginning=False, tệp mới tạo sau start() phải được đọc từ đầu để không mất dòng mở đầu."""
        log_file = tmp_path / "created_after_start.log"
        assert not log_file.exists()

        queue: asyncio.Queue[RawEvent] = asyncio.Queue()
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, poll_interval=0.05, from_beginning=False)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        await tailer.start()
        log_file.write_bytes(b"LINE_WRITTEN_AFTER_START_1\nLINE_WRITTEN_AFTER_START_2\n")

        await asyncio.sleep(0.15)
        await tailer.stop()

        collected = []
        while not queue.empty():
            collected.append(queue.get_nowait().payload)
        assert collected == [b"LINE_WRITTEN_AFTER_START_1", b"LINE_WRITTEN_AFTER_START_2"]

    # --------------------------------------------------------------------------
    # BƯỚC 5: Giới hạn bộ nhớ trước enqueue & Kiểm soát hàng đợi (NFR-08)
    # --------------------------------------------------------------------------

    def test_step5_queue_full_stops_reading_before_enqueue(self, tmp_path: Path) -> None:
        """Khi queue đầy, dừng đọc đĩa trước khi cấp phát/enqueue và đọc tiếp khi có chỗ."""
        log_file = tmp_path / "bounded.log"
        log_file.write_bytes(b"Msg 1\nMsg 2\nMsg 3\nMsg 4\nMsg 5\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=2)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=True, overflow_policy="backpressure")
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        # Lần 1: Chỉ đọc và tạo đúng 2 RawEvent tương ứng sức chứa của queue
        events1 = tailer.read_available()
        assert [e.payload for e in events1] == [b"Msg 1", b"Msg 2"]
        assert queue.qsize() == 2
        assert metrics.total_lines_read == 2
        assert metrics.total_bytes_read == len(b"Msg 1\nMsg 2\n")
        assert tailer.current_offset == len(b"Msg 1\nMsg 2\n")
        assert metrics.backpressure_pauses >= 1

        # Lần 2: Queue vẫn đầy -> không đọc thêm bất kỳ byte nào từ đĩa
        bytes_before = metrics.total_bytes_read
        events2 = tailer.read_available()
        assert events2 == []
        assert metrics.total_bytes_read == bytes_before

        # Giải phóng queue -> đọc tiếp đúng phần còn lại theo thứ tự, không mất dòng
        assert [queue.get_nowait().payload for _ in range(2)] == [b"Msg 1", b"Msg 2"]
        events3 = tailer.read_available()
        assert [e.payload for e in events3] == [b"Msg 3", b"Msg 4"]

        assert [queue.get_nowait().payload for _ in range(2)] == [b"Msg 3", b"Msg 4"]
        events4 = tailer.read_available()
        assert [e.payload for e in events4] == [b"Msg 5"]
        assert queue.get_nowait().payload == b"Msg 5"

        tailer.close()

    def test_step5_bounded_chunk_read_and_max_line_length(self, tmp_path: Path) -> None:
        """Kiểm tra giới hạn read_chunk_size/max_bytes_per_poll và trần max_line_length cho buffer."""
        log_file = tmp_path / "fast_growth.log"
        # Ghi 10 dòng x 20 byte = 200 byte
        content = b"".join(f"Line {i:02d} padding ok!\n".encode("utf-8") for i in range(10))
        log_file.write_bytes(content)

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=100)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(
            file_path=log_file,
            from_beginning=True,
            read_chunk_size=32,
            max_bytes_per_poll=64,
            max_line_length=40,
        )
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        # Một lượt poll không được đọc vượt quá max_bytes_per_poll (64 bytes)
        events_first_poll = tailer.read_available()
        assert metrics.total_bytes_read <= 64
        assert len(events_first_poll) < 10

        # Đọc tiếp các lượt sau cho tới hết tệp
        collected = [e.payload for e in events_first_poll]
        for _ in range(10):
            collected.extend(e.payload for e in tailer.read_available())
        assert len(collected) == 10

        # Kiểm tra dòng vượt quá max_line_length (40 bytes) không làm phình _line_buffer
        with open(log_file, "ab") as f:
            f.write(b"X" * 120)
        tailer.read_available()
        assert len(tailer.line_buffer) <= 40
        assert metrics.oversized_lines_dropped == 1

        with open(log_file, "ab") as f:
            f.write(b"TRAILING_OVER\nValid after huge\n")
        tailer.read_available()
        tailer.read_available()

        tail_items = []
        while not queue.empty():
            tail_items.append(queue.get_nowait().payload)
        assert tail_items[-1] == b"Valid after huge"

        tailer.close()

    def test_step5_drop_policy_when_configured(self, tmp_path: Path) -> None:
        """Kiểm tra chế độ overflow_policy='drop' vẫn giới hạn RAM và không tạo list thừa."""
        log_file = tmp_path / "drop_policy.log"
        log_file.write_bytes(b"Msg 1\nMsg 2\nMsg 3\nMsg 4\nMsg 5\n")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=2)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=True, overflow_policy="drop")
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        events = tailer.read_available()
        assert [e.payload for e in events] == [b"Msg 1", b"Msg 2"]
        assert queue.qsize() == 2
        assert metrics.dropped_lines == 3

        tailer.close()

    # --------------------------------------------------------------------------
    # BƯỚC 6: Tích hợp vòng đời FastAPI Lifespan & E2E Batch Import (FR-03)
    # --------------------------------------------------------------------------

    def test_step6_fastapi_lifespan_integration(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Kiểm tra tích hợp vòng đời FastAPI Lifespan và Graceful Shutdown."""
        log_file = tmp_path / "lifespan.log"
        log_file.write_bytes(b"Initial line\n")

        monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
        monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "true")
        monkeypatch.setenv("N42_FILE_TAILER_PATH", str(log_file))
        monkeypatch.setenv("N42_LAB_LOGS_DIR", str(tmp_path))
        monkeypatch.setenv("N42_FILE_TAILER_FROM_BEGINNING", "true")
        monkeypatch.setenv("N42_FILE_TAILER_POLL_INTERVAL", "0.05")

        while not ingest_queue.empty():
            ingest_queue.get_nowait()

        with TestClient(app):
            tailer = getattr(app.state, "file_tailer", None)
            assert tailer is not None
            assert tailer.is_running is True
            assert tailer.config.rotation_mode == "rename"

            with open(log_file, "ab") as f:
                f.write(b"Lifespan dynamic event\n")

            time.sleep(0.15)

            # Thực hiện rename/create rotation ngay trong lúc FastAPI Lifespan đang chạy
            log_file.rename(tmp_path / "lifespan.log.1")
            log_file.write_bytes(b"Lifespan rotated event\n")

            time.sleep(0.2)

            received = [ingest_queue.get_nowait() for _ in range(ingest_queue.qsize())]
            assert [ev.payload for ev in received] == [
                b"Initial line",
                b"Lifespan dynamic event",
                b"Lifespan rotated event",
            ]
            assert all(ev.channel == "file" for ev in received)
            assert tailer.metrics.rotations_detected == 1

        assert tailer.is_running is False

    def test_step6_tc_ing_011_batch_100_lines(self, tmp_path: Path) -> None:
        """TC-ING-011: Nạp batch 100 dòng Syslog chuẩn từ file vào hàng đợi (FR-03)."""
        log_file = tmp_path / "batch_100.log"
        lines = [
            f"<134>Nov 18 12:00:{i:02d} router-01 %LINK-3-UPDOWN: Interface Gi0/{i} changed state to up\n".encode(
                "utf-8"
            )
            for i in range(100)
        ]
        log_file.write_bytes(b"".join(lines))

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=10_000)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(file_path=log_file, from_beginning=True)
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)

        events = tailer.read_available()
        assert len(events) == 100
        assert queue.qsize() == 100
        assert metrics.total_lines_read == 100
        assert metrics.dropped_lines == 0

        first_event = queue.get_nowait()
        assert b"Interface Gi0/0" in first_event.payload
        assert first_event.channel == "file"

        tailer.close()

    def test_step6_tc_ing_012_013_empty_file_and_non_utf8_bytes(self, tmp_path: Path) -> None:
        """TC-ING-012/013: Tệp 0 byte an toàn, giữ nguyên bytes non-UTF8 và tách số nhận/chuyển/drop."""
        empty_file = tmp_path / "empty.log"
        empty_file.write_bytes(b"")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=3)
        metrics = FileTailerMetrics()
        empty_tailer = FileTailer(
            config=FileTailerConfig(file_path=empty_file, from_beginning=True),
            queue=queue,
            metrics=metrics,
        )
        assert empty_tailer.read_available() == []
        assert metrics.total_lines_read == 0
        assert metrics.lines_forwarded == 0
        empty_tailer.close()

        mixed_file = tmp_path / "mixed.log"
        # Dòng 1 hợp lệ, dòng 2 chứa bytes non-UTF8, dòng 3 & 4 hợp lệ (vượt maxsize=3 với overflow_policy='drop')
        mixed_file.write_bytes(b"Valid line 1\nBad bytes \xff\xfe\x00\nValid line 3\nValid line 4\n")

        mixed_metrics = FileTailerMetrics()
        mixed_tailer = FileTailer(
            config=FileTailerConfig(file_path=mixed_file, from_beginning=True, overflow_policy="drop"),
            queue=queue,
            metrics=mixed_metrics,
        )
        events = mixed_tailer.read_available()
        assert len(events) == 3
        assert events[1].payload == b"Bad bytes \xff\xfe\x00"
        assert mixed_metrics.total_lines_read == 4
        assert mixed_metrics.lines_forwarded == 3
        assert mixed_metrics.dropped_lines == 1

        mixed_tailer.close()

    @pytest.mark.asyncio
    async def test_step6_async_multi_rotation_under_slow_consumer(self, tmp_path: Path) -> None:
        """End-to-end bất đồng bộ: consumer chậm + queue nhỏ + xoay tệp 3 lần liên tiếp không mất ID nào."""
        log_file = tmp_path / "async_multi.log"
        log_file.write_bytes(b"")

        queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=2)
        metrics = FileTailerMetrics()
        config = FileTailerConfig(
            file_path=log_file,
            allowed_dir=tmp_path,
            poll_interval=0.02,
            from_beginning=True,
        )
        tailer = FileTailer(config=config, queue=queue, metrics=metrics)
        await tailer.start()

        received: list[bytes] = []

        async def slow_consumer() -> None:
            while len(received) < 20:
                ev = await asyncio.wait_for(queue.get(), timeout=3.0)
                received.append(ev.payload)
                await asyncio.sleep(0.015)

        consumer_task = asyncio.create_task(slow_consumer())

        # Ghi 20 dòng qua 3 lần xoay tệp
        with open(log_file, "ab") as f:
            for i in range(1, 6):
                f.write(f"ID={i:03d}\n".encode("utf-8"))

        log_file.rename(tmp_path / "async_multi.log.1")
        with open(log_file, "wb") as f:
            for i in range(6, 11):
                f.write(f"ID={i:03d}\n".encode("utf-8"))

        (tmp_path / "async_multi.log.1").rename(tmp_path / "async_multi.log.2")
        log_file.rename(tmp_path / "async_multi.log.1")
        with open(log_file, "wb") as f:
            for i in range(11, 16):
                f.write(f"ID={i:03d}\n".encode("utf-8"))

        await asyncio.sleep(0.05)

        (tmp_path / "async_multi.log.2").rename(tmp_path / "async_multi.log.3")
        (tmp_path / "async_multi.log.1").rename(tmp_path / "async_multi.log.2")
        log_file.rename(tmp_path / "async_multi.log.1")
        with open(log_file, "wb") as f:
            for i in range(16, 21):
                f.write(f"ID={i:03d}\n".encode("utf-8"))

        await consumer_task
        await tailer.stop()

        assert received == [f"ID={i:03d}".encode("utf-8") for i in range(1, 21)]
        assert metrics.rotations_detected == 3
        assert metrics.dropped_lines == 0
