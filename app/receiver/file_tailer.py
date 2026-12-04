"""File Watcher / File Tailer Adapter (Module M1 - BE1).

Chịu trách nhiệm theo dõi và đọc liên tục các dòng log mới phát sinh từ tệp
trong môi trường lab, xử lý bộ đệm dòng dở dang, hỗ trợ xoay tệp (log rotation),
giới hạn bộ nhớ trước enqueue và đóng gói thành RawEvent nạp vào hàng đợi.
Truy vết: FR-03, AC-01/07, TC-ING-011..013, TC-SEC-006, NFR-08.
"""

import asyncio
import codecs
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
import ipaddress
import logging
import math
import os
from pathlib import Path
from typing import BinaryIO, Deque, Dict, List, Literal, Optional, Set, Tuple, Union

from app.models.raw_event import RawEvent

logger = logging.getLogger(__name__)

DEFAULT_POLL_INTERVAL = 0.1  # Giây
DEFAULT_MAX_LINE_LENGTH = 65536  # 64 KB
DEFAULT_READ_CHUNK_SIZE = 65536  # 64 KB mỗi lần đọc đĩa
DEFAULT_MAX_BYTES_PER_POLL = 262144  # 256 KB tối đa mỗi lượt poll
DEFAULT_SOURCE_IP = "127.0.0.1"
DEFAULT_ROTATION_MODE: Literal["rename", "rename_or_truncate"] = "rename"
DEFAULT_ROTATION_NAMING: Literal["auto", "logrotate", "sequential"] = "auto"
DEFAULT_MAX_PENDING_ROTATIONS = 32
MAX_HISTORY_ENTRIES = 128
HEAD_PREFIX_BYTES = 256

_RotationCandidate = Tuple[Path, int, int, BinaryIO, Tuple[int, int]]


@dataclass
class _OpenSegment:
    """Đại diện cho một phân đoạn tệp đang mở chờ đọc vét theo thứ tự xoay tệp."""

    file: BinaryIO
    file_id: Optional[Tuple[int, int]]
    offset: int = 0
    mtime_ns: int = 0


def _open_shared_read(path: Path) -> BinaryIO:
    """Mở tệp ở chế độ đọc nhị phân, cho phép đổi tên/xóa khi đang mở trên Windows."""
    if os.name == "nt":
        import ctypes
        import msvcrt

        generic_read = 0x80000000
        share_all = 0x00000001 | 0x00000002 | 0x00000004  # READ | WRITE | DELETE
        open_existing = 3
        normal_attr = 0x80

        handle = ctypes.windll.kernel32.CreateFileW(
            str(path),
            generic_read,
            share_all,
            None,
            open_existing,
            normal_attr,
            None,
        )
        invalid_handle = ctypes.c_void_p(-1).value
        if handle in (-1, invalid_handle):
            raise ctypes.WinError()

        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
        except Exception:
            ctypes.windll.kernel32.CloseHandle(handle)
            raise
        return os.fdopen(fd, "rb")

    return open(path, "rb")


