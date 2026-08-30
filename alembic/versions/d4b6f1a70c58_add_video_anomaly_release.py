"""record an explicit release of the single-video anomaly pause

Revision ID: d4b6f1a70c58
Revises: c2f4e8a91d73
Create Date: 2026-08-30 10:10:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d4b6f1a70c58"
down_revision: str | Sequence[str] | None = "c2f4e8a91d73"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Give the anomaly pause somewhere to record that a person lifted it.

    The pause is checked independently of the creator's captured maximum, so
    without this column raising the maximum leaves a paused video paused. Null
    for every existing row: no video has been released, which is the correct
    starting position.
    """
    with op.batch_alter_table("videos", schema=None) as batch_op:
        batch_op.add_column(sa.Column("anomaly_pause_released_cents", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("videos", schema=None) as batch_op:
        batch_op.drop_column("anomaly_pause_released_cents")
