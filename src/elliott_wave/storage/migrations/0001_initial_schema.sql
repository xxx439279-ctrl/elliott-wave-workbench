-- 0001_initial_schema
-- depends:

CREATE TABLE IF NOT EXISTS bars (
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

CREATE INDEX IF NOT EXISTS idx_bars_lookup ON bars(symbol, interval, timestamp);

CREATE TABLE IF NOT EXISTS analysis_snapshots (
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

CREATE INDEX IF NOT EXISTS idx_analysis_history ON analysis_snapshots(symbol, interval, created_at DESC);

CREATE TABLE IF NOT EXISTS annotations (
    annotation_id TEXT PRIMARY KEY,
    analysis_id TEXT NOT NULL REFERENCES analysis_snapshots(analysis_id),
    candidate_id TEXT NOT NULL,
    verdict TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    corrected_payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS timeframe_links (
    base_analysis_id TEXT NOT NULL REFERENCES analysis_snapshots(analysis_id),
    target_interval TEXT NOT NULL,
    lookback INTEGER NOT NULL,
    related_analysis_id TEXT NOT NULL REFERENCES analysis_snapshots(analysis_id),
    comparison_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (base_analysis_id, target_interval, lookback)
);
