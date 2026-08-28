from __future__ import annotations

import base64
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from engine import schema
from engine.credential_crypto import CredentialCipher
from engine.platforms.youtube import UploadResult, VerifiedYouTubeIdentity
from tests.conftest import own_channel


@pytest.fixture()
def ops_client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'ops.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")
    raw_key = b"o" * 32
    key = base64.urlsafe_b64encode(raw_key).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    from engine import db

    db.reset_engine()
    db.create_all()
    with db.tx() as conn:
        conn.execute(
            schema.channels.insert().values(
                id="ch1",
                display_name="Channel One",
                niche_key="history-animation",
                platform_accounts={},
            )
        )
        own_channel(conn, "ch1")
        conn.execute(
            schema.topics.insert().values(
                id="topic-1",
                channel_id="ch1",
                batch_id="batch-1",
                title="A test publication",
                angle="Test angle",
                form_key="object_as_lens",
            )
        )
        conn.execute(
            schema.videos.insert().values(
                id="video-1",
                channel_id="ch1",
                topic_id="topic-1",
                state="publishing",
                form_key="object_as_lens",
                hold_reason="publication.reconciliation_required",
            )
        )
        operation_id = str(uuid.uuid4())
        publication_id = conn.execute(
            schema.publications.insert().values(
                channel_id="ch1",
                video_id="video-1",
                platform="youtube",
                operation_id=operation_id,
                operation_marker=f"faceless-engine-op:{operation_id}",
                state="reconciliation_required",
                ambiguity_code="youtube.marker_not_found",
                attempt_count=2,
            )
        ).inserted_primary_key[0]
        conn.execute(
            schema.channel_credentials.insert().values(
                channel_id="ch1",
                platform="youtube",
                ciphertext=b"credential-secret",
                nonce=b"nonce-secret",
                key_version="v1",
                metadata={"account_id": "account-1", "account_handle": "@one"},
                status="connected",
                scopes=[],
            )
        )
        session = CredentialCipher({"v1": raw_key}, "v1").encrypt(
            "ch1",
            f"youtube-upload-session:{operation_id}",
            {"session_uri": "https://upload.youtube.test/session/secret"},
        )
        conn.execute(
            schema.publication_attempts.insert().values(
                publication_id=publication_id,
                operation_id=operation_id,
                attempt_number=1,
                lease_token="lease-secret",
                kind="new_upload",
                state="ambiguous",
                session_ciphertext=session.ciphertext,
                session_nonce=session.nonce,
                session_key_version=session.key_version,
                safe_error_code="youtube.response_lost",
            )
        )
        conn.execute(
            schema.assets.insert().values(
                video_id="video-1",
                kind="render",
                uri="memory://video-1/render.mp4",
                provider="ffmpeg",
                bytes=12,
            )
        )

    from api.app import app

    with TestClient(app, raise_server_exceptions=True) as client:
        yield client, int(publication_id), db
    db.reset_engine()


def test_reconciliation_queue_is_allowlisted_and_secret_safe(ops_client):
    client, publication_id, _ = ops_client

    response = client.get("/api/ops/publications/reconciliation")

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": publication_id,
            "channel_id": "ch1",
            "channel_name": "Channel One",
            "platform": "youtube",
            "title": "A test publication",
            "marker_suffix": response.json()[0]["marker_suffix"],
            "safe_reason": "youtube.marker_not_found",
            "upload_started_at": None,
            "attempt_count": 2,
            "account_id": "account-1",
            "account_handle": "@one",
        }
    ]
    serialized = response.text
    for secret in (
        "credential-secret",
        "nonce-secret",
        "lease-secret",
        "https://upload.youtube.test/session/secret",
    ):
        assert secret not in serialized


def test_risk_retry_requires_exact_confirmation_and_account(ops_client):
    client, publication_id, _ = ops_client
    payload = {
        "confirmed_account_id": "account-1",
        "confirmation": "wrong",
        "note": "Operator accepts duplicate risk.",
    }

    response = client.post(
        f"/api/ops/publications/{publication_id}/retry-with-risk", json=payload
    )

    assert response.status_code == 422


