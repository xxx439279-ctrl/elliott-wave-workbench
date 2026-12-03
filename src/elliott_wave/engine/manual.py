from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime

from elliott_wave.engine.analyzer import CandidateGenerator
from elliott_wave.engine.features import extract_feature_vector
from elliott_wave.engine.geometry import decorate
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.engine.time_models import gann_time_references
from elliott_wave.engine.spacetime import attach_selection
from elliott_wave.models import OHLCVBar, Pivot, WaveCandidate


def restore_bars(snapshot):
    return [OHLCVBar(timestamp=datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")),
                     open=row["open"], high=row["high"], low=row["low"], close=row["close"],
                     volume=row["volume"], interval=row["interval"], source=row["source"],
                     contract_id=row.get("contract_id"), quality_flags=tuple(row.get("quality_flags", [])),
                     adjustment=row.get("adjustment", 0)) for row in snapshot["bars"]]


def preview_count(snapshot, pattern_type, points):
    try:
        spec = get_pattern(pattern_type)
    except ValueError as exc:
        raise ValueError("未知浪型") from exc
    partial = len(points) < spec.swing_count + 1
    allowed = set(range(2, 7)) if pattern_type == "impulse" else {3, 4} if pattern_type in ("zigzag", "flat") else {spec.swing_count+1}
    if len(points) not in allowed:
        raise ValueError(f"{spec.label_zh} 需要 {sorted(allowed)} 个端点（包含起点0）")
    bars = restore_bars(snapshot)
    pivots = []
    for point in points:
        index = point["index"]
        if index < 0 or index >= len(bars):
            raise ValueError("浪点索引超出快照行情范围")
        bar = bars[index]
        price = point.get("price")
        if price is None or not math.isfinite(price):
            raise ValueError("每个浪点需要有效价格")
        if not bar.analysis_low-1e-8 <= price <= bar.analysis_high+1e-8:
            raise ValueError(f"第 {index} 根K线的浪点价格须在调整后高低价范围内")
        kind = point.get("kind")
        if not kind:
            first_up = points[1]["price"] > points[0]["price"]
            kind = "high" if (len(pivots) % 2 == 1) == first_up else "low"
        pivots.append(Pivot(index, bar.timestamp, price, kind, True, bar.end_time, bar.end_time))
    rule = validate_candidate(spec, pivots, partial=partial, bars=bars)
    config = snapshot.get("quality_summary", {}).get("analysis_config", {})
    time_model, time_basis = config.get("time_model", "fibonacci"), config.get("time_basis", "calendar_days")
    features = extract_feature_vector(pivots, pattern_type, time_model, time_basis,
                                      config.get("effective_price_scale", "arithmetic"))
    if rule.status == "rejected":
        features = replace(features, score=None)
    candidate = WaveCandidate(
        candidate_id=CandidateGenerator._candidate_id(pattern_type, pivots, "manual"),
        pattern_type=pattern_type, pattern_name=spec.label_zh,
        direction="up" if pivots[1].price > pivots[0].price else "down",
        start=pivots[0].timestamp, end=pivots[-1].timestamp, pivots=pivots,
        features=features, rule=rule, state="developing" if partial else "complete",
        scale="manual", is_current=True, definition_mode="manual_structure",
    )
    if rule.status != "rejected":
        decorate(candidate, bars)
        candidate.time_references = gann_time_references(candidate, bars, time_model, time_basis)
        attach_selection(candidate, bars, config.get("ranking_mode", "relative"), time_basis)
    return candidate.to_dict()
