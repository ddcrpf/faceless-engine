"""add channel lifecycle and encrypted credentials

Revision ID: c4a92e7f63b0
Revises: 8b7e0c4d1a21
Create Date: 2026-08-16
"""

import datetime as dt
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c4a92e7f63b0"
down_revision: str | Sequence[str] | None = "8b7e0c4d1a21"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("channels", sa.Column("status", sa.String(), nullable=True))
    op.add_column("channels", sa.Column("timezone", sa.String(), nullable=True))
    op.add_column("channels", sa.Column("weekly_target", sa.Integer(), nullable=True))
    op.add_column("channels", sa.Column("cadence", sa.JSON(), nullable=True))
    op.add_column(
        "channels", sa.Column("monthly_budget_cents", sa.Integer(), nullable=True)
    )
    op.add_column("channels", sa.Column("storage_prefix", sa.String(), nullable=True))
    op.add_column(
        "channels", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("videos", sa.Column("hold_reason", sa.String(), nullable=True))
    op.add_column(
        "videos", sa.Column("held_at", sa.DateTime(timezone=True), nullable=True)
    )

    channels = sa.table(
        "channels",
        sa.column("id", sa.String()),
        sa.column("active", sa.Boolean()),
        sa.column("status", sa.String()),
        sa.column("timezone", sa.String()),
        sa.column("weekly_target", sa.Integer()),
        sa.column("cadence", sa.JSON()),
        sa.column("storage_prefix", sa.String()),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    now = dt.datetime.now(dt.timezone.utc)
    connection = op.get_bind()
    for row in connection.execute(sa.select(channels.c.id, channels.c.active)):
        connection.execute(
            channels.update()
            .where(channels.c.id == row.id)
            .values(
                status="ready" if row.active else "paused",
                timezone="UTC",
                weekly_target=7,
                cadence={},
                storage_prefix=f"channels/{row.id}",
                updated_at=now,
            )
        )

    with op.batch_alter_table("channels") as batch_op:
        batch_op.alter_column("status", nullable=False)
        batch_op.alter_column("timezone", nullable=False)
        batch_op.alter_column("weekly_target", nullable=False)
        batch_op.alter_column("cadence", nullable=False)
        batch_op.alter_column("updated_at", nullable=False)

    op.create_table(
        "channel_credentials",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("channel_id", sa.String(), nullable=False),
        sa.Column("platform", sa.String(), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("nonce", sa.LargeBinary(), nullable=False),
        sa.Column("key_version", sa.String(), nullable=False),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("refreshed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["channel_id"], ["channels.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "channel_id", "platform", name="uq_channel_credential_platform"
        ),
    )
    op.create_index(
        "ix_channel_credentials_channel_id",
        "channel_credentials",
        ["channel_id"],
        unique=False,
    )
    op.create_table(
        "channel_connection_attempts",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("channel_id", sa.String(), nullable=False),
        sa.Column("platform", sa.String(), nullable=False),
        sa.Column("state_hash", sa.String(), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("nonce", sa.LargeBinary(), nullable=False),
        sa.Column("key_version", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["channel_id"], ["channels.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("state_hash"),
    )
    op.create_index(
        "ix_channel_connection_attempts_channel_id",
        "channel_connection_attempts",
        ["channel_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_channel_connection_attempts_channel_id",
        table_name="channel_connection_attempts",
    )
    op.drop_table("channel_connection_attempts")
    op.drop_index(
        "ix_channel_credentials_channel_id", table_name="channel_credentials"
    )
    op.drop_table("channel_credentials")
    with op.batch_alter_table("videos") as batch_op:
        batch_op.drop_column("held_at")
        batch_op.drop_column("hold_reason")
    with op.batch_alter_table("channels") as batch_op:
        batch_op.drop_column("updated_at")
        batch_op.drop_column("storage_prefix")
        batch_op.drop_column("monthly_budget_cents")
        batch_op.drop_column("cadence")
        batch_op.drop_column("weekly_target")
        batch_op.drop_column("timezone")
        batch_op.drop_column("status")
