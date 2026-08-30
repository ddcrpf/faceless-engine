"""Authenticated, membership-scoped production-draft operations.

Every route resolves the project through current membership before reading
anything, and a non-member gets the same answer as a missing draft so a failed
authorization cannot confirm that another project's work exists.

Nothing here serializes a database row. Requests are bounded and closed
(`extra='forbid'`), and responses are built field by field from projections the
creative-profile and cost-preview boundaries already established, so provider
identifiers, credential material, and worker vocabulary cannot reach a creator
surface through this API.
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import desc, select

from api.deps import CurrentUserDep, require_current_user
from engine import budget as budget_mod
from engine import profiles, schema
from engine.briefs import experiment_budget, service
from engine.briefs import options as options_mod
from engine.briefs import preview as preview_mod
from engine.briefs.operations import (
    DraftImmutable,
    DraftNotFound,
    OperationConflict,
    RevisionConflict,
)
from engine.briefs.validation import DraftValidationContext, validate_draft
from engine.credentials import project_connection_summaries
from engine.db import tx
from engine.profiles import projection
from engine.profiles.config import ProfileError

router = APIRouter(dependencies=[require_current_user])

IdempotencyKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=256),
]

#: Only destinations something can actually produce. Offering the rest would be
#: a promise with no production path behind it.
StreamKey = Literal["youtube_short", "instagram_reel"]
LanguagePack = Literal["hindi", "hinglish"]
RecipeKey = Literal["illustrated_documentary"]
ScriptPresentation = Literal["devanagari", "mixed", "roman"]

_REVISION = Field(ge=1, le=2_147_483_647)
_BRIEF_LIST_ITEM = Annotated[str, Field(max_length=2_000)]


class Brief(BaseModel):
    """What the creator wants made. Closed and bounded on every field."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    core_idea: str | None = Field(default=None, max_length=5_000)
    audience_outcome: str | None = Field(default=None, max_length=2_000)
    angle: str | None = Field(default=None, max_length=2_000)
    key_points: list[_BRIEF_LIST_ITEM] | None = Field(default=None, max_length=50)
    exclusions: list[_BRIEF_LIST_ITEM] | None = Field(default=None, max_length=50)
    creator_notes: str | None = Field(default=None, max_length=5_000)
    existing_script: str | None = Field(default=None, max_length=50_000)
    language_pack: LanguagePack | None = None
    # Aliased because `register` shadows a BaseModel attribute. The wire name
    # is what matters: the validator reads `production.get("register")`.
    voice_register: str | None = Field(default=None, alias="register", max_length=100)
    recipe_key: RecipeKey | None = None
    script_presentation: ScriptPresentation | None = None
    target_duration_s: int | None = Field(default=None, ge=5, le=3_600)
    hook_enabled: bool | None = None


class CreateDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    working_title: str | None = Field(default=None, max_length=200)
    stream_key: StreamKey | None = None
    brief: Brief | None = None
    max_authorized_cost_cents: int | None = Field(default=None, ge=0, le=100_000_000)
    #: The one creative override this flow can save, as a closed choice: on,
    #: off, or null for whatever the project inherits. It is translated into
    #: the profile-override path server-side, so a client can never post a
    #: free-form configuration path through this route.
    music_enabled: StrictBool | None = None


class UpdateDraftRequest(CreateDraftRequest):
    expected_revision: int = _REVISION


class ArchiveDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int = _REVISION


class DuplicateDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_project_id: str | None = Field(default=None, min_length=1, max_length=100)


# --------------------------------------------------------------------------
# Membership
# --------------------------------------------------------------------------


def _member_project_or_404(conn, *, actor_id: str, project_id: str) -> str:
    """A project the caller belongs to, or the not-found every other API gives."""
    row = conn.execute(
        select(schema.projects.c.id, schema.projects.c.status)
        .join(
            schema.project_members,
            schema.project_members.c.project_id == schema.projects.c.id,
        )
        .where(
            schema.projects.c.id == project_id,
            schema.project_members.c.user_id == actor_id,
        )
    ).first()
    if row is None:
        raise HTTPException(404, "Project not found.")
    return row.id


def _draft_row_or_404(conn, *, actor_id: str, draft_id: str):
    row = conn.execute(
        select(schema.production_drafts)
        .join(
            schema.project_members,
            schema.project_members.c.project_id == schema.production_drafts.c.project_id,
        )
        .where(
            schema.production_drafts.c.id == draft_id,
            schema.project_members.c.user_id == actor_id,
        )
    ).first()
    if row is None:
        raise HTTPException(404, "Draft not found.")
    return row


# --------------------------------------------------------------------------
# Projections
# --------------------------------------------------------------------------