def test_risk_retry_replaces_operation_and_records_event(ops_client, monkeypatch):
    client, publication_id, db = ops_client
    from api.routes import publication_ops

    provider = ProviderClient()
    monkeypatch.setattr(
        publication_ops.YouTubeClient,
        "for_channel",
        lambda channel_id: provider,
    )
    payload = {
        "confirmed_account_id": "account-1",
        "confirmation": "AUTHORIZE POSSIBLE DUPLICATE",
        "note": "Operator accepts duplicate risk.",
    }

    response = client.post(
        f"/api/ops/publications/{publication_id}/retry-with-risk", json=payload
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True, "state": "pending"}
    with db.tx() as conn:
        publication = conn.execute(
            select(schema.publications).where(schema.publications.c.id == publication_id)
        ).one()
        event = conn.execute(select(schema.publication_resolution_events)).one()
        video = conn.execute(select(schema.videos)).one()
    assert publication.state == "pending"
    assert publication.operation_id != event.prior_operation_id
    assert event.replacement_operation_id == publication.operation_id
    assert event.action == "retry_with_risk"
    assert video.hold_reason is None

    duplicate = client.post(
        f"/api/ops/publications/{publication_id}/retry-with-risk", json=payload
    )
    assert duplicate.status_code == 409
    with db.tx() as conn:
        assert len(conn.execute(select(schema.publication_resolution_events)).all()) == 1


def test_resolution_notes_must_not_be_whitespace(ops_client):
    client, publication_id, _ = ops_client

    response = client.post(
        f"/api/ops/publications/{publication_id}/abandon",
        json={"note": "   "},
    )

    assert response.status_code == 422


def test_reconciliation_routes_require_auth(ops_client, monkeypatch):
    client, _, _ = ops_client
    monkeypatch.setenv("AUTH_MODE", "private_beta")

    response = client.get("/api/ops/publications/reconciliation")

    assert response.status_code == 401


def test_abandon_preserves_operation_and_records_event(ops_client):
    client, publication_id, db = ops_client

    response = client.post(
        f"/api/ops/publications/{publication_id}/abandon",
        json={"note": "This publication is no longer wanted."},
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True, "state": "removed"}
    with db.tx() as conn:
        publication = conn.execute(select(schema.publications)).one()
        event = conn.execute(select(schema.publication_resolution_events)).one()
    assert publication.state == "removed"
    assert event.action == "abandon"
    assert event.prior_operation_id == publication.operation_id


class ProviderClient:
    def __init__(self, *, marker_result=None, video_result=None):
        self.marker_result = marker_result
        self.video_result = video_result
        self.checked_video_id = None

    def verify_identity(self):
        return VerifiedYouTubeIdentity("account-1", "@one")

    def find_upload_by_marker(self, marker):
        return self.marker_result

    def probe_upload(self, session_uri, content_length):
        return self.marker_result

    def find_upload_by_id(self, video_id, marker):
        self.checked_video_id = video_id
        return self.video_result


def test_recheck_marks_marker_match_live(ops_client, monkeypatch):
    client, publication_id, db = ops_client
    provider = ProviderClient(
        marker_result=UploadResult("yt-found", "https://youtube.test/yt-found")
    )
    from api.routes import publication_ops
    from engine import operator_reconciliation

    monkeypatch.setattr(
        publication_ops.YouTubeClient,
        "for_channel",
        lambda channel_id: provider,
    )
    monkeypatch.setattr(
        operator_reconciliation.storage,
        "download",
        lambda uri, path: path.write_bytes(b"render-bytes"),
    )

    response = client.post(f"/api/ops/publications/{publication_id}/reconcile")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "state": "live"}
    with db.tx() as conn:
        publication = conn.execute(select(schema.publications)).one()
        event = conn.execute(select(schema.publication_resolution_events)).one()
    assert publication.platform_video_id == "yt-found"
    assert event.action == "reconcile_found"


