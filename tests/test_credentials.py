import base64

import pytest

from engine import schema
from engine.credential_crypto import (
    CredentialCipher,
    CredentialKeyError,
    load_cipher,
)


def _key(byte: int) -> str:
    return base64.urlsafe_b64encode(bytes([byte]) * 32).decode()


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
