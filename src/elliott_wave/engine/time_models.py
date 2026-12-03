from __future__ import annotations

from datetime import timedelta

from elliott_wave.engine._vendor.gann_square import get_number_by_pos
from elliott_wave.models import utc_iso


TIME_MODELS = {"fibonacci", "gann", "hybrid"}
TIME_BASES = {"calendar_days", "bars"}
# Declared research policies, not statistically estimated reversal frequencies.
GANN_CYCLES = (30, 45, 60, 90, 144, 180, 360)
GANN_RATIOS = (0.125, 0.25, 1/3, 0.5, 2/3, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0, 8.0)
TIME_POLICY_VERSION = "fibonacci-gann-time-v1"


def validate_time_settings(model, basis):
    if model not in TIME_MODELS:
        raise ValueError("未知时间模型；请选择fibonacci、gann或hybrid")
    if basis not in TIME_BASES:
        raise ValueError("未知时间单位；请选择calendar_days或bars")


def duration_units(pivots, basis):
    return [abs(b.index-a.index) if basis == "bars" else abs((b.timestamp-a.timestamp).total_seconds()) / 86400
            for a, b in zip(pivots, pivots[1:])]


def gann_time_references(candidate, bars, model, basis):
    """Only future reference counts; never manufacture future exchange bars.

    The square's north-axis positions are a declared display convention. They
    are separate from the cycle/ratio scoring policy and never scored as hits.
    """
    if model == "fibonacci" or not candidate.pivots or not bars:
        return []
    anchor = candidate.pivots[-1]
    boundary = bars[-1].end_time
    result = []
    groups = [("gann_cycle", [(count, None) for count in GANN_CYCLES]),
              ("gann_square9_north_axis", [(get_number_by_pos(0, ring)-1, ring) for ring in range(1, 13)])]
    for method, counts in groups:
        added = 0
        for count, ring in counts:
            timestamp = anchor.timestamp + timedelta(days=count) if basis == "calendar_days" else None
            target_index = anchor.index+count if basis == "bars" else None
            if timestamp is not None and timestamp <= boundary or target_index is not None and target_index < len(bars):
                continue
            result.append({"method": method, "anchor_timestamp": utc_iso(anchor.timestamp), "anchor_index": anchor.index,
                           "offset": count, "unit": basis, "timestamp": utc_iso(timestamp) if timestamp else None,
                           "target_index": target_index, "remaining_bars": target_index-len(bars)+1 if target_index is not None else None,
                           "square_ring": ring, "square_cell": [0, ring] if ring is not None else None,
                           "status": "conditional_reference", "policy_version": TIME_POLICY_VERSION,
                           "mapping": "calendar_offset" if timestamp else "future_trading_bar_time_unknown"})
            added += 1
            if method == "gann_square9_north_axis" and added == 5:
                break
    return result
