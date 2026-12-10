"""Versioned references to executable revisions durably accepted by one scope."""

import hashlib
from uuid import UUID

from app.services.rule_registry import RegistryError


def publication(snapshot):
    return {
        "contract_version": 1,
        "scope": snapshot.scope,
        "references": [
            {
                "rule_id": str(rule.rule_id),
                "enabled": rule.enabled,
                "activated_at": rule.activated_at.isoformat(),
                "definition_hash": hashlib.sha256(rule.definition_json.encode()).hexdigest(),
            }
            for rule in snapshot.rules
        ],
    }


def restore(registry, rows, saved, *, scope, required_rule_ids):
    """Rehydrate only DB-backed immutable revisions; never guess a historical owner."""
    try:
        if not isinstance(saved, dict) or saved.get("contract_version") != 1 or saved.get("scope") != scope:
            raise RegistryError("invalid accepted registry envelope")
        references = saved["references"]
        if not isinstance(references, list):
            raise RegistryError("invalid accepted registry references")
        by_id = {row["id"]: row for row in rows}
        selected, seen = [], set()
        for ref in references:
            rule_id = UUID(ref["rule_id"])
            if rule_id in seen or type(ref["enabled"]) is not bool:
                raise RegistryError("invalid accepted registry identity")
            seen.add(rule_id)
            if rule_id not in by_id:
                raise RegistryError("accepted revision unavailable")
            selected.append(dict(by_id[rule_id], enabled=ref["enabled"]))
        selected.extend(dict(by_id[key], enabled=False) for key in required_rule_ids - seen)
        candidate = registry.stage(selected, scope=scope, required_rule_ids=required_rule_ids | seen)
        actual = {ref["rule_id"]: ref for ref in publication(candidate.snapshot)["references"]}
        if any(actual.get(ref["rule_id"]) != ref for ref in references):
            raise RegistryError("accepted revision content or activation changed")
        return candidate
    except RegistryError:
        raise
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise RegistryError("invalid accepted registry publication") from exc
