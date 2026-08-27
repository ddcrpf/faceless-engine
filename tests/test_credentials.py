import base64
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from engine import cli, schema
from engine.credential_crypto import (
    CredentialCipher,
    CredentialKeyError,
    load_cipher,
)
from engine.credentials import (
    CredentialService,
    CredentialUnavailable,
    OAuthAttemptUnavailable,
)
from engine.platforms.youtube import (
    UploadMetadata,
    YouTubeClient,
    YouTubeIdentityMismatch,
)
from tests.conftest import own_channel


def _key(byte: int) -> str:
    return base64.urlsafe_b64encode(bytes([byte]) * 32).decode()


@pytest.fixture()
def cipher():
    return CredentialCipher.from_strings({"v1": _key(1)}, "v1")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """TestClient with a channel and credential keys set, for route-level tests.

    Keyed to match the `cipher` fixture (version "v1", byte 1) so credentials
    seeded directly via CredentialService(cipher) are readable by the route's
    own CredentialService().
    """
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'creds_api.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": _key(1)}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")

    from engine import db
    from engine.profiles.importer import import_yaml_as_workspace
    db.reset_engine()
    db.create_all()

    with db.tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="ch1", display_name="Test Channel", niche_key="history-animation",
            platform_accounts={},
        ))
        own_channel(conn, "ch1")
        import_yaml_as_workspace(conn, "history-animation")

    from api.app import app
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c
    db.reset_engine()


def _seed_youtube_credential(cipher):
    service = CredentialService(cipher)
    service.put_youtube(
        channel_id="ch1",
        client_id="client-id",
        client_secret="client-secret",
        refresh_token="refresh-token",
        project_id="project-1",
        account_id="UC123",
        account_handle="@history",
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    return service


def test_channel_schema_has_operational_lifecycle_fields():
    assert {
        "status",
        "timezone",
        "weekly_target",
        "cadence",
        "monthly_budget_cents",
        "storage_prefix",
    } <= set(schema.channels.c.keys())


def test_video_schema_can_hold_work_without_spending_retries():
    assert {"hold_reason", "held_at"} <= set(schema.videos.c.keys())


def test_credential_tables_never_define_plaintext_secret_columns():
    credential_names = set(schema.channel_credentials.c.keys())
    assert {
        "ciphertext",
        "nonce",
        "key_version",
        "metadata",
        "status",
    } <= credential_names
    forbidden = {
        "client_secret",
        "refresh_token",
        "access_token",
        "credentials",
        "secret",
    }
    assert not (credential_names & forbidden)


def test_oauth_attempts_store_only_encrypted_payload_and_hashed_state():
    names = set(schema.channel_connection_attempts.c.keys())
    assert {"state_hash", "ciphertext", "nonce", "key_version"} <= names
    assert "state" not in names


def test_credentials_round_trip_and_ciphertext_is_random():
    cipher = CredentialCipher.from_strings({"v1": _key(1)}, "v1")
    payload = {"client_id": "id", "client_secret": "secret", "refresh_token": "refresh"}
    first = cipher.encrypt("ch1", "youtube", payload)
    second = cipher.encrypt("ch1", "youtube", payload)
    assert first.ciphertext != second.ciphertext
    assert first.nonce != second.nonce
    assert cipher.decrypt("ch1", "youtube", first) == payload


def test_aad_prevents_cross_channel_or_platform_swaps():
    cipher = CredentialCipher.from_strings({"v1": _key(1)}, "v1")
    encrypted = cipher.encrypt("ch1", "youtube", {"refresh_token": "r"})
    with pytest.raises(CredentialKeyError, match="decryption failed"):
        cipher.decrypt("ch2", "youtube", encrypted)
    with pytest.raises(CredentialKeyError, match="decryption failed"):
        cipher.decrypt("ch1", "instagram", encrypted)


def test_old_key_decrypts_and_reencrypt_uses_active_key():
    old = CredentialCipher.from_strings({"v1": _key(1)}, "v1")
    encrypted = old.encrypt("ch1", "youtube", {"refresh_token": "r"})
    rotated = CredentialCipher.from_strings({"v1": _key(1), "v2": _key(2)}, "v2")
    replacement = rotated.reencrypt("ch1", "youtube", encrypted)
    assert replacement.key_version == "v2"
    assert rotated.decrypt("ch1", "youtube", replacement) == {"refresh_token": "r"}


def test_key_configuration_rejects_missing_or_non_32_byte_keys():
    with pytest.raises(CredentialKeyError):
        CredentialCipher.from_strings({}, "v1")
    with pytest.raises(CredentialKeyError):
        CredentialCipher.from_strings(
            {"v1": base64.urlsafe_b64encode(b"short").decode()}, "v1"
        )


def test_load_cipher_rejects_duplicate_or_unknown_versions(monkeypatch):
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v2")
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", '{"v1":"a","v1":"b"}')
    with pytest.raises(CredentialKeyError):
        load_cipher()

    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", f'{{"v1":"{_key(1)}"}}')
    with pytest.raises(CredentialKeyError):
        load_cipher()


def test_put_and_get_youtube_credentials_never_store_plaintext(tmp_db, channel, cipher):
    service = _seed_youtube_credential(cipher)
    loaded = service.get_youtube("ch1")
    assert loaded.client_secret == "client-secret"
    assert loaded.refresh_token == "refresh-token"
    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.channel_credentials)).one()
    assert b"client-secret" not in row.ciphertext
    assert b"refresh-token" not in row.ciphertext
    assert row._mapping["metadata"]["account_id"] == "UC123"


