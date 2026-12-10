"""Read-only projections of persisted rule configuration."""

import base64
import binascii
import json
from datetime import datetime
from typing import Generic, TypeVar
from uuid import UUID

from pydantic import BaseModel


class RuleSummary(BaseModel):
    rule_key: str
    name: str
    enabled_revision: str | None


class RuleRevision(BaseModel):
    id: UUID
    rule_key: str
    version: str
    name: str
    handler_key: str
    handler_revision: str
    definition: dict
    alert_severity: int | None
    enabled: bool
    activated_at: datetime | None
    created_at: datetime


Item = TypeVar("Item")


class RulePage(BaseModel, Generic[Item]):
    items: list[Item]
    next_cursor: str | None
    has_more: bool


def encode_cursor(scope: str, keys: list[str]) -> str:
    return base64.urlsafe_b64encode(json.dumps([scope, keys], separators=(",", ":")).encode()).decode().rstrip("=")


def decode_cursor(value: str | None, scope: str, count: int) -> list[str] | None:
    if value is None:
        return None
    try:
        if not value or len(value) > 2048:
            raise ValueError("cursor length")
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        data = json.loads(raw)
        if not isinstance(data, list) or len(data) != 2 or data[0] != scope:
            raise ValueError("cursor scope")
        keys = data[1]
        if not isinstance(keys, list) or len(keys) != count:
            raise ValueError("cursor keys")
        if any(not isinstance(key, str) or not key or len(key) > 100 for key in keys):
            raise ValueError("cursor key")
        if count == 2:
            UUID(keys[1])
        return keys
    except (ValueError, TypeError, binascii.Error, UnicodeError) as exc:
        raise ValueError("invalid rule cursor") from exc
