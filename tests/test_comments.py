"""The comments queue: what was said, and what we said back."""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from engine import schema
from engine.platforms.instagram_transport import (
    FakeInstagramTransport,
    PublishOutcomeUnknown,
)


def _publication(tmp_db, channel_id: str) -> int:
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=channel_id, batch_id="b", title="T",
            angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=channel_id, topic_id="t1",
            state="published", form_key="f",
        ))
        return conn.execute(schema.publications.insert().values(
            channel_id=channel_id, video_id="v1", platform="instagram",
            operation_id="op-1", operation_marker="m-1", state="live",
            platform_video_id="media-1",
            published_at=dt.datetime.now(dt.timezone.utc),
        )).inserted_primary_key[0]


def test_the_same_comment_cannot_be_stored_twice(tmp_db, channel):
    """Polling re-reads every comment on every run. The unique constraint is
    what makes that a no-op instead of a duplicate."""
    ch_id, _, _ = channel
    pub_id = _publication(tmp_db, ch_id)
    row = dict(
        publication_id=pub_id, platform_comment_id="17870913679156914",
        text="This is awesome!", posted_at=dt.datetime.now(dt.timezone.utc),
        state="fetched", fetched_at=dt.datetime.now(dt.timezone.utc),
    )
    with tmp_db.tx() as conn:
        conn.execute(schema.instagram_comments.insert().values(**row))

    with pytest.raises(IntegrityError):
        with tmp_db.tx() as conn:
            conn.execute(schema.instagram_comments.insert().values(**row))


def test_draft_and_approved_text_are_separate_columns(tmp_db, channel):
    """A member may edit the draft. The difference between what the model
    proposed and what the human sent is the signal worth keeping."""
    ch_id, _, _ = channel
    pub_id = _publication(tmp_db, ch_id)
    with tmp_db.tx() as conn:
        conn.execute(schema.instagram_comments.insert().values(
            publication_id=pub_id, platform_comment_id="c1", text="hi",
            posted_at=dt.datetime.now(dt.timezone.utc), state="approved",
            draft_reply="Thanks for watching!",
            approved_reply="Thanks for watching — part two is coming.",
            fetched_at=dt.datetime.now(dt.timezone.utc),
        ))
        row = conn.execute(select(schema.instagram_comments)).one()

    assert row.draft_reply != row.approved_reply
    assert row.platform_reply_id is None


def test_list_comments_returns_the_documented_shape():
    """Documented: {"data": [{"timestamp", "text", "id"}]}."""
    transport = FakeInstagramTransport(comments={
        "media-1": [{"id": "c1", "text": "This is awesome!",
                     "timestamp": "2026-08-23T19:16:02+0000"}],
    })

    payload = transport.list_comments("media-1")

    assert payload == {"data": [{"id": "c1", "text": "This is awesome!",
                                 "timestamp": "2026-08-23T19:16:02+0000"}]}


def test_a_media_with_no_comments_returns_an_empty_list():
    transport = FakeInstagramTransport(comments={})
    assert transport.list_comments("media-1") == {"data": []}


def test_reply_returns_the_new_reply_id_and_records_it():
    transport = FakeInstagramTransport(comments={
        "media-1": [{"id": "c1", "text": "hi", "timestamp": "2026-08-23T19:16:02+0000"}],
    })

    result = transport.reply_to_comment("c1", message="Thanks!")

    assert result["id"]
    replies = transport.comment_replies("c1")["data"]
    assert [r["text"] for r in replies] == ["Thanks!"]


def test_a_lost_reply_response_still_posted_the_reply():
    """The failure that turns a retry into a duplicate public reply.

    The reply IS live; the caller never learns its id. Recovery has to be by
    interrogation, never by retrying -- which is why the fake can simulate it.
    """
    transport = FakeInstagramTransport(
        comments={"media-1": [{"id": "c1", "text": "hi",
                               "timestamp": "2026-08-23T19:16:02+0000"}]},
        lose_reply_response=True,
    )

    with pytest.raises(PublishOutcomeUnknown):
        transport.reply_to_comment("c1", message="Thanks!")

    replies = transport.comment_replies("c1")["data"]
    assert [r["text"] for r in replies] == ["Thanks!"], (
        "the reply posted even though the caller saw an error"
    )
