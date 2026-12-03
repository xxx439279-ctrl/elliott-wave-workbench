import math
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from elliott_wave.data.sessions import keep_completed_bars
from elliott_wave.engine.analyzer import ElliottAnalyzer
from elliott_wave.engine.pivots import ScipyExtremaDetector
from elliott_wave.models import OHLCVBar
from elliott_wave.models import Pivot
from elliott_wave.services import WorkbenchService
from elliott_wave.storage.sqlite import SQLiteStore


def sample_bars(count=180, source="csv:fixture.csv"):
    start = datetime(2024, 1, 2, tzinfo=timezone.utc)
    rows = []
    for index in range(count):
        close = 2000 + 12 * math.sin(index / 2) + 25 * math.sin(index / 11)
        rows.append(OHLCVBar(
            timestamp=start + timedelta(days=index), open=close,
            high=close + 1, low=close - 1, close=close,
            interval="1d", source=source, contract_id="DEMO",
        ))
    return rows


def test_scipy_pivot_waits_for_full_right_window_and_records_three_clocks():
    bars = sample_bars(5)
    bars = [replace(bar, open=price, high=price + 1, low=price - 1, close=price)
            for bar, price in zip(bars, [100, 102, 110, 103, 101])]
    detector = ScipyExtremaDetector(2)
    assert detector.detect(bars[:4]) == []
    pivot = detector.detect(bars)[0]
    assert pivot.index == 2
    assert pivot.timestamp == bars[2].timestamp
    assert pivot.confirmed_at == bars[4].end_time
    assert pivot.available_at == pivot.confirmed_at


def test_multiscale_as_of_does_not_use_future_bars_and_is_deterministic():
    bars = sample_bars()
    cutoff = bars[89].end_time
    analyzer = ElliottAnalyzer()
    full = analyzer.analyze(bars, "GC", "1d", "same-input-revision", as_of=cutoff)
    prefix = analyzer.analyze(bars[:90], "GC", "1d", "same-input-revision", as_of=cutoff)
    assert full.to_dict() == prefix.to_dict()
    assert set(full.pivot_scales) == {"window-2", "window-5", "window-13"}
    assert all(pivot.available_at <= cutoff for pivots in full.pivot_scales.values() for pivot in pivots)
    assert all(candidate.degree == "unassigned" for candidate in full.candidates)
    matrix = full.to_dict()["feature_matrix"]
    assert matrix["candidate_ids"]
    assert len(matrix["values"]) == len(matrix["candidate_ids"])
    assert all(len(row) == len(matrix["columns"]) == 4 for row in matrix["values"])


def test_configuration_is_part_of_snapshot_identity():
    analyzer, bars = ElliottAnalyzer(), sample_bars()
    first = analyzer.analyze(bars, "GC", "1d", "revision", pivot_windows=(2,))
    changed = analyzer.analyze(bars, "GC", "1d", "revision", pivot_windows=(5,))
    other_method = analyzer.analyze(bars, "GC", "1d", "revision", pivot_method="fractal", pivot_windows=(2,))
    assert len({first.analysis_id, changed.analysis_id, other_method.analysis_id}) == 3


def test_empty_candidate_result_keeps_matrix_contract():
    bars = [replace(bar, open=2000+i, high=2001+i, low=1999+i, close=2000+i)
            for i, bar in enumerate(sample_bars(30))]
    result = ElliottAnalyzer().analyze(bars, "GC", "1d", "revision").to_dict()
    assert result["candidates"] == []
    assert len(result["feature_matrix"]["columns"]) == 4
    assert result["feature_matrix"]["values"] == []


def test_custom_adapter_cannot_supply_pivots_with_unknown_availability():
    class UnavailableAdapter:
        def detect(self, bars):
            return [Pivot(1, bars[1].timestamp, bars[1].high, "high")]

    with pytest.raises(ValueError, match="unconfirmed or unavailable"):
        ElliottAnalyzer(UnavailableAdapter()).analyze(sample_bars(), "GC", "1d", "revision")


def test_historical_limit_is_applied_after_cutoff_and_freezes_candles(tmp_path):
    store = SQLiteStore(tmp_path / "cache.db")
    service = WorkbenchService(store, None)
    bars = sample_bars()
    store.save_bars("GC", bars)
    cutoff = bars[59].end_time
    snapshot = service.analyze("GC", "1d", bars[0].source, 30, as_of=cutoff)
    assert len(snapshot["bars"]) == 30
    assert snapshot["bars"][-1]["timestamp"] == bars[59].to_dict()["timestamp"]
    revised_bar = replace(bars[59], open=3000, high=3001, low=2999, close=3000)
    store.save_bars("GC", [revised_bar])
    assert store.get_snapshot(snapshot["analysis_id"]) == snapshot
    revised_snapshot = service.analyze("GC", "1d", bars[0].source, 30, as_of=cutoff)
    assert revised_snapshot["analysis_id"] != snapshot["analysis_id"]


def test_ambiguous_cache_sources_are_rejected(tmp_path):
    store = SQLiteStore(tmp_path / "cache.db")
    service = WorkbenchService(store, None)
    store.save_bars("GC", sample_bars(30))
    store.save_bars("GC", sample_bars(30, source="demo:synthetic"))
    with pytest.raises(ValueError, match="Select one data source"):
        service.analyze("GC", "1d", None, 100)


def test_daily_vendor_bar_is_not_complete_at_cme_close():
    # Monday UTC bar can include the next CME session after the daily break.
    bar = sample_bars(1)[0]
    assert keep_completed_bars([bar], bar.timestamp + timedelta(hours=23)) == []
    assert keep_completed_bars([bar], bar.end_time) == [bar]


def test_snapshot_payload_is_immutable_on_same_id(tmp_path):
    store = SQLiteStore(tmp_path / "cache.db")
    snapshot = ElliottAnalyzer().analyze(sample_bars(), "GC", "1d", "revision")
    store.save_snapshot(snapshot)
    original = store.get_snapshot(snapshot.analysis_id)
    snapshot.quality_summary["mutated"] = True
    store.save_snapshot(snapshot)
    assert store.get_snapshot(snapshot.analysis_id) == original


def test_http_analysis_history_and_annotation_round_trip(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from elliott_wave import config

    monkeypatch.setattr(config, "DEFAULT_DB_PATH", tmp_path / "api.db")
    from elliott_wave import api

    store = SQLiteStore(tmp_path / "api-test.db")
    monkeypatch.setattr(api, "store", store)
    monkeypatch.setattr(api, "service", WorkbenchService(store, None))
    store.save_bars("GC", sample_bars())
    with TestClient(api.app) as client:
        response = client.post("/api/analysis", json={"symbol": "GC", "source": "csv:fixture.csv", "pivot_windows": [2, 5]})
        assert response.status_code == 200, response.text
        snapshot = response.json()
        assert snapshot["bars"] and snapshot["candidates"]
        assert client.get(f"/api/analysis/{snapshot['analysis_id']}").json() == snapshot
        candidate_id = snapshot["candidates"][0]["candidate_id"]
        annotation = client.post(f"/api/analysis/{snapshot['analysis_id']}/annotations", json={
            "candidate_id": candidate_id, "verdict": "corrected",
            "corrected_payload": {"pivots": [{"price": 1990}]},
        })
        assert annotation.status_code == 200
        assert annotation.json()["corrected_payload"] == {"pivots": [{"price": 1990}]}
        invalid = client.post("/api/analysis", json={"pivot_windows": [0]})
        assert invalid.status_code == 422
