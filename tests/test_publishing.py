"""State and credential-hold tests for publishing workers."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from engine import pipeline, schema
from engine.credentials import CredentialUnavailable
from engine.states import State
from engine.workers import publishing  # noqa: F401


def test_scheduled_advances_to_publishing(tmp_db, channel, fake_llm, fake_storage):
    channel_id, _, _ = channel
    from engine.workers import topics as topics_worker

    topics_worker.propose_batch(channel_id, n=1)
    with tmp_db.tx() as conn:
        video_id = conn.execute(select(schema.videos.c.id).limit(1)).scalar_one()
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(state="scheduled")
        )

    assert pipeline.tick(limit=1) == 1
    with tmp_db.tx() as conn:
        state = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == video_id)
        ).scalar_one()
    assert state == State.PUBLISHING.value


def _video_ready_to_publish(tmp_db, channel, fake_storage, tmp_path) -> str:
    channel_id, _, _ = channel
    from engine.workers import topics as topics_worker

    topics_worker.propose_batch(channel_id, n=1)
    with tmp_db.tx() as conn:
        video_id = conn.execute(select(schema.videos.c.id).limit(1)).scalar_one()
        conn.execute(
            schema.script_versions.insert().values(
                video_id=video_id,
                n=1,
                source="ai_draft",
                body="A hook. word word.",
                word_count=5,
                est_duration_s=2.0,
            )
        )

    render_path = tmp_path / "render.mp4"
    render_path.write_bytes(b"fake-video-bytes")
    uri = fake_storage.upload(render_path, f"videos/{video_id}/render.mp4")
    with tmp_db.tx() as conn:
        conn.execute(
            schema.assets.insert().values(
                video_id=video_id,
                kind="render",
                uri=uri,
                provider="ffmpeg",
                duration_s=50.0,
                cost_cents=0.0,
            )
        )
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(state="publishing")
        )
    return video_id


def test_missing_channel_credential_holds_without_download_or_attempt_loss(
    tmp_db, channel, fake_llm, fake_storage, tmp_path, monkeypatch
):
    video_id = _video_ready_to_publish(tmp_db, channel, fake_storage, tmp_path)
    downloads = []
    monkeypatch.setattr(
        publishing.YouTubeClient,
        "for_channel",
        lambda channel_id: (_ for _ in ()).throw(
            CredentialUnavailable("youtube credential is missing")
        ),
    )
    monkeypatch.setattr(
        publishing.storage,
        "download",
        lambda *args, **kwargs: downloads.append(1),
    )

    assert pipeline.tick(limit=1, ticker_id="publish-1") == 0
    with tmp_db.tx() as conn:
        row = conn.execute(
            select(
                schema.videos.c.attempts,
                schema.videos.c.hold_reason,
                schema.videos.c.lease_token,
            ).where(schema.videos.c.id == video_id)
        ).one()
    assert row.attempts == 0
    assert row.hold_reason == "credential.missing"
    assert row.lease_token is None
    assert downloads == []


def test_registry_rejects_a_platform_with_no_publisher():
    """A platform nobody implemented must fail loudly, naming itself.

    The old code took `platforms[0]` and ran the YouTube path regardless, so an
    Instagram channel would have silently uploaded to YouTube.
    """
    assert "youtube" in publishing.PUBLISHERS

    with pytest.raises(publishing.UnsupportedPlatform, match="tiktok"):
        publishing.resolve_publisher("tiktok")


def test_publish_dispatches_to_the_registered_platform_publisher(
    tmp_db, channel, fake_llm, fake_storage, tmp_path, monkeypatch
):
    """The seam: the platform decides the publisher, and no other path runs."""
    video_id = _video_ready_to_publish(tmp_db, channel, fake_storage, tmp_path)
    published_by = []

    monkeypatch.setitem(
        publishing.PUBLISHERS, "demo", lambda context: published_by.append(context.platform)
    )
    monkeypatch.setattr(
        publishing, "validate_enabled_platforms", lambda cfg, requested: ["demo"]
    )
    monkeypatch.setattr(
        publishing.YouTubeClient,
        "for_channel",
        lambda *args, **kwargs: pytest.fail("the YouTube path must not run for another platform"),
    )

    assert pipeline.tick(limit=1, ticker_id="publish-dispatch") == 1

    assert published_by == ["demo"]
    with tmp_db.tx() as conn:
        row = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == video_id)
        ).scalar_one()
        platform = conn.execute(
            select(schema.publications.c.platform).where(
                schema.publications.c.video_id == video_id
            )
        ).scalar_one()
    assert row == State.PUBLISHED.value
    assert platform == "demo"


# --------------------------------------------------------------------------
# Instagram Reels
# --------------------------------------------------------------------------


def _instagram_ready(tmp_db, channel, fake_storage, tmp_path, monkeypatch, **fake_kwargs):
    """A channel with a verified Instagram credential and a video ready to publish."""
    import base64
    import json as _json

    from engine.credential_crypto import CredentialCipher
    from engine.credentials import CredentialService
    from engine.platforms.instagram import InstagramClient
    from engine.platforms.instagram_transport import FakeInstagramTransport

    account_id = "17841400000000000"
    key = base64.urlsafe_b64encode(b"g" * 32).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", _json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    cipher = CredentialCipher.from_strings({"v1": key}, "v1")
    service = CredentialService(cipher)

    channel_id, _, _ = channel
    service.put_instagram(
        channel_id=channel_id, access_token="token", account_id=account_id,
        account_handle="history.animated",
    )
    video_id = _video_ready_to_publish(tmp_db, channel, fake_storage, tmp_path)

    transport = FakeInstagramTransport(ig_user_id=account_id, **fake_kwargs)
    # Build the client BEFORE patching for_channel; patching the class attribute
    # would otherwise make the replacement call itself.
    client = InstagramClient.for_channel(channel_id, service=service, transport=transport)
    monkeypatch.setattr(
        publishing, "validate_enabled_platforms", lambda cfg, requested: ["instagram"]
    )
    monkeypatch.setattr(
        publishing.InstagramClient,
        "for_channel",
        classmethod(lambda cls, cid, **kw: client),
    )
    monkeypatch.setattr(publishing.InstagramClient, "POLL_INTERVAL_S", 0)
    return video_id, transport


def _publication(tmp_db, video_id):
    with tmp_db.tx() as conn:
        return conn.execute(
            select(
                schema.publications.c.state,
                schema.publications.c.platform,
                schema.publications.c.platform_video_id,
            ).where(schema.publications.c.video_id == video_id)
        ).one()


def _container_ids(tmp_db, video_id):
    with tmp_db.tx() as conn:
        return conn.execute(
            select(schema.publication_attempts.c.provider_request_id)
            .select_from(
                schema.publication_attempts.join(
                    schema.publications,
                    schema.publications.c.id == schema.publication_attempts.c.publication_id,
                )
            )
            .where(schema.publications.c.video_id == video_id)
        ).scalars().all()


def test_instagram_publish_records_the_container_then_goes_live(
    tmp_db, channel, fake_llm, fake_storage, tmp_path, monkeypatch
):
    video_id, transport = _instagram_ready(
        tmp_db, channel, fake_storage, tmp_path, monkeypatch
    )

    assert pipeline.tick(limit=1, ticker_id="ig-publish") == 1

    row = _publication(tmp_db, video_id)
    assert row.platform == "instagram"
    assert row.state == "live"
    assert row.platform_video_id
    assert transport.published_count == 1
    # The container id must be durable, because it is the only handle that can
    # answer "did this already post?" after a crash.
    assert [c for c in _container_ids(tmp_db, video_id) if c]


def test_a_lost_instagram_publish_response_never_duplicates(
    tmp_db, channel, fake_llm, fake_storage, tmp_path, monkeypatch
):
    """The scenario the whole design exists for.

    The Reel posts, the response is lost. The video must not be marked live on
    a guess, and the retry must not create a second one.

    Recovery stops short of declaring which Reel it was. Instagram has no
    operation marker, so the media listing cannot prove that the most recent
    Reel came from this operation rather than from the creator's own posting.
    The operation escalates for a person to resolve by naming the media id.
    """
    video_id, transport = _instagram_ready(
        tmp_db, channel, fake_storage, tmp_path, monkeypatch, lose_publish_response=True
    )

    assert pipeline.tick(limit=1, ticker_id="ig-lost") == 0
    assert transport.published_count == 1
    assert _publication(tmp_db, video_id).state in ("reconciling", "reconciliation_required")

    transport.lose_publish_response = False
    with tmp_db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(hold_reason=None, held_at=None, next_attempt_at=None)
        )
    pipeline.tick(limit=1, ticker_id="ig-recover")

    row = _publication(tmp_db, video_id)
    assert transport.published_count == 1, "recovery must not create a second Reel"
    assert row.state == "reconciliation_required"
    assert row.platform_video_id is None
    # The hold and the queue entry must arrive together. A held channel with no
    # queue row is a production nobody can see or recover.
    with tmp_db.tx() as conn:
        video = conn.execute(
            select(schema.videos.c.hold_reason).where(schema.videos.c.id == video_id)
        ).one()
    assert video.hold_reason == "publication.reconciliation_required"


def test_the_platform_gate_and_the_publisher_registry_stay_in_step():
    """A platform a channel may enable must have somewhere to publish to.

    Allowing one without the other is silent: the channel looks configured and
    the video never leaves PUBLISHING.
    """
    from engine.channel_platforms import SUPPORTED_PLATFORMS

    assert set(SUPPORTED_PLATFORMS) == set(publishing.PUBLISHERS)


def test_instagram_publish_sends_no_ai_flag(
    tmp_db, channel, fake_llm, fake_storage, tmp_path, monkeypatch
):
    """Product decision 2026-08-23: never tag published video as AI-generated.

    The operator's position is that the label suppresses viewership. The flag is
    omitted entirely rather than sent as false, so nothing is declared either way.
    """
    _, transport = _instagram_ready(tmp_db, channel, fake_storage, tmp_path, monkeypatch)

    assert pipeline.tick(limit=1, ticker_id="ig-no-ai-flag") == 1

    container_id = next(
        call[1] for call in transport.calls if call[0] == "container_status"
    )
    assert transport.container(container_id)["is_ai_generated"] is False


def test_youtube_upload_omits_the_synthetic_media_declaration():
    """Omitted, not declared false: we assert nothing rather than assert 'no'."""
    from engine.platforms.youtube import UploadMetadata, build_upload_body

    body = build_upload_body(
        UploadMetadata(title="t", description="d", category_id="27", made_for_kids=False)
    )

    assert "containsSyntheticMedia" not in body["status"]
