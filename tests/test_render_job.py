from __future__ import annotations

from unittest.mock import Mock

from engine import db
from engine.states import WorkClass


def test_render_job_runs_exactly_one_render_pass(monkeypatch):
    from engine import render_job

    calls = []
    monkeypatch.setattr(render_job.db, "assert_schema_ready", lambda: None)
    monkeypatch.setattr(render_job.pipeline, "validate_worker_registry", lambda: None)
    monkeypatch.setattr(
        render_job.pipeline,
        "tick",
        lambda **kwargs: calls.append(kwargs) or 1,
    )

    assert render_job.main() == 0
    assert len(calls) == 1
    assert calls[0]["limit"] == 1
    assert calls[0]["work_class"] is WorkClass.RENDER
    assert calls[0]["ticker_id"].startswith("render-job-")


def test_render_job_refuses_missing_schema(monkeypatch):
    from engine import render_job

    monkeypatch.setattr(
        render_job.db,
        "assert_schema_ready",
        Mock(side_effect=db.SchemaNotReady("missing")),
    )
    monkeypatch.setattr(render_job.pipeline, "validate_worker_registry", lambda: None)

    assert render_job.main() == 1


def test_render_job_refuses_invalid_registry(monkeypatch):
    from engine import render_job

    monkeypatch.setattr(render_job.db, "assert_schema_ready", lambda: None)
    monkeypatch.setattr(
        render_job.pipeline,
        "validate_worker_registry",
        Mock(side_effect=RuntimeError("missing rendering worker")),
    )

    assert render_job.main() == 1
