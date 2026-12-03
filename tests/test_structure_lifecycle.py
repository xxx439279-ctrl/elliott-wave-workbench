from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from elliott_wave.engine.analyzer import CandidateGenerator, ElliottAnalyzer
from elliott_wave.engine.features import extract_feature_vector
from elliott_wave.engine.geometry import LABELS, link_nested_candidates
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.models import OHLCVBar, Pivot, WaveCandidate


START = datetime(2024, 1, 2, tzinfo=timezone.utc)


def points(indices, prices):
    up = prices[1] > prices[0]
    return [Pivot(index, START+timedelta(days=index), price,
                  "high" if (order % 2 == 1) == up else "low", True,
                  START+timedelta(days=index+1), START+timedelta(days=index+1))
            for order, (index, price) in enumerate(zip(indices, prices))]


def bars(prices):
    return [OHLCVBar(START+timedelta(days=index), price, price+0.1, price-0.1, price,
                     interval="1d", source="fixture:structure") for index, price in enumerate(prices)]


def candidate(family, indices, prices, scale="window-2", partial=False):
    pivots = points(indices, prices)
    rule = validate_candidate(get_pattern(family), pivots, partial=partial)
    assert rule.status != "rejected", rule
    return WaveCandidate(CandidateGenerator._candidate_id(family, pivots, scale), family,
                         get_pattern(family).label_zh, "up" if prices[1] > prices[0] else "down",
                         pivots[0].timestamp, pivots[-1].timestamp, pivots,
                         extract_feature_vector(pivots), rule,
                         state="developing" if partial else "complete", scale=scale,
                         labels=LABELS[family][:len(pivots)])


def test_completed_impulse_supersedes_its_unfinished_prefixes():
    prices = [100, 110, 105, 125, 115, 130]
    generator = CandidateGenerator([get_pattern("impulse")])
    market, pivots = bars(prices), points(range(6), prices)
    earlier = generator.generate(market[:4], pivots[:4], "1d")
    middle = generator.generate(market[:5], pivots[:5], "1d")
    later = generator.generate(market, pivots, "1d")
    before = next(item for item in earlier if item.start == START)
    developing = next(item for item in middle if item.start == START)
    finished = next(item for item in later if item.start == START)
    assert [len(before.pivots), len(developing.pivots), len(finished.pivots)] == [4, 5, 6]
    assert len([item for item in later if item.start == START]) == 1
    assert before.hypothesis_id == developing.hypothesis_id == finished.hypothesis_id
    assert before.candidate_id in developing.supersedes_candidate_ids
    assert {before.candidate_id, developing.candidate_id} <= set(finished.supersedes_candidate_ids)
    assert before.state == "developing" and finished.state == "complete"


def test_completed_zigzag_is_not_left_as_failed_ab_prefix_after_later_reversal():
    prices = [100, 90, 96, 82, 120]
    market = bars(prices)
    pivots = points(range(4), prices[:4])
    generated = CandidateGenerator([get_pattern("zigzag")]).generate(market, pivots, "1d")
    same_path = [item for item in generated if item.start == START]
    assert len(same_path) == 1 and same_path[0].state == "complete"
    assert same_path[0].supersedes_candidate_ids


def test_confirmed_wave5_is_not_replaced_by_invalidated_prefixes_later():
    prices = [100, 110, 105, 125, 115, 130, 125, 90]
    result = CandidateGenerator([get_pattern("impulse")]).generate(bars(prices), points(range(6), prices[:6]), "1d")
    original = [item for item in result if item.start == START]
    assert len(original) == 1 and original[0].state == "complete"


def test_wave3_diagonal_cannot_support_a_normal_impulse():
    parent = candidate("impulse", [0,10,20,40,50,60], [100,110,105,132,120,140])
    diagonal = candidate("ending_diagonal", [20,24,28,32,36,40], [105,125,115,130,122,132])
    edges = link_nested_candidates([parent, diagonal])
    assert not [edge for edge in edges if edge["parent_id"] == parent.candidate_id]
    leg3 = parent.subdivision["legs"][2]
    assert leg3["expected_families"] == ["impulse"]
    assert leg3["result"] == "unknown" and diagonal.candidate_id in leg3["incompatible_child_ids"]
    valid = candidate("impulse", [20,24,28,32,36,40], [105,115,110,125,118,132])
    edges = link_nested_candidates([parent, diagonal, valid])
    assert next(edge for edge in edges if edge["parent_id"] == parent.candidate_id and edge["leg"] == 3)["child_id"] == valid.candidate_id


def test_ending_diagonal_uses_corrective_subwaves():
    parent = candidate("ending_diagonal", [0,10,20,30,40,50], [100,120,110,125,117,127])
    correction = candidate("zigzag", [0,3,6,10], [100,115,108,120])
    impulse = candidate("impulse", [0,2,4,6,8,10], [100,108,104,115,110,120])
    edges = link_nested_candidates([parent, correction, impulse])
    leg = next(edge for edge in edges if edge["parent_id"] == parent.candidate_id and edge["leg"] == 1)
    assert leg["child_id"] == correction.candidate_id
    assert parent.subdivision["grammar"] == "3-3-3-3-3"


def test_leading_diagonal_conventions_are_never_mixed():
    parent = candidate("leading_diagonal", [0,10,20,30,40,50], [100,120,110,125,117,127])
    correction = candidate("zigzag", [0,3,6,10], [100,115,108,120])
    impulse = candidate("impulse", [0,2,4,6,8,10], [100,108,104,115,110,120])
    first = link_nested_candidates([parent, correction, impulse], "33333")
    assert next(edge for edge in first if edge["parent_id"] == parent.candidate_id)["child_id"] == correction.candidate_id
    second = link_nested_candidates([parent, correction, impulse], "53535")
    assert next(edge for edge in second if edge["parent_id"] == parent.candidate_id)["child_id"] == impulse.candidate_id
    assert parent.subdivision["selected_convention"] == "53535"
    assert parent.subdivision["other_convention"]["grammar"] == "3-3-3-3-3"


