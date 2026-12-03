from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import math

import pytest

from elliott_wave.engine.timeframes import compare_timeframes
from elliott_wave.models import OHLCVBar
from elliott_wave.services import WorkbenchService
from elliott_wave.storage.sqlite import SQLiteStore


START = datetime(2024, 1, 2, tzinfo=timezone.utc)


def paired_market():
    fine = []
    for i in range(120 * 6):
        price = 2000 + 30 * math.sin(i / 6) + 10 * math.sin(i / 17)
        fine.append(OHLCVBar(START + timedelta(hours=4*i), price, price+2, price-2, price,
                             100, "4h", "csv:gold.csv", "GCZ4"))
    daily = [OHLCVBar(chunk[0].timestamp, chunk[0].open, max(b.high for b in chunk),
                       min(b.low for b in chunk), chunk[-1].close, sum(b.volume for b in chunk),
                       "1d", "csv:gold.csv", "GCZ4") for chunk in (fine[i:i+6] for i in range(0, len(fine), 6))]
    return daily, fine


def service_with_pair(tmp_path):
    daily, fine = paired_market()
    store = SQLiteStore(tmp_path / "timeframes.db")
    store.save_bars("GC", daily)
    store.save_bars("GC", fine)
    service = WorkbenchService(store, None)
    base = service.analyze("GC", "1d", "csv:gold.csv", 60, "fractal", (1, 3), daily[59].end_time,
                           include_in_progress=False, leading_convention="53535")
    return service, base, fine


def test_same_cutoff_settings_no_future_bars_and_immutable_reuse(tmp_path):
    service, base, fine = service_with_pair(tmp_path)
    # Starts before cutoff, but ends after it: must not enter the linked analysis.
    unfinished = replace(fine[359], timestamp=fine[359].timestamp + timedelta(hours=2))
    service.store.save_bars("GC", [unfinished])
    result = service.related_timeframe(base["analysis_id"], "4h", 1000)
    linked = result["snapshot"]
    assert linked["as_of"] == base["as_of"]
    assert linked["source"] == base["source"] and linked["symbol"] == base["symbol"]
    assert len(linked["bars"]) == 360
    assert all(datetime.fromisoformat(bar["end_time"].replace("Z", "+00:00")) <= fine[359].end_time for bar in linked["bars"])
    config = linked["quality_summary"]["analysis_config"]
    assert config["pivot_method"] == "fractal" and config["pivot_windows"] == [1, 3]
    assert not config["include_in_progress"] and config["leading_convention"] == "53535"
    assert result["comparison"]["shared_window"]
    service.store.save_bars("GC", [replace(fine[350], open=3000, high=3002, low=2998, close=3000)])
    reused = service.related_timeframe(base["analysis_id"], "4h", 1000)
    assert reused["reused_frozen_link"]
    assert reused["snapshot"] == linked and reused["comparison"] == result["comparison"]
    assert service.store.get_snapshot(base["analysis_id"]) == base
    different_request = service.related_timeframe(base["analysis_id"], "4h", 999)
    assert different_request["snapshot"]["analysis_id"] != linked["analysis_id"]


@pytest.mark.parametrize("wrong_symbol,wrong_source", [("OTHER", "csv:gold.csv"), ("GC", "yahoo:GC=F")])
def test_missing_target_never_substitutes_another_symbol_or_source(tmp_path, wrong_symbol, wrong_source):
    daily, fine = paired_market()
    store = SQLiteStore(tmp_path / "missing.db")
    store.save_bars("GC", daily)
    store.save_bars(wrong_symbol, [replace(bar, source=wrong_source) for bar in fine])
    service = WorkbenchService(store, None)
    base = service.analyze("GC", "1d", daily[0].source, 60)
    with pytest.raises(ValueError, match="同来源4h对照不可用"):
        service.related_timeframe(base["analysis_id"], "4h")


