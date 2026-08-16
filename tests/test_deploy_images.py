from pathlib import Path


def test_production_images_include_migrations_and_only_tracked_sources():
    root = Path(__file__).parents[1]
    ticker = (root / "deploy" / "Dockerfile").read_text()
    api = (root / "deploy" / "Dockerfile.api").read_text()

    assert "COPY ui ./ui" not in ticker
    for dockerfile in (ticker, api):
        assert "COPY alembic.ini ./" in dockerfile
        assert "COPY alembic ./alembic" in dockerfile
