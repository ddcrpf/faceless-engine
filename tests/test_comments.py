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


def test_new_comments_are_stored_once_however_often_we_poll(
    tmp_db, channel, connected_instagram
):
    from engine import comments_job

    channel_id, _ = connected_instagram
    _publication(tmp_db, channel_id)
    transport = FakeInstagramTransport(
        ig_user_id="17841400000000000",
        comments={"media-1": [
            {"id": "c1", "text": "This is awesome!",
             "timestamp": "2026-08-23T19:16:02+0000"},
            {"id": "c2", "text": "part two?",
             "timestamp": "2026-08-23T20:01:00+0000"},
        ]},
    )

    first = comments_job.fetch_for_channel(channel_id, transport=transport)
    second = comments_job.fetch_for_channel(channel_id, transport=transport)

    with tmp_db.tx() as conn:
        rows = conn.execute(select(schema.instagram_comments)).all()

    assert first == 2
    assert second == 0, "re-polling must not duplicate"
    assert {r.platform_comment_id for r in rows} == {"c1", "c2"}
    assert all(r.state == "fetched" for r in rows)


def test_the_documented_timestamp_format_is_parsed(tmp_db, channel, connected_instagram):
    """Instagram sends +0000 with no colon. Storing it as a string, or failing
    to parse it, loses the ordering the queue depends on."""
    from engine import comments_job

    channel_id, _ = connected_instagram
    _publication(tmp_db, channel_id)
    transport = FakeInstagramTransport(
        ig_user_id="17841400000000000",
        comments={"media-1": [{"id": "c1", "text": "hi",
                               "timestamp": "2026-08-23T19:16:02+0000"}]},
    )

    comments_job.fetch_for_channel(channel_id, transport=transport)

    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.instagram_comments)).one()
    assert row.posted_at.year == 2026
    assert row.posted_at.hour == 19


def test_one_failing_publication_does_not_abandon_the_run(
    tmp_db, channel, connected_instagram
):
    from engine import comments_job

    channel_id, _ = connected_instagram
    _publication(tmp_db, channel_id)
    with tmp_db.tx() as conn:
        conn.execute(schema.videos.insert().values(
            id="v2", channel_id=channel_id, topic_id="t1",
            state="published", form_key="f",
        ))
        conn.execute(schema.publications.insert().values(
            channel_id=channel_id, video_id="v2", platform="instagram",
            operation_id="op-2", operation_marker="m-2", state="live",
            platform_video_id="media-boom",
            published_at=dt.datetime.now(dt.timezone.utc),
        ))

    transport = FakeInstagramTransport(
        ig_user_id="17841400000000000",
        comments={"media-1": [{"id": "c1", "text": "hi",
                               "timestamp": "2026-08-23T19:16:02+0000"}]},
    )
    original = transport.list_comments

    def boom(media_id):
        if media_id == "media-boom":
            raise RuntimeError("instagram is unhappy")
        return original(media_id)

    transport.list_comments = boom

    stored = comments_job.fetch_for_channel(channel_id, transport=transport)

    assert stored == 1, "the healthy publication's comment was still stored"


def _fetched_comment(tmp_db, channel_id, *, text="Loved this!") -> int:
    pub_id = _publication(tmp_db, channel_id)
    with tmp_db.tx() as conn:
        return conn.execute(schema.instagram_comments.insert().values(
            publication_id=pub_id, platform_comment_id="c1", text=text,
            posted_at=dt.datetime.now(dt.timezone.utc), state="fetched",
        )).inserted_primary_key[0]


def test_a_draft_is_written_and_billed(tmp_db, channel, fake_llm):
    from engine import comment_drafts

    ch_id, _, _ = channel
    _fetched_comment(tmp_db, ch_id)
    fake_llm.default = '{"reply": "Thanks for watching!"}'
    fake_llm.cost_cents = 0.4

    drafted = comment_drafts.draft_for_channel(ch_id, llm=fake_llm)

    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.instagram_comments)).one()
        costs = conn.execute(select(schema.cost_events).where(
            schema.cost_events.c.kind == "comment_reply"
        )).all()

    assert drafted == 1
    assert row.state == "drafted"
    assert row.draft_reply == "Thanks for watching!"
    assert row.prompt_version_id is not None, "which prompt wrote this must stay answerable"
    assert len(costs) == 1, "drafting spends money and the ledger must show it"


