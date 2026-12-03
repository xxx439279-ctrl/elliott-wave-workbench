from datetime import datetime, timezone

from elliott_wave.models import AnalysisSnapshot, OHLCVBar
from elliott_wave.storage.sqlite import SQLiteStore


def test_bar_upsert_snapshot_history_and_annotation(tmp_path):
    store = SQLiteStore(tmp_path / "test.sqlite3")
    sample = OHLCVBar(
        timestamp=datetime(2024, 1, 1, tzinfo=timezone.utc),
        open=10,
        high=12,
        low=9,
        close=11,
        volume=50,
        source="csv:sample.csv",
        contract_id="GCZ4",
    )
    assert store.save_bars("GC.v.0", [sample]) == 1
    assert store.save_bars("GC.v.0", [sample]) == 1
    result = store.get_bars("GC.v.0", "1d", source="csv:sample.csv")
    assert len(result) == 1
    assert result[0].contract_id == "GCZ4"

    snapshot = AnalysisSnapshot(
        analysis_id="analysis-1",
        symbol="GC.v.0",
        interval="1d",
        as_of=sample.timestamp,
        rules_version="rules-test",
        feature_version="features-test",
        data_revision="revision-1",
        source="csv:sample.csv",
    )
    store.save_snapshot(snapshot)
    assert store.get_snapshot("analysis-1")["source"] == "csv:sample.csv"
    assert store.list_history()[0]["analysis_id"] == "analysis-1"

    annotation = store.save_annotation(
        "analysis-1", "candidate-1", "corrected", "adjusted pivot", {"pivots": [{"price": 11}]}
    )
    saved_annotations = store.list_annotations("analysis-1")
    assert saved_annotations[0]["annotation_id"] == annotation["annotation_id"]
    assert saved_annotations[0]["corrected_payload"] == {"pivots": [{"price": 11}]}
