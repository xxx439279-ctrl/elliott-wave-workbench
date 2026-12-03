from datetime import datetime, timedelta, timezone
import math

from elliott_wave.models import OHLCVBar
from elliott_wave.services import WorkbenchService
from elliott_wave.storage.sqlite import SQLiteStore
from elliott_wave.engine.analyzer import ElliottAnalyzer
import pytest


def test_origin_prevents_rolling_left_boundary_and_survives_replay(tmp_path):
    origin = datetime(2024, 1, 1, tzinfo=timezone.utc)
    bars = []
    for i in range(100):
        price = 2000+20*math.sin(i/3)
        bars.append(OHLCVBar(origin+timedelta(days=i), price, price+1, price-1, price, source="csv:origin"))
    store = SQLiteStore(tmp_path/"origin.db")
    store.save_bars("GC", bars)
    service = WorkbenchService(store, None)
    first = service.analyze("GC", "1d", "csv:origin", 20, pivot_method="stable", as_of=bars[89].end_time, history_start=origin)
    second = service.analyze("GC", "1d", "csv:origin", 20, pivot_method="stable", as_of=bars[90].end_time, history_start=origin)
    assert len(first["bars"]) == 90 and len(second["bars"]) == 91
    assert first["bars"][0] == second["bars"][0]
    for scale, old in first["pivot_scales"].items():
        assert second["pivot_scales"][scale][:len(old)] == old
    replay = service.replay(second["analysis_id"], bars[89].end_time, pivot_method="stable")
    assert replay == first


def test_direct_engine_respects_origin_and_rejects_ambiguous_clock():
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    bars = [OHLCVBar(start+timedelta(days=i), 100, 101, 99, 100) for i in range(50)]
    engine = ElliottAnalyzer()
    result = engine.analyze(bars, "GC", "1d", "fixture", history_start=bars[10].timestamp)
    assert len(result.bars) == 40 and result.bars[0] == bars[10]
    with pytest.raises(ValueError, match="时区"):
        engine.analyze(bars, "GC", "1d", "fixture", history_start=start.replace(tzinfo=None))