@dataclass
class FileTailerConfig:
    """Cấu hình cho FileTailer với kiểm tra an toàn đường dẫn và giới hạn bộ nhớ.

    Chính sách rotation:
    - 'rename' (mặc định được hỗ trợ cho lab & runtime): chỉ xoay tệp khi đổi định danh
      tệp (rename/create với inode mới), đảm bảo đối soát 100% ID không sót/trùng dòng.
    - 'rename_or_truncate': tùy chọn bổ sung cho kịch bản copytruncate; lưu ý giới hạn cố hữu
      là có thể mất các dòng đầu nếu tệp bị truncate và ghi bù >= _last_offset với phần đầu
      (HEAD_PREFIX_BYTES) giống hệt tệp cũ trong cùng một chu kỳ poll.
    Lưu ý: trạng thái offset lưu trong RAM; khi restart tiến trình tuân theo from_beginning.
    """

    file_path: Union[str, Path]
    allowed_dir: Optional[Union[str, Path]] = None
    poll_interval: float = DEFAULT_POLL_INTERVAL
    from_beginning: bool = False
    encoding: str = "utf-8"
    source_ip: str = DEFAULT_SOURCE_IP
    max_line_length: int = DEFAULT_MAX_LINE_LENGTH
    read_chunk_size: int = DEFAULT_READ_CHUNK_SIZE
    max_bytes_per_poll: int = DEFAULT_MAX_BYTES_PER_POLL
    overflow_policy: Literal["backpressure", "drop"] = "backpressure"
    rotation_mode: Literal["rename", "rename_or_truncate"] = DEFAULT_ROTATION_MODE
    rotation_naming: Literal["auto", "logrotate", "sequential"] = DEFAULT_ROTATION_NAMING
    max_pending_rotations: int = DEFAULT_MAX_PENDING_ROTATIONS

    def __post_init__(self) -> None:
        """Thẩm định cấu hình, giới hạn bộ nhớ và chống Path Traversal (TC-SEC-006)."""
        if not math.isfinite(self.poll_interval) or self.poll_interval < 0:
            raise ValueError("poll_interval phải là số hữu hạn không âm")
        if self.max_line_length <= 0:
            raise ValueError("max_line_length phải lớn hơn 0")
        if self.read_chunk_size <= 0:
            raise ValueError("read_chunk_size phải lớn hơn 0")
        if self.max_bytes_per_poll <= 0:
            raise ValueError("max_bytes_per_poll phải lớn hơn 0")
        if self.max_pending_rotations <= 0:
            raise ValueError("max_pending_rotations phải lớn hơn 0")
        if self.overflow_policy not in ("backpressure", "drop"):
            raise ValueError(f"overflow_policy không hợp lệ: '{self.overflow_policy}'")
        if self.rotation_mode not in ("rename", "rename_or_truncate"):
            raise ValueError(f"rotation_mode không hợp lệ: '{self.rotation_mode}'")
        if self.rotation_naming not in ("auto", "logrotate", "sequential"):
            raise ValueError(f"rotation_naming không hợp lệ: '{self.rotation_naming}'")

        if not isinstance(self.source_ip, str) or not self.source_ip.strip():
            raise ValueError("source_ip không hợp lệ")
        try:
            self.source_ip = str(ipaddress.ip_address(self.source_ip.strip()))
        except ValueError as err:
            raise ValueError(f"source_ip không hợp lệ: '{self.source_ip}'") from err

        if not isinstance(self.encoding, str) or not self.encoding.strip():
            raise ValueError("encoding không hợp lệ")
        try:
            codecs.lookup(self.encoding)
        except LookupError as err:
            raise ValueError(f"encoding không hợp lệ: '{self.encoding}'") from err

        raw_path = Path(self.file_path)

        if self.allowed_dir is not None:
            resolved_allowed = Path(self.allowed_dir).resolve()
            target_path = (resolved_allowed / raw_path).resolve() if not raw_path.is_absolute() else raw_path.resolve()

            try:
                target_path.relative_to(resolved_allowed)
            except ValueError:
                raise ValueError(
                    f"Path traversal detected: '{self.file_path}' nằm ngoài thư mục cho phép '{self.allowed_dir}'"
                )
            self.file_path = target_path
            self.allowed_dir = resolved_allowed
        else:
            if ".." in raw_path.parts:
                raise ValueError(f"Path traversal detected: '{self.file_path}' chứa ký tự chuyển hướng thư mục '..'")
            self.file_path = raw_path.resolve()


@dataclass
class FileTailerMetrics:
    """Bộ đếm chỉ số hoạt động của FileTailer (tách riêng nhận, chuyển tiếp, từ chối)."""

    total_lines_read: int = 0
    lines_forwarded: int = 0
    total_bytes_read: int = 0
    incomplete_lines_buffered: int = 0
    rotations_detected: int = 0
    dropped_lines: int = 0
    oversized_lines_dropped: int = 0
    backpressure_pauses: int = 0
    open_failures: int = 0


