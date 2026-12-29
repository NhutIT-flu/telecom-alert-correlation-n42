from dataclasses import dataclass, field
import threading
from typing import Dict, Optional


@dataclass
class ReceiverMetrics:
    """Bộ đếm metrics nội bộ cho UDP Receiver (Module M1)."""

    udp_received_total: int = 0
    udp_enqueued_total: int = 0
    udp_truncated_total: int = 0
    udp_dropped_empty: int = 0
    udp_queue_full_drops: int = 0
    udp_handoff_drops: int = 0
    udp_errors: int = 0
    udp_socket_errors: int = 0
    udp_rejected_unregistered_ip: int = 0
    udp_rejected_disabled_device: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)
    _generation: int = field(default=0, init=False, repr=False, compare=False)

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def begin_datagram(self) -> int:
        """Tăng udp_received_total an toàn đa luồng và trả về epoch hiện tại."""
        with self._lock:
            self.udp_received_total += 1
            return self._generation

    def record_empty_drop(self, epoch: Optional[int] = None) -> None:
        with self._lock:
            if epoch is None or epoch == self._generation:
                self.udp_dropped_empty += 1

    def record_truncated(self, epoch: Optional[int] = None) -> None:
        with self._lock:
            if epoch is None or epoch == self._generation:
                self.udp_truncated_total += 1

    def record_enqueued(self, epoch: Optional[int] = None) -> None:
        with self._lock:
            if epoch is None or epoch == self._generation:
                self.udp_enqueued_total += 1

    def record_queue_full_drop(self, epoch: Optional[int] = None) -> None:
        with self._lock:
            if epoch is None or epoch == self._generation:
                self.udp_queue_full_drops += 1

    def record_handoff_drop(self, epoch: Optional[int] = None) -> None:
        with self._lock:
            if epoch is None or epoch == self._generation:
                self.udp_handoff_drops += 1

    def record_error(self, epoch: Optional[int] = None) -> None:
        with self._lock:
            if epoch is None or epoch == self._generation:
                self.udp_errors += 1

    def record_socket_error(self, epoch: Optional[int] = None) -> None:
        with self._lock:
            if epoch is None or epoch == self._generation:
                self.udp_socket_errors += 1

    def record_rejected_unregistered_ip(self, epoch: Optional[int] = None) -> None:
        with self._lock:
            if epoch is None or epoch == self._generation:
                self.udp_rejected_unregistered_ip += 1

    def record_rejected_disabled_device(self, epoch: Optional[int] = None) -> None:
        with self._lock:
            if epoch is None or epoch == self._generation:
                self.udp_rejected_disabled_device += 1

    def snapshot(self) -> Dict[str, int]:
        """Trả về bản sao nhất quán của các chỉ số hiện tại."""
        with self._lock:
            return {
                "udp_received_total": self.udp_received_total,
                "udp_enqueued_total": self.udp_enqueued_total,
                "udp_truncated_total": self.udp_truncated_total,
                "udp_dropped_empty": self.udp_dropped_empty,
                "udp_queue_full_drops": self.udp_queue_full_drops,
                "udp_handoff_drops": self.udp_handoff_drops,
                "udp_errors": self.udp_errors,
                "udp_socket_errors": self.udp_socket_errors,
                "udp_rejected_unregistered_ip": self.udp_rejected_unregistered_ip,
                "udp_rejected_disabled_device": self.udp_rejected_disabled_device,
            }

    def reset(self) -> None:
        """Đặt lại các bộ đếm về 0 và nâng epoch để cô lập callback đang chờ."""
        with self._lock:
            self._generation += 1
            self.udp_received_total = 0
            self.udp_enqueued_total = 0
            self.udp_truncated_total = 0
            self.udp_dropped_empty = 0
            self.udp_queue_full_drops = 0
            self.udp_handoff_drops = 0
            self.udp_errors = 0
            self.udp_socket_errors = 0
            self.udp_rejected_unregistered_ip = 0
            self.udp_rejected_disabled_device = 0
