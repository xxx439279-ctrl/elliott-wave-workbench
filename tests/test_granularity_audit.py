from datetime import datetime, timedelta

import pytest

from elliott_wave.engine.granularity_audit import calendar_bars, detector_experiment
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.reference_cases import MARKET_TZ
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.models import OHLCVBar
from test_structure_lifecycle import bars, points


def test_calendar_extrema_retain_source_session_and_open_periods_are_excluded():
    monday = datetime(2024, 2, 5, tzinfo=MARKET_TZ)
    history = [OHLCVBar(monday + timedelta(days=i), 100, 105+i, 95-i, 102,
                       1, source="fixture") for i in range(5)]
    early, _ = calendar_bars(history, "week", monday+timedelta(days=5))
    assert early == []
    week, origin = calendar_bars(history, "week", monday+timedelta(days=7))
    assert week[0].end_time == monday+timedelta(days=7)
    assert week[0].high == origin[0]["high"].high == 109
    assert origin[0]["low"].timestamp == monday+timedelta(days=4)
    assert calendar_bars(history, "month", monday+timedelta(days=7))[0] == []


def test_detector_experiment_keeps_observed_pivots_causal_even_with_future_rows():
    monday = datetime(2024, 1, 1, tzinfo=MARKET_TZ)
    prices = [100, 102, 108, 101, 97, 104, 106, 103, 95, 102, 101, 106]
    history = [OHLCVBar(monday+timedelta(days=i), price, price+0.1, price-0.1,
                       price, 1, source="fixture") for i, price in enumerate(prices)]
    observation = history[-2].end_time
    a = detector_experiment(history[:-1], observation)
    b = detector_experiment(history, observation)
    assert a == b
    assert a["day/zigzag-0.02"]
    assert all(datetime.fromisoformat(row[-1]) <= observation for setting in a.values() for row in setting)


@pytest.mark.parametrize("sign", (1, -1))
def test_research_threshold_cannot_hide_a_c_wave_invalidation(sign):
    prices = [sign * n for n in (100, 120, 103, 127)]
    flat = get_pattern("flat")
    anchors = points([0, 1, 2, 4], prices)
    assert "flat_b_retracement_below_90_percent" in validate_candidate(flat, anchors).reasons
    explained = validate_candidate(flat, anchors, inspect_flat_threshold=True)
    assert explained.status == "provisional"
    assert next(r for r in explained.checks if r["scope"] == "research_screen")["result"] == "unknown"
    market = bars([*prices[:3], sign*101, prices[-1]])
    failed = validate_candidate(flat, anchors, bars=market, inspect_flat_threshold=True)
    assert failed.status == "rejected"
    assert failed.reasons == ("abc_c_interior_crosses_b_end",)
