-- 0002_adopted_plans
-- depends: 0001_initial_schema

CREATE TABLE adopted_plans (
    plan_id TEXT PRIMARY KEY,
    plan_version INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    interval TEXT NOT NULL,
    source TEXT NOT NULL,
    annotation_id TEXT NOT NULL REFERENCES annotations(annotation_id),
    origin_analysis_id TEXT NOT NULL REFERENCES analysis_snapshots(analysis_id),
    pattern_type TEXT NOT NULL,
    anchor_points_json TEXT NOT NULL,
    history_start TEXT,
    status TEXT NOT NULL,
    invalidated_at TEXT,
    invalidation_reason TEXT NOT NULL DEFAULT '',
    unlocked_at TEXT,
    unlock_reason TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX idx_adopted_plans_scope ON adopted_plans(symbol, interval, source, status, plan_version DESC);

CREATE TABLE plan_events (
    event_id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL REFERENCES adopted_plans(plan_id),
    event_type TEXT NOT NULL,
    analysis_id TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX idx_plan_events_plan ON plan_events(plan_id, created_at DESC);
