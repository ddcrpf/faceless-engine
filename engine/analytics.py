"""Turning a platform's insights payload into a metric_snapshots row.

Pure functions, no I/O and no database: the mapping and the horizon arithmetic
are the parts most likely to be wrong, and both are testable without a provider
or a clock.

`reach` has no column of its own in metric_snapshots; it is deliberately dropped
rather than squeezed into `impressions`, which the schema reserves for YouTube's
CTR denominator.

Reading Instagram media insights requires the token to carry BOTH
`instagram_business_basic` and `instagram_business_manage_insights`. A token
missing the latter fails even when every requested metric name is valid --
see the comment on `media_insights` in engine/platforms/instagram_transport.py.
"""

from __future__ import annotations

import datetime as dt

# The horizon keys metric_snapshots.horizon documents. Ordered shortest first so
# a backlog is collected in the order the numbers were produced.
HORIZONS: dict[str, dt.timedelta] = {
    "24h": dt.timedelta(hours=24),
    "72h": dt.timedelta(hours=72),
    "7d": dt.timedelta(days=7),
    "30d": dt.timedelta(days=30),
}

#: metric_snapshots column -> Instagram metric name, verified against the live
#: API. The saves metric is `saved`; `saves` returns a 400 listing every valid
#: alternative. Keeping this in one named table means a Meta rename is a
#: one-line change, and `raw` on the row preserves the original either way.
#:
#: `impressions` is deliberately absent: it is documented as deprecated for
#: media created after 2024-07-02, which is every video this system will ever
#: produce, and an invalid metric name in the comma-separated `metric` param
#: fails the WHOLE request with a 400 -- one dead metric would cost every
#: other metric collected in the same call. The metric_snapshots.impressions
#: COLUMN stays; it is YouTube's CTR denominator and unrelated to this map.
#:
#: `follows` is also deliberately absent, for the same reason: it is a
#: profile-level (IG User insights) metric, not a media-level one, and is not
#: in the documented valid REELS metric set -- it only looked valid because it
#: appeared in a live error message that enumerates metrics valid for *some*
#: media type, not Reels specifically. The metric_snapshots.follows COLUMN
#: stays; another platform may populate it later, so an empty column here is
#: not an oversight.
INSTAGRAM_METRICS: dict[str, str] = {
    "views": "views",
    "likes": "likes",
    "comments": "comments",
    "shares": "shares",
    "saves": "saved",
}

#: Instagram reports average watch time in milliseconds; the column is seconds.
_WATCH_TIME_METRIC = "ig_reels_avg_watch_time"


def instagram_metric_names() -> list[str]:
    """Every metric name to request from the provider."""
    return [*INSTAGRAM_METRICS.values(), _WATCH_TIME_METRIC]


def due_horizons(
    published_at: dt.datetime, *, now: dt.datetime, collected
) -> list[str]:
    """Horizons that have elapsed and have no snapshot yet, shortest first.

    A horizon is due at its boundary, not after it: a video that is exactly 24
    hours old has reached its 24h mark.
    """
    age = now - published_at
    return [
        name
        for name, delta in HORIZONS.items()
        if age >= delta and name not in set(collected)
    ]


def map_instagram_insights(payload: dict) -> dict[str, float | int]:
    """Provider payload -> metric_snapshots columns.

    The payload is a list of named series (`data[].name`), not a flat dict.
    A series reports its number through EITHER `values[0].value` or
    `total_value.value` -- the documented shape allows both, and which one a
    given metric uses is not something this mapper should have to guess at.
    `values[0]` wins when both are present; a series with neither is absent.

    Series we do not recognise are ignored: Meta adds metrics without notice,
    and an unexpected name is not a reason to lose the ones we did understand.
    """
    series = {}
    for entry in payload.get("data") or []:
        values = entry.get("values") or []
        if values and values[0].get("value") is not None:
            value = values[0]["value"]
        else:
            total_value = entry.get("total_value") or {}
            value = total_value.get("value")
        if value is None:
            continue
        series[entry.get("name")] = value

    mapped: dict[str, float | int] = {}
    for column, metric in INSTAGRAM_METRICS.items():
        if series.get(metric) is not None:
            mapped[column] = series[metric]

    watch_ms = series.get(_WATCH_TIME_METRIC)
    if watch_ms is not None:
        mapped["avg_view_duration_s"] = watch_ms / 1000
    return mapped
