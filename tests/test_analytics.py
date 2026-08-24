"""Analytics sync: the metrics screen has always read a table nothing wrote."""

from __future__ import annotations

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
