"""The Instagram client: credential resolution, identity verification, publish.

Driven entirely through FakeInstagramTransport, so it runs offline like every
other test in this suite.
"""

from __future__ import annotations

import base64
import json

import pytest

from engine.credential_crypto import CredentialCipher
from engine.credentials import CredentialService, CredentialUnavailable
from engine.platforms.instagram import (
    InstagramClient,
    InstagramIdentityMismatch,
)
from engine.platforms.instagram_transport import (
    FakeInstagramTransport,
    InstagramAuthorizationFailed,
    PublishDefinitelyRejected,
    PublishOutcomeUnknown,
)

ACCOUNT_ID = "17841400000000000"
VIDEO_URL = "https://storage.invalid/renders/v1.mp4?signature=redacted"
CAPTION = "A hook, then three beats."


@pytest.fixture()
def cipher(monkeypatch):
    key = base64.urlsafe_b64encode(b"i" * 32).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    return CredentialCipher.from_strings({"v1": key}, "v1")


@pytest.fixture()
def connected(tmp_db, channel, cipher):
    """A channel with a stored Instagram credential."""
    channel_id, _, _ = channel
    service = CredentialService(cipher)
    service.put_instagram(
        channel_id=channel_id,
        access_token="long-lived-token",
        account_id=ACCOUNT_ID,
        account_handle="history.animated",
        page_id="page-1",
    )
    return channel_id, service


def _client(channel_id, service, transport):
    return InstagramClient.for_channel(channel_id, service=service, transport=transport)


def test_for_channel_resolves_the_stored_credential(connected):
    channel_id, service = connected
    transport = FakeInstagramTransport(ig_user_id=ACCOUNT_ID, username="history.animated")

    identity = _client(channel_id, service, transport).verify_identity()

    assert identity.account_id == ACCOUNT_ID
    assert identity.username == "history.animated"


def test_verify_identity_refuses_a_different_account(connected):
    """AGENTS.md decision 11: verify the authenticated account before publishing.

    A token that resolves to someone else's account must never be allowed to
    post, and the failure has to be distinguishable from a broken credential.
    """
    channel_id, service = connected
    # The token reaches the account, but Meta reports a different id than the
    # one we stored -- metadata drift, not a broken token.
    transport = FakeInstagramTransport(
        ig_user_id=ACCOUNT_ID,
        username="someone.else",
        reports_account_id="17849999999999999",
    )

    with pytest.raises(InstagramIdentityMismatch):
        _client(channel_id, service, transport).verify_identity()


def test_a_token_for_another_account_cannot_verify(connected):
    """The commoner failure: the token simply does not grant our account."""
    channel_id, service = connected
    transport = FakeInstagramTransport(ig_user_id="17849999999999999")

    with pytest.raises(InstagramAuthorizationFailed):
        _client(channel_id, service, transport).verify_identity()


def test_missing_credential_is_unavailable(tmp_db, channel, cipher):
    channel_id, _, _ = channel

    with pytest.raises(CredentialUnavailable):
        InstagramClient.for_channel(channel_id, service=CredentialService(cipher))


def test_publish_reel_returns_the_media_and_permalink(connected):
    channel_id, service = connected
    transport = FakeInstagramTransport(ig_user_id=ACCOUNT_ID)
    client = _client(channel_id, service, transport)

    container_id = client.create_container(video_url=VIDEO_URL, caption=CAPTION)
    client.await_container(container_id, sleep=lambda _: None)
    reel = client.publish(container_id)

    assert reel.platform_video_id
    assert reel.url.startswith("https://www.instagram.com/reel/")
    assert transport.published_count == 1


def test_publish_polls_until_the_container_finishes(connected):
    channel_id, service = connected
    transport = FakeInstagramTransport(ig_user_id=ACCOUNT_ID, processing_polls=3)
    client = _client(channel_id, service, transport)

    slept = []
    container_id = client.create_container(video_url=VIDEO_URL, caption=CAPTION)
    client.await_container(container_id, sleep=slept.append)

    assert client.publish(container_id).platform_video_id
    assert slept, "the client must wait between polls rather than hammer the API"


