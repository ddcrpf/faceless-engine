"""Append-only project audit events with safe, redacted details."""

from __future__ import annotations

import json
import re
import uuid

from engine import schema

_SENSITIVE_KEY = re.compile(r"secret|token|ciphertext|nonce|password|credential", re.I)


def _redact(value):
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, dict):
        return {
            str(key): _redact(child)
            for key, child in value.items()
            if not _SENSITIVE_KEY.search(str(key))
        }
    if isinstance(value, list | tuple):
        return [_redact(child) for child in value]
    raise TypeError("audit detail is not JSON-safe")


def write_audit_event(
    conn,
    *,
    actor_user_id: str | None,
    project_id: str | None,
    kind: str,
    target_type: str,
    target_id: str,
    detail: dict | None = None,
) -> str | None:
    """Persist a redacted event, dropping malformed detail rather than its transaction."""
    try:
        safe_detail = _redact(detail or {})
        json.dumps(safe_detail, allow_nan=False)
    except (TypeError, ValueError):
        return None

    event_id = str(uuid.uuid4())
    conn.execute(
        schema.audit_events.insert().values(
            id=event_id,
            actor_user_id=actor_user_id,
            project_id=project_id,
            kind=kind,
            target_type=target_type,
            target_id=target_id,
            detail=safe_detail,
        )
    )
    return event_id
