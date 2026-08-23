"""add budget_overruns

Revision ID: a1c7e94b2d60
Revises: e2c4d6f8a1b3
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1c7e94b2d60"
down_revision: str | Sequence[str] | None = "e2c4d6f8a1b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "budget_overruns",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("channel_id", sa.String(), sa.ForeignKey("channels.id"), nullable=False),
        sa.Column("video_id", sa.String(), sa.ForeignKey("videos.id")),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("limit_cents", sa.Integer(), nullable=False),
        sa.Column("spent_cents", sa.Integer(), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True)),
        sa.Column("acknowledged_by", sa.String(), sa.ForeignKey("users.id")),
        sa.CheckConstraint("kind IN ('item', 'monthly')", name="ck_budget_overrun_kind"),
    )
    op.create_index("ix_budget_overruns_channel_id", "budget_overruns", ["channel_id"])
    op.create_index("ix_budget_overruns_video_id", "budget_overruns", ["video_id"])
    op.create_index(
        "uq_budget_overrun_item_video",
        "budget_overruns",
        ["video_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'item'"),
        sqlite_where=sa.text("kind = 'item'"),
    )


def downgrade() -> None:
    op.drop_index("uq_budget_overrun_item_video", table_name="budget_overruns")
    op.drop_index("ix_budget_overruns_video_id", table_name="budget_overruns")
    op.drop_index("ix_budget_overruns_channel_id", table_name="budget_overruns")
    op.drop_table("budget_overruns")
