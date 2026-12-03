from dataclasses import replace

import pytest

from elliott_wave.engine.analyzer import CandidateGenerator
from elliott_wave.engine.changes import compare_snapshots
from elliott_wave.engine.geometry import decorate, link_nested_candidates
from elliott_wave.engine.impulse_evidence import wave3_launch_evidence, wave5_truncation_evidence
from elliott_wave.engine.patterns import get_pattern
from test_structure_lifecycle import START, bars, candidate, points


@pytest.mark.parametrize("mirror", [False, True])
def test_breakout_retest_and_volume_are_observed_on_distinct_bars(mirror):
    values = [100, 110, 104, 108, 113, 112]
    prices = [300 - value for value in values] if mirror else values
    market = bars(prices)
    market[1] = replace(market[1], volume=100)
    market[4] = replace(market[4], volume=260)
    market[5] = replace(market[5], high=191) if mirror else replace(market[5], low=109)
    turns = points(range(3), prices[:3])
    assert wave3_launch_evidence(turns, market[:4])["status"] == "waiting"
    breakout = wave3_launch_evidence(turns, market[:5])
    assert breakout["status"] == "breakout" and breakout["retest"] is None
    assert breakout["breakout"]["volume_to_wave1_median"] == pytest.approx(2.6)
    later = wave3_launch_evidence(turns, market)
    assert later["status"] == "retest_held"
    assert later["retest"]["available_at"] == market[5].to_dict()["end_time"]
    market[5] = replace(market[5], close=191 if mirror else 109)
    assert wave3_launch_evidence(turns, market)["status"] == "closed_back_inside"


def test_wave2_that_is_breached_before_launch_stays_open_for_recount():
    values = [100, 110, 104, 102, 118]
    market = bars(values)
    turns = points(range(3), values[:3])
    row = CandidateGenerator([get_pattern("impulse")]).generate(market, turns, "1d")[0]
    assert row.state == "developing" and row.count_evidence["needs_recount"]
    assert row.invalidation["price"] == 100
    launch = row.count_evidence["wave3_launch"]
    assert launch["status"] == "wave2_endpoint_recheck" and launch["breakout"] is None
    assert row.forming_point is None and not row.projections


def test_wave2_prefix_advances_to_wave3_during_replay():
    values = [100, 110, 104, 124]
    market = bars(values)
    turns = points(range(4), values)
    generator = CandidateGenerator([get_pattern("impulse")])
    first = generator.generate(market[:3], turns[:3], "1d")[0]
    next_row = next(c for c in generator.generate(market, turns, "1d") if len(c.pivots) == 4)
    assert first.stage == "已观察至 2，待 3"
    assert first.candidate_id in next_row.supersedes_candidate_ids
    assert next_row.count_evidence["wave3_launch"]["breakout"]["volume_to_wave1_median"] is None
    assert not any(row.candidate_id == first.candidate_id for row in generator.generate(market, turns, "1d"))
    def snapshot(row):
        return {"analysis_id": row.candidate_id, "symbol": "TEST", "interval": "1d",
                "as_of": row.end.isoformat(), "candidates": [row.to_dict()]}
    replay = compare_snapshots(snapshot(first), snapshot(next_row))
    assert replay["same_hypothesis"] and "同一路径继续延伸" in replay["observed_changes"]


def test_truncated_fifth_needs_five_swing_child_with_matching_endpoints():
    prices = [100, 110, 105, 150, 120, 126, 123, 135, 131, 140, 143]
    market = bars(prices)
    parent = candidate("impulse", [0, 1, 2, 3, 4, 9], [100, 110, 105, 150, 120, 140])
    decorate(parent, market)
    assert parent.count_evidence["wave5_truncation"]["subwaves"] == "unverified"
    assert parent.count_evidence["wave5_truncation"]["followup"] == "original_trend_extended"
    short_child = candidate("zigzag", [4, 5, 6, 9], [120, 126, 123, 140])
    child = candidate("impulse", [4, 5, 6, 7, 8, 9], [120, 126, 123, 135, 131, 140])
    link_nested_candidates([parent, short_child])
    assert parent.count_evidence["wave5_truncation"]["subwaves"] == "unverified"
    link_nested_candidates([parent, short_child, child])
    assert parent.count_evidence["wave5_truncation"]["child_id"] == child.candidate_id
    assert parent.rule.status == "provisional"
    market[-1] = bars([*prices[:-1], 118])[-1]
    assert wave5_truncation_evidence(parent.pivots, market)["followup"] == "countertrend_beyond_wave4"