def test_resolve_found_verifies_supplied_video_and_marker(ops_client, monkeypatch):
    client, publication_id, db = ops_client
    provider = ProviderClient(
        video_result=UploadResult("yt-supplied", "https://youtube.test/yt-supplied")
    )
    from api.routes import publication_ops

    monkeypatch.setattr(
        publication_ops.YouTubeClient,
        "for_channel",
        lambda channel_id: provider,
    )

    response = client.post(
        f"/api/ops/publications/{publication_id}/resolve-found",
        json={"platform_video_id": "yt-supplied"},
    )

    assert response.status_code == 200
    assert provider.checked_video_id == "yt-supplied"
    with db.tx() as conn:
        publication = conn.execute(select(schema.publications)).one()
        event = conn.execute(select(schema.publication_resolution_events)).one()
    assert publication.state == "live"
    assert event.action == "resolve_found"


def test_resolve_found_rejects_video_without_exact_marker(ops_client, monkeypatch):
    client, publication_id, _ = ops_client
    provider = ProviderClient(video_result=None)
    from api.routes import publication_ops

    monkeypatch.setattr(
        publication_ops.YouTubeClient,
        "for_channel",
        lambda channel_id: provider,
    )

    response = client.post(
        f"/api/ops/publications/{publication_id}/resolve-found",
        json={"platform_video_id": "wrong-video"},
    )

    assert response.status_code == 409


# --------------------------------------------------------------------------
# Instagram
# --------------------------------------------------------------------------
#
# Every resolution used to construct a YouTubeClient and look up account
# identity with a `platform == "youtube"` filter, so an Instagram publication
# could reach the queue and then fail every action, or be abandoned against an
# account id of "unavailable".


@pytest.fixture()
def instagram_ops_client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'ig-ops.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")
    key = base64.urlsafe_b64encode(b"i" * 32).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    from engine import db

    db.reset_engine()
    db.create_all()
    with db.tx() as conn:
        conn.execute(
            schema.channels.insert().values(
                id="ch1", display_name="Channel One",
                niche_key="history-animation", platform_accounts={},
                enabled_platforms=["instagram"],
            )
        )
        own_channel(conn, "ch1")
        conn.execute(
            schema.topics.insert().values(
                id="topic-1", channel_id="ch1", batch_id="batch-1",
                title="A stuck Reel", angle="Test angle", form_key="object_as_lens",
            )
        )
        conn.execute(
            schema.videos.insert().values(
                id="video-1", channel_id="ch1", topic_id="topic-1",
                state="publishing", form_key="object_as_lens",
                hold_reason="publication.reconciliation_required",
            )
        )
        operation_id = str(uuid.uuid4())
        publication_id = conn.execute(
            schema.publications.insert().values(
                channel_id="ch1", video_id="video-1", platform="instagram",
                operation_id=operation_id,
                operation_marker=f"faceless-engine-op:{operation_id}",
                state="reconciliation_required",
                ambiguity_code="instagram.published_media_ambiguous",
                attempt_count=2,
            )
        ).inserted_primary_key[0]
        conn.execute(
            schema.channel_credentials.insert().values(
                channel_id="ch1", platform="instagram",
                ciphertext=b"credential-secret", nonce=b"nonce-secret",
                key_version="v1",
                metadata={"account_id": "17841400000000000", "account_handle": "@one"},
                status="connected", scopes=[],
            )
        )
        conn.execute(
            schema.publication_attempts.insert().values(
                publication_id=publication_id, operation_id=operation_id,
                attempt_number=1, lease_token="lease-secret", kind="new_upload",
                state="ambiguous", provider_request_id="container-1",
                safe_error_code="instagram.published_media_ambiguous",
            )
        )

    from api.app import app

    with TestClient(app, raise_server_exceptions=True) as client:
        yield client, int(publication_id), db
    db.reset_engine()


class FakeInstagramProvider:
    def __init__(self, *, status="IN_PROGRESS", media=None):
        self.status = status
        self.media = media if media is not None else []

    def verify_identity(self):
        from engine.platforms.instagram import VerifiedInstagramIdentity

        return VerifiedInstagramIdentity(
            account_id="17841400000000000", username="one"
        )

    def container_status(self, container_id):
        return self.status

    def find_recent_media(self, limit=25):
        return self.media


