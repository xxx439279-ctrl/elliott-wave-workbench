"""Direction-symmetric Fibonacci wave-leg conformance adapter.

Adapted from DrEdwardPCB/python-taew (taew/ew.py, MIT License).
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from elliott_wave.models import Pivot

WAVE2_RATIOS: tuple[float, ...] = (0.146, 0.236, 0.382, 0.5, 0.618, 0.764, 0.854)
WAVE3_RATIOS: tuple[float, ...] = (1.236, 1.618, 2.0, 2.618, 3.236, 4.236)
WAVE4_RATIOS: tuple[float, ...] = (0.146, 0.236, 0.382, 0.5, 0.618, 0.764)
WAVE5_RATIOS: tuple[float, ...] = (0.382, 0.618, 0.764, 1.0)


def _nearest(observed: float, targets: tuple[float, ...]) -> tuple[float, float]:
    target = min(targets, key=lambda r: abs(observed - r))
    rel_err = abs(observed - target) / max(target, 1e-9)
    return target, rel_err


def evaluate_taew_fib(
    pivots: Sequence[Pivot],
    pattern_type: str,
    tolerance: float = 0.12,
) -> dict[str, Any]:
    """Evaluate wave-leg Fibonacci conformance symmetrically for up/down waves."""
    if len(pivots) < 3 or pattern_type not in {"impulse", "leading_diagonal", "ending_diagonal"}:
        return {
            "source": "taew",
            "applicable": False,
            "conformance_score": None,
            "passed_legs": 0,
            "total_legs": 0,
            "legs": [],
        }

    prices = [float(p.price) for p in pivots]
    legs_abs = [abs(b - a) for a, b in zip(prices, prices[1:])]
    w1 = legs_abs[0]
    if w1 <= 1e-12:
        return {
            "source": "taew",
            "applicable": False,
            "conformance_score": None,
            "passed_legs": 0,
            "total_legs": 0,
            "legs": [],
        }

    results: list[dict[str, Any]] = []

    # Wave 2 retracement vs Wave 1
    if len(legs_abs) >= 2:
        ratio2 = legs_abs[1] / w1
        tgt2, err2 = _nearest(ratio2, WAVE2_RATIOS)
        results.append({
            "leg": "wave_2_retrace",
            "observed_ratio": round(ratio2, 4),
            "nearest_ratio": tgt2,
            "relative_error": round(err2, 4),
            "passed": err2 <= tolerance,
        })

    # Wave 3 extension vs Wave 1 (and vs Wave 2 amplitude)
    if len(legs_abs) >= 3:
        ratio3 = legs_abs[2] / w1
        tgt3, err3 = _nearest(ratio3, WAVE3_RATIOS)
        results.append({
            "leg": "wave_3_extend",
            "observed_ratio": round(ratio3, 4),
            "nearest_ratio": tgt3,
            "relative_error": round(err3, 4),
            "passed": err3 <= tolerance,
        })

    # Wave 4 retracement vs Wave 3
    if len(legs_abs) >= 4 and legs_abs[2] > 1e-12:
        ratio4 = legs_abs[3] / legs_abs[2]
        tgt4, err4 = _nearest(ratio4, WAVE4_RATIOS)
        results.append({
            "leg": "wave_4_retrace",
            "observed_ratio": round(ratio4, 4),
            "nearest_ratio": tgt4,
            "relative_error": round(err4, 4),
            "passed": err4 <= tolerance,
        })

    # Wave 5 vs Wave 1 and vs (Wave 1 + Wave 3) net
    if len(legs_abs) >= 5:
        w5 = legs_abs[4]
        w1_3_net = abs(prices[3] - prices[0])
        cand_ratios: list[tuple[str, float, float, float]] = []
        r5_1 = w5 / w1
        t5_1, e5_1 = _nearest(r5_1, (1.0, 0.618, 1.618))
        cand_ratios.append(("w5_vs_w1", r5_1, t5_1, e5_1))
        if w1_3_net > 1e-12:
            r5_13 = w5 / w1_3_net
            t5_13, e5_13 = _nearest(r5_13, WAVE5_RATIOS)
            cand_ratios.append(("w5_vs_w0_3", r5_13, t5_13, e5_13))
        best_ref, obs5, tgt5, err5 = min(cand_ratios, key=lambda item: item[3])
        results.append({
            "leg": "wave_5_relation",
            "reference": best_ref,
            "observed_ratio": round(obs5, 4),
            "nearest_ratio": tgt5,
            "relative_error": round(err5, 4),
            "passed": err5 <= tolerance,
        })

    passed_count = sum(1 for item in results if item["passed"])
    avg_score = (
        sum(max(0.0, 1.0 - item["relative_error"] / max(tolerance * 2.0, 1e-6)) for item in results)
        / len(results)
        if results
        else 0.0
    )
    return {
        "source": "taew",
        "applicable": True,
        "conformance_score": round(avg_score, 4),
        "passed_legs": passed_count,
        "total_legs": len(results),
        "legs": results,
    }
