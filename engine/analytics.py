"""Turning a platform's insights payload into a metric_snapshots row.

Pure functions, no I/O and no database: the mapping and the horizon arithmetic
are the parts most likely to be wrong, and both are testable without a provider
or a clock.

`reach` has no column of its own in metric_snapshots; it is deliberately dropped
rather than squeezed into `impressions`, which the schema reserves for YouTube's
CTR denominator.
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
#: `reach` is extracted here but deliberately dropped when storing to
#: metric_snapshots, as it has no column of its own (rather than being squeezed
#: into `impressions`, which the schema reserves for YouTube's CTR denominator).
INSTAGRAM_METRICS: dict[str, str] = {
    "views": "views",
    "impressions": "impressions",
    "reach": "reach",
    "likes": "likes",
    "comments": "comments",
    "shares": "shares",
    "saves": "saved",
    "follows": "follows",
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

    The payload is a list of named series (`data[].name` / `.values[0].value`),
    not a flat dict. Series we do not recognise are ignored: Meta adds metrics
    without notice, and an unexpected name is not a reason to lose the ones we
    did understand.
    """
    series = {}
    for entry in payload.get("data") or []:
        values = entry.get("values") or []
        if not values:
            continue
        series[entry.get("name")] = values[0].get("value")

    mapped: dict[str, float | int] = {}
    for column, metric in INSTAGRAM_METRICS.items():
        if series.get(metric) is not None:
            mapped[column] = series[metric]

    watch_ms = series.get(_WATCH_TIME_METRIC)
    if watch_ms is not None:
        mapped["avg_view_duration_s"] = watch_ms / 1000
    return mapped
