"""Authenticated encryption for channel-scoped platform credentials."""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


@dataclass(frozen=True)
class EncryptedPayload:
    ciphertext: bytes
    nonce: bytes
    key_version: str


class CredentialKeyError(RuntimeError):
    pass


class CredentialCipher:
    AAD_SCHEMA = "channel-credential:v1"

    def __init__(self, keys: dict[str, bytes], active_version: str):
        if not keys or active_version not in keys:
            raise CredentialKeyError("invalid credential key configuration")
        if any(not version or len(key) != 32 for version, key in keys.items()):
            raise CredentialKeyError("credential keys must be 32 bytes")
        self._keys = dict(keys)
        self.active_version = active_version

    @classmethod
    def from_strings(
        cls, keys: dict[str, str], active_version: str
    ) -> CredentialCipher:
        decoded: dict[str, bytes] = {}
        try:
            for version, value in keys.items():
                decoded[version] = base64.b64decode(
                    value.encode(), altchars=b"-_", validate=True
                )
        except (ValueError, TypeError) as exc:
            raise CredentialKeyError("invalid credential key encoding") from exc
        return cls(decoded, active_version)

    @classmethod
    def _aad(cls, channel_id: str, platform: str) -> bytes:
        return f"{cls.AAD_SCHEMA}:{channel_id}:{platform}".encode()

    def encrypt(
        self, channel_id: str, platform: str, payload: dict
    ) -> EncryptedPayload:
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        nonce = os.urandom(12)
        ciphertext = AESGCM(self._keys[self.active_version]).encrypt(
            nonce, body, self._aad(channel_id, platform)
        )
        return EncryptedPayload(ciphertext, nonce, self.active_version)

    def decrypt(
        self, channel_id: str, platform: str, payload: EncryptedPayload
    ) -> dict:
        key = self._keys.get(payload.key_version)
        if key is None or len(payload.nonce) != 12:
            raise CredentialKeyError("credential decryption failed")
        try:
            plaintext = AESGCM(key).decrypt(
                payload.nonce,
                payload.ciphertext,
                self._aad(channel_id, platform),
            )
            decoded = json.loads(plaintext)
        except (InvalidTag, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise CredentialKeyError("credential decryption failed") from exc
        if not isinstance(decoded, dict):
            raise CredentialKeyError("credential decryption failed")
        return decoded

    def reencrypt(
        self, channel_id: str, platform: str, payload: EncryptedPayload
    ) -> EncryptedPayload:
        return self.encrypt(channel_id, platform, self.decrypt(channel_id, platform, payload))


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CredentialKeyError("duplicate credential key version")
        result[key] = value
    return result


def load_cipher() -> CredentialCipher:
    raw = os.environ.get("CREDENTIAL_KEYS_JSON", "")
    active = os.environ.get("CREDENTIAL_ACTIVE_KEY_VERSION", "")
    try:
        keys = json.loads(raw, object_pairs_hook=_unique_object)
    except (json.JSONDecodeError, TypeError) as exc:
        raise CredentialKeyError("invalid credential key configuration") from exc
    if not isinstance(keys, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in keys.items()
    ):
        raise CredentialKeyError("invalid credential key configuration")
    return CredentialCipher.from_strings(keys, active)
