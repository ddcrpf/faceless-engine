"""Creator-visible reference fields, rights rules, and safe projections."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine.briefs.reference_urls import UnsafeReferenceURL, validate_reference_url

_ADD_FIELDS = frozenset(
    {
        "source_kind",
        "source_value",
        "display_name",
        "intended_use",
        "rights_status",
        "attribution",
        "restrictions",
        "may_publish",
    }
)
_UPLOAD_FIELDS = _ADD_FIELDS - {"source_kind", "source_value"}
_INTENT_RIGHTS = {
    "inspiration_only": frozenset({"creator_declared", "licensed", "public_domain"}),
    "creator_owned": frozenset({"creator_declared"}),
    "licensed": frozenset({"licensed"}),
    "public_domain": frozenset({"public_domain"}),
    "rights_review_required": frozenset({None}),
}
PUBLISHABLE_INTENTS = frozenset({"creator_owned", "licensed", "public_domain"})


class ReferenceValidationError(RuntimeError):
    pass


def validated_reference(request: Mapping[str, Any]) -> dict[str, Any]:
    _validate_request_fields(request, _ADD_FIELDS)
    source_kind = request.get("source_kind")
    source_value = request.get("source_value")
    if source_kind not in {"description", "url"} or not isinstance(source_value, str):
        raise ReferenceValidationError("This reference is invalid.")
    source_value = source_value.strip()
    limit = 2_048 if source_kind == "url" else 10_000
    if not source_value or len(source_value) > limit:
        raise ReferenceValidationError("This reference is invalid.")
    if source_kind == "url":
        try:
            validate_reference_url(source_value)
        except UnsafeReferenceURL:
            raise ReferenceValidationError("This reference URL is not allowed.") from None
    return {
        "source_kind": source_kind,
        "source_value": source_value,
        "storage_uri": None,
        "media_type": None,
        **validated_metadata(request),
        **validated_rights(request),
    }


def validated_upload(
    request: Mapping[str, Any], *, filename: str | None, claimed_media_type: str | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    _validate_request_fields(request, _UPLOAD_FIELDS)
    if filename is not None and (not isinstance(filename, str) or len(filename) > 255):
        raise ReferenceValidationError("The upload filename is too long.")
    if claimed_media_type is not None and (
        not isinstance(claimed_media_type, str) or len(claimed_media_type) > 255
    ):
        raise ReferenceValidationError("The uploaded file type is not allowed.")
    return validated_metadata(request), validated_rights(request)


def validated_metadata(request: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "display_name": _optional_text(request.get("display_name"), 255),
        "attribution": _optional_text(request.get("attribution"), 2_000),
        "restrictions": _optional_text(request.get("restrictions"), 2_000),
    }


def validated_rights(request: Mapping[str, Any]) -> dict[str, Any]:
    intent = request.get("intended_use")
    rights_status = request.get("rights_status")
    if intent not in _INTENT_RIGHTS or rights_status not in _INTENT_RIGHTS[intent]:
        raise ReferenceValidationError("Rights information does not match the selected use.")
    may_publish = intent in PUBLISHABLE_INTENTS
    supplied_publish = request.get("may_publish")
    if supplied_publish is not None and supplied_publish is not may_publish:
        raise ReferenceValidationError(
            "Publication use must match the selected rights intent."
        )
    return {"intended_use": intent, "rights_status": rights_status}


def project_reference(row) -> dict[str, Any]:
    source = {"kind": row.source_kind}
    if row.source_kind != "upload":
        source["value"] = row.source_value
    return {
        "id": row.id,
        "source": source,
        "display_name": row.display_name,
        "media_type": row.media_type,
        "intended_use": row.intended_use,
        "rights_status": row.rights_status,
        "attribution": row.attribution,
        "restrictions": row.restrictions,
        "may_publish": row.intended_use in PUBLISHABLE_INTENTS,
        "rights_review_required": row.intended_use == "rights_review_required",
    }


def _validate_request_fields(request: Mapping[str, Any], allowed: frozenset[str]) -> None:
    if not isinstance(request, Mapping) or any(key not in allowed for key in request):
        raise ReferenceValidationError("This reference is invalid.")


def _optional_text(value: Any, maximum: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > maximum:
        raise ReferenceValidationError("This reference is invalid.")
    return value


__all__ = [
    "ReferenceValidationError",
    "project_reference",
    "validated_reference",
    "validated_upload",
]
