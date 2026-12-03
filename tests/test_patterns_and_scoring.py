from datetime import datetime, timedelta, timezone

from elliott_wave.engine.features import FEATURE_COLUMNS, extract_feature_vector
from elliott_wave.engine.patterns import PATTERN_REGISTRY, PATTERN_SPECS, PatternType, validate_registry
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.models import Pivot


def pivots(prices):
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    rows = []
    first_up = prices[1] > prices[0]
    for index, price in enumerate(prices):
        kind = "high" if (index % 2 == 1) == first_up else "low"
        rows.append(Pivot(index, start + timedelta(days=index), price, kind))
    return rows


def test_registry_has_the_v5_wave_families():
    validate_registry()
    assert len(PATTERN_REGISTRY) == 11
    assert set(PATTERN_REGISTRY) == set(PatternType)


def test_candidate_feature_matrix_has_fixed_columns_and_equal_group_weight():
    vector = extract_feature_vector(pivots([100, 110, 104, 120, 111, 129]))
    assert vector.columns == FEATURE_COLUMNS
    assert len(vector.values) == 4
    assert vector.score == 100 * (0.5 * vector.space_score + 0.5 * vector.time_score)
    assert 0 <= vector.score <= 100


def test_simple_zigzag_passes_endpoints_and_keeps_internal_structure_unknown():
    spec = PATTERN_REGISTRY[PatternType.ZIGZAG]
    outcome = validate_candidate(spec, pivots([100, 90, 96, 82]))
    assert outcome.status == "provisional"
    assert any(check["rule_id"] == "internal_subdivision" and check["result"] == "unknown" for check in outcome.checks)


def test_zigzag_with_full_b_retracement_is_rejected():
    spec = PATTERN_REGISTRY[PatternType.ZIGZAG]
    outcome = validate_candidate(spec, pivots([100, 90, 100, 82]))
    assert outcome.status == "rejected"
    assert "zigzag_b_retraces_entire_a" in outcome.reasons


def test_composite_patterns_are_not_misreported_as_fully_validated():
    spec = PATTERN_REGISTRY[PatternType.DOUBLE_ZIGZAG]
    outcome = validate_candidate(spec, pivots([100, 90, 95, 80]))
    assert outcome.status == "pending_structure"
    assert "nested_components_not_supplied" in outcome.reasons
