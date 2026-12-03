from dataclasses import replace
from datetime import datetime
import math
import sqlite3

import pytest

from elliott_wave.engine.analyzer import CandidateGenerator, ElliottAnalyzer
from elliott_wave.engine.changes import compare_snapshots
from elliott_wave.engine.constrained import generate_constrained_branches
from elliott_wave.engine.features import choose_price_scale, extract_feature_vector
from elliott_wave.engine.geometry import decorate
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.services import WorkbenchService
from elliott_wave.storage.sqlite import SQLiteStore
from test_structure_lifecycle import bars, candidate, points


SYMBOL = "TEST"
SOURCE = "fixture:structure"


def locked_plan(family, anchors):
    return {
        "plan_id": "locked", "plan_version": 1, "annotation_id": "manual",
        "pattern_type": family, "symbol": SYMBOL, "interval": "1d", "source": SOURCE,
        "anchor_points": [point.to_dict() for point in anchors],
    }


def search(market, vertices, plan, include_in_progress=True, maximum=30):
    return generate_constrained_branches(
        market, {"fixture": vertices}, plan, market[-1].end_time, CandidateGenerator(),
        "fibonacci", "bars", "arithmetic", include_in_progress, maximum,
    )


def test_top_one_returns_a_finished_extension_when_the_open_root_is_hidden():
    prices = [100, 110, 105, 130, 120, 145]
    turning = points(range(len(prices)), prices)
    locked = locked_plan("impulse", turning[:3])
    candidates, state = search(bars(prices), turning, locked, include_in_progress=False, maximum=1)
    assert state["branch_count"] == len(candidates) == 1
    assert candidates[0].anchor_constraint["branch_role"] == "locked_extension"
    assert [(point.timestamp, point.price) for point in candidates[0].pivots] == [
        (point.timestamp, point.price) for point in turning
    ]
    assert len(state["branch_tree"]["nodes"]) == len(turning)
    assert len(state["branch_tree"]["edges"]) == len(turning) - 1


def test_beyond_wave_five_keeps_completed_count_and_expanded_flat_alternate():
    prices = [100, 110, 105, 130, 120, 145, 132, 148, 127]
    turning = points(range(len(prices)), prices)
    locked = locked_plan("impulse", turning[:6])
    candidates, state = search(bars(prices), turning, locked)
    assert state["status"] == "active"
    assert candidates[0].anchor_constraint["branch_role"] == "locked_prefix"
    assert any(
        row.pattern_type == "flat" and row.state == "complete"
        and [p.price for p in row.pivots] == prices[5:]
        for row in candidates if row.anchor_constraint["branch_role"] == "post_impulse_correction"
    )


@pytest.mark.parametrize("sign", (1, -1))
def test_later_boundary_preserves_an_already_observed_completion(sign):
    prices = [sign * price for price in (100, 110, 105, 130, 120, 145, 100)]
    turning = points(range(len(prices)), prices)
    locked = locked_plan("impulse", turning[:3])
    available, state = search(bars(prices), turning, locked)
    assert state["status"] == "completion_before_breach"
    assert {row.anchor_constraint["branch_role"] for row in available} == {"locked_prefix", "locked_extension"}
    no_completion, invalid = search(bars([*prices[:3], prices[-1]]), turning[:3], locked)
    assert invalid["status"] == "invalidated"
    assert invalid["breached_at"] is not None
    assert no_completion == []


def service_fixture(tmp_path):
    path = tmp_path / "波浪 数据.sqlite3"
    market = bars([110] * 10 + [100, 110, 105, 130, 120, 145, 138, 142])
    service = WorkbenchService(SQLiteStore(path), None)
    service.store.save_bars(SYMBOL, market)
    base = service.analyze(SYMBOL, "1d", SOURCE, 100, as_of=market[-1].end_time)
    corrected = [{"index": i, "price": market[i].close} for i in (10, 11, 12)]
    return path, service, market, base, corrected


