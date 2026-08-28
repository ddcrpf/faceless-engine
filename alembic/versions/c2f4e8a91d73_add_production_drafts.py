"""add production drafts

Revision ID: c2f4e8a91d73
Revises: b8e1c4d70f35
Create Date: 2026-08-28 13:40:24.772802

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c2f4e8a91d73"
down_revision: str | Sequence[str] | None = "b8e1c4d70f35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "production_drafts",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("created_by_user_id", sa.String(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("working_title", sa.String(), nullable=True),
        sa.Column("stream_key", sa.String(), nullable=True),
        sa.Column("brief", sa.JSON(), nullable=True),
        sa.Column("profile_override", sa.JSON(), nullable=True),
        sa.Column("approval_override", sa.JSON(), nullable=True),
        sa.Column("max_authorized_cost_cents", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('editable', 'started', 'archived')",
            name="ck_production_draft_status",
        ),
        sa.CheckConstraint("revision >= 1", name="ck_production_draft_revision"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_production_drafts_created_by_user_id",
        "production_drafts",
        ["created_by_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_production_drafts_project_id",
        "production_drafts",
        ["project_id"],
        unique=False,
    )

    op.create_table(
        "production_draft_references",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("draft_id", sa.String(), nullable=False),
        sa.Column("source_kind", sa.String(), nullable=False),
        sa.Column("source_value", sa.Text(), nullable=True),
        sa.Column("storage_uri", sa.String(), nullable=True),
        sa.Column("display_name", sa.String(), nullable=True),
        sa.Column("media_type", sa.String(), nullable=True),
        sa.Column("intended_use", sa.String(), nullable=True),
        sa.Column("rights_status", sa.String(), nullable=True),
        sa.Column("attribution", sa.Text(), nullable=True),
        sa.Column("restrictions", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "source_kind IN ('description', 'url', 'upload')",
            name="ck_production_draft_reference_source_kind",
        ),
        sa.ForeignKeyConstraint(["draft_id"], ["production_drafts.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_production_draft_references_draft_id",
        "production_draft_references",
        ["draft_id"],
        unique=False,
    )

    op.create_table(
        "draft_operations",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("actor_user_id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("operation_key", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("request_hash", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("draft_id", sa.String(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('committed', 'uncertain')", name="ck_draft_operation_state"
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["draft_id"], ["production_drafts.id"]),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "actor_user_id", "operation_key", name="uq_draft_operation_actor_key"
        ),
    )
    op.create_index(
        "ix_draft_operations_actor_user_id", "draft_operations", ["actor_user_id"], unique=False
    )
    op.create_index(
        "ix_draft_operations_draft_id", "draft_operations", ["draft_id"], unique=False
    )
    op.create_index(
        "ix_draft_operations_project_id", "draft_operations", ["project_id"], unique=False
    )

    op.create_table(
        "draft_cost_previews",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("draft_id", sa.String(), nullable=False),
        sa.Column("draft_revision", sa.Integer(), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("low_cents", sa.Integer(), nullable=False),
        sa.Column("likely_cents", sa.Integer(), nullable=False),
        sa.Column("high_cents", sa.Integer(), nullable=False),
        sa.Column("stage_breakdown", sa.JSON(), nullable=False),
        sa.Column("assumptions", sa.JSON(), nullable=False),
        sa.Column("unpriced_stages", sa.JSON(), nullable=False),
        sa.Column("currency", sa.String(), nullable=False),
        sa.Column("budget_snapshot", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["draft_id"], ["production_drafts.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "draft_id", "fingerprint", name="uq_draft_cost_preview_fingerprint"
        ),
    )
    op.create_index(
        "ix_draft_cost_previews_draft_id", "draft_cost_previews", ["draft_id"], unique=False
    )

    with op.batch_alter_table("videos", schema=None) as batch_op:
        batch_op.add_column(sa.Column("stream_key", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("production_draft_id", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("production_brief", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("authorized_cost_cents", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_videos_production_draft_id",
            "production_drafts",
            ["production_draft_id"],
            ["id"],
        )
        batch_op.create_unique_constraint(
            "uq_videos_production_draft_id", ["production_draft_id"]
        )

    op.create_table(
        "production_starts",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("draft_id", sa.String(), nullable=False),
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("actor_user_id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("draft_revision", sa.Integer(), nullable=False),
        sa.Column("stream_key", sa.String(), nullable=False),
        sa.Column("destination_snapshot", sa.JSON(), nullable=False),
        sa.Column("effective_config_id", sa.Integer(), nullable=False),
        sa.Column("cost_preview_id", sa.String(), nullable=False),
        sa.Column("max_authorized_cost_cents", sa.Integer(), nullable=False),
        sa.Column("approval_snapshot", sa.JSON(), nullable=False),
        sa.Column("rights_snapshot", sa.JSON(), nullable=False),
        sa.Column("video_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["cost_preview_id"], ["draft_cost_previews.id"]),
        sa.ForeignKeyConstraint(["draft_id"], ["production_drafts.id"]),
        sa.ForeignKeyConstraint(["effective_config_id"], ["effective_configs.id"]),
        sa.ForeignKeyConstraint(["operation_id"], ["draft_operations.id"]),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["video_id"], ["videos.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("draft_id", name="uq_production_start_draft"),
        sa.UniqueConstraint("operation_id", name="uq_production_start_operation"),
        sa.UniqueConstraint("video_id", name="uq_production_start_video"),
    )
    op.create_index(
        "ix_production_starts_actor_user_id", "production_starts", ["actor_user_id"], unique=False
    )
    op.create_index(
        "ix_production_starts_project_id", "production_starts", ["project_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_production_starts_project_id", table_name="production_starts")
    op.drop_index("ix_production_starts_actor_user_id", table_name="production_starts")
    op.drop_table("production_starts")

    with op.batch_alter_table("videos", schema=None) as batch_op:
        batch_op.drop_constraint("uq_videos_production_draft_id", type_="unique")
        batch_op.drop_constraint("fk_videos_production_draft_id", type_="foreignkey")
        batch_op.drop_column("authorized_cost_cents")
        batch_op.drop_column("production_brief")
        batch_op.drop_column("production_draft_id")
        batch_op.drop_column("stream_key")

    op.drop_index("ix_draft_cost_previews_draft_id", table_name="draft_cost_previews")
    op.drop_table("draft_cost_previews")

    op.drop_index("ix_draft_operations_project_id", table_name="draft_operations")
    op.drop_index("ix_draft_operations_draft_id", table_name="draft_operations")
    op.drop_index("ix_draft_operations_actor_user_id", table_name="draft_operations")
    op.drop_table("draft_operations")

    op.drop_index(
        "ix_production_draft_references_draft_id", table_name="production_draft_references"
    )
    op.drop_table("production_draft_references")

    op.drop_index("ix_production_drafts_project_id", table_name="production_drafts")
    op.drop_index("ix_production_drafts_created_by_user_id", table_name="production_drafts")
    op.drop_table("production_drafts")
