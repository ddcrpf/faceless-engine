"""Analytics sync: the metrics screen has always read a table nothing wrote."""

from __future__ import annotations

import datetime as dt

from engine import analytics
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
            {"name": "views", "values": [{"value": 1200}]},
            {"name": "saved", "values": [{"value": 7}]},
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