def test_replay_uses_frozen_plan_without_leaking_later_locks_or_unlocks(tmp_path):
    path, service, market, base, corrected = service_fixture(tmp_path)
    plan = service.manual_count(base["analysis_id"], "impulse", corrected, save=True, adopt=True)["adopted_plan"]
    plan_id = plan["plan_id"]
    restarted = WorkbenchService(SQLiteStore(path), None)
    selected = restarted.store.get_active_plan(SYMBOL, "1d", SOURCE)
    assert selected["plan_id"] == plan_id
    snapshot = restarted.analyze(SYMBOL, "1d", SOURCE, 100)
    assert snapshot["quality_summary"]["adopted_plan_state"]["plan_id"] == plan_id

    stranger = [replace(bar, source="fixture:other") for bar in market]
    restarted.store.save_bars(SYMBOL, stranger)
    with pytest.raises(ValueError, match="来源不一致"):
        restarted.analyze(SYMBOL, "1d", "fixture:other", 100, plan_id=plan_id)

    earlier = market[14].end_time
    assert restarted.replay(base["analysis_id"], earlier)["quality_summary"]["adopted_plan_state"] is None
    explicit = restarted.replay(base["analysis_id"], earlier, plan_id=plan_id)
    explicit_state = explicit["quality_summary"]["adopted_plan_state"]
    assert explicit_state["status"] == "not_yet_available"
    assert explicit_state["branch_tree"]["nodes"] == []
    assert not any(row.get("anchor_constraint") for row in explicit["candidates"])
    rewind = restarted.replay(snapshot["analysis_id"], market[-1].end_time)
    assert rewind["quality_summary"]["adopted_plan_state"]["status"] == "not_yet_available"

    restarted.store.unlock_plan(plan_id)
    restarted.store.unlock_plan(plan_id)
    assert restarted.analyze(SYMBOL, "1d", SOURCE, 100)["quality_summary"]["adopted_plan_state"] is None
    frozen = restarted.replay(snapshot["analysis_id"], datetime.fromisoformat(plan["created_at"]))
    assert frozen["quality_summary"]["adopted_plan_state"]["status"] == "active"
    events = restarted.store.list_plan_events(plan_id)
    assert [event["event_type"] for event in events] == ["unlocked", "adopted"]


def test_frozen_anchor_price_is_kept_when_data_changes_and_flagged_when_impossible(tmp_path):
    _, service, market, original, corrected = service_fixture(tmp_path)
    note = service.manual_count(original["analysis_id"], "impulse", corrected, save=True, adopt=True)
    plan_id = note["adopted_plan"]["plan_id"]
    service.store.save_bars(SYMBOL, [replace(market[10], volume=12)])
    revised = service.analyze(SYMBOL, "1d", SOURCE, 100)
    state = revised["quality_summary"]["adopted_plan_state"]
    assert state["status"] == "revised_compatible"
    assert [row["field"] for row in state["revisions"]] == ["volume"]
    assert state["branch_tree"]["nodes"][0]["price"] == 100
    service.store.record_plan_event(plan_id, "revision_detected", revised["analysis_id"], {"revisions": state["revisions"]})
    assert sum(row["event_type"] == "revision_detected" for row in service.store.list_plan_events(plan_id)) == 1

    service.store.save_bars(SYMBOL, [replace(market[10], open=103, high=104, low=102, close=103)])
    conflicting = service.analyze(SYMBOL, "1d", SOURCE, 100)["quality_summary"]["adopted_plan_state"]
    assert conflicting["status"] == "revision_conflict"
    assert conflicting["branch_count"] == 0


