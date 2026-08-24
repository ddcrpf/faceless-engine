"""Analytics sync: the metrics screen has always read a table nothing wrote."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import select

from engine import analytics, schema
from engine.platforms.instagram_transport import FakeInstagramTransport


def test_fake_returns_the_providers_real_response_shape():
    """`data` is a list of named series, not a flat dict.

    An earlier fake in this project encoded a convenient assumption about an
    Instagram response and nine tests passed against a fiction. The shape here
    is the one the live API returns.
    """
    transport = FakeInstagramTransport(insights={"views": 1200, "saved": 7})

    payload = transport.media_insights("media-1", metrics=["views", "saved"])

    assert payload == {
        "data": [
            {
                "name": "views",
                "period": "lifetime",
                "values": [{"value": 1200}],
                "total_value": {"value": 1200},
            },
            {
                "name": "saved",
                "period": "lifetime",
                "values": [{"value": 7}],
                "total_value": {"value": 7},
            },
        ]
    }


def test_fake_omits_metrics_it_was_not_given():
    """Instagram omits a series it has no data for rather than returning zero.
    Treating absent as zero would record a real zero we never observed."""
    transport = FakeInstagramTransport(insights={"views": 5})

    payload = transport.media_insights("media-1", metrics=["views", "follows"])

    assert [s["name"] for s in payload["data"]] == ["views"]


def test_due_horizons_returns_only_elapsed_and_uncollected():
    published = dt.datetime(2026, 8, 20, 12, 0, tzinfo=dt.timezone.utc)
    now = published + dt.timedelta(days=4)

    due = analytics.due_horizons(published, now=now, collected={"24h"})

    assert due == ["72h"]  # 24h already collected; 7d and 30d have not elapsed


def test_a_horizon_is_due_exactly_at_its_boundary():
    """At, not merely after: a horizon that has arrived is due."""
    published = dt.datetime(2026, 8, 20, 12, 0, tzinfo=dt.timezone.utc)

    due = analytics.due_horizons(published, now=published + dt.timedelta(hours=24),
                                 collected=set())

    assert due == ["24h"]


def test_due_horizons_are_ordered_shortest_first():
    published = dt.datetime(2026, 7, 1, tzinfo=dt.timezone.utc)
    now = published + dt.timedelta(days=40)

    assert analytics.due_horizons(published, now=now, collected=set()) == [
        "24h", "72h", "7d", "30d"
    ]


def test_saves_maps_from_saved_not_saves():
    """Verified against the live API: the metric is `saved`. `saves` 400s.

    This test exists because `saves` is the obvious guess, reads correctly in
    review, and fails only against the real provider.
    """
    assert analytics.INSTAGRAM_METRICS["saves"] == "saved"

    mapped = analytics.map_instagram_insights(
        {"data": [{"name": "saved", "values": [{"value": 9}]}]}
    )
    assert mapped == {"saves": 9}

    # The wrong name must map to nothing rather than silently landing somewhere.
    assert analytics.map_instagram_insights(
        {"data": [{"name": "saves", "values": [{"value": 9}]}]}
    ) == {}


def test_watch_time_is_converted_from_milliseconds():
    """ig_reels_avg_watch_time is milliseconds; the column is seconds."""
    mapped = analytics.map_instagram_insights(
        {"data": [{"name": "ig_reels_avg_watch_time", "values": [{"value": 8400}]}]}
    )
    assert mapped == {"avg_view_duration_s": 8.4}


def test_mapping_reads_the_named_series_shape():
    payload = {
        "data": [
            {"name": "views", "values": [{"value": 1200}]},
            {"name": "likes", "values": [{"value": 34}]},
        ]
    }
    assert analytics.map_instagram_insights(payload) == {
        "views": 1200, "likes": 34,
    }


def test_reach_is_dropped_because_there_is_no_column_for_it():
    """metric_snapshots has no `reach` column, and impressions is reserved for
    YouTube's CTR denominator. Mapping reach would emit a key that crashes the
    insert with `Unconsumed column names: reach`. It survives in `raw`."""
    assert "reach" not in analytics.INSTAGRAM_METRICS
    assert analytics.map_instagram_insights(
        {"data": [{"name": "reach", "values": [{"value": 900}]}]}
    ) == {}


def test_a_real_zero_survives_mapping():
    """Instagram omits a series it has no data for, but a genuine 0 is data.
    A truthiness check instead of `is not None` would silently drop it."""
    assert analytics.map_instagram_insights(
        {"data": [{"name": "likes", "values": [{"value": 0}]}]}
    ) == {"likes": 0}


def test_unknown_series_are_ignored_not_crashed_on():
    """Meta adds metrics without warning. An unrecognised series is not an error."""
    payload = {"data": [{"name": "threads_views", "values": [{"value": 3}]}]}
    assert analytics.map_instagram_insights(payload) == {}


def _published(tmp_db, channel_id, *, media_id="media-1", days_ago=3):
    """A live Instagram publication, published `days_ago` days ago.

    3 days (72h) is the default rather than 2: HORIZONS has no due point
    between 24h and 72h, so a 2-day-old post only has the 24h horizon due.
    3 days lands exactly on the 72h boundary, and a horizon is due at its
    boundary, not after it -- so both 24h and 72h come due together.
    """
    now = dt.datetime.now(dt.timezone.utc)
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=channel_id, batch_id="b", title="T",
            angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=channel_id, topic_id="t1",
            state="published", form_key="f",
        ))
        conn.execute(schema.publications.insert().values(
            channel_id=channel_id, video_id="v1", platform="instagram",
            operation_id="op-1", operation_marker="m-1", state="live",
            platform_video_id=media_id,
            published_at=now - dt.timedelta(days=days_ago),
        ))
    return "v1"


def test_a_due_horizon_is_collected(tmp_db, channel, connected_instagram):
    from engine import metrics_job

    channel_id, service = connected_instagram
    _published(tmp_db, channel_id)
    transport = FakeInstagramTransport(
        ig_user_id="17841400000000000",
        insights={"views": 1200, "saved": 7, "ig_reels_avg_watch_time": 8400},
    )

    written = metrics_job.collect_for_channel(channel_id, transport=transport)

    with tmp_db.tx() as conn:
        rows = conn.execute(select(schema.metric_snapshots)).all()
    assert written == 2, "24h and 72h are both due for a 3-day-old post"
    assert {r.horizon for r in rows} == {"24h", "72h"}
    assert rows[0].views == 1200
    assert rows[0].saves == 7
    assert rows[0].avg_view_duration_s == 8.4
    assert rows[0].raw is not None, "the untransformed payload must be kept"


def test_a_collected_horizon_is_not_collected_again(tmp_db, channel, connected_instagram):
    from engine import metrics_job

    channel_id, service = connected_instagram
    _published(tmp_db, channel_id)
    transport = FakeInstagramTransport(
        ig_user_id="17841400000000000", insights={"views": 10},
    )

    metrics_job.collect_for_channel(channel_id, transport=transport)
    second = metrics_job.collect_for_channel(channel_id, transport=transport)

    assert second == 0, "re-running the job must not duplicate work"


def test_an_empty_payload_writes_no_snapshot(tmp_db, channel, connected_instagram):
    """An all-null row satisfies the unique constraint and permanently blocks
    the retry that would have collected the real numbers."""
    from engine import metrics_job

    channel_id, service = connected_instagram
    _published(tmp_db, channel_id)
    transport = FakeInstagramTransport(ig_user_id="17841400000000000", insights={})

    written = metrics_job.collect_for_channel(channel_id, transport=transport)

    with tmp_db.tx() as conn:
        rows = conn.execute(select(schema.metric_snapshots)).all()
    assert written == 0
    assert rows == []


# The documented valid metrics for REELS media insights. Any name
# INSTAGRAM_METRICS maps to must be a member of this set: an invalid metric
# name in the comma-separated `metric` param fails the WHOLE request with a
# 400, so one dead metric costs every other metric collected in the same call.
# This is intentionally duplicated from engine/analytics.py rather than
# imported from it -- the point of the test is to catch a future addition to
# INSTAGRAM_METRICS that is not actually valid for REELS, which an import
# from the same module under test could never do.
DOCUMENTED_REELS_METRICS = frozenset({
    "comments", "crossposted_views", "facebook_views", "likes", "reach",
    "saved", "shares", "total_interactions", "views", "ig_reels_avg_watch_time",
    "ig_reels_video_view_total_time", "reels_skip_rate", "reposts",
    "total_comments", "total_likes", "total_views",
})


def test_impressions_and_follows_are_not_requested():
    """impressions is deprecated for media created after 2024-07-02 -- which is
    every video this system will ever produce. follows is a profile-level (IG
    User insights) metric, not a media-level one -- it is not in the
    documented REELS metric set, even though it appeared in a live error
    message that enumerates metrics valid for *some* media type, not for
    Reels specifically. An invalid metric name in the comma-separated
    `metric` param fails the WHOLE request with a 400, so one dead metric
    costs every other metric collected in the same call."""
    assert "impressions" not in analytics.INSTAGRAM_METRICS
    assert "impressions" not in analytics.INSTAGRAM_METRICS.values()
    assert "impressions" not in analytics.instagram_metric_names()

    assert "follows" not in analytics.INSTAGRAM_METRICS
    assert "follows" not in analytics.INSTAGRAM_METRICS.values()
    assert "follows" not in analytics.instagram_metric_names()


def test_every_requested_metric_is_a_documented_reels_metric():
    """The general fix, not just the two specific names: any future addition
    to INSTAGRAM_METRICS that is not a valid REELS metric must fail this test
    immediately rather than fail a live request in production."""
    for name in analytics.instagram_metric_names():
        assert name in DOCUMENTED_REELS_METRICS, (
            f"{name!r} is not a documented REELS metric"
        )


def test_mapping_reads_total_value_when_values_array_is_absent():
    """Some metrics report only through `total_value.value`, not `values[0]`.
    A mapper that reads only `values[0]` silently drops these."""
    payload = {
        "data": [
            {"name": "views", "total_value": {"value": 42}},
        ]
    }
    assert analytics.map_instagram_insights(payload) == {"views": 42}


def test_mapping_prefers_values_over_total_value_when_both_present():
    payload = {
        "data": [
            {"name": "views", "values": [{"value": 7}], "total_value": {"value": 999}},
        ]
    }
    assert analytics.map_instagram_insights(payload) == {"views": 7}


def test_mapping_treats_metric_as_absent_without_either_value_location():
    payload = {
        "data": [
            {"name": "views", "period": "lifetime"},
        ]
    }
    assert analytics.map_instagram_insights(payload) == {}


def test_fake_media_insights_returns_period_and_total_value():
    """The fake must model the documented response shape -- both value
    locations plus `period` -- not a simplified two-field subset."""
    transport = FakeInstagramTransport(insights={"views": 1200})

    payload = transport.media_insights("media-1", metrics=["views"])

    assert payload == {
        "data": [
            {
                "name": "views",
                "period": "lifetime",
                "values": [{"value": 1200}],
                "total_value": {"value": 1200},
            },
        ]
    }


def test_one_failing_publication_does_not_abandon_the_others(
    tmp_db, channel, connected_instagram
):
    from engine import metrics_job

    channel_id, service = connected_instagram
    _published(tmp_db, channel_id, media_id="media-boom", days_ago=3)
    with tmp_db.tx() as conn:
        conn.execute(schema.videos.insert().values(
            id="v2", channel_id=channel_id, topic_id="t1",
            state="published", form_key="f",
        ))
        conn.execute(schema.publications.insert().values(
            channel_id=channel_id, video_id="v2", platform="instagram",
            operation_id="op-2", operation_marker="m-2", state="live",
            platform_video_id="media-ok",
            published_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=3),
        ))

    transport = FakeInstagramTransport(
        ig_user_id="17841400000000000", insights={"views": 5},
    )
    original = transport.media_insights

    def boom(media_id, *, metrics):
        if media_id == "media-boom":
            raise RuntimeError("instagram is unhappy")
        return original(media_id, metrics=metrics)

    transport.media_insights = boom

    written = metrics_job.collect_for_channel(channel_id, transport=transport)

    assert written == 2, "the healthy publication still had both horizons collected"
