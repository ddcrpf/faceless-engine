from engine.stage_stats import medians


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
