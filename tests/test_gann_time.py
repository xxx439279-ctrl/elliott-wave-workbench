from dataclasses import replace
from datetime import datetime, timedelta, timezone
import math

import pytest

from elliott_wave.engine._vendor.gann_square import get_date_from_pos, get_number_by_pos
from elliott_wave.engine.analyzer import CandidateGenerator
from elliott_wave.engine.features import extract_feature_vector
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.time_models import gann_time_references
from elliott_wave.models import OHLCVBar, Pivot
from elliott_wave.services import WorkbenchService
from elliott_wave.storage.sqlite import SQLiteStore


START = datetime(2024, 1, 2, tzinfo=timezone.utc)


def points(prices=(100, 90, 96, 80), days=30, index_step=10):
    first_up = prices[1] > prices[0]
    return [Pivot(i*index_step, START+timedelta(days=i*days), price,
                  "high" if (i % 2 == 1) == first_up else "low", True,
                  START+timedelta(days=i*days+1), START+timedelta(days=i*days+1))
            for i, price in enumerate(prices)]


@pytest.mark.parametrize("x,y,expected", [(0, 0, 1), (0, 1, 4), (1, 2, 16), (3, 3, 37),
                                         (-7, 7, 183), (0, -3, 46), (-2, -2, 25), (-5, -9, 357)])
def test_reused_square_matches_upstream_known_cells(x, y, expected):
    assert get_number_by_pos(x, y) == expected


def test_square_grid_is_unique_and_origin_date_has_no_off_by_one():
    values = {get_number_by_pos(x, y) for x in range(-5, 6) for y in range(-5, 6)}
    assert values == set(range(1, 122))
    assert get_date_from_pos(0, 0, START) == START
    assert get_date_from_pos(0, 1, START) == START+timedelta(days=3)
    assert get_date_from_pos(-2, -2, START) == START+timedelta(days=24)


def test_absolute_cycle_changes_gann_ranking_but_not_fibonacci_ratios():
    aligned, off_cycle = points(days=30), points(days=37)
    gann = extract_feature_vector(aligned, "zigzag", "gann")
    changed = extract_feature_vector(off_cycle, "zigzag", "gann")
    assert gann.time_models["gann"]["cycle_fit"] == 1
    assert gann.time_score > changed.time_score and gann.score > changed.score
    assert gann.space_score == changed.space_score
    fib = extract_feature_vector(aligned, "zigzag", "fibonacci")
    fib_changed = extract_feature_vector(off_cycle, "zigzag", "fibonacci")
    assert fib.time_score == fib_changed.time_score
    durations = [row for row in gann.measurements if row.get("measurement") == "duration"]
    assert all(row["observed_value"] == 30 and row["observed_ratio"] is None and row["unit"] == "calendar_days" for row in durations)


def test_hybrid_keeps_models_equal_within_the_fifty_percent_time_group():
    rows = points(days=37)
    fib = extract_feature_vector(rows, "zigzag", "fibonacci")
    gann = extract_feature_vector(rows, "zigzag", "gann")
    hybrid = extract_feature_vector(rows, "zigzag", "hybrid")
    assert hybrid.time_score == pytest.approx((fib.time_score+gann.time_score)/2)
    assert hybrid.score == 100*(0.5*hybrid.space_score+0.5*hybrid.time_score)
    assert hybrid.space_score == fib.space_score == gann.space_score
    assert hybrid.time_models["weights"] == {"fibonacci": 0.5, "gann": 0.5}


def test_calendar_and_bar_counts_are_distinct_measurements():
    rows = points(days=30, index_step=10)
    calendar = extract_feature_vector(rows, "zigzag", "gann", "calendar_days")
    bars = extract_feature_vector(rows, "zigzag", "gann", "bars")
    assert calendar.time_models["gann"]["cycle_fit"] > bars.time_models["gann"]["cycle_fit"]
    assert bars.time_models["basis"] == "bars"
    assert all(row["observed_value"] == 10 for row in bars.measurements if row.get("measurement") == "duration")


