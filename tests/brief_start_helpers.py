from __future__ import annotations

import datetime as dt
import json
from pathlib import Path


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def activate_profile(conn, *, scope: str, scope_ref: str, groups: dict) -> int:
    from engine.profiles import store

    version_id = store.create_version(
        conn,
        scope=scope,
        scope_ref=scope_ref,
        groups=groups,
        created_by="dev-user",
    )
    profile_id = store.ensure_profile(conn, scope=scope, scope_ref=scope_ref)
    store.activate(conn, profile_id=profile_id, version_id=version_id)
    return version_id


def workspace_groups() -> dict:
    fixture = Path(__file__).parent / "fixtures" / "history_animation_golden.json"
    groups = json.loads(fixture.read_text(encoding="utf-8"))
    groups["production"] = {
        "language_pack": "hindi",
        "register": "conversational",
        "script_presentation": "devanagari",
        "recipe_key": "illustrated_documentary",
        "target_duration_s": 45,
        "hook_enabled": True,
    }
    return groups


def priced_stage_bounds(config, brief=None, *, pricing=None):
    """Task 8-shaped bounded evidence persisted through the real preview service."""
    from engine.briefs.estimate import StageEstimate

    labels = {
        "script": "Writing the script",
        "factcheck": "Checking the facts",
        "voice": "Recording the narration",
        "shot_plan": "Planning the shots",
        "image": "Creating the images",
        "render": "Assembling the video",
    }
    return [
        StageEstimate(
            key=key,
            label=label,
            low_cents=5,
            likely_cents=7,
            high_cents=10,
            units=1,
            unit="bounded_units",
            priced=True,
            limits={"enforced": True},
        )
        for key, label in labels.items()
    ]


def unpriced_stage_bounds(config, brief=None, *, pricing=None):
    """The real estimator with one rate withdrawn, so a stage cannot be priced.

    Every paid stage prices from an enforced unit now, so a test that needs the
    unpriced path has to remove a price rather than rely on the estimator being
    unable to bound anything.
    """
    from engine.briefs.estimate import DEFAULT_PRICING, estimate_stage_bounds

    return estimate_stage_bounds(
        config, brief, pricing=DEFAULT_PRICING.without("voice")
    )


def clear_previews(db) -> None:
    """Drop the seeded preview so a differently-priced one can be stored."""
    from engine import schema

    with db.tx() as conn:
        conn.execute(schema.draft_cost_previews.delete())


def seed_startable_draft(conn, *, project_id: str = "project-1") -> str:
    from engine import profiles, schema
    from engine.briefs.preview import preview_draft

    conn.execute(
        schema.projects.insert().values(
            id=project_id,
            display_name="Rail stories",
            platform="youtube",
            timezone="UTC",
            status="active",
            monthly_budget_cents=50_000,
        )
    )
    conn.execute(
        schema.project_members.insert().values(
            id=f"member-{project_id}", project_id=project_id, user_id="dev-user"
        )
    )
    conn.execute(
        schema.project_streams.insert().values(
            id=f"stream-{project_id}",
            project_id=project_id,
            key="youtube_short",
            enabled=True,
            settings={},
        )
    )
    conn.execute(
        schema.channels.insert().values(
            id=f"channel-{project_id}",
            display_name="Rail stories",
            niche_key="history-animation",
            project_id=project_id,
            platform_accounts={},
            status="ready",
            active=True,
            monthly_budget_cents=50_000,
        )
    )
    verified_at = now()
    upload_scope = "https://www.googleapis.com/auth/youtube.upload"
    conn.execute(
        schema.channel_credentials.insert().values(
            channel_id=f"channel-{project_id}",
            platform="youtube",
            ciphertext=b"sealed",
            nonce=b"nonce",
            key_version="v1",
            metadata={"account_id": "UC-rail", "account_handle": "@railstories"},
            status="connected",
            scopes=[upload_scope],
            verified_at=verified_at,
        )
    )
    conn.execute(
        schema.project_connections.insert().values(
            id=f"connection-{project_id}",
            project_id=project_id,
            platform="youtube",
            external_account_id="UC-rail",
            handle="@railstories",
            status="connected",
            capabilities=[upload_scope],
            metadata={},
            verified_at=verified_at,
        )
    )
    activate_profile(
        conn,
        scope="workspace",
        scope_ref=schema.WORKSPACE_SCOPE_REF,
        groups=workspace_groups(),
    )
    activate_profile(
        conn,
        scope="stream",
        scope_ref=profiles.stream_scope_ref(project_id, "youtube_short"),
        groups={"prompts": {"temperature": 0.41}},
    )
    draft_id = "draft-rail"
    conn.execute(
        schema.production_drafts.insert().values(
            id=draft_id,
            project_id=project_id,
            created_by_user_id="dev-user",
            revision=4,
            status="editable",
            working_title="भारत की पहली रेल",
            stream_key="youtube_short",
            brief={
                "core_idea": "भारत की पहली रेल का सफर",
                "audience_outcome": "दर्शक समझें कि पहली यात्रा कैसी थी",
                "angle": "यात्रियों की नज़र से",
                "language_pack": "hindi",
                "recipe_key": "illustrated_documentary",
                "script_presentation": "devanagari",
            },
            profile_override={"prompts": {"target_words": 88}},
            approval_override={"script": "human"},
            max_authorized_cost_cents=2_000,
        )
    )
    conn.execute(
        schema.production_draft_references.insert().values(
            id="reference-inspiration",
            draft_id=draft_id,
            source_kind="description",
            source_value="Use the pacing, not the protected expression",
            intended_use="inspiration_only",
            rights_status="creator_declared",
        )
    )
    preview_draft(conn, actor_id="dev-user", draft_id=draft_id)
    return draft_id


def post_start(client, draft_id: str, *, key: str, maximum: int = 2_000):
    return client.post(
        f"/api/drafts/{draft_id}/start",
        headers={"Idempotency-Key": key},
        json={"expected_revision": 4, "maximum_cost_cents": maximum},
    )


def start_priced(client, draft_id: str, *, key: str = "start-priced", maximum: int = 2_000):
    response = post_start(client, draft_id, key=key, maximum=maximum)
    assert response.status_code == 201, response.json()
    return response.json()
