from datetime import datetime, timedelta, timezone

import pytest

from elliott_wave.data.normalize import normalize_bars
from elliott_wave.engine.analyzer import ElliottAnalyzer
from elliott_wave.models import OHLCVBar
from elliott_wave.services import WorkbenchService
from elliott_wave.storage.sqlite import SQLiteStore


def intraday_bars():
    start = datetime(2024, 1, 8, tzinfo=timezone.utc)
    return [OHLCVBar(start+timedelta(hours=i), 2000, 2002, 1998, 2001, 100,
                     interval="1h", source="csv:missing.csv") for i in range(20)]


def test_known_exchange_session_gap_cannot_enter_analysis_scoring(tmp_path):
    complete = intraday_bars()
    gapped = complete[:7] + complete[8:]
    store = SQLiteStore(tmp_path / "quality.db")
    service = WorkbenchService(store, None)
    store.save_bars("GC", gapped)
    with pytest.raises(ValueError, match="缺失K线"):
        service.analyze("GC", "1h", "csv:missing.csv", 100)
    assert store.list_history() == []
    store.save_bars("GC", [complete[7]])
    assert len(service.analyze("GC", "1h", "csv:missing.csv", 100)["bars"]) == 20


def test_legacy_frozen_snapshot_with_known_gap_is_rejected_during_replay(tmp_path):
    complete = intraday_bars()
    normalized, report = normalize_bars(complete[:7] + complete[8:])
    assert report.gaps == 1
    # A legacy snapshot could have been created before this quality gate.
    snapshot = ElliottAnalyzer().analyze(normalized, "GC", "1h", report.revision, source="csv:missing.csv")
    store = SQLiteStore(tmp_path / "legacy.db")
    store.save_snapshot(snapshot)
    service = WorkbenchService(store, None)
    with pytest.raises(ValueError, match="无法进行可靠回放"):
        service.replay(snapshot.analysis_id, complete[-1].end_time)
    assert len(store.list_history()) == 1
