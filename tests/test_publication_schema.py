from sqlalchemy import CheckConstraint

from engine import schema


def test_channels_default_to_youtube_only():
    default = schema.channels.c.enabled_platforms.default.arg

    assert default(None) == ["youtube"]


def test_publications_store_durable_operation_and_fencing_fields():
    assert {
        "channel_id",
        "operation_id",
        "operation_marker",
        "attempt_count",
        "quota_units_estimated",
        "upload_started_at",
        "last_attempt_at",
        "reconciled_at",
        "updated_at",
        "ambiguity_code",
        "upload_lease_token",
    } <= set(schema.publications.c.keys())


def test_publication_operation_id_is_unique():
    unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in schema.publications.constraints
        if getattr(constraint, "unique", False)
        or constraint.__class__.__name__ == "UniqueConstraint"
    }

    assert ("operation_id",) in unique_columns


def test_publication_state_is_database_constrained():
    checks = [
        constraint.sqltext.text
        for constraint in schema.publications.constraints
        if isinstance(constraint, CheckConstraint)
    ]

    assert any("reconciliation_required" in check for check in checks)


def test_attempts_and_operator_resolutions_have_required_audit_fields():
    assert {
        "publication_id",
        "operation_id",
        "attempt_number",
        "lease_token",
        "kind",
        "state",
        "bytes_confirmed",
        "session_ciphertext",
        "session_nonce",
        "session_key_version",
        "provider_request_id",
        "platform_video_id",
        "quota_units_estimated",
        "safe_error_code",
        "started_at",
        "updated_at",
        "completed_at",
    } <= set(schema.publication_attempts.c.keys())
    assert {
        "publication_id",
        "prior_operation_id",
        "replacement_operation_id",
        "action",
        "note",
        "confirmed_account_id",
        "created_at",
    } <= set(schema.publication_resolution_events.c.keys())


def test_session_storage_has_no_plaintext_uri_column():
    names = set(schema.publication_attempts.c.keys())

    assert "session_uri" not in names
    assert {"session_ciphertext", "session_nonce", "session_key_version"} <= names
