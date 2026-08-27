"""scope prompts and examples to projects

Revision ID: 23d2b71ab1a9
Revises: 9107a67db6c5
Create Date: 2026-08-27 13:52:17.892028

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '23d2b71ab1a9'
down_revision: Union[str, Sequence[str], None] = '9107a67db6c5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Scope the prompt registry and the few-shot pool to projects.

    The two tables need different backfills and the difference matters.

    prompt_versions rows are attribution records for content already generated;
    nothing reads them to produce new output. Each row is assigned to the project
    of the earliest-created channel using that niche. For a niche shared by two
    channels this attributes historical rows to one project -- a bounded
    inaccuracy in attribution only.

    script_examples is the live few-shot pool feeding every script generation.
    An empty pool degrades output immediately, so the pool is COPIED to every
    project whose channel used that niche rather than assigned to one.
    """
    conn = op.get_bind()

    op.add_column("prompt_versions", sa.Column("project_id", sa.String(), nullable=True))
    op.add_column("script_examples", sa.Column("project_id", sa.String(), nullable=True))

    conn.execute(sa.text("""
        UPDATE prompt_versions SET project_id = (
            SELECT c.project_id FROM channels c
            WHERE c.niche_key = prompt_versions.niche_key
              AND c.project_id IS NOT NULL
            ORDER BY c.created_at LIMIT 1
        )
    """))

    conn.execute(sa.text("""
        INSERT INTO script_examples
            (niche_key, project_id, form_key, body, source, source_video_id,
             weight, active, created_at)
        SELECT e.niche_key, c.project_id, e.form_key, e.body, e.source,
               e.source_video_id, e.weight, e.active, e.created_at
        FROM script_examples e
        JOIN channels c ON c.niche_key = e.niche_key
        WHERE e.project_id IS NULL AND c.project_id IS NOT NULL
    """))
    conn.execute(sa.text("DELETE FROM script_examples WHERE project_id IS NULL"))

    # Rows whose niche no longer maps to any project cannot be attributed.
    conn.execute(sa.text("DELETE FROM prompt_versions WHERE project_id IS NULL"))

    with op.batch_alter_table("prompt_versions", schema=None) as batch_op:
        batch_op.alter_column("project_id", nullable=False)
        batch_op.drop_column("niche_key")
        batch_op.create_index(
            batch_op.f("ix_prompt_versions_project_id"), ["project_id"], unique=False
        )
        batch_op.create_unique_constraint(
            "uq_prompt_project_hash", ["project_id", "kind", "content_hash"]
        )
        batch_op.create_foreign_key(
            "fk_prompt_versions_project_id", "projects", ["project_id"], ["id"]
        )

    with op.batch_alter_table("script_examples", schema=None) as batch_op:
        batch_op.alter_column("project_id", nullable=False)
        batch_op.drop_column("niche_key")
        batch_op.create_index(
            batch_op.f("ix_script_examples_project_id"), ["project_id"], unique=False
        )
        batch_op.create_foreign_key(
            "fk_script_examples_project_id", "projects", ["project_id"], ["id"]
        )


def downgrade() -> None:
    """Restore niche_key from each row's project channel.

    Lossy by nature: the copies made for a second project collapse back onto the
    shared niche key.
    """
    conn = op.get_bind()

    op.add_column("prompt_versions", sa.Column("niche_key", sa.String(), nullable=True))
    op.add_column("script_examples", sa.Column("niche_key", sa.String(), nullable=True))

    for table in ("prompt_versions", "script_examples"):
        conn.execute(sa.text(f"""
            UPDATE {table} SET niche_key = (
                SELECT c.niche_key FROM channels c
                WHERE c.project_id = {table}.project_id
                ORDER BY c.created_at LIMIT 1
            )
        """))
        conn.execute(sa.text(f"DELETE FROM {table} WHERE niche_key IS NULL"))

    with op.batch_alter_table("prompt_versions", schema=None) as batch_op:
        batch_op.alter_column("niche_key", nullable=False)
        batch_op.drop_constraint("fk_prompt_versions_project_id", type_="foreignkey")
        batch_op.drop_constraint("uq_prompt_project_hash", type_="unique")
        batch_op.drop_index(batch_op.f("ix_prompt_versions_project_id"))
        batch_op.drop_column("project_id")
        batch_op.create_unique_constraint(
            "uq_prompt_hash", ["niche_key", "kind", "content_hash"]
        )

    with op.batch_alter_table("script_examples", schema=None) as batch_op:
        batch_op.alter_column("niche_key", nullable=False)
        batch_op.drop_constraint("fk_script_examples_project_id", type_="foreignkey")
        batch_op.drop_index(batch_op.f("ix_script_examples_project_id"))
        batch_op.drop_column("project_id")
