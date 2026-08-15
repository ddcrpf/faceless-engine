import base64
import json

import pytest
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
)


def _key(byte: int) -> str:
    return base64.urlsafe_b64encode(bytes([byte]) * 32).decode()


@pytest.fixture()
def cipher():
    return CredentialCipher.from_strings({"v1": _key(1)}, "v1")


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