def test_credential_status_contains_metadata_but_no_secrets(tmp_db, channel, cipher):
    service = _seed_youtube_credential(cipher)
    status = service.credential_status("ch1", "youtube")
    serialized = json.dumps(status)
    assert status["account_id"] == "UC123"
    assert "client_secret" not in serialized
    assert "refresh_token" not in serialized
    assert "ciphertext" not in serialized


def test_revoke_blocks_reads_without_deleting_audit_row(tmp_db, channel, cipher):
    service = _seed_youtube_credential(cipher)
    service.revoke("ch1", "youtube")
    with pytest.raises(CredentialUnavailable, match="revoked"):
        service.get_youtube("ch1")
    assert service.credential_status("ch1", "youtube")["status"] == "revoked"
    with tmp_db.tx() as conn:
        assert conn.execute(select(schema.channel_credentials.c.id)).one()


def test_rotate_all_reencrypts_old_versions(tmp_db, channel):
    old_cipher = CredentialCipher.from_strings({"v1": _key(1)}, "v1")
    _seed_youtube_credential(old_cipher)
    new_cipher = CredentialCipher.from_strings({"v1": _key(1), "v2": _key(2)}, "v2")
    new_service = CredentialService(new_cipher)
    assert new_service.rotate_all() == 1
    assert new_service.get_youtube("ch1").refresh_token == "refresh-token"
    with tmp_db.tx() as conn:
        assert conn.execute(select(schema.channel_credentials.c.key_version)).scalar_one() == "v2"


def test_oauth_attempt_rejects_expired_unknown_and_consumed_state(tmp_db, channel, cipher):
    import datetime as dt

    service = CredentialService(cipher)
    _, state = service.create_youtube_attempt(
        "ch1", {"client_id": "id", "client_secret": "secret"}
    )
    assert service.consume_youtube_attempt("ch1", state)["client_id"] == "id"
    with pytest.raises(OAuthAttemptUnavailable):
        service.consume_youtube_attempt("ch1", state)
    with pytest.raises(OAuthAttemptUnavailable):
        service.consume_youtube_attempt("ch1", "unknown")

    _, expired = service.create_youtube_attempt("ch1", {"client_id": "id"})
    with tmp_db.tx() as conn:
        conn.execute(schema.channel_connection_attempts.update().where(
            schema.channel_connection_attempts.c.consumed_at.is_(None)
        ).values(expires_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)))
    with pytest.raises(OAuthAttemptUnavailable):
        service.consume_youtube_attempt("ch1", expired)


