from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal


PivotKind = Literal["high", "low"]
RuleStatus = Literal["rejected", "pending_structure", "pending_v5_rules", "provisional"]


def utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class OHLCVBar:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    interval: str = "1d"
    source: str = "csv"
    contract_id: str | None = None
    quality_flags: tuple[str, ...] = ()
    adjustment: float = 0.0

    @property
    def end_time(self) -> datetime:
        seconds = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
        if self.interval not in seconds:
            raise ValueError(f"Unknown bar interval: {self.interval}")
        return self.timestamp + timedelta(seconds=seconds[self.interval])

    @property
    def analysis_open(self) -> float:
        return self.open + self.adjustment

    @property
    def analysis_high(self) -> float:
        return self.high + self.adjustment

    @property
    def analysis_low(self) -> float:
        return self.low + self.adjustment

    @property
    def analysis_close(self) -> float:
        return self.close + self.adjustment

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": utc_iso(self.timestamp),
            "end_time": utc_iso(self.end_time),
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "interval": self.interval,
            "source": self.source,
            "contract_id": self.contract_id,
            "quality_flags": list(self.quality_flags),
            "adjustment": self.adjustment,
            "analysis_open": self.analysis_open,
            "analysis_high": self.analysis_high,
            "analysis_low": self.analysis_low,
            "analysis_close": self.analysis_close,
        }


@dataclass(frozen=True, slots=True)
class Pivot:
    index: int
    timestamp: datetime
    price: float
    kind: PivotKind
    confirmed: bool = True
    confirmed_at: datetime | None = None
    available_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "timestamp": utc_iso(self.timestamp),
            "event_time": utc_iso(self.timestamp),
            "confirmed_at": utc_iso(self.confirmed_at) if self.confirmed_at else None,
            "available_at": utc_iso(self.available_at) if self.available_at else None,
            "price": self.price,
            "kind": self.kind,
            "confirmed": self.confirmed,
        }


@dataclass(frozen=True, slots=True)
class FeatureVector:
    columns: tuple[str, ...]
    values: tuple[float | None, ...]
    space_score: float | None
    time_score: float | None
    score: float | None
    coverage: float
    measurements: tuple[dict[str, Any], ...] = ()
    profile: str = "generic"
    time_models: dict[str, Any] = field(default_factory=dict)
    price_scale: str = "arithmetic"

    def to_dict(self) -> dict[str, Any]:
        return {
            "columns": list(self.columns),
            "values": list(self.values),
            "space_score": self.space_score,
            "time_score": self.time_score,
            "score": self.score,
            "coverage": self.coverage,
            "measurements": list(self.measurements),
            "profile": self.profile,
            "time_models": self.time_models,
            "price_scale": self.price_scale,
        }


@dataclass(frozen=True, slots=True)
class RuleOutcome:
    status: RuleStatus
    reasons: tuple[str, ...] = ()
    checks: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "reasons": list(self.reasons), "checks": list(self.checks)}


@dataclass(slots=True)
class WaveCandidate:
    candidate_id: str
    pattern_type: str
    pattern_name: str
    direction: Literal["up", "down", "mixed"]
    start: datetime
    end: datetime
    pivots: list[Pivot]
    features: FeatureVector
    rule: RuleOutcome
    state: Literal["developing", "complete", "invalidated"] = "developing"
    degree: str = "unassigned"
    rank: int = 0
    scale: str = "window-2"
    labels: list[str] = field(default_factory=list)
    stage: str = ""
    is_current: bool = False
    projections: list[dict[str, Any]] = field(default_factory=list)
    invalidation: dict[str, Any] = field(default_factory=dict)
    channels: list[dict[str, Any]] = field(default_factory=list)
    components: list[dict[str, Any]] = field(default_factory=list)
    parent_id: str | None = None
    parent_ids: list[str] = field(default_factory=list)
    child_ids: list[str] = field(default_factory=list)
    definition_mode: str = "swing_proxy"
    forming_point: dict[str, Any] | None = None
    subdivision: dict[str, Any] = field(default_factory=dict)
    hypothesis_id: str = ""
    supersedes_candidate_ids: list[str] = field(default_factory=list)
    time_references: list[dict[str, Any]] = field(default_factory=list)
    selection: dict[str, Any] = field(default_factory=dict)
    count_evidence: dict[str, Any] = field(default_factory=dict)
    anchor_constraint: dict[str, Any] | None = None
    target_zone: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "pattern_type": self.pattern_type,
            "pattern_name": self.pattern_name,
            "direction": self.direction,
            "start": utc_iso(self.start),
            "end": utc_iso(self.end),
            "pivots": [pivot.to_dict() for pivot in self.pivots],
            "features": self.features.to_dict(),
            "rule": self.rule.to_dict(),
            "state": self.state,
            "degree": self.degree,
            "scale": self.scale,
            "definition_mode": self.definition_mode,
            "labels": self.labels,
            "stage": self.stage,
            "is_current": self.is_current,
            "projections": self.projections,
            "invalidation": self.invalidation,
            "channels": self.channels,
            "components": self.components,
            "parent_id": self.parent_id,
            "parent_ids": self.parent_ids,
            "child_ids": self.child_ids,
            "forming_point": self.forming_point,
            "subdivision": self.subdivision,
            "hypothesis_id": self.hypothesis_id,
            "supersedes_candidate_ids": self.supersedes_candidate_ids,
            "time_references": self.time_references,
            "selection": self.selection,
            "count_evidence": self.count_evidence,
            "anchor_constraint": self.anchor_constraint,
            "target_zone": self.target_zone,
            "rank": self.rank,
        }


@dataclass(slots=True)
class AnalysisSnapshot:
    analysis_id: str
    symbol: str
    interval: str
    as_of: datetime
    rules_version: str
    feature_version: str
    data_revision: str
    source: str | None = None
    pivots: list[Pivot] = field(default_factory=list)
    candidates: list[WaveCandidate] = field(default_factory=list)
    quality_summary: dict[str, Any] = field(default_factory=dict)
    bars: list[OHLCVBar] = field(default_factory=list)
    pivot_scales: dict[str, list[Pivot]] = field(default_factory=dict)
    feature_columns: tuple[str, ...] = ()
    wave_tree: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "analysis_id": self.analysis_id,
            "symbol": self.symbol,
            "interval": self.interval,
            "as_of": utc_iso(self.as_of),
            "rules_version": self.rules_version,
            "feature_version": self.feature_version,
            "data_revision": self.data_revision,
            "source": self.source,
            "pivots": [pivot.to_dict() for pivot in self.pivots],
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "quality_summary": self.quality_summary,
            "bars": [bar.to_dict() for bar in self.bars],
            "pivot_scales": {scale: [pivot.to_dict() for pivot in pivots] for scale, pivots in self.pivot_scales.items()},
            "wave_tree": self.wave_tree,
            "feature_matrix": {
                "columns": list(self.feature_columns),
                "candidate_ids": [candidate.candidate_id for candidate in self.candidates],
                "values": [list(candidate.features.values) for candidate in self.candidates],
            },
        }


def dataclass_payload(value: Any) -> dict[str, Any]:
    """A small helper for API/storage code that needs a plain dataclass mapping."""
    return asdict(value)