def _use_instagram(monkeypatch, provider):
    from api.routes import publication_ops

    monkeypatch.setattr(
        publication_ops.InstagramClient, "for_channel",
        classmethod(lambda cls, channel_id, **kw: provider),
    )


def test_instagram_publication_appears_in_the_reconciliation_queue(
    instagram_ops_client,
):
    client, publication_id, _ = instagram_ops_client

    body = client.get("/api/ops/publications/reconciliation").json()

    assert [row["id"] for row in body] == [publication_id]
    assert body[0]["platform"] == "instagram"
    assert body[0]["safe_reason"] == "instagram.published_media_ambiguous"
    assert body[0]["account_handle"] == "@one"


def test_instagram_reconcile_uses_an_instagram_client(
    instagram_ops_client, monkeypatch
):
    client, publication_id, db = instagram_ops_client
    _use_instagram(monkeypatch, FakeInstagramProvider(status="ERROR"))

    response = client.post(f"/api/ops/publications/{publication_id}/reconcile")

    assert response.status_code == 200
    # The container is dead, so no Reel exists. That releases the hold and lets
    # the ordinary retry path open a fresh container.
    assert response.json() == {"ok": True, "state": "failed"}
    with db.tx() as conn:
        publication = conn.execute(select(schema.publications)).one()
        video = conn.execute(select(schema.videos)).one()
    assert publication.state == "failed"
    assert video.hold_reason is None


def test_instagram_resolve_found_requires_a_note(instagram_ops_client, monkeypatch):
    client, publication_id, _ = instagram_ops_client
    _use_instagram(
        monkeypatch,
        FakeInstagramProvider(status="PUBLISHED", media=[{"id": "reel-1"}]),
    )

    response = client.post(
        f"/api/ops/publications/{publication_id}/resolve-found",
        json={"platform_video_id": "reel-1", "note": "   "},
    )

    assert response.status_code == 422


def test_instagram_resolve_found_rejects_media_the_account_does_not_own(
    instagram_ops_client, monkeypatch
):
    client, publication_id, _ = instagram_ops_client
    _use_instagram(
        monkeypatch,
        FakeInstagramProvider(status="PUBLISHED", media=[{"id": "someone-elses"}]),
    )

    response = client.post(
        f"/api/ops/publications/{publication_id}/resolve-found",
        json={"platform_video_id": "reel-1", "note": "I checked the account."},
    )

    assert response.status_code == 409


def test_instagram_resolve_found_records_the_operator_note(
    instagram_ops_client, monkeypatch
):
    client, publication_id, db = instagram_ops_client
    _use_instagram(
        monkeypatch,
        FakeInstagramProvider(
            status="PUBLISHED",
            media=[{"id": "reel-1", "permalink": "https://instagram.test/reel-1"}],
        ),
    )

    response = client.post(
        f"/api/ops/publications/{publication_id}/resolve-found",
        json={
            "platform_video_id": "reel-1",
            "note": "Matched the caption and posting time in the app.",
        },
    )

    assert response.status_code == 200
    with db.tx() as conn:
        publication = conn.execute(select(schema.publications)).one()
        event = conn.execute(select(schema.publication_resolution_events)).one()
    assert publication.state == "live"
    assert publication.platform_video_id == "reel-1"
    # The operator's reasoning is the only link between this operation and that
    # Reel, so it has to be what the audit record stores.
    assert event.note == "Matched the caption and posting time in the app."
    assert event.confirmed_account_id == "17841400000000000"


def test_instagram_abandon_attributes_the_instagram_account(instagram_ops_client):
    client, publication_id, db = instagram_ops_client

    response = client.post(
        f"/api/ops/publications/{publication_id}/abandon",
        json={"note": "Confirmed nothing posted."},
    )

    assert response.status_code == 200
    with db.tx() as conn:
        event = conn.execute(select(schema.publication_resolution_events)).one()
    assert event.confirmed_account_id == "17841400000000000"
