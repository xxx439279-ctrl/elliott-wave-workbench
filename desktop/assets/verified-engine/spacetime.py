"""Candidate path fidelity using tslearn, independent of Elliott hard rules.

This compares observed closes with the candidate's endpoint polyline, not with
a learned wave template. Duration ratios remain in the existing time score;
constrained DTW must not silently erase them. Scores are uncalibrated.
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

from elliott_wave.engine.time_models import duration_units

POLICY_VERSION = "dc-dtw-spacetime-v1"
RANKING_MODES = ("relative", "price_only", "spatiotemporal")
DEFAULT_DC_THRESHOLDS = (0.005, 0.01, 0.02)
SAMPLES = 64
WARP_RADIUS = 4


def validate_selection_settings(ranking_mode, dc_thresholds):
    if ranking_mode not in RANKING_MODES:
        raise ValueError("未知候选排序模式")
    if not 1 <= len(dc_thresholds) <= 5 or any(
        not math.isfinite(t) or not 0.0001 <= t <= 0.5 for t in dc_thresholds
    ):
        raise ValueError("方向变化阈值须为0.01%至50%，最多5个")
    if ranking_mode == "spatiotemporal":
        _dtw_backend()


@lru_cache(maxsize=1)
def _dtw_backend():
    try:
        from tslearn.metrics import dtw_path
    except ImportError as exc:
        raise ValueError("时空路径评分需要tslearn：请安装项目的spacetime可选依赖") from exc
    return dtw_path


def _path_fit(candidate, bars, time_basis):
    start, end = candidate.pivots[0].index, candidate.pivots[-1].index
    points = candidate.pivots
    scale = max(p.price for p in points) - min(p.price for p in points)
    if end <= start or scale <= 0:
        return {"status": "unavailable", "score": None}
    segment = bars[start:end + 1]
    if time_basis == "bars":
        clock = np.arange(len(segment), dtype=float)
        knots = np.asarray([p.index - start for p in points], dtype=float)
    else:
        origin = segment[0].timestamp
        clock = np.asarray([(b.timestamp - origin).total_seconds() for b in segment])
        knots = np.asarray([(p.timestamp - origin).total_seconds() for p in points])
    grid = np.linspace(0.0, clock[-1], SAMPLES)
    direction = 1 if candidate.direction == "up" else -1
    normalize = lambda values: direction * (np.asarray(values) - points[0].price) / scale
    observed = np.interp(grid, clock, normalize([b.analysis_close for b in segment]))
    expected = np.interp(grid, knots, normalize([p.price for p in points]))
    path, distance = _dtw_backend()(observed, expected, global_constraint="sakoe_chiba",
                                    sakoe_chiba_radius=WARP_RADIUS)
    rmse = float(distance) / math.sqrt(len(path))
    fit = math.exp(-rmse / 0.2)
    return {"status": "observed", "score": fit, "normalized_rmse": rmse,
            "samples": SAMPLES, "warp_radius": WARP_RADIUS,
            "backend": "tslearn.metrics.dtw_path", "basis": time_basis,
            "reference": "candidate_endpoint_polyline", "observation": "adjusted_close",
            "scale": "candidate_price_range", "policy": "uncalibrated_path_fidelity"}


def attach_selection(candidate, bars, ranking_mode, time_basis, path_cache=None):
    features = candidate.features
    price = features.space_score * 100 if features.space_score is not None else None
    joint = features.score
    path = {"status": "not_requested", "score": None}
    if ranking_mode == "spatiotemporal":
        key = tuple((p.index, p.price) for p in candidate.pivots)
        if path_cache is not None and key in path_cache:
            path = path_cache[key]
        else:
            path = _path_fit(candidate, bars, time_basis)
            if path_cache is not None:
                path_cache[key] = path
    score = price if ranking_mode == "price_only" else joint
    if ranking_mode == "spatiotemporal":
        score = (0.8 * joint + 20 * path["score"]) if joint is not None and path["score"] is not None else None
    times = duration_units(candidate.pivots, time_basis)
    legs = []
    for i, (a, b) in enumerate(zip(candidate.pivots, candidate.pivots[1:])):
        closes = [bar.analysis_close for bar in bars[a.index:b.index + 1]]
        travel = sum(abs(y - x) for x, y in zip(closes, closes[1:]))
        efficiency = abs(closes[-1] - closes[0]) / travel if travel else None
        amplitude = abs(b.price - a.price)
        legs.append({"leg": i + 1, "amplitude": amplitude, "duration": times[i],
                     "time_basis": time_basis, "bar_count": b.index - a.index,
                     "speed": amplitude / times[i] if times[i] else None,
                     "close_path_efficiency": efficiency,
                     "endpoint_available_at": b.available_at.isoformat() if b.available_at is not None else None})
    candidate.selection = {"policy_version": POLICY_VERSION, "mode": ranking_mode,
                           "selected_score": score, "price_only_score": price,
                           "time_price_score": joint, "path_fit": path, "legs": legs,
                           "weights": {"price": 1.0, "time": 0.0, "path": 0.0} if ranking_mode == "price_only"
                           else {"price": 0.4, "time": 0.4, "path": 0.2} if ranking_mode == "spatiotemporal"
                           else {"price": 0.5, "time": 0.5, "path": 0.0}}


def add_rank_comparison(candidates, structural=False):
    from elliott_wave.engine.ranking import candidate_order

    for mode, field in (("price_only", "price_rank"), ("relative", "time_price_rank")):
        ordered = sorted(candidates, key=lambda c: candidate_order(c, structural, mode))
        for rank, candidate in enumerate(ordered, 1):
            candidate.selection[field] = rank
