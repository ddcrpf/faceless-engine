"""add durable publication operations

Revision ID: f7d3a8c91b42
Revises: c4a92e7f63b0
Create Date: 2026-08-16
"""

import datetime as dt
import uuid
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f7d3a8c91b42"
down_revision: str | Sequence[str] | None = "c4a92e7f63b0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UNRESOLVED_STATES = ("uploading", "reconciling", "reconciliation_required")


def _add_columns() -> None:
    op.add_column("channels", sa.Column("enabled_platforms", sa.JSON(), nullable=True))
    op.add_column("publications", sa.Column("channel_id", sa.String(), nullable=True))
    op.add_column("publications", sa.Column("operation_id", sa.String(), nullable=True))
    op.add_column("publications", sa.Column("operation_marker", sa.String(), nullable=True))
    op.add_column("publications", sa.Column("attempt_count", sa.Integer(), nullable=True))
    op.add_column(
        "publications", sa.Column("quota_units_estimated", sa.Integer(), nullable=True)
    )
    op.add_column(
        "publications",
        sa.Column("upload_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "publications",
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "publications",
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "publications",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("publications", sa.Column("ambiguity_code", sa.String(), nullable=True))
    op.add_column(
        "publications", sa.Column("upload_lease_token", sa.String(), nullable=True)
    )


def _backfill() -> None:
    connection = op.get_bind()
    now = dt.datetime.now(dt.timezone.utc)
    channels = sa.table(
        "channels",
        sa.column("enabled_platforms", sa.JSON()),
    )
    connection.execute(channels.update().values(enabled_platforms=["youtube"]))
    publications = sa.table(
        "publications",
        sa.column("id", sa.Integer()),
        sa.column("video_id", sa.String()),
        sa.column("channel_id", sa.String()),
        sa.column("operation_id", sa.String()),
        sa.column("operation_marker", sa.String()),
        sa.column("state", sa.String()),
        sa.column("attempt_count", sa.Integer()),
        sa.column("quota_units_estimated", sa.Integer()),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    videos = sa.table(
        "videos",
        sa.column("id", sa.String()),
        sa.column("channel_id", sa.String()),
    )
    for row in connection.execute(
        sa.select(publications.c.id, publications.c.video_id, publications.c.state)
    ):
        channel_id = connection.execute(
            sa.select(videos.c.channel_id).where(videos.c.id == row.video_id)
        ).scalar_one()
        operation_id = str(uuid.uuid4())
        state = row.state if row.state in {"live", "failed", "removed"} else "pending"
        connection.execute(
            publications.update()
            .where(publications.c.id == row.id)
            .values(
                channel_id=channel_id,
                operation_id=operation_id,
                operation_marker=f"faceless-engine-op:{operation_id}",
                state=state,
                attempt_count=0,
                quota_units_estimated=0,
                updated_at=now,
            )
        )


def _constrain_columns() -> None:
    with op.batch_alter_table("channels") as batch_op:
        batch_op.alter_column("enabled_platforms", nullable=False)
    with op.batch_alter_table("publications") as batch_op:
        batch_op.alter_column("channel_id", nullable=False)
        batch_op.alter_column("operation_id", nullable=False)
        batch_op.alter_column("operation_marker", nullable=False)
        batch_op.alter_column("attempt_count", nullable=False)
        batch_op.alter_column("quota_units_estimated", nullable=False)
        batch_op.alter_column("updated_at", nullable=False)
        batch_op.create_foreign_key(
            "fk_publications_channel_id_channels", "channels", ["channel_id"], ["id"]
        )
        batch_op.create_unique_constraint(
            "uq_publications_operation_id", ["operation_id"]
        )
        batch_op.create_unique_constraint(
            "uq_publications_operation_marker", ["operation_marker"]
        )
        batch_op.create_check_constraint(
            "ck_publication_state",
            "state IN ('pending', 'uploading', 'reconciling', 'live', 'failed', "
            "'reconciliation_required', 'removed')",
        )
        batch_op.create_check_constraint(
            "ck_publication_attempt_count", "attempt_count >= 0"
        )
        batch_op.create_check_constraint(
            "ck_publication_quota_units", "quota_units_estimated >= 0"
        )
    op.create_index(
        "ix_publications_channel_id", "publications", ["channel_id"], unique=False
    )


def _create_attempts() -> None:
    op.create_table(
        "publication_attempts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("publication_id", sa.Integer(), nullable=False),
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("bytes_confirmed", sa.Integer(), nullable=True),
        sa.Column("session_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("session_nonce", sa.LargeBinary(), nullable=True),
        sa.Column("session_key_version", sa.String(), nullable=True),
        sa.Column("provider_request_id", sa.String(), nullable=True),
        sa.Column("platform_video_id", sa.String(), nullable=True),
        sa.Column("quota_units_estimated", sa.Integer(), nullable=False),
        sa.Column("safe_error_code", sa.String(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("attempt_number > 0", name="ck_publication_attempt_number"),
        sa.CheckConstraint(
            "bytes_confirmed IS NULL OR bytes_confirmed >= 0",
            name="ck_publication_attempt_bytes",
        ),
        sa.CheckConstraint(
            "quota_units_estimated >= 0", name="ck_publication_attempt_quota_units"
        ),
        sa.CheckConstraint(
            "kind IN ('new_upload', 'resume', 'automatic_reconcile', "
            "'operator_reconcile')",
            name="ck_publication_attempt_kind",
        ),
        sa.CheckConstraint(
            "state IN ('started', 'progress', 'succeeded', 'definite_failure', "
            "'ambiguous', 'superseded')",
            name="ck_publication_attempt_state",
        ),
        sa.ForeignKeyConstraint(["publication_id"], ["publications.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "publication_id", "attempt_number", name="uq_publication_attempt_number"
        ),
    )
    op.create_index(
        "ix_publication_attempts_publication_id",
        "publication_attempts",
        ["publication_id"],
        unique=False,
    )


def _create_resolution_events() -> None:
    op.create_table(
        "publication_resolution_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("publication_id", sa.Integer(), nullable=False),
        sa.Column("prior_operation_id", sa.String(), nullable=False),
        sa.Column("replacement_operation_id", sa.String(), nullable=True),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("confirmed_account_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["publication_id"], ["publications.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_publication_resolution_events_publication_id",
        "publication_resolution_events",
        ["publication_id"],
        unique=False,
    )


def upgrade() -> None:
    _add_columns()
    _backfill()
    _constrain_columns()
    _create_attempts()
    _create_resolution_events()


def downgrade() -> None:
    connection = op.get_bind()
    unresolved = connection.execute(
        sa.text(
            "SELECT 1 FROM publications WHERE state IN "
            "('uploading', 'reconciling', 'reconciliation_required') LIMIT 1"
        )
    ).first()
    if unresolved:
        raise RuntimeError("cannot downgrade with unresolved publication operations")

    op.drop_index(
        "ix_publication_resolution_events_publication_id",
        table_name="publication_resolution_events",
    )
    op.drop_table("publication_resolution_events")
    op.drop_index(
        "ix_publication_attempts_publication_id", table_name="publication_attempts"
    )
    op.drop_table("publication_attempts")
    op.drop_index("ix_publications_channel_id", table_name="publications")
    with op.batch_alter_table("publications") as batch_op:
        batch_op.drop_constraint("ck_publication_quota_units", type_="check")
        batch_op.drop_constraint("ck_publication_attempt_count", type_="check")
        batch_op.drop_constraint("ck_publication_state", type_="check")
        batch_op.drop_constraint("uq_publications_operation_marker", type_="unique")
        batch_op.drop_constraint("uq_publications_operation_id", type_="unique")
        batch_op.drop_constraint(
            "fk_publications_channel_id_channels", type_="foreignkey"
        )
        batch_op.drop_column("upload_lease_token")
        batch_op.drop_column("ambiguity_code")
        batch_op.drop_column("updated_at")
        batch_op.drop_column("reconciled_at")
        batch_op.drop_column("last_attempt_at")
        batch_op.drop_column("upload_started_at")
        batch_op.drop_column("quota_units_estimated")
        batch_op.drop_column("attempt_count")
        batch_op.drop_column("operation_marker")
        batch_op.drop_column("operation_id")
        batch_op.drop_column("channel_id")
    with op.batch_alter_table("channels") as batch_op:
        batch_op.drop_column("enabled_platforms")