def test_failed_adoption_rolls_back_annotation_and_plan_supersession(tmp_path):
    path, service, _, base, corrected = service_fixture(tmp_path)
    first = service.manual_count(base["analysis_id"], "impulse", corrected, save=True, adopt=True)
    with sqlite3.connect(path) as conn:
        conn.executescript(
            "CREATE TRIGGER reject_adoption BEFORE INSERT ON plan_events "
            "WHEN NEW.event_type='adopted' BEGIN SELECT RAISE(ABORT, 'fixture failure'); END;"
        )
    with pytest.raises(sqlite3.IntegrityError, match="fixture failure"):
        service.manual_count(base["analysis_id"], "impulse", corrected, save=True, adopt=True)
    assert service.store.get_active_plan(SYMBOL, "1d", SOURCE)["plan_id"] == first["adopted_plan"]["plan_id"]
    assert len(service.store.list_annotations(base["analysis_id"])) == 1
    assert len(service.store.list_plans(SYMBOL, "1d", SOURCE)) == 1


def test_log_projection_and_scoring_use_multiplicative_amplitude():
    prices = [100, 200, 140, 280, 220]
    market = bars(prices)
    row = candidate("impulse", range(len(prices)), prices, partial=True)
    row.features = extract_feature_vector(row.pivots, "impulse", price_scale="log")
    decorate(row, market)
    one = next(option for option in row.projections if option["ratio"] == 1)
    assert one["price"] == pytest.approx(440)
    assert row.target_zone["price_min"] <= one["price"] <= row.target_zone["price_max"]
    assert row.target_zone["price_scale"] == "log"
    assert row.channels[0]["points"][0]["value"] == pytest.approx(140 * (140 / 220))
    ratio = next(item for item in row.features.measurements if item["relationship"] == "2/1")
    assert ratio["observed_ratio"] == pytest.approx(math.log(200 / 140) / math.log(200 / 100))
    assert choose_price_scale([90, 135], "auto") == "log"
    assert choose_price_scale([90, 134], "auto") == "arithmetic"
    assert choose_price_scale([0, 300], "log") == "arithmetic"


@pytest.mark.parametrize("sign", (1, -1))
def test_flat_threshold_and_c_wave_interior_are_mirrored(sign):
    flat = get_pattern("flat")
    below = [sign * price for price in (100, 80, 97.9, 78)]
    exact = [sign * price for price in (100, 80, 98, 78)]
    assert validate_candidate(flat, points(range(4), below)).status == "rejected"
    assert validate_candidate(flat, points(range(4), exact)).status != "rejected"
    inside = [sign * price for price in (100, 80, 98, 100, 78)]
    invalid = validate_candidate(flat, points([0, 1, 2, 4], exact), bars=bars(inside))
    assert "abc_c_interior_crosses_b_end" in invalid.reasons


def test_auto_scale_uses_only_bars_closed_at_the_observation():
    market = bars([100 + index for index in range(14)] + [200])
    analyzer = ElliottAnalyzer()
    early = analyzer.analyze(market, SYMBOL, "1d", "rev", as_of=market[-2].end_time, price_scale="auto")
    late = analyzer.analyze(market, SYMBOL, "1d", "rev", as_of=market[-1].end_time, price_scale="auto")
    assert early.quality_summary["analysis_config"]["effective_price_scale"] == "arithmetic"
    assert late.quality_summary["analysis_config"]["effective_price_scale"] == "log"


def test_switch_between_locked_branches_is_reported_as_a_different_path():
    def snapshot(label, end_price):
        pivots = points(range(4), [100, 110, 105, end_price])
        return {
            "analysis_id": label, "as_of": pivots[-1].available_at.isoformat(),
            "symbol": SYMBOL, "interval": "1d", "source": SOURCE, "pivot_scales": {},
            "candidates": [{"candidate_id": label, "state": "developing", "is_current": True,
                            "hypothesis_id": "same-family", "anchor_constraint": {"plan_id": "locked"},
                            "pivots": [point.to_dict() for point in pivots]}],
        }

    change = compare_snapshots(snapshot("first", 130), snapshot("second", 131))
    assert not change["same_hypothesis"]
    assert "首选替代路径更换" in change["observed_changes"]
