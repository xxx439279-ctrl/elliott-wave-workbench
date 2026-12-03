from dataclasses import replace
from datetime import date, timedelta

import pytest

from elliott_wave.engine.forum_replay import compare_forum, envelope_scan, replay_levels
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.validator import validate_candidate
from test_count_study import daily, fixture_market
from test_structure_lifecycle import points


@pytest.mark.parametrize("sign", (1, -1))
def test_overlap_distinguishes_impulse_from_compatible_unfinished_diagonal(sign):
    prices = [sign * value for value in (100, 120, 107, 125, 118)]
    turns = points(range(5), prices)
    impulse = validate_candidate(get_pattern("impulse"), turns, partial=True)
    assert "wave_4_overlaps_wave_1" in impulse.reasons
    for family in ("leading_diagonal", "ending_diagonal"):
        prefix = validate_candidate(get_pattern(family), turns, partial=True)
        assert prefix.status == "provisional"
        assert any(row["rule_id"] == "diagonal_wave5_pending" and row["result"] == "unknown" for row in prefix.checks)
        assert validate_candidate(get_pattern(family), turns).status == "rejected"
        incompatible = points(range(6), [*prices, sign * 140])
        assert "diagonal_wedge_geometry" in validate_candidate(get_pattern(family), incompatible).reasons


def test_forum_comparison_rejects_different_input_and_future_cutoff():
    market = fixture_market()
    cutoff = market[-1].end_time
    snapshot = envelope_scan(market, date(2010, 1, 1), cutoff, "up")
    assert snapshot == envelope_scan(
        [*market, replace(market[-1], timestamp=market[-1].timestamp+timedelta(days=1))],
        date(2010, 1, 1), cutoff, "up",
    )
    other = [replace(market[0], volume=999), *market[1:]]
    with pytest.raises(ValueError, match="original frozen market"):
        compare_forum(snapshot, {"published_cutoff": cutoff.isoformat()}, other)
    with pytest.raises(ValueError, match="exceeds publication"):
        compare_forum(snapshot, {"published_cutoff": market[-2].end_time.isoformat()}, market)


def test_forum_level_keeps_publication_intraday_separate_from_later_closes():
    market = daily([103, 102, 104, 103, 99, 98, 97])
    market[1] = replace(market[1], low=99)
    market[3] = replace(market[3], low=99.5)
    case = {"id": "fixture", "published_cutoff": market[1].end_time.isoformat(), "levels": [
        {"label": "100", "price": 100, "direction": "below", "through": "2010-01-06"},
    ]}
    event, = replay_levels(market, case)["events"]
    assert event["publication_session"]["intraday"] == 99
    assert event["first_intraday_cross"]["date"] == "2010-01-04"
    assert event["first_close_cross"]["date"] == "2010-01-05"
    assert event["first_second_consecutive_close"]["date"] == "2010-01-06"
    assert event["observed_bars"] == 4
    assert event["most_extreme"]["date"] == "2010-01-06"
