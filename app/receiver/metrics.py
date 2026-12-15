from dataclasses import dataclass
from typing import Dict


@dataclass
class ReceiverMetrics:
    """Bộ đếm metrics nội bộ cho UDP Receiver (Module M1)."""

    udp_received_total: int = 0
    udp_enqueued_total: int = 0
    udp_truncated_total: int = 0
    udp_dropped_empty: int = 0
    udp_queue_full_drops: int = 0
    udp_errors: int = 0
    udp_rejected_unregistered_ip: int = 0
    udp_rejected_disabled_device: int = 0

    def snapshot(self) -> Dict[str, int]:
        """Trả về bản sao các chỉ số hiện tại."""
        return {
            "udp_received_total": self.udp_received_total,
            "udp_enqueued_total": self.udp_enqueued_total,
            "udp_truncated_total": self.udp_truncated_total,
            "udp_dropped_empty": self.udp_dropped_empty,
            "udp_queue_full_drops": self.udp_queue_full_drops,
            "udp_errors": self.udp_errors,
            "udp_rejected_unregistered_ip": self.udp_rejected_unregistered_ip,
            "udp_rejected_disabled_device": self.udp_rejected_disabled_device,
        }

    def reset(self) -> None:
        """Đặt lại các bộ đếm về 0."""
        self.udp_received_total = 0
        self.udp_enqueued_total = 0
        self.udp_truncated_total = 0
        self.udp_dropped_empty = 0
        self.udp_queue_full_drops = 0
        self.udp_errors = 0
        self.udp_rejected_unregistered_ip = 0
        self.udp_rejected_disabled_device = 0
