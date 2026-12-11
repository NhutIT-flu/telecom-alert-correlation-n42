"""Build the 001 correlation projection from a committed Storage v2 events row."""

from collections.abc import Mapping
from typing import Any

from app.models.normalized_event import NormalizedEvent


def project_pending_event(row: Mapping[str, Any]) -> NormalizedEvent:
    """Validate a selected pending event without reading raw or inventing fields.

    The caller owns the DB transaction, scope selection and source watermark. This
    function accepts the named columns of ``events`` in Storage v2, not parser DTOs.
    """
    if row["normalization_status"] not in ("success", "partial"):
        raise ValueError("event normalization is not eligible for correlation")
    if row["correlation_status"] != "pending":
        raise ValueError("only pending events may enter correlation")

    metadata = row["source_metadata"]
    if not isinstance(metadata, Mapping):
        raise ValueError("source_metadata must be an object")
    return NormalizedEvent.model_validate(
        {
            "event_id": row["id"],
            "event_type": row["event_type"],
            "event_time": row["event_time"],
            "time_status": row["time_status"],
            "received_at": row["received_at"],
            "device_id": row["device_id"],
            "correlation_scope": row["correlation_scope"],
            "fields": row["attributes"],
            "normalization_schema_version": metadata["normalization_schema_version"],
            "parser_revision": metadata["parser_revision"],
            "source_metadata": dict(metadata),
        }
    )