def test_same_timestamp_with_different_price_does_not_establish_nesting():
    parent = candidate("impulse", [0,10,20,40,50,60], [100,110,105,132,120,140])
    child = candidate("impulse", [0,2,4,6,8,10], [100,104,102,107,105,109.9])
    assert link_nested_candidates([parent, child]) == []
    assert parent.subdivision["supported_legs"] == 0


def test_alternate_parents_are_retained_without_order_dependent_degree_labels():
    first = candidate("impulse", [0,10,20,40,50,60], [100,110,105,132,120,140])
    second = candidate("impulse", [0,10,20,40,50,60], [100,110,105,135,122,145])
    child = candidate("impulse", [0,2,4,6,8,10], [100,104,102,107,105,110])
    original = link_nested_candidates([first, second, child])
    expected = sorted([first.candidate_id, second.candidate_id])
    assert child.parent_ids == expected and child.degree == "sub"
    assert link_nested_candidates([child, second, first]) == original
    assert child.parent_ids == expected and child.parent_id == expected[0]


def test_full_endpoint_subdivision_cover_is_not_misrepresented_as_strict_proof():
    parent = candidate("impulse", [0,10,20,30,40,50], [100,110,105,132,120,140])
    children = []
    for leg, (start, end) in enumerate(zip(parent.pivots, parent.pivots[1:]), 1):
        if leg % 2:
            fractions, indices, family = [0,.4,.2,.7,.5,1], [start.index+i for i in [0,2,4,6,8,10]], "impulse"
        else:
            fractions, indices, family = [0,.6,.3,1], [start.index+i for i in [0,3,6,10]], "zigzag"
        values = [start.price+(end.price-start.price)*fraction for fraction in fractions]
        values[0], values[-1] = start.price, end.price
        children.append(candidate(family, indices, values))
    link_nested_candidates([parent, *children])
    assert parent.subdivision["status"] == "complete_endpoint_cover"
    assert parent.subdivision["supported_legs"] == 5
    assert parent.subdivision["strict_internal_rules_verified"] is False
    assert parent.rule.status == "provisional"
    assert next(check for check in parent.rule.checks if check["rule_id"] == "internal_subdivision")["result"] == "unknown"


@pytest.mark.parametrize("sign", [1,-1])
def test_observed_interior_breach_rejects_a_leg_even_when_endpoints_pass(sign):
    values = [100,105,110,107.5,105,115,125,120,115,122,130]
    if sign < 0:
        values = [300-value for value in values]
    market = bars(values)
    selected = points([0,2,4,6,8,10], [values[i] for i in [0,2,4,6,8,10]])
    if sign > 0:
        market[3] = replace(market[3], low=99)
    else:
        market[3] = replace(market[3], high=201)
    spec = get_pattern("impulse")
    assert validate_candidate(spec, selected).status == "provisional"
    result = validate_candidate(spec, selected, bars=market)
    assert result.status == "rejected" and "wave_2_interior_origin_breach" in result.reasons


@pytest.mark.parametrize("sign", [1,-1])
def test_forming_wave5_cannot_point_in_the_opposite_direction(sign):
    prices = [100,110,105,125,115,113]
    if sign < 0:
        prices = [300-price for price in prices]
    result = CandidateGenerator([get_pattern("impulse")]).generate(bars(prices), points(range(5), prices[:5]), "1d")
    assert next(item for item in result if len(item.pivots) == 5).forming_point is None


@pytest.mark.parametrize("problem", ["naive", "reversed_clock", "wrong_index", "price_outside_bar"])
def test_custom_pivot_adapter_rejects_inconsistent_observation_metadata(problem):
    market = bars([100,110,105,125,115,130])
    point = points([2,3], [105,125])[0]
    if problem == "naive":
        point = replace(point, available_at=point.available_at.replace(tzinfo=None))
    elif problem == "reversed_clock":
        point = replace(point, confirmed_at=point.timestamp-timedelta(seconds=1))
    elif problem == "wrong_index":
        point = replace(point, index=99)
    else:
        point = replace(point, price=9999)
    class Adapter:
        def detect(self, rows): return [point]
    with pytest.raises(ValueError, match="unconfirmed or unavailable"):
        ElliottAnalyzer(Adapter()).analyze(market, "GC", "1d", "revision")


def test_leading_convention_is_part_of_reproducible_analysis_identity():
    market = bars([100,110,105,125,115,130])
    analyzer = ElliottAnalyzer()
    first = analyzer.analyze(market,"GC","1d","revision",leading_convention="33333")
    second = analyzer.analyze(market,"GC","1d","revision",leading_convention="53535")
    assert first.analysis_id != second.analysis_id
    assert second.quality_summary["analysis_config"]["leading_convention"] == "53535"


def test_nested_payload_rank_matches_the_same_candidate_in_main_results():
    values = [150,130,140,120,135,127,142,120,130,100,105,108]
    market = bars(values)
    turns = points(range(10), values[:10])
    class Adapter:
        def detect(self, rows): return turns
    result = ElliottAnalyzer(Adapter()).analyze(market,"GC","1d","revision").to_dict()
    by_id = {item["candidate_id"]: item for item in result["candidates"]}
    assert result["wave_tree"]
    for edge in result["wave_tree"]:
        if edge["child_id"] in by_id:
            assert edge["child"] == by_id[edge["child_id"]]
        else:
            assert edge["child"]["rank"] == 0
