from engine import schema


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
