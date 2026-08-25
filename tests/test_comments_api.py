"""The gate: a human edits, approves or rejects before anything is posted."""

from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from engine import schema


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'comments.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")
    from engine import db

    db.reset_engine()
    db.create_all()
    from api.app import app

    with TestClient(app, raise_server_exceptions=True) as test_client:
        yield test_client
    db.reset_engine()


def _drafted_comment(tmp_db, owner="dev-user") -> int:
    from tests.conftest import own_channel

    with tmp_db.tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="ch1", display_name="Test", niche_key="history-animation",
            platform_accounts={}, status="ready",
        ))
        own_channel(conn, "ch1", user_id=owner)
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id="ch1", batch_id="b", title="T",
            angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id="ch1", topic_id="t1",
            state="published", form_key="f",
        ))
        pub_id = conn.execute(schema.publications.insert().values(
            channel_id="ch1", video_id="v1", platform="instagram",
            operation_id="op-1", operation_marker="m-1", state="live",
            platform_video_id="media-1",
            published_at=dt.datetime.now(dt.timezone.utc),
        )).inserted_primary_key[0]
        return conn.execute(schema.instagram_comments.insert().values(
            publication_id=pub_id, platform_comment_id="c1", text="Loved this!",
            posted_at=dt.datetime.now(dt.timezone.utc), state="drafted",
            draft_reply="Thanks for watching!",
        )).inserted_primary_key[0]


def test_approving_stores_the_edited_text_not_the_draft(client, tmp_db):
    """The member may edit. What they approved is what gets posted."""
    comment_id = _drafted_comment(tmp_db)

    response = client.post(f"/api/comments/{comment_id}/approve",
                           json={"reply": "Thanks — part two lands Friday."})

    assert response.status_code == 200
    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.instagram_comments)).one()
    assert row.state == "approved"
    assert row.approved_reply == "Thanks — part two lands Friday."
    assert row.draft_reply != row.approved_reply
    assert row.decided_by is not None
    assert row.platform_reply_id is None, "approving must not post"


def test_approving_without_an_edit_keeps_the_draft(client, tmp_db):
    comment_id = _drafted_comment(tmp_db)

    client.post(f"/api/comments/{comment_id}/approve", json={})

    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.instagram_comments)).one()
    assert row.approved_reply == row.draft_reply


def test_rejecting_is_terminal_and_posts_nothing(client, tmp_db):
    comment_id = _drafted_comment(tmp_db)

    client.post(f"/api/comments/{comment_id}/reject", json={})

    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.instagram_comments)).one()
    assert row.state == "rejected"
    assert row.approved_reply is None


def test_a_comment_on_an_invisible_channel_is_404_not_403(client, tmp_db):
    """A user who cannot see a channel must not learn it exists."""
    comment_id = _drafted_comment(tmp_db, owner="someone-else")

    response = client.post(f"/api/comments/{comment_id}/approve", json={})

    assert response.status_code == 404
