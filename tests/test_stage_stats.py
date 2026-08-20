from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from engine.stage_stats import classify, medians, next_gate_estimate


def test_median_and_sample_count():
    rows = [("voicing", 100), ("voicing", 300), ("voicing", 200)]
    assert medians(rows) == {"voicing": (200.0, 3)}


def test_empty_input_yields_empty_map():
    assert medians([]) == {}


def test_none_durations_are_skipped():
    rows = [("voicing", 100), ("voicing", None), ("voicing", 300)]
    assert medians(rows) == {"voicing": (200.0, 2)}


def test_multiple_workers_grouped_independently():
    rows = [("voicing", 100), ("rendering", 500), ("voicing", 300), ("rendering", 700)]
    assert medians(rows) == {"voicing": (200.0, 2), "rendering": (600.0, 2)}


def test_even_count_averages_middle_two():
    # statistics.median of two samples is their mean -- pin this explicitly
    # since it's easy to assume median always returns an observed value.
    rows = [("rendering", 100), ("rendering", 300)]
    assert medians(rows) == {"rendering": (200.0, 2)}


def test_forecast_stops_at_the_next_gate():
    estimate = next_gate_estimate("voicing", {"voicing": (4000.0, 10)})

    assert estimate.next_gate == "gate2b_voice"
    assert estimate.seconds == 4.0
    assert estimate.confidence == "high"


def test_forecast_resolves_the_optional_gate_three_branch():
    stats = {
        "visualizing": (40000.0, 5),
        "rendering": (180000.0, 5),
        "scheduled": (100.0, 5),
        "publishing": (17000.0, 5),
    }

    estimate = next_gate_estimate("visualizing", stats, gate3_required=False)

    assert estimate.next_gate is None
    assert estimate.seconds == 237.1
    assert estimate.confidence == "medium"


def test_forecast_is_low_confidence_for_one_successful_run():
    estimate = next_gate_estimate("voicing", {"voicing": (4000.0, 1)})

    assert estimate.confidence == "low"


def test_forecast_is_suppressed_when_a_stage_has_no_duration_history():
    estimate = next_gate_estimate("voicing", {})

    assert estimate.seconds is None
    assert estimate.confidence == "none"


def test_forecast_floors_elapsed_time_at_zero():
    estimate = next_gate_estimate("voicing", {"voicing": (4000.0, 10)}, elapsed_s=99.0)

    assert estimate.seconds == 0.0


def _video_row(**values):
    defaults = {
        "state": "rendering",
        "attempts": 0,
        "last_error": None,
        "hold_reason": None,
        "lease_expires_at": None,
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


def test_health_prioritizes_a_hold_over_every_other_status():
    row = _video_row(attempts=3, last_error="provider error", hold_reason="operator.manual")

    assert classify(row) == "held"


def test_health_marks_a_retrying_video_blocked():
    row = _video_row(state="visualizing", attempts=3, last_error="402 Payment Required")

    assert classify(row) == "blocked"


def test_health_marks_a_gate_as_waiting():
    assert classify(_video_row(state="voice_review")) == "waiting"


def test_health_marks_a_live_lease_as_working():
    row = _video_row(lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1))

    assert classify(row) == "working"


def test_health_marks_an_unleased_worker_state_idle():
    assert classify(_video_row()) == "idle"