def endpoint_snapshots():
    daily, fine = paired_market()
    prices = [100, 110, 105, 125, 115, 130]

    def point(timestamp, price, kind):
        return {"timestamp": timestamp.isoformat().replace("+00:00", "Z"), "price": price, "kind": kind}

    def candidate(identifier, family, points):
        return {"candidate_id": identifier, "pattern_type": family, "pivots": points,
                "features": {"score": 80}, "state": "complete", "rule": {"status": "provisional"}}

    parent = candidate("parent", "impulse", [point(daily[i].timestamp, price, "high" if i % 2 else "low") for i, price in enumerate(prices)])
    child_times = [START+timedelta(hours=h) for h in (4, 8, 12, 16, 20, 28)]
    child = candidate("child", "impulse", [point(stamp, price, "high" if i % 2 else "low") for i, (stamp, price) in enumerate(zip(child_times, [100, 104, 102, 108, 106, 110]))])
    coarse = {"analysis_id": "daily", "symbol": "GC", "source": "csv:gold.csv", "interval": "1d",
              "as_of": daily[7].to_dict()["end_time"], "bars": [b.to_dict() for b in daily[:8]], "candidates": [parent]}
    small = {**coarse, "analysis_id": "four-hour", "interval": "4h", "bars": [b.to_dict() for b in fine[:48]], "candidates": [child]}
    return coarse, small


def test_precise_cross_period_endpoint_support_is_not_strict_proof():
    coarse, fine = endpoint_snapshots()
    result = compare_timeframes(coarse, fine)
    assert len(result["edges"]) == 1
    assert result["edges"][0]["leg"] == 1
    assert result["parents"][0]["supported_legs"] == 1
    assert not result["strict_internal_rules_verified"]
    assert not result["vendor_historical_revision_verified"]
    assert compare_timeframes(fine, coarse) == result


@pytest.mark.parametrize("mismatch", ["price", "kind", "offset", "contract", "straddling_bar"])
def test_date_or_price_similarity_alone_cannot_connect_anchors(mismatch):
    coarse, fine = endpoint_snapshots()
    anchor = fine["candidates"][0]["pivots"][0]
    if mismatch == "price":
        anchor["price"] += 0.01
    elif mismatch == "kind":
        anchor["kind"] = "high"
    elif mismatch == "offset":
        fine["bars"][1]["adjustment"] = 1
    elif mismatch == "contract":
        fine["bars"][1]["contract_id"] = "GCG5"
    else:
        anchor["timestamp"] = (START + timedelta(hours=23)).isoformat()
        fine["bars"][1]["timestamp"] = anchor["timestamp"]
        fine["bars"][1]["end_time"] = (START + timedelta(hours=27)).isoformat()
    assert compare_timeframes(coarse, fine)["edges"] == []


def test_wave_three_does_not_accept_diagonal_from_smaller_timeframe():
    coarse, fine = endpoint_snapshots()
    child = fine["candidates"][0]
    for pivot in child["pivots"]:
        pivot["timestamp"] = (datetime.fromisoformat(pivot["timestamp"].replace("Z", "+00:00")) + timedelta(days=2)).isoformat()
    child["pivots"][0]["price"], child["pivots"][-1]["price"] = 105, 125
    child["pattern_type"] = "ending_diagonal"
    assert compare_timeframes(coarse, fine)["edges"] == []
    child["pattern_type"] = "impulse"
    assert compare_timeframes(coarse, fine)["edges"][0]["leg"] == 3


def test_nonoverlapping_windows_are_explicit_and_never_mapped():
    coarse, fine = endpoint_snapshots()
    fine["bars"] = fine["bars"][:6]
    coarse["bars"] = coarse["bars"][3:]
    result = compare_timeframes(coarse, fine)
    assert result["shared_window"] is None and result["edges"] == []


def test_timeframe_http_contract_and_errors(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from elliott_wave import api

    service, base, _ = service_with_pair(tmp_path)
    monkeypatch.setattr(api, "service", service)
    with TestClient(api.app) as client:
        url = f"/api/analysis/{base['analysis_id']}/timeframes"
        result = client.post(url, json={"interval": "4h", "limit": 500})
        assert result.status_code == 200, result.text
        assert result.json()["snapshot"]["as_of"] == base["as_of"]
        assert client.post(url, json={"interval": "1d"}).status_code == 422
        assert client.post(url, json={"interval": "5m"}).status_code == 422
        assert client.post(url, json={"interval": "4h", "limit": 11}).status_code == 422
        assert client.post("/api/analysis/missing/timeframes", json={"interval": "4h"}).status_code == 404


@pytest.mark.parametrize("field,value", [("source", "other"), ("symbol", "OTHER"), ("as_of", "2024-02-01T00:00:00Z")])
def test_comparison_requires_identical_instrument_source_and_cutoff(field, value):
    coarse, fine = endpoint_snapshots()
    fine = deepcopy(fine)
    fine[field] = value
    with pytest.raises(ValueError):
        compare_timeframes(coarse, fine)
