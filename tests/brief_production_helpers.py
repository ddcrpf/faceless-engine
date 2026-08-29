"""Helpers for driving a real brief-started production through the tick loop."""

from __future__ import annotations

import base64

from sqlalchemy import select


def voice_response(text: str) -> dict:
    chars = list(text[:10])
    n = len(chars)
    return {
        "audio_base64": base64.b64encode(b"fake-mp3-bytes").decode(),
        "alignment": {
            "characters": chars,
            "character_start_times_seconds": [i * 0.1 for i in range(n)],
            "character_end_times_seconds": [(i + 1) * 0.1 for i in range(n)],
        },
    }


def state_of(db, video_id: str) -> str:
    from engine import schema

    with db.tx() as conn:
        return conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == video_id)
        ).scalar_one()


def video_row(db, video_id: str):
    from engine import schema

    with db.tx() as conn:
        return conn.execute(
            select(schema.videos).where(schema.videos.c.id == video_id)
        ).one()


def force_state(db, video_id: str, state: str) -> None:
    from engine import schema

    with db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(state=state, attempts=0, hold_reason=None, next_attempt_at=None)
        )


def clear_backoff(db, video_id: str) -> None:
    """Let the next tick claim a failed attempt without waiting out its backoff."""
    from engine import schema

    with db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(next_attempt_at=None)
        )


def spend(db, *, channel_id: str, video_id: str | None, cents: float) -> None:
    from engine import cost

    with db.tx() as conn:
        cost.record(
            conn,
            channel_id=channel_id,
            video_id=video_id,
            kind="script",
            provider="anthropic",
            cents=cents,
        )


def amend_draft(db, draft_id: str, **values) -> None:
    """Change the draft and refresh its preview, as a creator edit would."""
    from engine import schema
    from engine.briefs.preview import preview_draft

    with db.tx() as conn:
        conn.execute(
            schema.production_drafts.update()
            .where(schema.production_drafts.c.id == draft_id)
            .values(**values)
        )
        conn.execute(schema.draft_cost_previews.delete())
        preview_draft(conn, actor_id="dev-user", draft_id=draft_id)


def start_draft(db, draft_id: str, *, maximum: int = 2_000, key: str = "task8-start"):
    from engine.briefs.start import start_production

    with db.engine().connect() as conn:
        result = start_production(
            conn,
            actor_id="dev-user",
            draft_id=draft_id,
            expected_revision=4,
            operation_key=key,
            maximum_cost_cents=maximum,
        )
    assert result.outcome == "started", result
    return result.video_id
