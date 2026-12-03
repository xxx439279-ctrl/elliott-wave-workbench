from dataclasses import replace
from datetime import date, datetime, timedelta
import math

import pytest

from elliott_wave.engine.count_study import (
    Analysis, check_wxy_followup, compare_reference, market_origin, nested_options, scan_market, turn_score,
)
from elliott_wave.engine.reference_cases import MARKET_TZ
from elliott_wave.models import OHLCVBar


def daily(prices):
    first = datetime(2010, 1, 1, tzinfo=MARKET_TZ)
    return [OHLCVBar(first+timedelta(days=i), price, price+0.2, price-0.2, price, 100.0,
                     source="fixture:index") for i, price in enumerate(prices)]


def fixture_market():
    prices = [140, 130, 115, 100, 103, 107, 110, 108, 105, 109, 120, 130, 127, 121, 119,
              126, 133, 140, 135, 130, 128, 132, 139, 147, 144, 139, 136, 134, 133, 135,
              136, 137, 134, 135]
    return daily(prices)


def test_frozen_scan_excludes_future_market_and_turn_confirmations():
    market = fixture_market()
    cutoff = market[-1].end_time
    extra = [replace(market[-1], timestamp=market[-1].timestamp+timedelta(days=1),
                     open=295, high=300, low=292, close=294)]
    settings = (date(2010, 1, 1), cutoff, "impulse")
    a = scan_market(market, *settings, limit=25)
    b = scan_market(market + extra, *settings, limit=25)
    assert a == b
    assert a["considered"] > 0
    assert all(datetime.fromisoformat(p["available_at"]) <= cutoff for p in a["turn_pool"])


def test_reference_review_cannot_use_changed_market_or_future_cutoff():
    market = fixture_market()
    cutoff = market[-1].end_time
    reference = {"as_of": cutoff.isoformat()}
    frozen = scan_market(market, date(2010, 1, 1), cutoff, "impulse", limit=1)
    revised = [replace(market[0], volume=900.0), *market[1:]]
    with pytest.raises(ValueError, match="same input"):
        compare_reference(frozen, reference, revised)
    with pytest.raises(ValueError, match="later than the reference"):
        compare_reference(frozen, {"as_of": market[-2].end_time.isoformat()}, market)


def test_envelope_requires_an_observed_turn_after_the_extreme():
    market = fixture_market()
    market[-1] = replace(market[-1], open=200, high=201, low=198, close=200)
    result = scan_market(market, date(2010, 1, 1), market[-1].end_time, "impulse", limit=2)
    assert result["status"] == "envelope_end_unconfirmed"
    assert result["candidates"] == []
    analysis = Analysis.from_bars(market)
    assert market_origin(analysis, "down") is None


def test_non_extreme_structural_turn_remains_a_soft_penalty():
    prices = [120, 116, 113, 110, 113, 118, 125, 122, 119, 121, 127, 130, 126, 123, 126, 132, 131, 129, 130]
    market = Analysis.from_bars(daily(prices))
    turns = {(turn.index, turn.kind): turn for turn in market.turns}
    points = [turns[(6, "high")], turns[(13, "low")], turns[(15, "high")]]
    # A later local low is a valid structural possibility even if a lower low occurred in the same move.
    result = turn_score(points, market)
    assert math.isclose(result["nearby_extreme_penalty"], (123-119)/(125.2-122.8))


def test_nested_grammar_accepts_one_pass_family_iterables():
    prices = [110, 105, 100, 110, 115, 120, 115, 112, 110, 115, 125, 130, 140, 138, 134]
    market = Analysis.from_bars(daily(prices))
    by_key = {(turn.index, turn.kind): turn for turn in market.turns}
    options = nested_options(market, (by_key[(2, "low")], by_key[(12, "high")]), iter(["zigzag"]))
    assert list(options) == ["zigzag"]
    assert [p["index"] for p in options["zigzag"]["points"]] == [2, 5, 8, 12]


def test_dual_scale_ranking_preserves_baseline_paths_and_reports_its_comparison():
    market = fixture_market()
    args = (market, date(2010, 1, 1), market[-1].end_time, "impulse")
    baseline = scan_market(*args, limit=500)
    dual = scan_market(*args, limit=500, ranking="dual-scale")
    original = [row["points"] for row in baseline["candidates"]]
    assert original
    assert baseline["considered"] == dual["considered"]
    assert sorted(row["baseline_rank"] for row in dual["candidates"]) == list(range(1, len(original)+1))
    statuses = {"pass": 0, "unknown": 1, "fail": 2}
    order = [statuses[row["dual_scale_evidence"]["status"]] for row in dual["candidates"]]
    assert order == sorted(order)
    assert all(row["points"] == original[row["baseline_rank"]-1] for row in dual["candidates"])

    hierarchy = scan_market(*args, limit=500, ranking="hierarchical")
    ordered = [(statuses[row["dual_scale_evidence"]["status"]], -len(row["supported_parent_legs"]))
               for row in hierarchy["candidates"]]
    assert ordered == sorted(ordered)
    assert all(set(row["supported_parent_legs"]) <= set("12345") for row in hierarchy["candidates"])
    assert all(row["points"] == original[row["baseline_rank"]-1] for row in hierarchy["candidates"])


def test_followup_distinguishes_low_and_close_crosses_without_loading_future_bars():
    history = fixture_market()
    start = history[-1].end_time
    raw = daily([120] * 34)
    later = [replace(bar, timestamp=start+timedelta(days=index)) for index, bar in enumerate(raw)]
    later[2] = replace(later[2], low=99)
    later[33] = replace(later[33], low=94, close=95)
    cutoff = later[-2].end_time
    frozen = scan_market(history, date(2010, 1, 1), start, "wxy")
    frozen["candidates"] = [{
        "roles": {"X": {"points": [{"price": 100}]}, "Y": {"points": [{"price": 100}, {"price": 130}]}}
    }]
    result = check_wxy_followup(frozen, history + later, start, cutoff)
    assert result["bars"] == 33
    assert result["first_adverse_intraday_cross"]["price"] == 99
    assert result["adverse_extreme"]["price"] == 99
    assert result["first_adverse_close_cross"] is None
    assert result["completion_status"] == "unverified_without_c_structure"
