from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from yoyo import get_backend, read_migrations

from elliott_wave.models import AnalysisSnapshot, OHLCVBar

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
PLAN_VISIBLE_STATUSES = ("active", "invalidated")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SQLiteStore:
    def list_series(self):
        with self._connect() as connection:
            rows = connection.execute("SELECT symbol, interval, source, COUNT(*) AS count, MIN(timestamp) AS start, MAX(timestamp) AS end FROM bars GROUP BY symbol, interval, source ORDER BY MAX(timestamp) DESC").fetchall()
        return [dict(row) for row in rows]

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    # ------------------------------------------------------------------ migrations
    def _backend(self):
        return get_backend("sqlite:///" + self.path.resolve().as_posix())

    def _initialize(self) -> None:
        """Apply explicit, versioned migrations (yoyo-migrations, Apache-2.0)."""
        backend = self._backend()
        try:
            migrations = read_migrations(str(MIGRATIONS_DIR))
            with backend.lock():
                backend.apply_migrations(backend.to_apply(migrations))
        finally:
            backend.connection.close()

    def get_schema_version(self) -> dict[str, Any]:
        with self._connect() as connection:
            try:
                rows = connection.execute(
                    "SELECT migration_id, applied_at_utc FROM _yoyo_migration ORDER BY applied_at_utc, migration_id"
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
        applied = [row["migration_id"] for row in rows]
        return {"applied": applied, "count": len(applied), "latest": applied[-1] if applied else None}

    def rollback_last_migration(self) -> list[str]:
        backend = self._backend()
        try:
            migrations = read_migrations(str(MIGRATIONS_DIR))
            with backend.lock():
                batch = list(backend.to_rollback(migrations))[:1]
                backend.rollback_migrations(batch)
            return [migration.id for migration in batch]
        finally:
            backend.connection.close()

    def apply_pending_migrations(self) -> None:
        self._initialize()

    # ------------------------------------------------------------------ bars
    def save_bars(self, symbol: str, bars: list[OHLCVBar]) -> int:
        rows = [
            (
                symbol,
                bar.interval,
                bar.timestamp.astimezone(timezone.utc).isoformat(),
                bar.source,
                bar.open,
                bar.high,
                bar.low,
                bar.close,
                bar.volume,
                bar.contract_id,
                json.dumps(list(bar.quality_flags)),
                bar.adjustment,
            )
            for bar in bars
        ]
        if not rows:
            return 0
        with self._connect() as connection:
            connection.executemany(
                """
                INSERT INTO bars (
                    symbol, interval, timestamp, source, open, high, low, close,
                    volume, contract_id, quality_flags_json, adjustment
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, interval, timestamp, source) DO UPDATE SET
                    open=excluded.open, high=excluded.high, low=excluded.low,
                    close=excluded.close, volume=excluded.volume,
                    contract_id=excluded.contract_id,
                    quality_flags_json=excluded.quality_flags_json,
                    adjustment=excluded.adjustment
                """,
                rows,
            )
        return len(rows)

    def get_bars(
        self,
        symbol: str,
        interval: str,
        limit: int = 5000,
        source: str | None = None,
        before: datetime | None = None,
        after: datetime | None = None,
    ) -> list[OHLCVBar]:
        query = "SELECT * FROM bars WHERE symbol=? AND interval=?"
        args: list[Any] = [symbol, interval]
        if source:
            query += " AND source = ?"
            args.append(source)
        if before is not None:
            query += " AND timestamp < ?"
            args.append(before.astimezone(timezone.utc).isoformat())
        if after is not None:
            query += " AND timestamp >= ?"
            args.append(after.astimezone(timezone.utc).isoformat())
        query += " ORDER BY timestamp " + ("ASC" if after is not None else "DESC") + " LIMIT ?"
        args.append(max(1, min(limit, 20000)))
        with self._connect() as connection:
            rows = connection.execute(query, args).fetchall()
        rows = list(rows) if after is not None else list(reversed(rows))
        return [
            OHLCVBar(
                timestamp=datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")),
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                volume=row["volume"],
                interval=row["interval"],
                source=row["source"],
                contract_id=row["contract_id"],
                quality_flags=tuple(json.loads(row["quality_flags_json"])),
                adjustment=row["adjustment"],
            )
            for row in rows
        ]

    # ------------------------------------------------------------------ snapshots
    def save_snapshot(self, snapshot: AnalysisSnapshot) -> None:
        payload = snapshot.to_dict()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO analysis_snapshots (
                    analysis_id, symbol, interval, as_of, data_revision,
                    rules_version, feature_version, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(analysis_id) DO NOTHING
                """,
                (
                    snapshot.analysis_id,
                    snapshot.symbol,
                    snapshot.interval,
                    payload["as_of"],
                    snapshot.data_revision,
                    snapshot.rules_version,
                    snapshot.feature_version,
                    json.dumps(payload, ensure_ascii=False),
                    _now(),
                ),
            )

    def get_snapshot(self, analysis_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM analysis_snapshots WHERE analysis_id=?", (analysis_id,)
            ).fetchone()
        return json.loads(row["payload_json"]) if row else None

    def list_history(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT analysis_id, symbol, interval, as_of, rules_version, feature_version, created_at "
                "FROM analysis_snapshots ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_timeframe_link(self, analysis_id, interval, lookback):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT related_analysis_id, comparison_json FROM timeframe_links "
                "WHERE base_analysis_id=? AND target_interval=? AND lookback=?",
                (analysis_id, interval, lookback),
            ).fetchone()
        return {"related_analysis_id": row["related_analysis_id"], "comparison": json.loads(row["comparison_json"])} if row else None

    def save_timeframe_link(self, analysis_id, interval, lookback, related_id, comparison):
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO timeframe_links VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(base_analysis_id, target_interval, lookback) DO NOTHING",
                (analysis_id, interval, lookback, related_id, json.dumps(comparison, ensure_ascii=False),
                 _now()),
            )
        return self.get_timeframe_link(analysis_id, interval, lookback)

    # ------------------------------------------------------------------ annotations
    def save_annotation(
        self,
        analysis_id: str,
        candidate_id: str,
        verdict: str,
        note: str,
        corrected_payload: dict[str, Any],
    ) -> dict[str, Any]:
        annotation = {
            "annotation_id": uuid4().hex,
            "analysis_id": analysis_id,
            "candidate_id": candidate_id,
            "verdict": verdict,
            "note": note,
            "corrected_payload": corrected_payload,
            "created_at": _now(),
        }
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO annotations
                (annotation_id, analysis_id, candidate_id, verdict, note, corrected_payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    annotation["annotation_id"],
                    analysis_id,
                    candidate_id,
                    verdict,
                    note,
                    json.dumps(corrected_payload, ensure_ascii=False),
                    annotation["created_at"],
                ),
            )
        return annotation

    def list_annotations(self, analysis_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM annotations WHERE analysis_id=? ORDER BY created_at", (analysis_id,)
            ).fetchall()
        return [
            {
                "annotation_id": row["annotation_id"],
                "analysis_id": row["analysis_id"],
                "candidate_id": row["candidate_id"],
                "verdict": row["verdict"],
                "note": row["note"],
                "corrected_payload": json.loads(row["corrected_payload_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    # ------------------------------------------------------------------ adopted plans
    @staticmethod
    def _plan_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "plan_id": row["plan_id"],
            "plan_version": row["plan_version"],
            "symbol": row["symbol"],
            "interval": row["interval"],
            "source": row["source"],
            "annotation_id": row["annotation_id"],
            "origin_analysis_id": row["origin_analysis_id"],
            "pattern_type": row["pattern_type"],
            "anchor_points": json.loads(row["anchor_points_json"]),
            "history_start": row["history_start"],
            "status": row["status"],
            "invalidated_at": row["invalidated_at"],
            "invalidation_reason": row["invalidation_reason"],
            "unlocked_at": row["unlocked_at"],
            "unlock_reason": row["unlock_reason"],
            "note": row["note"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _insert_event(connection, plan_id, event_type, analysis_id=None, detail=None) -> dict[str, Any]:
        event = {"event_id": uuid4().hex, "plan_id": plan_id, "event_type": event_type,
                 "analysis_id": analysis_id, "detail": detail or {}, "created_at": _now()}
        connection.execute(
            "INSERT INTO plan_events (event_id, plan_id, event_type, analysis_id, detail_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (event["event_id"], plan_id, event_type, analysis_id, json.dumps(event["detail"], ensure_ascii=False), event["created_at"]),
        )
        return event

    def adopt_plan(self, symbol: str, interval: str, source: str, annotation_id: str, origin_analysis_id: str,
                   pattern_type: str, anchor_points: list[dict[str, Any]], history_start: str | None = None,
                   note: str = "", candidate: dict[str, Any] | None = None,
                   annotation_created_at: str | None = None) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if candidate is not None:
                connection.execute(
                    """INSERT INTO annotations
                    (annotation_id, analysis_id, candidate_id, verdict, note, corrected_payload_json, created_at)
                    VALUES (?, ?, ?, 'corrected', ?, ?, ?)""",
                    (annotation_id, origin_analysis_id, candidate["candidate_id"], note,
                     json.dumps(candidate, ensure_ascii=False), annotation_created_at or _now()),
                )
            previous = connection.execute(
                "SELECT plan_id FROM adopted_plans WHERE symbol=? AND interval=? AND source=? AND status IN ('active','invalidated')",
                (symbol, interval, source),
            ).fetchall()
            now = _now()
            version_row = connection.execute(
                "SELECT COALESCE(MAX(plan_version), 0) AS v FROM adopted_plans WHERE symbol=? AND interval=? AND source=?",
                (symbol, interval, source),
            ).fetchone()
            next_version = int(version_row["v"]) + 1
            plan_id = uuid4().hex
            for row in previous:
                connection.execute("UPDATE adopted_plans SET status='superseded', updated_at=? WHERE plan_id=?", (now, row["plan_id"]))
                self._insert_event(connection, row["plan_id"], "superseded", origin_analysis_id, {"superseded_by": plan_id})
            connection.execute(
                """INSERT INTO adopted_plans (plan_id, plan_version, symbol, interval, source, annotation_id,
                origin_analysis_id, pattern_type, anchor_points_json, history_start, status, note, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)""",
                (plan_id, next_version, symbol, interval, source, annotation_id, origin_analysis_id, pattern_type,
                 json.dumps(anchor_points, ensure_ascii=False), history_start, note, now, now),
            )
            self._insert_event(connection, plan_id, "adopted", origin_analysis_id,
                               {"annotation_id": annotation_id, "pattern_type": pattern_type, "anchors": len(anchor_points)})
            connection.commit()
        return self.get_plan(plan_id)

    def get_plan(self, plan_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM adopted_plans WHERE plan_id=?", (plan_id,)).fetchone()
        return self._plan_row(row) if row else None

    def get_active_plan(self, symbol: str, interval: str, source: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM adopted_plans WHERE symbol=? AND interval=? AND source=? AND status IN ('active','invalidated') "
                "ORDER BY plan_version DESC LIMIT 1",
                (symbol, interval, source),
            ).fetchone()
        return self._plan_row(row) if row else None

    def list_plans(self, symbol: str | None = None, interval: str | None = None, source: str | None = None,
                   limit: int = 20) -> list[dict[str, Any]]:
        query, args = "SELECT * FROM adopted_plans WHERE 1=1", []
        for column, value in (("symbol", symbol), ("interval", interval), ("source", source)):
            if value:
                query += f" AND {column}=?"
                args.append(value)
        query += " ORDER BY created_at DESC, plan_version DESC LIMIT ?"
        args.append(max(1, min(limit, 200)))
        with self._connect() as connection:
            rows = connection.execute(query, args).fetchall()
        return [self._plan_row(row) for row in rows]

    def record_plan_event(self, plan_id: str, event_type: str, analysis_id: str | None = None,
                          detail: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM adopted_plans WHERE plan_id=?", (plan_id,)).fetchone() is None:
                raise KeyError("plan_not_found")
            if analysis_id is not None:
                prior = connection.execute(
                    "SELECT event_id, created_at, detail_json FROM plan_events WHERE plan_id=? AND event_type=? AND analysis_id=? LIMIT 1",
                    (plan_id, event_type, analysis_id),
                ).fetchone()
                if prior:
                    return {"event_id": prior["event_id"], "plan_id": plan_id, "event_type": event_type,
                            "analysis_id": analysis_id, "created_at": prior["created_at"],
                            "detail": json.loads(prior["detail_json"])}
            return self._insert_event(connection, plan_id, event_type, analysis_id, detail)

    def list_plan_events(self, plan_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM plan_events WHERE plan_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (plan_id, max(1, min(limit, 500))),
            ).fetchall()
        return [{"event_id": r["event_id"], "plan_id": r["plan_id"], "event_type": r["event_type"],
                 "analysis_id": r["analysis_id"], "detail": json.loads(r["detail_json"]), "created_at": r["created_at"]}
                for r in rows]

    def mark_plan_invalidated(self, plan_id: str, invalidated_at: str, reason: str,
                              analysis_id: str | None = None) -> dict[str, Any]:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE adopted_plans SET status='invalidated', invalidated_at=?, invalidation_reason=?, updated_at=? "
                "WHERE plan_id=? AND status='active'",
                (invalidated_at, reason, _now(), plan_id),
            )
            if cursor.rowcount:
                self._insert_event(connection, plan_id, "invalidated", analysis_id,
                                   {"invalidated_at": invalidated_at, "reason": reason})
        plan = self.get_plan(plan_id)
        if plan is None:
            raise KeyError("plan_not_found")
        return plan

    def unlock_plan(self, plan_id: str, reason: str = "") -> dict[str, Any]:
        with self._connect() as connection:
            now = _now()
            updated = connection.execute(
                "UPDATE adopted_plans SET status='unlocked', unlocked_at=?, unlock_reason=?, updated_at=? "
                "WHERE plan_id=? AND status IN ('active','invalidated')", (now, reason, now, plan_id),
            )
            if updated.rowcount:
                self._insert_event(connection, plan_id, "unlocked", None, {"reason": reason})
        plan = self.get_plan(plan_id)
        if plan is None:
            raise KeyError("plan_not_found")
        return plan
