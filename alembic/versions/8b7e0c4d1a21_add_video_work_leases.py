"""add durable video work leases

Revision ID: 8b7e0c4d1a21
Revises: 495517ed4365
Create Date: 2026-08-16
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "8b7e0c4d1a21"
down_revision: str | Sequence[str] | None = "495517ed4365"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("videos") as batch_op:
        batch_op.drop_index("ix_videos_workqueue")
        batch_op.add_column(sa.Column("lease_token", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("leased_by", sa.String(), nullable=True))
        batch_op.add_column(
            sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("attempt_started_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.create_index(
            "ix_videos_workqueue",
            ["state", "next_attempt_at", "lease_expires_at"],
            unique=False,
        )
    with op.batch_alter_table("worker_runs") as batch_op:
        batch_op.add_column(sa.Column("state", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("lease_token", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("leased_by", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("worker_runs") as batch_op:
        batch_op.drop_column("leased_by")
        batch_op.drop_column("lease_token")
        batch_op.drop_column("state")
    with op.batch_alter_table("videos") as batch_op:
        batch_op.drop_index("ix_videos_workqueue")
        batch_op.drop_column("attempt_started_at")
        batch_op.drop_column("lease_expires_at")
        batch_op.drop_column("leased_by")
        batch_op.drop_column("lease_token")
        batch_op.create_index(
            "ix_videos_workqueue", ["state", "next_attempt_at"], unique=False
        )
