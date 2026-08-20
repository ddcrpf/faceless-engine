"""add cost event tokens

Revision ID: 0122b688c35b
Revises: f7d3a8c91b42
Create Date: 2026-08-20
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0122b688c35b"
down_revision: str | Sequence[str] | None = "f7d3a8c91b42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("cost_events", schema=None) as batch_op:
        batch_op.add_column(sa.Column("input_tokens", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("output_tokens", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("model", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("cost_events", schema=None) as batch_op:
        batch_op.drop_column("model")
        batch_op.drop_column("output_tokens")
        batch_op.drop_column("input_tokens")
