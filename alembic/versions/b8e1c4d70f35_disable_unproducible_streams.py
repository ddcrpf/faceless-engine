"""disable streams that have no production path

Every project was seeded with all of its platform's streams enabled, but
publishing resolves its destination from channels.enabled_platforms[0] and
ignores the stream key. Only youtube_short and instagram_reel can actually be
produced, so the rest were destinations a creator could switch on and never
receive anything from.

This turns those rows off. It is an update, not a delete: no row is removed, no
ownership changes, and re-enabling remains possible the moment a production path
exists and PRODUCIBLE_STREAM_KEYS grows.

Revision ID: b8e1c4d70f35
Revises: a651319ce5ea
Create Date: 2026-08-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b8e1c4d70f35"
down_revision: str | Sequence[str] | None = "a651319ce5ea"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PRODUCIBLE = ("youtube_short", "instagram_reel")


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE project_streams SET enabled = :off "
            "WHERE key NOT IN :producible AND enabled = :on"
        ).bindparams(
            sa.bindparam("producible", value=_PRODUCIBLE, expanding=True),
            sa.bindparam("off", value=False),
            sa.bindparam("on", value=True),
        )
    )


def downgrade() -> None:
    # Deliberately not reversible. Which of these rows a creator had explicitly
    # enabled is not recorded, so re-enabling all of them would invent state and
    # re-promise destinations that still cannot be produced.
    pass
