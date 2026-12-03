"""Historical structure retrieval from the frozen pre-query price prefix.

References are automatically generated hypotheses, not verified Elliott labels
or evidence of forecast accuracy. Retrieval never modifies candidate ranking.
"""
from __future__ import annotations

import math
from datetime import datetime

import numpy as np

from elliott_wave.engine.analyzer import CandidateGenerator, ElliottAnalyzer
from elliott_wave.engine.manual import restore_bars
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.spacetime import SAMPLES, WARP_RADIUS, _dtw_backend
from elliott_wave.models import utc_iso

ANALOG_POLICY_VERSION = "prefix-structure-analogs-v1"
SHORTLIST_LIMIT = 64


def _stamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _descriptor(candidate, bars, basis, width=None, price_scale="arithmetic"):
    points = candidate["pivots"][:width]
    indices = np.asarray([p["index"] for p in points], dtype=int)
    prices = np.asarray([p["price"] for p in points], dtype=float)
    if len(points) < 3 or indices[0] < 0 or indices[-1] >= len(bars) or np.any(np.diff(indices) <= 0):
        raise ValueError("候选端点与冻结行情不一致")
    if not np.all(np.isfinite(prices)) or float(np.ptp(prices)) <= 0:
        raise ValueError("候选价格范围无效")
    segment = bars[int(indices[0]):int(indices[-1]) + 1]
    if basis == "bars":
        clock = np.arange(len(segment), dtype=float)
        knots = indices - indices[0]
    elif basis == "calendar_days":
        origin = segment[0].timestamp
        clock = np.asarray([(b.timestamp - origin).total_seconds() / 86400 for b in segment])
        knots = np.asarray([(bars[int(i)].timestamp - origin).total_seconds() / 86400 for i in indices])
    else:
        raise ValueError("未知时间计量")
    durations = np.diff(knots).astype(float)
    if np.any(durations <= 0):
        raise ValueError("候选持续时间须为正数")
    direction = 1 if candidate["direction"] == "up" else -1
    closes = np.asarray([b.analysis_close for b in segment])
    if price_scale == "log":
        if np.any(prices <= 0) or np.any(closes <= 0):
            raise ValueError("对数历史参考需要正的端点和收盘价")
        prices, closes = np.log(prices), np.log(closes)
    span = float(np.ptp(prices))
    if span <= 0:
        raise ValueError("候选价格范围无效")
    trace = np.interp(np.linspace(0, clock[-1], SAMPLES), clock,
                      direction * (closes - prices[0]) / span)
    amplitudes = np.abs(np.diff(prices))
    if np.any(amplitudes <= 0):
        raise ValueError("候选包含零幅度浪段")
    return {"trace": trace, "time_shares": durations / durations.sum(),
            "price_shares": amplitudes / amplitudes.sum(),
            "duration": float(durations.sum()), "amplitude": span}


def _log_error(a, b):
    return float(np.sqrt(np.mean(np.square(np.log(a / b)))))


def _nonoverlapping(matches, limit):
    chosen = []
    for match in matches:
        if any(_stamp(match["start"]) <= _stamp(other["end"]) and _stamp(other["start"]) <= _stamp(match["end"]) for other in chosen):
            continue
        chosen.append(match)
        if len(chosen) >= limit:
            break
    return chosen


