"""add instagram_comments

Revision ID: c3f8b1d47e92
Revises: a1c7e94b2d60
Create Date: 2026-08-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3f8b1d47e92"
down_revision: str | Sequence[str] | None = "a1c7e94b2d60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "instagram_comments",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("publication_id", sa.Integer(), sa.ForeignKey("publications.id"),
                  nullable=False),
        sa.Column("platform_comment_id", sa.String(), nullable=False),
        sa.Column("author_username", sa.String()),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("draft_reply", sa.Text()),
        sa.Column("approved_reply", sa.Text()),
        sa.Column("draft_cost_cents", sa.Float()),
        sa.Column("prompt_version_id", sa.Integer(), sa.ForeignKey("prompt_versions.id")),
        sa.Column("reply_operation_id", sa.String()),
        sa.Column("platform_reply_id", sa.String()),
        sa.Column("replied_at", sa.DateTime(timezone=True)),
        sa.Column("decided_by", sa.String(), sa.ForeignKey("users.id")),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String()),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('fetched', 'drafted', 'approved', 'rejected', 'replied')",
            name="ck_comment_state",
        ),
        sa.UniqueConstraint("publication_id", "platform_comment_id",
                            name="uq_comment_platform_id"),
    )
    op.create_index("ix_instagram_comments_publication_id",
                    "instagram_comments", ["publication_id"])


def downgrade() -> None:
    op.drop_index("ix_instagram_comments_publication_id",
                  table_name="instagram_comments")
    op.drop_table("instagram_comments")
