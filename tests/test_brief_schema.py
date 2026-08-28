import pytest


@pytest.fixture()
def seeded_draft_video(tmp_db, channel):
    from engine import schema

    if "production_drafts" not in schema.metadata.tables:
        pytest.skip("production draft schema is not defined yet")

    original = {
        "id": "first-video",
        "channel_id": "ch1",
        "topic_id": "brief-topic",
        "state": "topic_approved",
        "form_key": "ledger",
        "production_draft_id": "draft-1",
    }
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="brief-topic",
            channel_id="ch1",
            batch_id="brief-batch",
            title="A creator idea",
            angle="Why it matters",
            form_key="ledger",
        ))
        conn.execute(schema.production_drafts.insert().values(
            id="draft-1",
            project_id="project-ch1",
            created_by_user_id="dev-user",
            revision=1,
            status="editable",
        ))
        conn.execute(schema.videos.insert().values(**original))

    return original


def test_brief_tables_and_video_provenance_exist(tmp_db):
    from engine import schema

    names = set(schema.metadata.tables)
    assert {
        "production_drafts",
        "production_draft_references",
        "draft_operations",
        "draft_cost_previews",
        "production_starts",
    } <= names
    assert {
        "stream_key",
        "production_draft_id",
        "production_brief",
        "authorized_cost_cents",
    } <= set(schema.videos.c.keys())


def test_one_production_per_draft_is_a_database_constraint(tmp_db, seeded_draft_video):
    from sqlalchemy.exc import IntegrityError

    from engine import schema

    duplicate = dict(seeded_draft_video)
    duplicate["id"] = "second-video"
    with tmp_db.tx() as conn, pytest.raises(IntegrityError):
        conn.execute(schema.videos.insert().values(**duplicate))
