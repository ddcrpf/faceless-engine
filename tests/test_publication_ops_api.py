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