def test_a_lost_publish_response_is_never_swallowed(connected):
    """The client must not convert an unknown outcome into a failure.

    Reporting 'failed' for a Reel that actually posted is how duplicates get
    created on the retry.
    """
    channel_id, service = connected
    transport = FakeInstagramTransport(ig_user_id=ACCOUNT_ID, lose_publish_response=True)
    client = _client(channel_id, service, transport)

    container_id = client.create_container(video_url=VIDEO_URL, caption=CAPTION)
    client.await_container(container_id, sleep=lambda _: None)

    with pytest.raises(PublishOutcomeUnknown):
        client.publish(container_id)
    assert transport.published_count == 1


def test_republishing_a_consumed_container_is_definitely_rejected(connected):
    channel_id, service = connected
    transport = FakeInstagramTransport(ig_user_id=ACCOUNT_ID)
    client = _client(channel_id, service, transport)

    container_id = client.create_container(video_url=VIDEO_URL, caption=CAPTION)
    client.await_container(container_id, sleep=lambda _: None)
    client.publish(container_id)

    with pytest.raises(PublishDefinitelyRejected):
        client.publish(container_id)
    assert transport.published_count == 1


def test_failed_container_is_definitely_rejected(connected):
    channel_id, service = connected
    transport = FakeInstagramTransport(ig_user_id=ACCOUNT_ID)
    client = _client(channel_id, service, transport)

    container_id = client.create_container(video_url=VIDEO_URL, caption=CAPTION)
    transport.fail_container(container_id)

    with pytest.raises(PublishDefinitelyRejected):
        client.await_container(container_id, sleep=lambda _: None)


def test_find_recent_media_supports_reconciliation(connected):
    channel_id, service = connected
    transport = FakeInstagramTransport(ig_user_id=ACCOUNT_ID)
    client = _client(channel_id, service, transport)
    container_id = client.create_container(video_url=VIDEO_URL, caption=CAPTION)
    client.await_container(container_id, sleep=lambda _: None)
    reel = client.publish(container_id)

    recent = client.find_recent_media()

    assert [item["id"] for item in recent] == [reel.platform_video_id]


def test_identity_compares_the_professional_account_id_not_the_app_scoped_id(connected):
    """Instagram Login returns both. Comparing the wrong one rejects every
    valid token, which is exactly what happened against the real API."""
    channel_id, service = connected
    transport = FakeInstagramTransport(
        ig_user_id=ACCOUNT_ID, username="ma.ple9884", app_scoped_id="28132018579793300"
    )

    raw = transport.account(ACCOUNT_ID)
    assert raw["id"] != raw["user_id"], "the fake must model both identifiers"

    identity = _client(channel_id, service, transport).verify_identity()

    assert identity.account_id == ACCOUNT_ID


def test_publish_returns_the_real_permalink_not_a_built_one(connected):
    """Instagram's permalink uses a shortcode, not the media id.

    The live Reel published as instagram.com/reel/DcXM5_6km4x/ while the
    publication row stored instagram.com/reel/18136101949718148/ -- a link
    built from the media id, which does not resolve. Reconciliation already
    prefers the API's `permalink` field, so the recovery path was right and
    the happy path was wrong.
    """
    channel_id, service = connected
    transport = FakeInstagramTransport(ig_user_id=ACCOUNT_ID)
    client = _client(channel_id, service, transport)
    container_id = client.create_container(video_url="https://v/x.mp4", caption="c")
    client.await_container(container_id, sleep=lambda _s: None)

    reel = client.publish(container_id)

    live = transport.recent_media(transport.ig_user_id)["data"][0]
    assert reel.url == live["permalink"]
    assert reel.platform_video_id not in reel.url, (
        "url was rebuilt from the media id instead of read from the API"
    )


def test_a_failed_permalink_lookup_does_not_fail_a_live_publish(connected):
    """By the time the URL is read, the Reel is already public.

    Turning a lookup failure into a publish failure would mark a live post as
    failed and invite a retry that duplicates it -- the exact outcome the
    three-way outcome vocabulary exists to prevent.
    """
    channel_id, service = connected
    transport = FakeInstagramTransport(ig_user_id=ACCOUNT_ID)
    client = _client(channel_id, service, transport)
    container_id = client.create_container(video_url="https://v/x.mp4", caption="c")
    client.await_container(container_id, sleep=lambda _s: None)

    def boom(_media_id):
        raise RuntimeError("graph api unavailable")

    transport.media = boom

    reel = client.publish(container_id)

    assert reel.platform_video_id
    assert reel.url.endswith(f"/{reel.platform_video_id}/"), "expected the fallback"