def test_only_future_references_and_no_fabricated_future_bar_timestamps():
    bars = [OHLCVBar(START+timedelta(days=i), 100, 101, 99, 100) for i in range(50)]
    candidate = type("Candidate", (), {"pivots": points(days=1, index_step=1)})()
    calendar = gann_time_references(candidate, bars, "hybrid", "calendar_days")
    assert calendar
    assert all(datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")) > bars[-1].end_time for row in calendar)
    square = [row for row in calendar if row["method"] == "gann_square9_north_axis"]
    assert square and all(row["offset"] == get_number_by_pos(*row["square_cell"])-1 for row in square)
    by_bars = gann_time_references(candidate, bars, "gann", "bars")
    assert by_bars and all(row["timestamp"] is None and row["target_index"] >= len(bars) and row["remaining_bars"] > 0 for row in by_bars)
    assert gann_time_references(candidate, bars, "fibonacci", "bars") == []


@pytest.mark.parametrize("model", ["fibonacci", "gann", "hybrid"])
def test_time_fit_cannot_rescue_failed_elliott_hard_rules(model):
    pivots = points([100, 110, 99, 125, 115, 130], index_step=1)
    bars = [OHLCVBar(p.timestamp, p.price, p.price+1, p.price-1, p.price) for p in pivots]
    result = CandidateGenerator([get_pattern("impulse")]).generate(bars, pivots, "1d", include_in_progress=False, time_model=model)
    assert result == []


def cached_service(tmp_path):
    store = SQLiteStore(tmp_path / "gann.db")
    daily = []
    fine = []
    for i in range(120):
        price = 2000+30*math.sin(i/3)+15*math.sin(i/11)+i*0.1
        bar = OHLCVBar(START+timedelta(days=i), price, price+2, price-2, price, 100, source="csv:gann.csv")
        daily.append(bar)
        fine.extend(replace(bar, timestamp=bar.timestamp+timedelta(hours=4*h), interval="4h") for h in range(6))
    store.save_bars("GC", daily)
    store.save_bars("GC", fine)
    return WorkbenchService(store, None), daily


def test_snapshot_manual_replay_and_link_preserve_selected_time_model(tmp_path):
    service, bars = cached_service(tmp_path)
    base = service.analyze("GC", "1d", "csv:gann.csv", 120, time_model="hybrid", time_basis="bars")
    assert base["candidates"]
    candidate = next(item for item in base["candidates"] if not item["components"])
    manual = service.manual_count(base["analysis_id"], candidate["pattern_type"],
                                   [{"index": p["index"], "price": p["price"], "kind": p["kind"]} for p in candidate["pivots"]])
    assert manual["features"]["time_models"]["selected"] == "hybrid"
    assert manual["features"]["time_models"]["basis"] == "bars"
    replay = service.replay(base["analysis_id"], bars[99].end_time)
    assert replay["quality_summary"]["analysis_config"]["time_model"] == "hybrid"
    assert replay["quality_summary"]["analysis_config"]["time_basis"] == "bars"
    assert len(replay["bars"]) == 100
    service.store.save_bars("GC", [replace(bars[90], open=3000, high=3002, low=2998, close=3000)])
    assert service.replay(base["analysis_id"], bars[99].end_time) == replay
    linked = service.related_timeframe(base["analysis_id"], "4h", 1000)["snapshot"]
    assert linked["quality_summary"]["analysis_config"]["time_model"] == "hybrid"
    assert linked["quality_summary"]["analysis_config"]["time_basis"] == "bars"
    pure = service.analyze("GC", "1d", "csv:gann.csv", 120, time_model="fibonacci")
    assert pure["analysis_id"] != base["analysis_id"]


def test_http_time_options_and_replay_inheritance(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from elliott_wave import api

    service, _ = cached_service(tmp_path)
    monkeypatch.setattr(api, "service", service)
    with TestClient(api.app) as client:
        body = {"symbol": "GC", "source": "csv:gann.csv", "time_model": "gann", "time_basis": "bars"}
        response = client.post("/api/analysis", json=body)
        assert response.status_code == 200, response.text
        base = response.json()
        assert base["quality_summary"]["analysis_config"]["time_model"] == "gann"
        replay = client.post(f"/api/analysis/{base['analysis_id']}/replay", json={"as_of": base["as_of"]})
        assert replay.status_code == 200 and replay.json()["quality_summary"]["analysis_config"]["time_basis"] == "bars"
        assert client.post("/api/analysis", json={**body, "time_model": "unknown"}).status_code == 422
        assert client.post("/api/analysis", json={**body, "time_basis": "business_days"}).status_code == 422
