from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from elliott_wave.engine.features import FEATURE_COLUMNS, extract_feature_vector
from elliott_wave.engine.patterns import PATTERN_SPECS, get_pattern
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.models import Pivot


def points(prices, durations=None):
    stamp = datetime(2024, 1, 1, tzinfo=timezone.utc)
    rows = []
    direction = prices[1] > prices[0]
    for index, price in enumerate(prices):
        if index:
            stamp += timedelta(days=durations[index-1] if durations else 1)
        rows.append(Pivot(index, stamp, price, "high" if (index % 2 == 1) == direction else "low"))
    return rows


@pytest.mark.parametrize("spec", PATTERN_SPECS, ids=lambda spec: spec.pattern_type.value)
def test_all_families_have_named_role_measurements_and_equal_weights(spec):
    rows = points([100, 110, 104, 121, 114, 125][:spec.swing_count+1])
    vector = extract_feature_vector(rows, spec.pattern_type.value)
    assert vector.profile == spec.pattern_type.value
    assert vector.columns == FEATURE_COLUMNS and len(vector.values) == 4
    assert vector.coverage == 1
    assert vector.score == 100 * (0.5 * vector.space_score + 0.5 * vector.time_score)
    for column in ("price_role_fit", "time_role_fit"):
        records = [row for row in vector.measurements if row["column"] == column]
        assert records and all(row["relationship"] and row["status"] == "observed" for row in records)


def test_same_legal_abc_points_prefer_flat_to_zigzag_when_b_nearly_retraces_a():
    rows = points([100, 90, 99.5, 89.5])
    for family in ("flat", "zigzag"):
        assert validate_candidate(get_pattern(family), rows).status == "provisional"
    flat = extract_feature_vector(rows, "flat")
    zigzag = extract_feature_vector(rows, "zigzag")
    assert flat.values[0] == zigzag.values[0]  # identical generic adjacent fit
    assert flat.values[1] > zigzag.values[1]  # distinguish wave-role policy
    assert flat.score > zigzag.score


def test_price_and_time_role_changes_move_ranking_independently():
    rows = points([100, 110, 103.82, 120, 113.82, 123.82], [5, 3, 8, 3, 5])
    baseline = extract_feature_vector(rows, "impulse")
    price_rows = rows[:-1] + [replace(rows[-1], price=126.82)]
    time_rows = rows[:-1] + [replace(rows[-1], timestamp=rows[-1].timestamp+timedelta(days=1.5))]
    price = extract_feature_vector(price_rows, "impulse")
    time = extract_feature_vector(time_rows, "impulse")
    assert price.space_score < baseline.space_score and price.time_score == baseline.time_score
    assert time.time_score < baseline.time_score and time.space_score == baseline.space_score
    assert baseline.score > max(price.score, time.score)
    ratio = next(row for row in baseline.measurements if row["column"] == "price_role_fit" and row["relationship"] == "5/1")
    assert ratio["observed_ratio"] == 1


def test_partial_count_has_no_future_role_observations_or_fabricated_zeroes():
    vector = extract_feature_vector(points([100, 110, 104, 122]), "impulse")
    future = [row for row in vector.measurements if row["column"] in {"price_role_fit", "time_role_fit"} and row["relationship"] in {"4/3", "5/1"}]
    assert len(future) == 4
    assert all(row["observed_ratio"] is None and row["fit"] is None and row["nearest_target"] is None for row in future)
    assert 0 < vector.coverage < 1 and vector.score is not None


def test_unchanged_ratios_preserve_scores_under_direction_and_time_scale_changes():
    rows = points([100, 110, 104, 122, 114, 124], [5, 3, 8, 3, 5])
    reflected = [replace(row, price=300-row.price, kind="low" if row.kind == "high" else "high") for row in rows]
    stretched = [replace(row, timestamp=rows[0].timestamp+(row.timestamp-rows[0].timestamp)*2) for row in rows]
    baseline = extract_feature_vector(rows, "impulse")
    assert extract_feature_vector(reflected, "impulse").values == baseline.values
    assert extract_feature_vector(stretched, "impulse").values == baseline.values
