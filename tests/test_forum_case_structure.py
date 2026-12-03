from dataclasses import replace
from datetime import timedelta

import pytest

from elliott_wave.engine.analyzer import CandidateGenerator
from elliott_wave.engine.extensions import extension_allocations
from elliott_wave.engine.geometry import link_nested_candidates
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.reference_cases import audit_reference
from test_structure_lifecycle import START, bars, candidate, points
from test_wave_core_v3 import CASES


def test_only_position_four_supports_a_triangle_in_an_impulse():
    triangle = candidate("contracting_triangle", [6, 7, 8, 9, 10, 12], [130, 116, 125, 117, 123, 120])
    wave_four = candidate("impulse", [0, 2, 4, 6, 12, 15], [100, 110, 105, 130, 120, 145])
    wave_two = candidate("impulse", [1, 6, 12, 14, 16, 18], [100, 130, 120, 150, 140, 160])
    edges = link_nested_candidates([triangle, wave_four, wave_two])
    assert {edge["parent_id"] for edge in edges if edge["child_id"] == triangle.candidate_id} == {
        wave_four.candidate_id
    }
    context, = triangle.count_evidence["triangle_contexts"]
    assert (context["slot"], context["next_wave"], context["expected_exit"]) == ("4", "5", "up")


@pytest.mark.parametrize("mirror", [False, True])
def test_running_triangle_exit_counts_a_close_and_records_availability(mirror):
    prices = [100, 120, 98, 118, 100, 110, 110, 119]
    prices = [300-value for value in prices] if mirror else prices
    dated = bars(prices)
    dated[6] = replace(dated[6], low=90) if mirror else replace(dated[6], high=125)
    turns = points(range(6), prices[:6])
    turns[-1] = replace(turns[-1], available_at=dated[7].end_time)
    spec = get_pattern("contracting_triangle")
    engine = CandidateGenerator([spec])
    earlier = engine.generate(dated[:7], turns, "1d")[0]
    later = engine.generate(dated, turns, "1d")[0]
    assert earlier.count_evidence["triangle_exit"]["state"] == "watching"
    signal = later.count_evidence["triangle_exit"]
    assert signal["running"] and signal["state"] == "closed_outside"
    assert signal["breakout"]["direction"] == ("down" if mirror else "up")
    assert signal["breakout"]["available_at"] == dated[7].to_dict()["end_time"]


def test_all_three_extension_allocations_expose_point_and_percent_disagreement():
    # SSE 998–6124, with estimated windows for the four unlabeled internal dates.
    values = [998.23, 1223.56, 1067.41, 1678.60, 1512.52, 2994.28, 2541.52, 4335.96, 3563.54, 6124.04]
    result = extension_allocations(get_pattern("impulse"), points(range(10), values), bars(values))
    assert [row["wave"] for row in result] == [1, 3, 5]
    first, third, fifth = result
    assert "wave_3_is_shortest" in first["parent_rejections"]
    assert third["passes_both"] is True
    assert fifth["eligible"] and fifth["child_lengths"]["points_pass"]
    assert fifth["child_lengths"]["percent_pass"] is False and fifth["passes_both"] is False


@pytest.mark.parametrize("family, next_label", [("double_flat", "Y-C"), ("triple_zigzag", "Z-C")])
def test_combination_before_last_c_is_developing_with_same_hypothesis_as_complete(family, next_label):
    values = CASES[family]
    market, turns = bars(values), points(range(len(values)), values)
    engine = CandidateGenerator([get_pattern(family)])
    pending = engine.generate(market[:-1], turns[:-1], "1d")[0]
    final = engine.generate(market, turns, "1d")[0]
    assert pending.state == "developing" and pending.is_current
    assert pending.count_evidence["pending_component"]["next_label"] == next_label
    assert pending.pivots[-1].index == len(values)-4
    assert pending.components[-1]["labels"] == ["0", "A", "B"]
    assert len(pending.components[-1]["pivots"]) == 3
    assert final.state == "complete" and len(final.components[-1]["pivots"]) == 4
    assert pending.hypothesis_id == final.hypothesis_id
    assert pending.candidate_id in final.supersedes_candidate_ids


def test_reference_windows_require_complete_bars_before_global_cutoff():
    market = bars([100, 120, 108, 130])
    spec = {
        "id":"fixture", "source":"test", "symbol":"000001.SH", "source_basis":"fixture",
        "as_of":(START + timedelta(days=3)).isoformat(),
        "sections":[{"id":"Y", "purpose":"ABC analysis", "families":["zigzag"], "missing_next":"Y-C",
                     "anchors":[{"label":"0", "kind":"low", "date":"2024-01-02", "price":99.9},
                                {"label":"A", "kind":"high", "date":"2024-01-03", "price":120.1},
                                {"label":"B", "kind":"low", "date":"2024-01-04", "price":107.9}]}],
    }
    report = audit_reference(spec, market, START + timedelta(days=2))
    section, = report["sections"]
    assert report["market_bars"] == 2 and len(section["rule_cases"]) == 0
    assert section["anchors"][-1]["status"] == "no_completed_match"
    latest = audit_reference(spec, market)
    section, = latest["sections"]
    assert latest["market_bars"] == 3 and section["missing_next"] == "Y-C"
    assert section["rule_cases"][0]["status"] == "provisional"