class FileTailer:
    """Bộ thu thập log liên tục từ tệp tin (File Watcher / Tailer)."""

    def __init__(
        self,
        config: FileTailerConfig,
        queue: Optional[object] = None,
        metrics: Optional[FileTailerMetrics] = None,
    ) -> None:
        self.config = config
        self.queue = queue
        self.metrics = metrics or FileTailerMetrics()

        self._file: Optional[BinaryIO] = None
        self._last_offset: int = 0
        self._last_mtime_ns: int = 0
        self._line_buffer: bytes = b""
        self._head_prefix: bytes = b""
        self._skipping_oversized_line: bool = False
        self._has_opened_once: bool = False
        self._awaited_missing_file_on_start: bool = False
        self._siblings_snapshotted: bool = False
        self._is_running: bool = False
        self._file_id: Optional[Tuple[int, int]] = None
        self._last_anchor_idx: Optional[int] = None
        self._task: Optional[asyncio.Task] = None
        self._pending_segments: Deque[_OpenSegment] = deque()
        self._preexisting_siblings: Set[Tuple[int, int]] = set()
        self._drained_history: "OrderedDict[Tuple[int, int], None]" = OrderedDict()

    @property
    def is_running(self) -> bool:
        return self._is_running

    @property
    def current_offset(self) -> int:
        return self._last_offset

    @property
    def line_buffer(self) -> bytes:
        return self._line_buffer

    def _get_file_id(self, stat_result: os.stat_result) -> Optional[Tuple[int, int]]:
        """Trả về định danh tệp (st_ino, st_dev) nếu hệ thống tệp hỗ trợ inode."""
        ino = getattr(stat_result, "st_ino", 0)
        dev = getattr(stat_result, "st_dev", 0)
        if ino:
            return (int(ino), int(dev))
        return None

    def _is_queue_full(self) -> bool:
        """Kiểm tra hàng đợi đã đầy hay chưa trước khi cấp phát/đọc thêm dữ liệu."""
        return self.queue is not None and hasattr(self.queue, "full") and bool(self.queue.full())

    def _is_within_allowed_dir(self, path: Path) -> bool:
        """Xác minh đường dẫn thực (sau resolve symlink) nằm trong allowed_dir."""
        if self.config.allowed_dir is None:
            return True
        try:
            path.resolve().relative_to(self.config.allowed_dir)
            return True
        except (OSError, ValueError):
            return False

    def _reset_stream_state(self) -> None:
        """Đặt lại bộ đệm dòng khi chuyển tệp hoặc truncate."""
        self._line_buffer = b""
        self._skipping_oversized_line = False
        self.metrics.incomplete_lines_buffered = 0

    def _refresh_head_prefix(self) -> None:
        """Lưu lại tối đa HEAD_PREFIX_BYTES đầu tệp để phát hiện ghi đè sau truncate."""
        if self._file is None or self._file.closed or self._last_offset <= 0:
            return
        target_len = min(self._last_offset, HEAD_PREFIX_BYTES)
        if len(self._head_prefix) >= target_len:
            return
        saved_pos = self._file.tell()
        try:
            self._file.seek(0, os.SEEK_SET)
            self._head_prefix = self._file.read(target_len)
        except OSError:
            pass
        finally:
            self._file.seek(saved_pos, os.SEEK_SET)

    def _has_head_prefix_changed(self) -> bool:
        """Kiểm tra phần đầu tệp đã bị thay đổi do truncate + ghi đè nhanh hay chưa."""
        if self._file is None or self._file.closed or self._last_offset <= 0 or not self._head_prefix:
            return False
        saved_pos = self._file.tell()
        try:
            self._file.seek(0, os.SEEK_SET)
            current_head = self._file.read(len(self._head_prefix))
            return current_head != self._head_prefix
        except OSError:
            return False
        finally:
            self._file.seek(saved_pos, os.SEEK_SET)

    def open_file(self, seek_to_end: Optional[bool] = None) -> bool:
        """Mở tệp tin và định vị con trỏ đọc ban đầu."""
        target_path = Path(self.config.file_path)
        if not target_path.exists() or not target_path.is_file() or not self._is_within_allowed_dir(target_path):
            if not self._has_opened_once:
                self._awaited_missing_file_on_start = True
            self.metrics.open_failures += 1
            return False

        opened_handle: Optional[BinaryIO] = None
        try:
            opened_handle = _open_shared_read(target_path)
            stat_res = os.fstat(opened_handle.fileno())
            if not self._siblings_snapshotted:
                self._snapshot_preexisting_siblings(target_path)
                self._siblings_snapshotted = True

            self._file_id = self._get_file_id(stat_res)
            self._last_mtime_ns = int(stat_res.st_mtime_ns)

            if seek_to_end is not None:
                should_seek_end = seek_to_end
            elif self._has_opened_once or self._awaited_missing_file_on_start:
                # Mở lại sau rotation hoặc mở tệp mới tạo sau khi start đã chờ: đọc từ byte 0
                should_seek_end = False
            else:
                should_seek_end = not self.config.from_beginning

            if should_seek_end:
                opened_handle.seek(0, os.SEEK_END)
                file_size = opened_handle.tell()
                # Nếu tệp đang kết thúc giữa dòng (chưa có \n), bỏ qua phần nối tiếp
                # cho tới \n đầu tiên để tránh phát mảnh dòng dở khi mở ở EOF.
                if file_size > 0:
                    opened_handle.seek(file_size - 1, os.SEEK_SET)
                    self._skipping_oversized_line = opened_handle.read(1) != b"\n"
                else:
                    self._skipping_oversized_line = False
                self._last_offset = file_size
            else:
                opened_handle.seek(0, os.SEEK_SET)
                self._skipping_oversized_line = False
                self._last_offset = 0

            self._file = opened_handle
            self._has_opened_once = True
            self._awaited_missing_file_on_start = False
            self._head_prefix = b""
            self._refresh_head_prefix()
            logger.info("FileTailer opened file %s at offset %d", target_path, self._last_offset)
            return True
        except (OSError, PermissionError) as err:
            if opened_handle is not None and not opened_handle.closed:
                opened_handle.close()
            logger.warning("FileTailer could not open %s: %s", target_path, err)
            self.metrics.open_failures += 1
            return False

    def close(self) -> None:
        """Đóng tệp hiện tại, các phân đoạn chờ xoay và giải phóng tài nguyên."""
        if self._file and not self._file.closed:
            self._file.close()
        while self._pending_segments:
            seg = self._pending_segments.popleft()
            if not seg.file.closed:
                seg.file.close()
        self._file = None
        self._last_offset = 0
        self._file_id = None
        self._last_anchor_idx = None
        self._has_opened_once = False
        self._awaited_missing_file_on_start = False
        self._siblings_snapshotted = False
        self._head_prefix = b""
        self._preexisting_siblings.clear()
        self._drained_history.clear()
        self._reset_stream_state()

    @staticmethod
    def _extract_rotation_index(path: Path, target_path: Path) -> Optional[int]:
        """Trích xuất chỉ số xoay số học chính tắc (<target>.<N> với N >= 1, không 0 dẫn đầu)."""
        norm_name = os.path.normcase(path.name)
        prefix = os.path.normcase(f"{target_path.name}.")
        if not norm_name.startswith(prefix):
            return None
        suffix_part = path.name[len(prefix) :]
        if suffix_part.isascii() and suffix_part.isdigit() and not suffix_part.startswith("0"):
            return int(suffix_part)
        return None

    def _iter_rotated_sibling_paths(self, target_path: Path) -> List[Path]:
        """Chỉ liệt kê các tệp xoay hợp lệ có hậu tố số nguyên dương <target>.<N> trong thư mục cho phép."""
        try:
            entries = list(target_path.parent.iterdir())
        except OSError:
            return []

        norm_target = os.path.normcase(target_path.name)
        siblings: List[Path] = []
        for entry in entries:
            if os.path.normcase(entry.name) == norm_target or not entry.is_file():
                continue
            if self._extract_rotation_index(entry, target_path) is None:
                continue
            if not self._is_within_allowed_dir(entry):
                continue
            siblings.append(entry)

        return siblings

    def _snapshot_preexisting_siblings(self, target_path: Path) -> None:
        """Ghi nhận file_id các tệp xoay đã tồn tại trước khi khởi động để không đọc nhầm lịch sử cũ."""
        self._preexisting_siblings.clear()
        for sib in self._iter_rotated_sibling_paths(target_path):
            try:
                st = os.stat(sib)
            except OSError:
                continue
            sib_id = self._get_file_id(st)
            if sib_id is not None:
                self._preexisting_siblings.add(sib_id)

    def _record_drained_segment(self, file_id: Optional[Tuple[int, int]]) -> None:
        """Lưu dấu file_id của phân đoạn đã đọc xong hoặc bị loại để tránh phát hiện lại."""
        if file_id is None:
            return
        if file_id in self._drained_history:
            self._drained_history.move_to_end(file_id)
        self._drained_history[file_id] = None
        while len(self._drained_history) > MAX_HISTORY_ENTRIES:
            self._drained_history.popitem(last=False)

    def _is_known_or_open_segment(self, file_id: Optional[Tuple[int, int]]) -> bool:
        """Kiểm tra file_id có đang mở, đang chờ hoặc đã thuộc lịch sử trước đó không."""
        if file_id is None:
            return True
        if file_id == self._file_id:
            return True
        if any(seg.file_id == file_id for seg in self._pending_segments):
            return True
        if file_id in self._preexisting_siblings or file_id in self._drained_history:
            return True
        return False

    def _count_lines_bounded(self, f: BinaryIO, start_offset: int) -> int:
        """Đếm số dòng chưa đọc theo chunk giới hạn khi một phân đoạn bị loại do tràn hàng đợi xoay."""
        count = 0
        saw_trailing_bytes = False
        try:
            f.seek(start_offset, os.SEEK_SET)
            while True:
                chunk = f.read(self.config.read_chunk_size)
                if not chunk:
                    break
                count += chunk.count(b"\n")
                saw_trailing_bytes = not chunk.endswith(b"\n")
            return count + (1 if saw_trailing_bytes else 0)
        except OSError:
            return 1

    def _enqueue_pending_segment(self, seg: _OpenSegment) -> None:
        """Đưa phân đoạn mới vào hàng chờ xoay; nếu vượt ngưỡng thì loại cũ nhất và ghi nhận dropped_lines."""
        if len(self._pending_segments) >= self.config.max_pending_rotations:
            evicted = self._pending_segments.popleft()
            dropped = self._count_lines_bounded(evicted.file, evicted.offset)
            self.metrics.dropped_lines += dropped
            self._record_drained_segment(evicted.file_id)
            if not evicted.file.closed:
                evicted.file.close()
            logger.warning(
                "Pending rotation segments exceeded limit (%d); dropped %d unread lines",
                self.config.max_pending_rotations,
                dropped,
            )
        self._pending_segments.append(seg)

    @staticmethod
    def _collect_decrement_chain(by_idx: Dict[int, _RotationCandidate], start_idx: int) -> List[_RotationCandidate]:
        """Thu thập chuỗi chỉ số giảm dần liên tiếp (start_idx, start_idx - 1, ... >= 1)."""
        chain: List[_RotationCandidate] = []
        idx = start_idx
        while idx >= 1 and idx in by_idx:
            chain.append(by_idx[idx])
            idx -= 1
        return chain

    @staticmethod
    def _collect_increment_chain(by_idx: Dict[int, _RotationCandidate], start_idx: int) -> List[_RotationCandidate]:
        """Thu thập chuỗi chỉ số tăng dần liên tiếp (start_idx, start_idx + 1, ...)."""
        chain: List[_RotationCandidate] = []
        idx = start_idx
        while idx in by_idx:
            chain.append(by_idx[idx])
            idx += 1
        return chain

    def _resolve_sequential_start_idx(self, by_idx: Dict[int, _RotationCandidate]) -> Optional[int]:
        """Xác định chỉ số khởi đầu cho chuỗi tăng dần khi tệp mốc đã bị dọn khỏi đĩa."""
        if not by_idx:
            return None
        if self._last_anchor_idx is not None and (self._last_anchor_idx + 1) in by_idx:
            return self._last_anchor_idx + 1
        higher_candidates = [idx for idx in by_idx if self._last_anchor_idx is None or idx > self._last_anchor_idx]
        if higher_candidates:
            return min(higher_candidates)
        return min(by_idx)

    def _select_rotation_chain(
        self,
        anchor_idx: Optional[int],
        by_idx: Dict[int, _RotationCandidate],
    ) -> List[_RotationCandidate]:
        """Chọn danh sách tệp xoay theo đúng quy ước đặt tên và thứ tự đọc kế tiếp."""
        naming = self.config.rotation_naming
        selected: List[_RotationCandidate] = []

        if anchor_idx is not None:
            self._last_anchor_idx = anchor_idx
            if naming == "logrotate":
                selected = self._collect_decrement_chain(by_idx, anchor_idx - 1)
            elif naming == "sequential":
                selected = self._collect_increment_chain(by_idx, anchor_idx + 1)
            elif (anchor_idx - 1) in by_idx:
                selected = self._collect_decrement_chain(by_idx, anchor_idx - 1)
            elif (anchor_idx + 1) in by_idx:
                selected = self._collect_increment_chain(by_idx, anchor_idx + 1)
            return selected

        # Khi tệp mốc xoay trên đĩa đã biến mất (anchor_idx is None)
        if naming == "logrotate":
            if 1 in by_idx:
                selected = list(reversed(self._collect_increment_chain(by_idx, 1)))
        elif naming == "sequential":
            start_idx = self._resolve_sequential_start_idx(by_idx)
            if start_idx is not None:
                selected = self._collect_increment_chain(by_idx, start_idx)
        elif 1 in by_idx:
            selected = list(reversed(self._collect_increment_chain(by_idx, 1)))
        else:
            start_idx = self._resolve_sequential_start_idx(by_idx)
            if start_idx is not None:
                selected = self._collect_increment_chain(by_idx, start_idx)

        if selected and (naming == "sequential" or (naming == "auto" and 1 not in by_idx)):
            self._last_anchor_idx = selected[-1][1]
        return selected

    def _discover_rotations(self) -> None:
        """Phát hiện chuỗi xoay tệp liên tiếp (kể cả khi đang tạm dừng do queue đầy)."""
        if self._file is None:
            return
        target_path = Path(self.config.file_path)
        if not target_path.exists() or not self._is_within_allowed_dir(target_path):
            return

        try:
            curr_stat = os.stat(target_path)
        except OSError:
            return

        curr_id = self._get_file_id(curr_stat)
        latest_id = self._pending_segments[-1].file_id if self._pending_segments else self._file_id
        if latest_id is None or curr_id is None or curr_id == latest_id:
            return

        anchor_idx: Optional[int] = None
        candidates: List[_RotationCandidate] = []

        for sib in self._iter_rotated_sibling_paths(target_path):
            try:
                st = os.stat(sib)
            except OSError:
                continue

            cand_id = self._get_file_id(st)
            if cand_id == latest_id:
                anchor_idx = self._extract_rotation_index(sib, target_path)
                continue
            if cand_id is None or cand_id == curr_id or self._is_known_or_open_segment(cand_id):
                continue

            try:
                f = _open_shared_read(sib)
            except OSError:
                continue

            try:
                fstat = os.fstat(f.fileno())
                f_id = self._get_file_id(fstat)
                f_mtime = int(fstat.st_mtime_ns)
            except OSError:
                f.close()
                continue

            if f_id is None or f_id == curr_id or self._is_known_or_open_segment(f_id):
                f.close()
                continue

            rot_idx = self._extract_rotation_index(sib, target_path)
            if rot_idx is None:
                f.close()
                continue

            candidates.append((sib, rot_idx, f_mtime, f, f_id))

        by_idx: Dict[int, _RotationCandidate] = {}
        for item in candidates:
            rot_idx = item[1]
            if rot_idx in by_idx:
                item[3].close()
            else:
                by_idx[rot_idx] = item

        selected = self._select_rotation_chain(anchor_idx, by_idx)

        selected_handles = {id(item[3]) for item in selected}
        for _, _, _, handle, _ in candidates:
            if id(handle) not in selected_handles and not handle.closed:
                handle.close()

        for _, _, f_mtime, f, f_id in selected:
            self._enqueue_pending_segment(_OpenSegment(file=f, file_id=f_id, offset=0, mtime_ns=f_mtime))

        if not self._is_within_allowed_dir(target_path):
            return

        try:
            target_f = _open_shared_read(target_path)
        except OSError:
            return

        try:
            tstat = os.fstat(target_f.fileno())
            t_id = self._get_file_id(tstat)
            t_mtime = int(tstat.st_mtime_ns)
        except OSError:
            target_f.close()
            return

        if t_id is None or t_id == self._file_id or any(seg.file_id == t_id for seg in self._pending_segments):
            target_f.close()
            return

        self._preexisting_siblings.discard(t_id)
        self._drained_history.pop(t_id, None)
        self._enqueue_pending_segment(_OpenSegment(file=target_f, file_id=t_id, offset=0, mtime_ns=t_mtime))

    def _advance_to_next_segment(self) -> None:
        """Chuyển từ phân đoạn đã đọc vét xong sang phân đoạn kế tiếp trong hàng chờ xoay."""
        if self._file is not None:
            self._record_drained_segment(self._file_id)
            if not self._file.closed:
                self._file.close()

        next_seg = self._pending_segments.popleft()
        self._file = next_seg.file
        self._file_id = next_seg.file_id
        self._last_offset = next_seg.offset
        self._last_mtime_ns = next_seg.mtime_ns
        self._head_prefix = b""
        self._reset_stream_state()
        self._refresh_head_prefix()
        self.metrics.rotations_detected += 1

    def _read_within_budget(self, bytes_budget: int) -> Tuple[List[RawEvent], int, bool, bool]:
        """Đọc dữ liệu từ handle hiện tại trong giới hạn bytes_budget.

        Trả về: (events, remaining_budget, reached_eof, paused_by_backpressure).
        """
        events: List[RawEvent] = []
        reached_eof = False
        paused = False

        while bytes_budget > 0:
            if self.config.overflow_policy == "backpressure" and self._is_queue_full():
                self.metrics.backpressure_pauses += 1
                paused = True
                break

            to_read = min(self.config.read_chunk_size, bytes_budget)
            before_offset = self._last_offset
            chunk_events, chunk_eof, chunk_paused = self._read_bounded_chunk(to_read)
            events.extend(chunk_events)
            bytes_budget -= max(0, self._last_offset - before_offset)

            if chunk_paused:
                paused = True
                break
            if chunk_eof:
                reached_eof = True
                break

        return events, bytes_budget, reached_eof, paused

    def _drain_old_handle_before_switch(self, bytes_budget: int) -> Tuple[List[RawEvent], bool, int]:
        """Đọc vét phần còn lại của tệp cũ trong giới hạn bytes_budget trước khi đổi tệp.

        Trả về: (danh sách events vét được, đã đọc tới EOF hay chưa, ngân sách byte còn lại).
        """
        if self._file is None or self._file.closed:
            return [], True, bytes_budget

        drained, remaining_budget, reached_eof, paused = self._read_within_budget(bytes_budget)
        if paused or not reached_eof:
            return drained, False, remaining_budget

        # Không phát dòng dở dang (chưa kết thúc bằng \n) khi tệp cũ xoay đi;
        # xóa sạch buffer để tránh ghép nhầm sang dòng đầu tiên của tệp mới.
        if self._line_buffer:
            logger.warning(
                "Discarded incomplete trailing line (%d bytes) on rotated file",
                len(self._line_buffer),
            )
            self.metrics.dropped_lines += 1
            self._reset_stream_state()

        return drained, True, remaining_budget

    def check_log_rotation(self, bytes_budget: Optional[int] = None) -> Tuple[bool, List[RawEvent], int]:
        """Phát hiện và xử lý xoay tệp (ưu tiên đổi inode và hỗ trợ chuỗi xoay liên tiếp)."""
        budget = self.config.max_bytes_per_poll if bytes_budget is None else bytes_budget
        target_path = Path(self.config.file_path)
        if self._file is None:
            return False, [], budget

        self._discover_rotations()

        if self._pending_segments:
            all_drained: List[RawEvent] = []
            rotated_any = False
            while self._pending_segments:
                drained_events, fully_drained, budget = self._drain_old_handle_before_switch(budget)
                all_drained.extend(drained_events)
                if not fully_drained:
                    return rotated_any, all_drained, budget
                self._advance_to_next_segment()
                rotated_any = True
            return rotated_any, all_drained, budget

        if not target_path.exists():
            return False, [], budget

        try:
            curr_stat = os.stat(target_path)
            curr_size = curr_stat.st_size
            curr_mtime = int(curr_stat.st_mtime_ns)
            curr_id = self._get_file_id(curr_stat)

            # Cùng inode nhưng tệp bị thu nhỏ kích thước thực sự hoặc bị truncate + ghi đè nhanh
            # Tuyệt đối không kích hoạt rotation chỉ vì đổi mtime để tránh phát lại dòng cũ.
            if (
                self.config.rotation_mode == "rename_or_truncate"
                and (curr_id is None or self._file_id is None or curr_id == self._file_id)
                and (curr_size < self._last_offset or self._has_head_prefix_changed())
            ):
                logger.info(
                    "Log rotation detected (file truncated from %d to %d)",
                    self._last_offset,
                    curr_size,
                )
                self.metrics.rotations_detected += 1
                self._file.seek(0, os.SEEK_SET)
                self._last_offset = 0
                self._last_mtime_ns = curr_mtime
                self._head_prefix = b""
                self._reset_stream_state()
                return True, [], budget

        except (OSError, PermissionError) as err:
            logger.debug("Stat failed during rotation check: %s", err)

        return False, [], budget

    def _emit_line(self, clean_line: bytes, received_at: datetime) -> Optional[RawEvent]:
        """Kiểm tra độ dài, áp dụng queue policy và tạo RawEvent khi được chấp nhận."""
        if len(clean_line) > self.config.max_line_length:
            self.metrics.oversized_lines_dropped += 1
            self.metrics.dropped_lines += 1
            logger.warning(
                "Dropped oversized log line (%d bytes > max %d bytes)",
                len(clean_line),
                self.config.max_line_length,
            )
            return None

        self.metrics.total_lines_read += 1

        if self.queue is not None and self.config.overflow_policy == "drop" and self._is_queue_full():
            self.metrics.dropped_lines += 1
            logger.warning("Ingest queue full: dropped file log line: %s", clean_line[:40])
            return None

        event = RawEvent(
            payload=clean_line,
            source_ip=self.config.source_ip,
            received_at=received_at,
            channel="file",
        )

        if self.queue is not None:
            if not self._enqueue_event(event):
                return None
            self.metrics.lines_forwarded += 1

        return event

    def _enqueue_event(self, event: RawEvent) -> bool:
        """Đẩy event vào queue có kiểm soát dung lượng (Bounded Queue)."""
        if self.queue is None:
            return False

        try:
            if hasattr(self.queue, "full") and self.queue.full():
                self.metrics.dropped_lines += 1
                logger.warning("Ingest queue full: dropped file log line: %s", event.payload[:40])
                return False
            if hasattr(self.queue, "put_nowait"):
                self.queue.put_nowait(event)
                return True
        except Exception as err:
            self.metrics.dropped_lines += 1
            logger.warning("Could not enqueue RawEvent: %s", err)
            return False
        return False

    def _read_bounded_chunk(self, chunk_size: int) -> Tuple[List[RawEvent], bool, bool]:
        """Đọc tối đa chunk_size byte từ đĩa, giới hạn RAM trước enqueue.

        Trả về: (events, reached_eof, paused_by_backpressure).
        """
        if self._file is None or self._file.closed:
            return [], True, False

        chunk_start_offset = self._last_offset
        self._file.seek(chunk_start_offset)
        new_data = self._file.read(chunk_size)
        if not new_data:
            return [], True, False

        reached_eof = len(new_data) < chunk_size

        try:
            stat_after = os.fstat(self._file.fileno())
            self._last_mtime_ns = int(stat_after.st_mtime_ns)
        except OSError:
            pass

        # Nếu đang ở trạng thái xả bỏ phần dư của dòng quá dài, tìm \n tiếp theo mà không giữ RAM
        scan_start = 0
        if self._skipping_oversized_line:
            nl_idx = new_data.find(b"\n")
            if nl_idx == -1:
                self._last_offset = chunk_start_offset + len(new_data)
                self.metrics.total_bytes_read += len(new_data)
                self._refresh_head_prefix()
                return [], reached_eof, False
            scan_start = nl_idx + 1
            self._skipping_oversized_line = False

        effective_data = new_data[scan_start:]
        pre_buffer_len = len(self._line_buffer)
        combined = self._line_buffer + effective_data

        events: List[RawEvent] = []
        now = datetime.now(timezone.utc)
        pos = 0
        committed_offset = chunk_start_offset + scan_start
        committed_any_line = scan_start > 0

        while True:
            nl_pos = combined.find(b"\n", pos)
            if nl_pos == -1:
                break

            raw_line = combined[pos:nl_pos]
            line_end_pos = nl_pos + 1
            clean_line = raw_line.removesuffix(b"\r")

            # Kiểm tra hàng đợi TRƯỚC khi tạo RawEvent và tiêu thụ dòng tiếp theo
            if clean_line and self.config.overflow_policy == "backpressure" and self._is_queue_full():
                self.metrics.backpressure_pauses += 1
                if committed_any_line:
                    self._last_offset = committed_offset
                    self._reset_stream_state()
                else:
                    self._last_offset = chunk_start_offset
                self._file.seek(self._last_offset)
                self.metrics.total_bytes_read += self._last_offset - chunk_start_offset
                self._refresh_head_prefix()
                return events, False, True

            if clean_line:
                ev = self._emit_line(clean_line, now)
                if ev is not None:
                    events.append(ev)

            pos = line_end_pos
            if line_end_pos >= pre_buffer_len:
                committed_offset = chunk_start_offset + scan_start + (line_end_pos - pre_buffer_len)
                committed_any_line = True

        # Xử lý phần dòng chưa có \n ở cuối chunk (giới hạn chặt bởi max_line_length)
        trailing = combined[pos:]
        effective_trailing_len = len(trailing) - (1 if trailing.endswith(b"\r") else 0)
        if effective_trailing_len > self.config.max_line_length:
            self.metrics.oversized_lines_dropped += 1
            self.metrics.dropped_lines += 1
            logger.warning(
                "Cleared oversized incomplete line buffer (%d bytes > max %d bytes)",
                len(trailing),
                self.config.max_line_length,
            )
            self._line_buffer = b""
            self._skipping_oversized_line = True
            self.metrics.incomplete_lines_buffered = 0
        else:
            self._line_buffer = trailing
            self.metrics.incomplete_lines_buffered = len(self._line_buffer)

        self._last_offset = chunk_start_offset + len(new_data)
        self.metrics.total_bytes_read += len(new_data)
        self._refresh_head_prefix()
        return events, reached_eof, False

    def read_available(self) -> List[RawEvent]:
        """Đọc dữ liệu log có sẵn theo từng chunk giới hạn bộ nhớ."""
        if self._file is None and not self.open_file():
            if self.config.overflow_policy == "backpressure" and self._is_queue_full():
                self.metrics.backpressure_pauses += 1
            return []

        if self.config.overflow_policy == "backpressure" and self._is_queue_full():
            self._discover_rotations()
            self.metrics.backpressure_pauses += 1
            return []

        events: List[RawEvent] = []
        bytes_budget = self.config.max_bytes_per_poll

        _, drained_events, bytes_budget = self.check_log_rotation(bytes_budget)
        events.extend(drained_events)
        if bytes_budget <= 0 or (self.config.overflow_policy == "backpressure" and self._is_queue_full()):
            return events

        new_events, _, _, _ = self._read_within_budget(bytes_budget)
        events.extend(new_events)
        return events

    async def start(self) -> None:
        """Khởi động tác vụ nền theo dõi tệp (File Tailer Background Task)."""
        if self._is_running:
            return
        target_path = Path(self.config.file_path)
        if self._file is None:
            if target_path.exists() and target_path.is_file():
                self.open_file()
            else:
                self._awaited_missing_file_on_start = True
        self._is_running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("FileTailer background task started for %s", self.config.file_path)

    async def stop(self) -> None:
        """Dừng tác vụ nền và giải phóng tài nguyên (Graceful Shutdown)."""
        if not self._is_running:
            return
        self._is_running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self.close()
        logger.info("FileTailer background task stopped for %s", self.config.file_path)

    async def _run_loop(self) -> None:
        """Vòng lặp đọc tệp bất đồng bộ kèm cơ chế thử lại (Retry Loop)."""
        while self._is_running:
            try:
                self.read_available()
            except Exception as err:
                logger.warning("Error in FileTailer loop for %s: %s", self.config.file_path, err)

            try:
                await asyncio.sleep(self.config.poll_interval)
            except asyncio.CancelledError:
                break
