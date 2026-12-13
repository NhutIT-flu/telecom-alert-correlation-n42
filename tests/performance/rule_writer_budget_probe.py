"""Production writer JSON formatting budget, separate from compact JSON and JSONB storage."""

import json
from datetime import timedelta
from pathlib import Path

from app.handlers.bgp_peer_down import BgpPeerDownHandler
from tests.test_bgp_peer_down_core import BASE, context as bgp_context, event as bgp_event


def run():
    measured = []
    handler, ctx = BgpPeerDownHandler(), bgp_context(45)
    state = handler.initialize(ctx)
    for index in range(512):
        instant = BASE + timedelta(seconds=index * 20 / 512, microseconds=999)
        incoming = bgp_event(0, number=index + 1).model_copy(
            update={"event_time": instant, "received_at": instant + timedelta(seconds=1)}
        )
        state = handler.on_event(incoming, state, ctx).new_state
    state = state.model_copy(update={"version": 512})
    value = state.model_dump(mode="json")
    measured.append(
        {
            "rule": "bgp_peer_down",
            "generation": 512,
            "observations": 512,
            "compact_json_bytes": len(json.dumps(value, separators=(",", ":")).encode()),
            "writer_json_bytes": len(json.dumps(value).encode()),
        }
    )
    assert all(row["writer_json_bytes"] <= 262144 for row in measured)
    report = {
        "budget_bytes": 262144,
        "scope": "real production codecs with default json.dumps writer formatting",
        "results": measured,
    }
    Path("docs/evidence/N42-65/resource-writer-budget-py312.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report))


if __name__ == "__main__":
    run()
