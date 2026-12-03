from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from elliott_wave.models import OHLCVBar
from elliott_wave.storage.sqlite import SQLiteStore


def _legacy_080_db(path):
    """Create a real 0.8.0 SQLite database using the exact 0.8.0 schema and sample rows."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE bars (
            symbol TEXT NOT NULL,
            interval TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            source TEXT NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume REAL NOT NULL,
            contract_id TEXT,
            quality_flags_json TEXT NOT NULL,
            adjustment REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (symbol, interval, timestamp, source)
        );
        CREATE INDEX idx_bars_lookup ON bars(symbol, interval, timestamp);
        CREATE TABLE analysis_snapshots (
            analysis_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            interval TEXT NOT NULL,
            as_of TEXT NOT NULL,
            data_revision TEXT NOT NULL,
            rules_version TEXT NOT NULL,
            feature_version TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_analysis_history ON analysis_snapshots(symbol, interval, created_at DESC);
        CREATE TABLE annotations (
            annotation_id TEXT PRIMARY KEY,
            analysis_id TEXT NOT NULL REFERENCES analysis_snapshots(analysis_id),
            candidate_id TEXT NOT NULL,
            verdict TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            corrected_payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE TABLE timeframe_links (
            base_analysis_id TEXT NOT NULL REFERENCES analysis_snapshots(analysis_id),
            target_interval TEXT NOT NULL,
            lookback INTEGER NOT NULL,
            related_analysis_id TEXT NOT NULL REFERENCES analysis_snapshots(analysis_id),
            comparison_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (base_analysis_id, target_interval, lookback)
        );
        """
    )
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT INTO bars VALUES ('GC.v.0','1d','2024-01-02T00:00:00+00:00','demo:synthetic',2000,2010,1990,2005,100,'DEMO','[]',0)"
    )
    conn.execute(
        "INSERT INTO analysis_snapshots VALUES ('snap080','GC.v.0','1d',?, 'rev1','elliott-structure-v4','v5',?,?)",
        (now, json.dumps({"analysis_id": "snap080", "symbol": "GC.v.0", "interval": "1d", "bars": []}), now),
    )
    conn.execute(
        "INSERT INTO annotations VALUES ('ann080','snap080','cand080','corrected','legacy note','{}',?)",
        (now,),
    )
    conn.commit()
    conn.close()


def test_fresh_migrations_and_rollback(tmp_path):
    db_path = tmp_path / "fresh.sqlite3"
    store = SQLiteStore(db_path)
    schema = store.get_schema_version()
    assert schema["applied"] == ["0001_initial_schema", "0002_adopted_plans"]
    assert schema["count"] == 2
    assert schema["latest"] == "0002_adopted_plans"

    rolled_back = store.rollback_last_migration()
    assert rolled_back == ["0002_adopted_plans"]
    assert store.get_schema_version()["latest"] == "0001_initial_schema"

    with sqlite3.connect(db_path) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "bars" in tables
        assert "adopted_plans" not in tables

    store.apply_pending_migrations()
    assert store.get_schema_version()["latest"] == "0002_adopted_plans"
    with sqlite3.connect(db_path) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert {"adopted_plans", "plan_events"}.issubset(tables)


def test_upgrade_legacy_080_database_preserves_data(tmp_path):
    db_path = tmp_path / "旧版 行情库.sqlite3"
    _legacy_080_db(db_path)

    store = SQLiteStore(db_path)
    assert store.get_schema_version()["applied"] == ["0001_initial_schema", "0002_adopted_plans"]
    bars = store.get_bars("GC.v.0", "1d", source="demo:synthetic")
    assert len(bars) == 1
    assert bars[0].close == 2005
    assert store.get_snapshot("snap080") is not None
    anns = store.list_annotations("snap080")
    assert len(anns) == 1 and anns[0]["annotation_id"] == "ann080"

    # Rollback 0002 keeps legacy 0.8.0 rows intact
    store.rollback_last_migration()
    assert len(store.list_annotations("snap080")) == 1
    store.apply_pending_migrations()


def test_adopted_plan_persistence_lifecycle(tmp_path):
    db_path = tmp_path / "plans.sqlite3"
    _legacy_080_db(db_path)
    store1 = SQLiteStore(db_path)

    anchors = [
        {"timestamp": "2024-01-02T00:00:00Z", "price": 1990.0, "kind": "low", "frozen_bar": {"low": 1990.0, "high": 2010.0}},
        {"timestamp": "2024-01-10T00:00:00Z", "price": 2090.0, "kind": "high", "frozen_bar": {"low": 2070.0, "high": 2090.0}},
    ]
    p1 = store1.adopt_plan("GC.v.0", "1d", "demo:synthetic", "ann080", "snap080", "impulse", anchors, note="v1")
    assert p1["plan_version"] == 1
    assert p1["status"] == "active"

    # Simulate restart by instantiating a brand new SQLiteStore
    store2 = SQLiteStore(db_path)
    restored = store2.get_active_plan("GC.v.0", "1d", "demo:synthetic")
    assert restored is not None
    assert restored["plan_id"] == p1["plan_id"]
    assert restored["annotation_id"] == "ann080"

    # Adopt v2 -> supersedes v1
    p2 = store2.adopt_plan("GC.v.0", "1d", "demo:synthetic", "ann080", "snap080", "impulse", anchors, note="v2")
    assert p2["plan_version"] == 2
    assert p2["status"] == "active"
    assert store2.get_plan(p1["plan_id"])["status"] == "superseded"

    # Unlock v2
    unlocked = store2.unlock_plan(p2["plan_id"], reason="user unlocked")
    assert unlocked["status"] == "unlocked"
    assert unlocked["unlock_reason"] == "user unlocked"
    assert store2.get_active_plan("GC.v.0", "1d", "demo:synthetic") is None

    events_p2 = store2.list_plan_events(p2["plan_id"])
    assert [e["event_type"] for e in events_p2] == ["unlocked", "adopted"]

    with pytest.raises(KeyError):
        store2.unlock_plan("nonexistent")
