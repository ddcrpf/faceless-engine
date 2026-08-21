"""add private beta identity, projects, streams, connections, and audit events

Revision ID: e2c4d6f8a1b3
Revises: 0122b688c35b
Create Date: 2026-08-21
"""

import datetime as dt
import uuid
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e2c4d6f8a1b3"
down_revision: str | Sequence[str] | None = "0122b688c35b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROJECT_TABLES = (
    "audit_events",
    "auth_oauth_attempts",
    "project_connections",
    "project_streams",
    "project_invitations",
    "project_members",
    "projects",
    "users",
)


def _create_tables() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("google_subject", sa.String(), nullable=True),
        sa.Column("display_name", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.UniqueConstraint("google_subject", name="uq_users_google_subject"),
    )
    op.create_table(
        "projects",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("platform", sa.String(), nullable=False),
        sa.Column("timezone", sa.String(), nullable=False),
        sa.Column("monthly_budget_cents", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "platform IN ('instagram', 'youtube')", name="ck_projects_platform"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "project_members",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("invited_by_user_id", sa.String(), nullable=True),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["invited_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "user_id", name="uq_project_member"),
    )
    op.create_index(
        "ix_project_members_project_id", "project_members", ["project_id"], unique=False
    )
    op.create_index(
        "ix_project_members_user_id", "project_members", ["user_id"], unique=False
    )
    op.create_table(
        "project_invitations",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("invited_by_user_id", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('pending', 'accepted', 'revoked', 'expired')",
            name="ck_project_invitation_state",
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["invited_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_project_invitations_project_id",
        "project_invitations",
        ["project_id"],
        unique=False,
    )
    # Partial index: a revoked or expired invitation must not block a re-invite.
    op.create_index(
        "uq_project_invitation_pending",
        "project_invitations",
        ["project_id", "email"],
        unique=True,
        sqlite_where=sa.text("state = 'pending'"),
        postgresql_where=sa.text("state = 'pending'"),
    )
    op.create_table(
        "project_streams",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("monthly_budget_cents", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "key IN ('instagram_reel', 'instagram_feed', 'instagram_story', "
            "'youtube_short', 'youtube_longform')",
            name="ck_project_stream_key",
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "key", name="uq_project_stream"),
    )
    op.create_index(
        "ix_project_streams_project_id", "project_streams", ["project_id"], unique=False
    )
    op.create_table(
        "project_connections",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("platform", sa.String(), nullable=False),
        sa.Column("external_account_id", sa.String(), nullable=True),
        sa.Column("handle", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("capabilities", sa.JSON(), nullable=False),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "platform IN ('instagram', 'youtube')",
            name="ck_project_connection_platform",
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "external_account_id", name="uq_project_connection_account"
        ),
        sa.UniqueConstraint(
            "project_id", "platform", name="uq_project_connection_platform"
        ),
    )
    op.create_index(
        "ix_project_connections_project_id",
        "project_connections",
        ["project_id"],
        unique=False,
    )
    op.create_table(
        "auth_oauth_attempts",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("state_hash", sa.String(), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("nonce", sa.LargeBinary(), nullable=False),
        sa.Column("key_version", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("state_hash", name="uq_auth_oauth_attempt_state"),
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("actor_user_id", sa.String(), nullable=True),
        sa.Column("project_id", sa.String(), nullable=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("target_type", sa.String(), nullable=False),
        sa.Column("target_id", sa.String(), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_audit_events_actor_user_id", "audit_events", ["actor_user_id"], unique=False
    )
    op.create_index(
        "ix_audit_events_project_id", "audit_events", ["project_id"], unique=False
    )
    op.create_index(
        "ix_audit_events_created_at", "audit_events", ["created_at"], unique=False
    )


def _bridge_channels_to_projects() -> None:
    """One project per existing channel, so no production history is orphaned.

    Memberships are deliberately not created here: the users do not exist yet
    and ownership must come from the controlled bootstrap command.
    """
    channels = sa.table(
        "channels",
        sa.column("id", sa.String()),
        sa.column("display_name", sa.String()),
        sa.column("timezone", sa.String()),
        sa.column("monthly_budget_cents", sa.Integer()),
        sa.column("project_id", sa.String()),
    )
    projects = sa.table(
        "projects",
        sa.column("id", sa.String()),
        sa.column("display_name", sa.String()),
        sa.column("platform", sa.String()),
        sa.column("timezone", sa.String()),
        sa.column("monthly_budget_cents", sa.Integer()),
        sa.column("status", sa.String()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    streams = sa.table(
        "project_streams",
        sa.column("id", sa.String()),
        sa.column("project_id", sa.String()),
        sa.column("key", sa.String()),
        sa.column("enabled", sa.Boolean()),
        sa.column("settings", sa.JSON()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )

    now = dt.datetime.now(dt.timezone.utc)
    connection = op.get_bind()
    rows = connection.execute(
        sa.select(
            channels.c.id,
            channels.c.display_name,
            channels.c.timezone,
            channels.c.monthly_budget_cents,
        ).order_by(channels.c.id)
    ).all()

    for row in rows:
        project_id = str(uuid.uuid4())
        connection.execute(
            projects.insert().values(
                id=project_id,
                display_name=row.display_name,
                platform="youtube",
                timezone=row.timezone or "UTC",
                monthly_budget_cents=row.monthly_budget_cents,
                status="active",
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            channels.update()
            .where(channels.c.id == row.id)
            .values(project_id=project_id)
        )
        # Every existing channel publishes Shorts; long-form is opt-in later.
        for key, enabled in (("youtube_short", True), ("youtube_longform", False)):
            connection.execute(
                streams.insert().values(
                    id=str(uuid.uuid4()),
                    project_id=project_id,
                    key=key,
                    enabled=enabled,
                    settings={},
                    created_at=now,
                    updated_at=now,
                )
            )


def upgrade() -> None:
    _create_tables()
    with op.batch_alter_table("channels", schema=None) as batch_op:
        batch_op.add_column(sa.Column("project_id", sa.String(), nullable=True))
        batch_op.create_foreign_key(
            "fk_channels_project", "projects", ["project_id"], ["id"]
        )
        batch_op.create_unique_constraint("uq_channels_project", ["project_id"])
    _bridge_channels_to_projects()


def downgrade() -> None:
    # Only the objects this revision added are removed. Channel, video,
    # publication, credential, and script history is left untouched.
    with op.batch_alter_table("channels", schema=None) as batch_op:
        batch_op.drop_constraint("uq_channels_project", type_="unique")
        batch_op.drop_constraint("fk_channels_project", type_="foreignkey")
        batch_op.drop_column("project_id")
    for table in PROJECT_TABLES:
        op.drop_table(table)