def test_import_cli_never_prints_youtube_secrets(
    tmp_db, channel, monkeypatch, capsys
):
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": _key(1)}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    monkeypatch.setenv("YT_CLIENT_ID", "cli-client-id")
    monkeypatch.setenv("YT_CLIENT_SECRET", "cli-client-secret")
    monkeypatch.setenv("YT_REFRESH_TOKEN", "cli-refresh-token")

    assert cli.main(
        [
            "credentials-import-youtube",
            "--channel",
            "ch1",
            "--project-id",
            "project-1",
            "--account-id",
            "UC123",
            "--account-handle",
            "@history",
        ]
    ) == 0
    output = capsys.readouterr().out
    assert "cli-client-secret" not in output
    assert "cli-refresh-token" not in output
    assert CredentialService().get_youtube("ch1").client_id == "cli-client-id"


def test_import_cli_missing_environment_is_nonzero_and_secret_safe(
    tmp_db, channel, monkeypatch, capsys
):
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": _key(1)}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    monkeypatch.setenv("YT_CLIENT_ID", "partial-client")
    monkeypatch.delenv("YT_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("YT_REFRESH_TOKEN", "partial-refresh")
    assert cli.main(
        [
            "credentials-import-youtube",
            "--channel",
            "ch1",
            "--project-id",
            "project-1",
            "--account-id",
            "UC123",
        ]
    ) == 1
    output = capsys.readouterr()
    combined = output.out + output.err
    assert "partial-client" not in combined
    assert "partial-refresh" not in combined


def test_rotate_cli_reports_count_not_plaintext(tmp_db, channel, monkeypatch, capsys):
    _seed_youtube_credential(CredentialCipher.from_strings({"v1": _key(1)}, "v1"))
    monkeypatch.setenv(
        "CREDENTIAL_KEYS_JSON", json.dumps({"v1": _key(1), "v2": _key(2)})
    )
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v2")
    assert cli.main(["credentials-rotate"]) == 0
    output = capsys.readouterr().out
    assert "1" in output
    assert "v2" in output
    assert "client-secret" not in output
    assert "refresh-token" not in output


class FakeYouTubeTransport:
    def __init__(self, identity):
        self.identity = identity
        self.upload_calls = []

    def mine_identity(self):
        return self.identity

    def upload(self, video_path, metadata, on_progress=None):
        self.upload_calls.append((video_path, metadata))
        return {"id": "video-1", "url": "https://youtube.test/video-1"}


def test_youtube_client_uses_requested_channel_credential(tmp_db, channel, cipher):
    with tmp_db.tx() as conn:
        conn.execute(
            schema.channels.insert().values(
                id="ch2",
                display_name="Second",
                niche_key="science-infographics",
                platform_accounts={},
                status="ready",
            )
        )
    service = CredentialService(cipher)
    for channel_id, account_id, token in (
        ("ch1", "UC111", "refresh-one"),
        ("ch2", "UC222", "refresh-two"),
    ):
        service.put_youtube(
            channel_id=channel_id,
            client_id=f"client-{channel_id}",
            client_secret=f"secret-{channel_id}",
            refresh_token=token,
            project_id=f"project-{channel_id}",
            account_id=account_id,
        )
    first = YouTubeClient.for_channel(
        "ch1", service=service, transport=FakeYouTubeTransport({"id": "UC111"})
    )
    second = YouTubeClient.for_channel(
        "ch2", service=service, transport=FakeYouTubeTransport({"id": "UC222"})
    )
    assert first.credential.account_id == "UC111"
    assert first.credential.refresh_token == "refresh-one"
    assert second.credential.account_id == "UC222"
    assert second.credential.refresh_token == "refresh-two"


def test_identity_mismatch_stops_before_upload(tmp_db, channel, cipher, tmp_path):
    service = _seed_youtube_credential(cipher)
    transport = FakeYouTubeTransport({"id": "UC-WRONG", "handle": "@wrong"})
    client = YouTubeClient.for_channel("ch1", service=service, transport=transport)
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")
    with pytest.raises(YouTubeIdentityMismatch, match="registered account"):
        client.upload(video, UploadMetadata(title="Title", description="Description"))
    assert transport.upload_calls == []


def test_verify_without_live_mode_returns_409(client, cipher, monkeypatch):
    monkeypatch.delenv("ENGINE_LIVE", raising=False)
    # A real (but unverified) credential must exist so the route reaches
    # GoogleYouTubeTransport's spend guard instead of failing earlier on a
    # missing credential -- that's what exercises the DryRunViolation path.
    _seed_youtube_credential(cipher)

    resp = client.post("/api/channels/ch1/credentials/youtube/verify")

    assert resp.status_code == 409
    assert "live" in resp.json()["detail"].lower()


def test_instagram_import_persists_a_credential_without_returning_the_token(client):
    payload = {
        "access_token": "${IG_LONG_LIVED_ACCESS_TOKEN}",
        "account_id": "17841400000000000",
        "account_handle": "@testaccount",
        "expires_at": "2026-10-21T00:00:00Z",
        "scopes": ["instagram_basic", "instagram_content_publish"],
    }

    resp = client.post("/api/channels/ch1/credentials/instagram/import", json=payload)

    assert resp.status_code == 200
    body = resp.json()
    assert body["platform"] == "instagram"
    assert body["status"] == "connected"
    assert body["account_id"] == "17841400000000000"
    assert body["account_handle"] == "@testaccount"
    assert body["scopes"] == ["instagram_basic", "instagram_content_publish"]
    assert body["verified_at"] is None
    assert body["expires_at"] == "2026-10-21T00:00:00"
    assert payload["access_token"] not in resp.text

    from engine import db

    with db.tx() as conn:
        encrypted = conn.execute(select(schema.channel_credentials.c.ciphertext)).scalar_one()
    assert payload["access_token"].encode() not in encrypted


def test_instagram_verify_without_live_mode_returns_409(client):
    client.post("/api/channels/ch1/credentials/instagram/import", json={
        "access_token": "${IG_LONG_LIVED_ACCESS_TOKEN}",
        "account_id": "17841400000000000",
        "expires_at": "2026-10-21T00:00:00Z",
    })

    resp = client.post("/api/channels/ch1/credentials/instagram/verify")

    assert resp.status_code == 409
    assert "live" in resp.json()["detail"].lower()


def test_instagram_import_cli_stores_the_credential_without_printing_it(
    tmp_db, channel, monkeypatch, capsys
):
    """The token is a secret and comes from the environment; the account id is
    a public identifier and comes from the command line, as YouTube does."""
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": _key(1)}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    monkeypatch.setenv("IG_TOKEN", "cli-long-lived-token")

    assert cli.main(
        [
            "credentials-import-instagram",
            "--channel", "ch1",
            "--account-id", "17841430702482172",
            "--account-handle", "ma.ple9884",
            "--expires-at", "2026-10-22T00:00:00+00:00",
        ]
    ) == 0

    output = capsys.readouterr().out
    assert "cli-long-lived-token" not in output
    credential = CredentialService().get_instagram("ch1")
    assert credential.access_token == "cli-long-lived-token"
    assert credential.account_id == "17841430702482172"
    assert credential.account_handle == "ma.ple9884"


def test_instagram_import_cli_without_a_token_is_nonzero_and_secret_safe(
    tmp_db, channel, monkeypatch, capsys
):
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": _key(1)}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    monkeypatch.delenv("IG_TOKEN", raising=False)

    assert cli.main(
        ["credentials-import-instagram", "--channel", "ch1",
         "--account-id", "17841430702482172"]
    ) == 1

    assert "IG_TOKEN" in capsys.readouterr().err


def test_instagram_import_cli_allows_an_unknown_expiry_but_warns(
    tmp_db, channel, monkeypatch, capsys
):
    """expires_at is nullable. Absent means no expiry monitoring, which must be
    said out loud rather than silently accepted -- a 60-day token that dies
    unnoticed is the documented failure mode."""
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": _key(1)}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    monkeypatch.setenv("IG_TOKEN", "cli-long-lived-token")

    assert cli.main(
        ["credentials-import-instagram", "--channel", "ch1",
         "--account-id", "17841430702482172"]
    ) == 0

    assert "expiry" in capsys.readouterr().out.lower()
