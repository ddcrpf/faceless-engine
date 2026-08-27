"""repoint video config pin

Revision ID: a651319ce5ea
Revises: 23d2b71ab1a9
Create Date: 2026-08-27 13:56:11.754457

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import sqlite

# revision identifiers, used by Alembic.
revision: str = 'a651319ce5ea'
down_revision: Union[str, Sequence[str], None] = '23d2b71ab1a9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Carry historical pins into effective_configs, then drop the old path.

    Already-published videos must keep resolving to exactly what made them, so
    the rows are copied across and the FK rewritten before anything is dropped.
    """
    conn = op.get_bind()

    conn.execute(sa.text("""
        INSERT INTO effective_configs (content_hash, config, first_seen_at)
        SELECT content_hash, config, first_seen_at FROM niche_config_versions
        WHERE content_hash NOT IN (SELECT content_hash FROM effective_configs)
    """))
    conn.execute(sa.text("""
        UPDATE videos SET effective_config_id = (
            SELECT e.id FROM effective_configs e
            JOIN niche_config_versions n ON n.content_hash = e.content_hash
            WHERE n.id = videos.niche_config_version_id
        )
        WHERE videos.niche_config_version_id IS NOT NULL
          AND videos.effective_config_id IS NULL
    """))

    with op.batch_alter_table("videos", schema=None) as batch_op:
        batch_op.drop_column("niche_config_version_id")
    op.drop_table("niche_config_versions")


def downgrade() -> None:
    """Recreate the table and the column. The historical mapping is not restored:
    effective_configs has no niche_key to put back."""
    op.create_table(
        "niche_config_versions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("niche_key", sa.String(), nullable=False),
        sa.Column("content_hash", sa.String(), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("niche_key", "content_hash", name="uq_niche_hash"),
    )
    with op.batch_alter_table("videos", schema=None) as batch_op:
        batch_op.add_column(sa.Column("niche_config_version_id", sa.Integer(), nullable=True))
