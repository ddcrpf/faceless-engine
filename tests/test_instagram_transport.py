"""The Instagram transport seam.

The fake is the load-bearing artifact here: every later task -- the adapter, the
publisher registry, and the reconciliation strategy -- is tested against it
offline. Its most important job is to express the ambiguity that makes
publishing dangerous: the post went out, and the response was lost.
"""

from __future__ import annotations

import pytest

from engine.platforms.instagram_transport import (
    GRAPH_API_ROOT,
    ContainerStatus,
    FakeInstagramTransport,
    GraphTransport,
    PublishDefinitelyRejected,
    PublishOutcomeUnknown,
)
from engine.spend import DryRunViolation

VIDEO_URL = "https://storage.invalid/renders/v1.mp4?signature=redacted"
CAPTION = "A hook, then three beats."


def _finished_container(transport: FakeInstagramTransport) -> str:
    container_id = transport.create_container(
        transport.ig_user_id, video_url=VIDEO_URL, caption=CAPTION
    )["id"]
    assert transport.container_status(container_id)["status_code"] == ContainerStatus.FINISHED
    return container_id


def test_fake_completes_a_normal_reel_publish():
    transport = FakeInstagramTransport()

    container_id = _finished_container(transport)
    media_id = transport.publish(transport.ig_user_id, creation_id=container_id)["id"]

    media = transport.recent_media(transport.ig_user_id)["data"]
    assert [item["id"] for item in media] == [media_id]
    assert transport.container_status(container_id)["status_code"] == ContainerStatus.PUBLISHED


def test_container_must_finish_processing_before_publish():
    transport = FakeInstagramTransport(processing_polls=1)

    container_id = transport.create_container(
        transport.ig_user_id, video_url=VIDEO_URL, caption=CAPTION
    )["id"]

    assert transport.container_status(container_id)["status_code"] == ContainerStatus.IN_PROGRESS
    with pytest.raises(PublishDefinitelyRejected):
        transport.publish(transport.ig_user_id, creation_id=container_id)

    assert transport.container_status(container_id)["status_code"] == ContainerStatus.FINISHED
    assert transport.publish(transport.ig_user_id, creation_id=container_id)["id"]


def test_a_lost_publish_response_still_published_server_side():
    """The scenario the whole durability design exists for.

    A caller that only sees the exception cannot tell whether a public post
    exists. The container and the media listing both must say that it does,
    because that is what reconciliation will interrogate.
    """
    transport = FakeInstagramTransport(lose_publish_response=True)
    container_id = _finished_container(transport)

    with pytest.raises(PublishOutcomeUnknown):
        transport.publish(transport.ig_user_id, creation_id=container_id)

    assert transport.container_status(container_id)["status_code"] == ContainerStatus.PUBLISHED
    assert len(transport.recent_media(transport.ig_user_id)["data"]) == 1


def test_a_consumed_container_cannot_publish_twice():
    """Meta consumes the container on publish. This is what stops duplicates."""
    transport = FakeInstagramTransport()
    container_id = _finished_container(transport)
    transport.publish(transport.ig_user_id, creation_id=container_id)

    with pytest.raises(PublishDefinitelyRejected):
        transport.publish(transport.ig_user_id, creation_id=container_id)

    assert len(transport.recent_media(transport.ig_user_id)["data"]) == 1


def test_an_errored_container_is_definitely_rejected():
    transport = FakeInstagramTransport()
    container_id = _finished_container(transport)
    transport.fail_container(container_id)

    assert transport.container_status(container_id)["status_code"] == ContainerStatus.ERROR
    with pytest.raises(PublishDefinitelyRejected):
        transport.publish(transport.ig_user_id, creation_id=container_id)
    assert transport.recent_media(transport.ig_user_id)["data"] == []


def test_account_reports_the_verifiable_identity():
    transport = FakeInstagramTransport(ig_user_id="17841400000000000", username="history.animated")

    account = transport.account("17841400000000000")

    # user_id is the professional account id; id is app-scoped and differs.
    assert account["user_id"] == "17841400000000000"
    assert account["id"] != account["user_id"]
    assert account["username"] == "history.animated"


def test_unknown_container_is_definitely_rejected():
    transport = FakeInstagramTransport()

    with pytest.raises(PublishDefinitelyRejected):
        transport.publish(transport.ig_user_id, creation_id="not-a-container")


def test_real_transport_refuses_to_construct_without_live_spend(monkeypatch):
    """The spend guard is the only thing standing between a test run and a
    real public post. GoogleYouTubeTransport asserts the same way."""
    monkeypatch.delenv("ENGINE_LIVE", raising=False)

    with pytest.raises(DryRunViolation):
        GraphTransport(access_token="unused", ig_user_id="17841400000000000")


def test_transport_targets_the_instagram_login_host():
    """The two Instagram API paths use different hosts.

    Instagram Login publishes through graph.instagram.com; graph.facebook.com is
    the Facebook Login path, which needs a linked Page we deliberately avoid.
    Getting this wrong fails in a way that looks like a bad token.
    """
    assert GRAPH_API_ROOT.startswith("https://graph.instagram.com/")


def test_container_defaults_to_no_ai_flag():
    transport = FakeInstagramTransport()

    container_id = transport.create_container(
        transport.ig_user_id, video_url=VIDEO_URL, caption=CAPTION
    )["id"]

    assert transport.container(container_id)["is_ai_generated"] is False


def test_poll_cadence_matches_the_documented_guidance():
    """Meta: query a container's status once per minute, for no more than five."""
    from engine.platforms.instagram import InstagramClient

    assert InstagramClient.POLL_INTERVAL_S == 60
    assert InstagramClient.POLL_LIMIT == 5