def test_drafting_is_refused_when_the_channel_is_over_budget(tmp_db, channel, fake_llm):
    """Comment volume is not ours to control. Drafting every comment could cost
    more than the video did, so it obeys the same budget as everything else."""
    from engine import comment_drafts, cost

    ch_id, _, _ = channel
    _fetched_comment(tmp_db, ch_id)
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(monthly_budget_cents=100))
        cost.record(conn, channel_id=ch_id, kind="script", provider="anthropic",
                    cents=100.0)

    drafted = comment_drafts.draft_for_channel(ch_id, llm=fake_llm)

    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.instagram_comments)).one()
    assert drafted == 0
    assert row.state == "fetched", "an undrafted comment stays fetched, not failed"
    assert fake_llm.calls == [], "deciding not to spend must not itself spend"


def test_a_niche_without_a_reply_prompt_is_skipped_not_failed(
    tmp_db, channel, fake_llm, monkeypatch
):
    from engine import comment_drafts, profiles

    ch_id, cfg, _ = channel
    _fetched_comment(tmp_db, ch_id)
    original = profiles.resolve_for_channel

    def without_prompt(channel_id):
        loaded = original(channel_id)
        loaded.raw["prompts"] = {
            k: v for k, v in loaded.raw["prompts"].items() if k != "comment_reply"
        }
        return loaded

    # Patched on the module that calls it, so the test fails if comment_drafts
    # ever resolves config through something else again.
    monkeypatch.setattr(comment_drafts.profiles, "resolve_for_channel", without_prompt)

    assert comment_drafts.draft_for_channel(ch_id, llm=fake_llm) == 0
    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.instagram_comments)).one()
    assert row.state == "fetched"
    assert row.last_error is None, "not opting in is not an error"


def _approved_comment(tmp_db, channel_id, *, text="Thanks!") -> int:
    pub_id = _publication(tmp_db, channel_id)
    with tmp_db.tx() as conn:
        return conn.execute(schema.instagram_comments.insert().values(
            publication_id=pub_id, platform_comment_id="c1", text="Loved this!",
            posted_at=dt.datetime.now(dt.timezone.utc), state="approved",
            draft_reply=text, approved_reply=text,
        )).inserted_primary_key[0]


def test_an_approved_reply_is_posted_and_recorded(tmp_db, channel, connected_instagram):
    from engine import comment_replies

    channel_id, _ = connected_instagram
    _approved_comment(tmp_db, channel_id)
    transport = FakeInstagramTransport(
        ig_user_id="17841400000000000",
        comments={"media-1": [{"id": "c1", "text": "Loved this!",
                               "timestamp": "2026-08-23T19:16:02+0000"}]},
    )

    posted = comment_replies.post_approved_for_channel(channel_id, transport=transport)

    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.instagram_comments)).one()
    assert posted == 1
    assert row.state == "replied"
    assert row.platform_reply_id
    assert row.replied_at is not None


def test_a_lost_response_does_not_produce_a_second_reply(
    tmp_db, channel, connected_instagram
):
    """The test this subsystem exists to pass.

    The reply IS live; the caller saw an error. Retrying blindly would post a
    second public reply. Recovery must be by interrogation.
    """
    from engine import comment_replies

    channel_id, _ = connected_instagram
    _approved_comment(tmp_db, channel_id, text="Thanks!")
    transport = FakeInstagramTransport(
        ig_user_id="17841400000000000",
        comments={"media-1": [{"id": "c1", "text": "Loved this!",
                               "timestamp": "2026-08-23T19:16:02+0000"}]},
        lose_reply_response=True,
    )

    comment_replies.post_approved_for_channel(channel_id, transport=transport)

    # The next run must reconcile, not repost.
    transport.lose_reply_response = False
    comment_replies.post_approved_for_channel(channel_id, transport=transport)

    replies = transport.comment_replies("c1")["data"]
    assert len(replies) == 1, "a second public reply was posted"

    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.instagram_comments)).one()
    assert row.state == "replied"
    assert row.platform_reply_id


def test_a_rejected_comment_is_never_posted(tmp_db, channel, connected_instagram):
    from engine import comment_replies

    channel_id, _ = connected_instagram
    comment_id = _approved_comment(tmp_db, channel_id)
    with tmp_db.tx() as conn:
        conn.execute(schema.instagram_comments.update()
                     .where(schema.instagram_comments.c.id == comment_id)
                     .values(state="rejected"))
    transport = FakeInstagramTransport(ig_user_id="17841400000000000", comments={})

    posted = comment_replies.post_approved_for_channel(channel_id, transport=transport)

    assert posted == 0
    assert ("reply_to_comment", "c1") not in transport.calls
