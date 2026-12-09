"""Code-owned templates; register renderers after reviewing source samples.

The UI never accepts raw sample uploads. Renderers receive synthetic context
and return one raw line. No vendor format is marked ready without a renderer.
"""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Template:
    version: str
    render: Callable[[dict], str]
    expected: Callable[[dict], dict]


PLATFORMS = (
    {"id": "ios-xr", "vendor": "cisco", "device": "router", "label": "Cisco IOS XR"},
    {"id": "nexus", "vendor": "cisco", "device": "switch", "label": "Cisco Nexus NX-OS"},
    {"id": "vmx", "vendor": "juniper", "device": "router", "label": "Juniper vMX"},
    {"id": "vjunos-router", "vendor": "juniper", "device": "router", "label": "Juniper vJunos Router"},
    {"id": "vjunos-switch", "vendor": "juniper", "device": "switch", "label": "Juniper vJunos Switch"},
)

# Empty until the corresponding source samples have been reviewed.
MODELS: dict[str, list[dict[str, str]]] = {}
TEMPLATES: dict[tuple[str, str], Template] = {}

SCENARIOS = {
    "kb01": {
        "label": "KB-01 · Link Flap",
        "events": ["link_down", "link_up"],
        "variants": ["standard", "below", "boundary", "outside", "other_interface", "other_device", "storm"],
        "note": "5 transitions / 60s; TC-COR-001–007.",
    },
    "kb02": {
        "label": "KB-02 · Lỗi nguồn",
        "events": ["power_failed"],
        "variants": ["standard"],
        "note": "Single-hit/severity phía nhận cần rule được duyệt.",
    },
    "kb03": {
        "label": "KB-03 · SYN Flood",
        "events": ["firewall_deny"],
        "variants": ["standard", "below", "above"],
        "note": "Cần xác nhận threshold/window; chỉ sinh log, không phát gói tấn công.",
    },
    "kb04": {
        "label": "KB-04 · Trùng IP",
        "events": ["ip_conflict"],
        "variants": ["standard", "other_interface"],
        "note": "Đối chiếu IP/interface/VLAN/MAC và phân nhóm.",
    },
    "kb05": {
        "label": "KB-05 · BGP Neighbor Down",
        "events": ["bgp_down"],
        "variants": ["standard", "below", "above"],
        "note": "Retry/window là cấu hình đề xuất, chưa là acceptance được duyệt.",
    },
    "kb06": {
        "label": "KB-06 · Nhiệt độ cao",
        "events": ["temperature_high"],
        "variants": ["standard", "below", "boundary"],
        "note": "Số đo/ngưỡng nhiệt độ; comparator và severity cần xác nhận.",
    },
    "kb07": {
        "label": "KB-07 · Log sai định dạng",
        "events": [],
        "variants": ["standard"],
        "note": "Đang phát triển: cần payload limit và raw bytes contract của receiver.",
    },
    "kb08": {
        "label": "KB-08 · Phát tải",
        "events": [],
        "variants": ["standard"],
        "note": "Đo nguồn phát riêng; chưa phải bài recovery/DB hay nghiệm thu N42-57.",
    },
}
