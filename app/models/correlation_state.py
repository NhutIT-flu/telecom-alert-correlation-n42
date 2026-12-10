"""Immutable checkpoint envelope; its generation is owned by the engine."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.services.sliding_window import GroupKey, Observation, _require_utc

MAX_CHECKPOINT_OBSERVATIONS = 10_000


@dataclass(frozen=True)
class Checkpoint:
    version: int
    observations: tuple[Observation, ...]
    history_complete: bool
    episode_boundary: datetime | None = None
    episode_history_version: int | None = None
    boundary_baseline_pruned: bool = False
    last_transition_at: datetime | None = None
    handoff_alert_id: UUID | None = None
    handoff_floor: datetime | None = None

    def __post_init__(self):
        if type(self.version) is not int or self.version < 0:
            raise ValueError("invalid checkpoint generation")
        if not isinstance(self.observations, tuple) or type(self.history_complete) is not bool:
            raise ValueError("checkpoint must contain immutable observations and a boolean completeness")
        if type(self.boundary_baseline_pruned) is not bool:
            raise ValueError("invalid boundary baseline flag")
        if self.handoff_alert_id is not None and not isinstance(self.handoff_alert_id, UUID):
            raise ValueError("invalid checkpoint handoff alert id")
        if self.handoff_alert_id is not None and self.handoff_floor is None:
            raise ValueError("closed-alert handoff requires a source boundary")
        for instant in (self.episode_boundary, self.last_transition_at, self.handoff_floor):
            if instant is not None:
                _require_utc(instant)
        for item in self.observations:
            if not isinstance(item, Observation) or item.interface_state not in ("UP", "DOWN"):
                raise ValueError("invalid checkpoint observation")
            if not isinstance(item.event_id, UUID) or not isinstance(item.group_key, GroupKey):
                raise ValueError("invalid checkpoint identity")
            _require_utc(item.event_time)
            if item.received_at is not None:
                _require_utc(item.received_at)
        if any(a.event_time > b.event_time for a, b in zip(self.observations, self.observations[1:])):
            raise ValueError("checkpoint observations must be ordered")


def restore_checkpoint(group: GroupKey, payload: dict, version: int, schema_version: int = 1) -> Checkpoint:
    """Decode the existing storage v1 payload; restore failure never means empty."""
    if schema_version != 1 or not isinstance(payload, dict) or payload.get("history_complete") is not True:
        raise RuntimeError("checkpoint schema or history is unavailable")
    if not isinstance(payload.get("observations"), list) or len(payload["observations"]) > MAX_CHECKPOINT_OBSERVATIONS:
        raise RuntimeError("checkpoint observation budget or schema unavailable")
    try:
        observations = tuple(
            Observation(
                group,
                UUID(item["event_id"]),
                datetime.fromisoformat(item["event_time"]),
                item["interface_state"],
                datetime.fromisoformat(item["received_at"]),
            )
            for item in payload["observations"]
        )
        boundary = payload.get("episode_boundary")
        if boundary is not None and not isinstance(boundary, dict):
            raise ValueError("invalid episode boundary")
        state = Checkpoint(
            version,
            observations,
            True,
            datetime.fromisoformat(boundary["effective_at"]) if boundary is not None else None,
            boundary.get("history_version") if boundary is not None else None,
            payload.get("boundary_baseline_pruned", False),
            datetime.fromisoformat(payload["last_transition_at"]) if payload.get("last_transition_at") else None,
            UUID(payload["handoff_alert_id"]) if payload.get("handoff_alert_id") else None,
            datetime.fromisoformat(payload["handoff_floor"]) if payload.get("handoff_floor") else None,
        )
        return state
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise RuntimeError("checkpoint schema or history is unavailable") from exc


def checkpoint_payload(checkpoint: Checkpoint) -> dict:
    """One storage codec shared by legacy and atomic-batch writes."""
    from app.services.sliding_window import episode_history

    if not checkpoint.history_complete or len(checkpoint.observations) > MAX_CHECKPOINT_OBSERVATIONS:
        raise RuntimeError("checkpoint history or observation budget unavailable")
    episode_history(
        checkpoint.observations, checkpoint.episode_boundary, baseline_pruned=checkpoint.boundary_baseline_pruned
    )
    if any(item.received_at is None for item in checkpoint.observations):
        raise ValueError("checkpoint observations require received_at locators")
    return {
        "history_complete": True,
        "last_transition_at": checkpoint.last_transition_at.isoformat() if checkpoint.last_transition_at else None,
        "handoff_alert_id": str(checkpoint.handoff_alert_id) if checkpoint.handoff_alert_id else None,
        "handoff_floor": checkpoint.handoff_floor.isoformat() if checkpoint.handoff_floor else None,
        "boundary_baseline_pruned": checkpoint.boundary_baseline_pruned,
        "episode_boundary": (
            {
                "effective_at": checkpoint.episode_boundary.isoformat(),
                "history_version": checkpoint.episode_history_version,
            }
            if checkpoint.episode_boundary
            else None
        ),
        "observations": [
            {
                "event_id": str(item.event_id),
                "event_time": item.event_time.isoformat(),
                "interface_state": item.interface_state,
                "received_at": item.received_at.isoformat(),
            }
            for item in checkpoint.observations
        ],
    }