def _iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, dt.datetime) else value


def _draft_payload(row) -> dict[str, Any]:
    """Named fields only. A row is never handed to the serializer whole."""
    return {
        "id": row.id,
        "project_id": row.project_id,
        "revision": row.revision,
        "status": row.status,
        "working_title": row.working_title,
        "stream_key": row.stream_key,
        "brief": row.brief or {},
        "max_authorized_cost_cents": row.max_authorized_cost_cents,
        "music_enabled": service.music_choice(row.profile_override),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _effective(conn, row) -> dict[str, Any]:
    """The inherited configuration, curated for a creator, with attribution.

    Passed through the creative-profile projection rather than returned raw:
    the resolved configuration is the workers' input and carries prompt bodies
    and provider identifiers that must not cross this boundary.
    """
    try:
        cfg = profiles.resolve_for_draft(
            conn, row.project_id,
            stream_key=row.stream_key,
            override=row.profile_override or None,
        )
    except ProfileError:
        return {"settings": {}, "sources": {}, "available": False}
    return {
        "settings": projection.project_settings(cfg.raw),
        "sources": projection.project_sources(cfg.sources),
        "available": True,
    }


def _draft_with_effective(conn, row) -> dict[str, Any]:
    return {**_draft_payload(row), "effective": _effective(conn, row)}


def _operation_result_payload(conn, result: dict[str, Any]) -> dict[str, Any]:
    """Return the durable lifecycle result without rereading a changed draft."""
    payload = {
        key: result.get(key)
        for key in (
            "id",
            "project_id",
            "revision",
            "status",
            "working_title",
            "stream_key",
            "max_authorized_cost_cents",
            "created_at",
            "updated_at",
        )
    }
    payload["brief"] = result.get("brief") or {}
    payload["music_enabled"] = service.music_choice(result.get("profile_override"))
    try:
        cfg = profiles.resolve_for_draft(
            conn,
            payload["project_id"],
            stream_key=payload["stream_key"],
            override=result.get("profile_override") or None,
        )
    except ProfileError:
        effective = {"settings": {}, "sources": {}, "available": False}
    else:
        effective = {
            "settings": projection.project_settings(cfg.raw),
            "sources": projection.project_sources(cfg.sources),
            "available": True,
        }
    return {**payload, "effective": effective}


def _service_result_or_404(conn, *, actor_id: str, draft_id: str) -> dict[str, Any]:
    return _draft_with_effective(
        conn, _draft_row_or_404(conn, actor_id=actor_id, draft_id=draft_id)
    )


# --------------------------------------------------------------------------
# Draft lifecycle
# --------------------------------------------------------------------------


@router.post("/projects/{project_id}/drafts", status_code=201)
def create_draft(
    user: CurrentUserDep,
    project_id: str,
    request: CreateDraftRequest,
    operation_key: IdempotencyKey,
):
    with tx() as conn:
        _member_project_or_404(conn, actor_id=user.id, project_id=project_id)
        try:
            result = service.create_draft(
                conn,
                actor_id=user.id,
                project_id=project_id,
                operation_key=operation_key,
                request=_creator_request(request),
            )
        except Exception as exc:  # noqa: BLE001 - mapped to a creator category
            _raise_http(exc)
        return _operation_result_payload(conn, result)


@router.get("/projects/{project_id}/drafts")
def list_drafts(user: CurrentUserDep, project_id: str):
    with tx() as conn:
        _member_project_or_404(conn, actor_id=user.id, project_id=project_id)
        rows = conn.execute(
            select(schema.production_drafts)
            .where(
                schema.production_drafts.c.project_id == project_id,
                schema.production_drafts.c.status != "archived",
            )
            .order_by(desc(schema.production_drafts.c.updated_at))
        ).all()
        return {"drafts": [_draft_payload(row) for row in rows]}


@router.get("/drafts/{draft_id}")
def read_draft(user: CurrentUserDep, draft_id: str):
    with tx() as conn:
        return _service_result_or_404(conn, actor_id=user.id, draft_id=draft_id)


@router.patch("/drafts/{draft_id}")
def update_draft(
    user: CurrentUserDep,
    draft_id: str,
    request: UpdateDraftRequest,
    operation_key: IdempotencyKey,
):
    with tx() as conn:
        _draft_row_or_404(conn, actor_id=user.id, draft_id=draft_id)
        try:
            result = service.update_draft(
                conn,
                actor_id=user.id,
                draft_id=draft_id,
                expected_revision=request.expected_revision,
                operation_key=operation_key,
                patch=_creator_request(request),
            )
        except Exception as exc:  # noqa: BLE001 - mapped to a creator category
            _raise_http(exc)
        return _operation_result_payload(conn, result)


@router.post("/drafts/{draft_id}/archive")
def archive_draft(
    user: CurrentUserDep,
    draft_id: str,
    request: ArchiveDraftRequest,
    operation_key: IdempotencyKey,
):
    with tx() as conn:
        _draft_row_or_404(conn, actor_id=user.id, draft_id=draft_id)
        try:
            result = service.archive_draft(
                conn,
                actor_id=user.id,
                draft_id=draft_id,
                expected_revision=request.expected_revision,
                operation_key=operation_key,
            )
        except Exception as exc:  # noqa: BLE001 - mapped to a creator category
            _raise_http(exc)
        return _operation_result_payload(conn, result)


@router.post("/drafts/{draft_id}/duplicate", status_code=201)
def duplicate_draft(
    user: CurrentUserDep,
    draft_id: str,
    request: DuplicateDraftRequest,
    operation_key: IdempotencyKey,
):
    with tx() as conn:
        source = _draft_row_or_404(conn, actor_id=user.id, draft_id=draft_id)
        target = request.target_project_id or source.project_id
        _member_project_or_404(conn, actor_id=user.id, project_id=target)
        try:
            result = service.duplicate_draft(
                conn,
                actor_id=user.id,
                draft_id=draft_id,
                target_project_id=target,
                operation_key=operation_key,
            )
        except Exception as exc:  # noqa: BLE001 - mapped to a creator category
            _raise_http(exc)
        return _operation_result_payload(conn, result)


# --------------------------------------------------------------------------
# Options, validation, preview
# --------------------------------------------------------------------------


@router.get("/projects/{project_id}/draft-options")
def draft_options(user: CurrentUserDep, project_id: str):
    with tx() as conn:
        _member_project_or_404(conn, actor_id=user.id, project_id=project_id)
        streams = conn.execute(
            select(schema.project_streams).where(
                schema.project_streams.c.project_id == project_id
            )
        ).all()
        try:
            cfg = profiles.resolve_for_draft(conn, project_id)
        except ProfileError:
            raise HTTPException(
                409, "This project is not ready to plan a video yet."
            ) from None
        return options_mod.supported_options(
            cfg,
            [
                {"project_id": row.project_id, "key": row.key, "enabled": row.enabled}
                for row in streams
            ],
        )


@router.post("/drafts/{draft_id}/validate")
def validate(user: CurrentUserDep, draft_id: str):
    with tx() as conn:
        row = _draft_row_or_404(conn, actor_id=user.id, draft_id=draft_id)
        problems = validate_draft(_validation_context(conn, actor_id=user.id, row=row))
    return {
        "startable": not problems,
        "problems": [
            {
                "code": problem.code,
                "field": problem.field,
                "message": problem.message,
                "recovery": problem.recovery,
            }
            for problem in problems
        ],
    }


@router.get("/drafts/{draft_id}/internal-experiment")
def internal_experiment(user: CurrentUserDep, draft_id: str):
    """What remains of the internal experiment authorization for this draft.

    Deliberately a separate contract from the cost preview's `budget`: that is
    the project's monthly operational limit in the currency providers bill in,
    and this is one total rupee authorization that does not reset with the
    month. Sharing a field name between them is how a screen ends up showing
    one figure where the other belongs.
    """
    with tx() as conn:
        row = _draft_row_or_404(conn, actor_id=user.id, draft_id=draft_id)
        return {
            "internal_experiment": experiment_budget.experiment_projection(
                conn, row.project_id
            )
        }


@router.post("/drafts/{draft_id}/preview")
def preview(user: CurrentUserDep, draft_id: str):
    """A cost and consequence preview. Never a way around an unpriced stage.

    The estimator marks a paid stage unpriced when nothing enforces a ceiling
    on it, and that verdict is reported here as it stands. Presenting a total
    as authorizable would be granting an authorization the estimator refused.
    """
    with tx() as conn:
        _draft_row_or_404(conn, actor_id=user.id, draft_id=draft_id)
        try:
            result = preview_mod.preview_draft(
                conn, actor_id=user.id, draft_id=draft_id
            )
        except Exception as exc:  # noqa: BLE001 - mapped to a creator category
            _raise_http(exc)
        return result.as_creator_payload()


# --------------------------------------------------------------------------
# Validation context
# --------------------------------------------------------------------------


def _validation_context(conn, *, actor_id: str, row) -> DraftValidationContext:
    """Assemble the already-resolved facts the validator decides from."""
    project = conn.execute(
        select(schema.projects.c.status).where(schema.projects.c.id == row.project_id)
    ).first()
    streams = conn.execute(
        select(schema.project_streams).where(
            schema.project_streams.c.project_id == row.project_id
        )
    ).all()
    references = conn.execute(
        select(schema.production_draft_references).where(
            schema.production_draft_references.c.draft_id == row.id
        )
    ).all()
    connection = project_connection_summaries(conn, [row.project_id]).get(row.project_id)

    try:
        cfg = profiles.resolve_for_draft(
            conn, row.project_id,
            stream_key=row.stream_key,
            override=row.profile_override or None,
        )
    except ProfileError:
        cfg = None

    stored = conn.execute(
        select(schema.draft_cost_previews)
        .where(schema.draft_cost_previews.c.draft_id == row.id)
        .order_by(desc(schema.draft_cost_previews.c.created_at))
        .limit(1)
    ).first()
    preview_payload = None
    if stored is not None:
        preview_payload = {
            "fresh": preview_mod.is_fresh(
                conn, actor_id=actor_id, draft_id=row.id,
                fingerprint=stored.fingerprint,
            ),
            "low_cents": stored.low_cents,
            "likely_cents": stored.likely_cents,
            "high_cents": stored.high_cents,
            "unpriced_stages": list(stored.unpriced_stages or []),
            "currency": stored.currency,
        }

    started = conn.execute(
        select(schema.production_starts.c.id).where(
            schema.production_starts.c.draft_id == row.id
        )
    ).first()

    limits, budget_state = _budget_for(conn, row.project_id)
    return DraftValidationContext(
        member=True,
        project_active=bool(project and project.status == "active"),
        project_id=row.project_id,
        stream_key=row.stream_key,
        streams=[
            {"project_id": item.project_id, "key": item.key, "enabled": item.enabled}
            for item in streams
        ],
        connection=connection,
        connection_project_matches=True if connection else None,
        brief=row.brief or {},
        effective_config=cfg,
        profile_override=row.profile_override or None,
        references=[
            {
                "id": item.id,
                "source_kind": item.source_kind,
                "source_value": item.source_value,
                "storage_uri": item.storage_uri,
                "intended_use": item.intended_use,
                "rights_status": item.rights_status,
                "attribution": item.attribution,
                "restrictions": item.restrictions,
            }
            for item in references
        ],
        approval_policy=row.approval_override or None,
        preview=preview_payload,
        max_authorized_cost_cents=row.max_authorized_cost_cents,
        item_cost_limit_cents=limits,
        budget_remaining_cents=budget_state["remaining"],
        budget_allows_start=budget_state["allowed"],
        already_started=started is not None,
    )


def _budget_for(conn, project_id: str) -> tuple[int | None, dict[str, Any]]:
    channel_id = conn.execute(
        select(schema.channels.c.id).where(schema.channels.c.project_id == project_id)
    ).scalar_one_or_none()
    if channel_id is None:
        return None, {"remaining": None, "allowed": False}
    limits = budget_mod.resolve_limits(conn, channel_id)
    spent = int(budget_mod.month_to_date_cents(conn, channel_id))
    decision = budget_mod.may_start_work(conn, channel_id)
    return int(limits.item_cents), {
        "remaining": max(0, int(limits.monthly_cents) - spent),
        "allowed": decision.allowed,
    }


# --------------------------------------------------------------------------
# Requests and errors
# --------------------------------------------------------------------------


def _creator_request(request: CreateDraftRequest) -> dict[str, Any]:
    """Only the fields a creator owns, and only those they actually supplied.

    `exclude_unset` is what separates "left alone" from "cleared", at both
    levels: Pydantic applies it to the nested brief as well, so a field the
    client never mentioned is absent from this dictionary while a field it sent
    as null is present and null. The service reads exactly that difference.
    """
    return request.model_dump(
        exclude_unset=True, exclude={"expected_revision"}, by_alias=True
    )


def _raise_http(exc: Exception) -> None:
    """Creator-facing categories. No exception text ever reaches the response."""
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, DraftNotFound):
        raise HTTPException(404, "Draft not found.") from None
    if isinstance(exc, RevisionConflict):
        raise HTTPException(
            409,
            {
                "message": "Draft changed elsewhere.",
                "latest_revision": exc.latest["revision"],
            },
        ) from None
    if isinstance(exc, DraftImmutable):
        raise HTTPException(409, "This draft is read-only.") from None
    if isinstance(exc, OperationConflict):
        raise HTTPException(409, "This operation key is already in use.") from None
    if isinstance(exc, ProfileError):
        raise HTTPException(
            409, "This project's production settings need attention."
        ) from None
    raise HTTPException(
        409, "The draft operation could not be completed safely."
    ) from None
