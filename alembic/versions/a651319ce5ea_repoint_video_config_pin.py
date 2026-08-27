"""repoint video config pin

Revision ID: a651319ce5ea
Revises: 23d2b71ab1a9
Create Date: 2026-08-27 13:56:11.754457

"""
import datetime as dt
import hashlib
import json
import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import sqlite

# revision identifiers, used by Alembic.
revision: str = 'a651319ce5ea'
down_revision: Union[str, Sequence[str], None] = '23d2b71ab1a9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Project identity, not creative configuration; it lives on the project row.
IDENTITY_KEYS = ("niche_key", "display_name")

# Lightweight table stubs. A migration must not import engine.schema or
# engine.profiles: both keep moving, and a migration has to keep meaning what it
# meant on the day it ran.
_niche_config_versions = sa.table(
    "niche_config_versions",
    sa.column("id", sa.Integer),
    sa.column("niche_key", sa.String),
    sa.column("config", sa.JSON),
)
_creative_profiles = sa.table(
    "creative_profiles",
    sa.column("id", sa.String),
    sa.column("scope", sa.String),
    sa.column("scope_ref", sa.String),
    sa.column("active_version_id", sa.Integer),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)
_creative_profile_versions = sa.table(
    "creative_profile_versions",
    sa.column("id", sa.Integer),
    sa.column("profile_id", sa.String),
    sa.column("version_no", sa.Integer),
    sa.column("groups", sa.JSON),
    sa.column("content_hash", sa.String),
    sa.column("note", sa.Text),
    sa.column("created_at", sa.DateTime(timezone=True)),
)


def _content_hash(payload) -> str:
    """Same digest engine.profiles.config.canonical_hash produces.

    Duplicated deliberately rather than imported -- see the table stubs above.
    """
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _bootstrap_workspace_profile(conn) -> None:
    """Create and activate the workspace profile from the config already in the DB.

    Without this, an existing deployment has no workspace profile between
    `alembic upgrade head` and a manual import: resolve_for_channel raises,
    GET /api/videos 500s, and every worker burns a retry attempt on every
    claimable video. The last niche_config_versions snapshot is exactly the
    config those videos were produced under, so it is the right seed and it needs
    no YAML on disk.

    One workspace profile can only carry one niche's config. Where two niches
    exist, the niche of the earliest project-bearing channel wins; per-project
    divergence is what project-scope profiles are for.
    """
    already = conn.execute(
        sa.select(_creative_profiles.c.id).where(
            _creative_profiles.c.scope == "workspace",
            _creative_profiles.c.active_version_id.isnot(None),
        )
    ).first()
    if already:
        return

    primary_niche = conn.execute(sa.text(
        "SELECT niche_key FROM channels WHERE project_id IS NOT NULL "
        "ORDER BY created_at LIMIT 1"
    )).scalar()
    config = None
    if primary_niche:
        config = conn.execute(
            sa.select(_niche_config_versions.c.config)
            .where(_niche_config_versions.c.niche_key == primary_niche)
            .order_by(_niche_config_versions.c.id.desc()).limit(1)
        ).scalar()
    if config is None:
        config = conn.execute(
            sa.select(_niche_config_versions.c.config)
            .order_by(_niche_config_versions.c.id.desc()).limit(1)
        ).scalar()
    if config is None:
        return      # nothing has ever run here; there is nothing to carry over

    groups = {k: v for k, v in dict(config).items() if k not in IDENTITY_KEYS}
    now = dt.datetime.now(dt.timezone.utc)
    profile_id = f"cp_{uuid.uuid4().hex[:10]}"
    digest = _content_hash(groups)

    conn.execute(_creative_profiles.insert().values(
        id=profile_id, scope="workspace", scope_ref="",
        created_at=now, updated_at=now,
    ))
    conn.execute(_creative_profile_versions.insert().values(
        profile_id=profile_id, version_no=1, groups=groups, content_hash=digest,
        note="bootstrapped from the last niche_config_versions snapshot",
        created_at=now,
    ))
    version_id = conn.execute(
        sa.select(_creative_profile_versions.c.id).where(
            _creative_profile_versions.c.profile_id == profile_id,
            _creative_profile_versions.c.content_hash == digest,
        )
    ).scalar_one()
    conn.execute(
        _creative_profiles.update()
        .where(_creative_profiles.c.id == profile_id)
        .values(active_version_id=version_id, updated_at=now)
    )


def upgrade() -> None:
    """Carry historical pins into effective_configs, then drop the old path.

    Already-published videos must keep resolving to exactly what made them, so
    the rows are copied across and the FK rewritten before anything is dropped.
    """
    conn = op.get_bind()

    # One row per content_hash. The old constraint was UNIQUE(niche_key,
    # content_hash), so two niches may hold the same config; effective_configs
    # is unique on content_hash alone and a straight copy raises IntegrityError.
    conn.execute(sa.text("""
        INSERT INTO effective_configs (content_hash, config, first_seen_at)
        SELECT n.content_hash, n.config, n.first_seen_at
        FROM niche_config_versions n
        WHERE n.content_hash NOT IN (SELECT content_hash FROM effective_configs)
          AND n.id = (
              SELECT MIN(m.id) FROM niche_config_versions m
              WHERE m.content_hash = n.content_hash
          )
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

    _bootstrap_workspace_profile(conn)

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