def historical_analogs(snapshot, candidate, max_results=5, pool_limit=2000):
    if not 1 <= max_results <= 10 or not 100 <= pool_limit <= 5000:
        raise ValueError("历史参考数量须为1至10，候选池上限须为100至5000")
    backend = _dtw_backend()
    config = snapshot.get("quality_summary", {}).get("analysis_config", {})
    basis = config.get("time_basis", "calendar_days")
    price_scale = config.get("effective_price_scale", "arithmetic")
    method = config.get("pivot_method", "scipy")
    if method not in {"scipy", "stable", "fractal", "directional_change"}:
        raise ValueError("自定义浪点适配器的快照不能自动重建历史参考库")
    if candidate.get("rule", {}).get("status") == "rejected":
        raise ValueError("违规候选不能用于历史结构检索")
    bars = restore_bars(snapshot)
    cutoff = _stamp(candidate["start"])
    prefix = [bar for bar in bars if bar.end_time <= cutoff]
    result = {"policy_version": ANALOG_POLICY_VERSION, "analysis_id": snapshot["analysis_id"],
              "candidate_id": candidate["candidate_id"], "cutoff": utc_iso(cutoff),
              "basis": basis, "price_scale": price_scale, "matches": [], "eligible_count": 0, "shortlisted_count": 0,
              "pool_limit": pool_limit, "pool_truncated": False,
              "reference_labels": "automatic_endpoint_hypotheses_not_ground_truth",
              "scope": "same_symbol_source_interval_family_direction_nonoverlapping_past",
              "point_in_time_scope": "frozen_cached_revision_prefix_not_historical_vendor_vintage",
              "weights": {"path": 0.5, "price_proportions": 0.25, "time": 0.25},
              "time_weights": {"leg_proportions": 0.75, "total_duration": 0.25},
              "shortlist_limit": SHORTLIST_LIMIT, "samples": SAMPLES, "warp_radius": WARP_RADIUS,
              "target_trace": [], "query_endpoint_count": len(candidate["pivots"]),
              "ranking_effect": "none", "status": "insufficient_history"}
    query = _descriptor(candidate, bars, basis, price_scale=price_scale)
    result["target_trace"] = query["trace"].tolist()
    result["target_duration"] = query["duration"]
    if len(prefix) < 12:
        return result
    # Re-run extraction on the earlier prefix. Filtering a full-window candidate
    # list would leak later extraction/replacement decisions into the library.
    analyzer = ElliottAnalyzer()
    analyzer.generator = CandidateGenerator((get_pattern(candidate["pattern_type"]),))
    history = analyzer.analyze(
        prefix, snapshot["symbol"], snapshot["interval"], snapshot["data_revision"],
        source=snapshot.get("source"), as_of=cutoff, top_n=pool_limit,
        pivot_method=method, pivot_windows=tuple(config.get("pivot_windows", [2, 5, 13])),
        include_in_progress=False, leading_convention=config.get("leading_convention", "33333"),
        time_model=config.get("time_model", "fibonacci"), time_basis=basis,
        ranking_mode="relative", price_scale=price_scale,
        dc_thresholds=tuple(config.get("dc_thresholds", [0.005, 0.01, 0.02])))
    result["history_analysis_id"] = history.analysis_id
    result["history_bar_count"] = len(prefix)
    result["pool_truncated"] = history.quality_summary["generated_candidates"] > pool_limit
    seen, shortlist = set(), []
    width = len(candidate["pivots"])
    for reference in history.candidates:
        if (reference.state != "complete" or reference.pattern_type != candidate["pattern_type"]
                or reference.direction != candidate["direction"] or len(reference.pivots) < width):
            continue
        if any(p.available_at is None or p.available_at > cutoff for p in reference.pivots):
            continue
        identity = tuple((p.timestamp, p.price, p.kind) for p in reference.pivots)
        if identity in seen:
            continue
        seen.add(identity)
        ref = reference.to_dict()
        descriptor = _descriptor(ref, prefix, basis, width, price_scale)
        price_error = _log_error(query["price_shares"], descriptor["price_shares"])
        time_error = (0.75 * _log_error(query["time_shares"], descriptor["time_shares"])
                      + 0.25 * abs(math.log(query["duration"] / descriptor["duration"])))
        rough_path_error = float(np.sqrt(np.mean((query["trace"] - descriptor["trace"]) ** 2)))
        rough_cost = 0.5 * rough_path_error + 0.25 * price_error + 0.25 * time_error
        shortlist.append((rough_cost, ref["candidate_id"], ref, descriptor, price_error, time_error))
    result["eligible_count"] = len(shortlist)
    shortlist.sort(key=lambda row: (row[0], row[1]))
    shortlist = shortlist[:SHORTLIST_LIMIT]
    result["shortlisted_count"] = len(shortlist)
    matches = []
    for _, _, ref, descriptor, price_error, time_error in shortlist:
        path, distance = backend(query["trace"], descriptor["trace"],
                                 global_constraint="sakoe_chiba", sakoe_chiba_radius=WARP_RADIUS)
        path_error = float(distance) / math.sqrt(len(path))
        cost = 0.5 * path_error + 0.25 * price_error + 0.25 * time_error
        matches.append({"candidate_id": ref["candidate_id"], "pattern_name": ref["pattern_name"],
                        "start": ref["start"], "end": ref["end"], "scale": ref["scale"],
                        "matched_end": ref["pivots"][width - 1]["timestamp"],
                        "available_at": utc_iso(max(_stamp(p["available_at"]) for p in ref["pivots"])),
                        "similarity_score": 100 * math.exp(-cost), "cost": cost,
                        "path_error": path_error, "price_error": price_error, "time_error": time_error,
                        "duration": descriptor["duration"],
                        "duration_ratio": query["duration"] / descriptor["duration"],
                        "trace": descriptor["trace"].tolist(), "matched_endpoint_count": width,
                        "reference_endpoint_count": len(ref["pivots"]),
                        "rule_status": ref["rule"]["status"], "pivots": ref["pivots"]})
    matches.sort(key=lambda item: (item["cost"], item["candidate_id"]))
    result["matches"] = _nonoverlapping(matches, max_results)
    result["status"] = "matched" if result["matches"] else "no_eligible_reference"
    return result
