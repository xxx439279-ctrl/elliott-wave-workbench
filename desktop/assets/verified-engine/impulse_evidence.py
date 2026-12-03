"""Time-stamped evidence for the start and end of an impulse."""
from __future__ import annotations

from math import isfinite
from statistics import median

from elliott_wave.models import utc_iso


def _points_indexed(points, bars):
    return all(0 <= point.index < len(bars) and bars[point.index].timestamp == point.timestamp for point in points)


def _event(bar, anchor):
    return {
        "close": bar.analysis_close,
        "bar_closed_at": utc_iso(bar.end_time),
        "available_at": utc_iso(max(bar.end_time, anchor.available_at or anchor.timestamp)),
    }


def wave3_launch_evidence(points, bars):
    if len(points) < 3 or not _points_indexed(points[:3], bars):
        return None
    origin, wave1, wave2 = points[:3]
    direction = 1 if wave1.price > origin.price else -1
    end = points[3].index + 1 if len(points) >= 4 and _points_indexed(points[3:4], bars) else len(bars)
    level = wave1.price
    result = {"level": level, "direction": "up" if direction > 0 else "down",
              "status": "waiting", "breakout": None, "retest": None}
    for index in range(wave2.index+1, end):
        bar = bars[index]
        close_beyond = (bar.analysis_close - level) * direction > 0
        if result["breakout"] is None:
            adverse = bar.analysis_low if direction > 0 else bar.analysis_high
            if (adverse - wave2.price) * direction < 0:
                result["status"] = "wave2_endpoint_recheck"
                result["retest"] = _event(bar, wave2)
                break
            if not close_beyond:
                continue
            wave1_volumes = [bars[i].volume for i in range(origin.index+1, wave1.index+1)]
            baseline = median(wave1_volumes) if wave1_volumes and all(
                isfinite(volume) and volume > 0 for volume in wave1_volumes
            ) else None
            relative_volume = bar.volume / baseline if baseline and isfinite(bar.volume) and bar.volume > 0 else None
            result["breakout"] = {**_event(bar, wave2), "volume": bar.volume if relative_volume is not None else None,
                                  "volume_to_wave1_median": relative_volume}
            result["status"] = "breakout"
        elif (bar.analysis_close - level) * direction < 0:
            result["status"] = "closed_back_inside"
            result["retest"] = _event(bar, wave2)
            break
        elif close_beyond and bar.analysis_low <= level <= bar.analysis_high:
            result["status"] = "retest_held"
            result["retest"] = _event(bar, wave2)
            break
    return result


def wave5_truncation_evidence(points, bars):
    if len(points) != 6:
        return None
    direction = 1 if points[1].price > points[0].price else -1
    wave3, wave4, wave5 = points[3:]
    if (wave5.price - wave3.price) * direction > 0:
        return None
    result = {"subwaves": "unverified", "child_id": None,
              "wave3_price": wave3.price, "wave5_price": wave5.price,
              "countertrend_boundary": wave4.price, "continuation_boundary": wave5.price,
              "followup": "waiting", "event": None}
    if _points_indexed(points, bars):
        for index in range(wave5.index+1, len(bars)):
            bar = bars[index]
            if (bar.analysis_close - wave5.price) * direction > 0:
                result["followup"] = "original_trend_extended"
            elif (bar.analysis_close - wave4.price) * direction < 0:
                result["followup"] = "countertrend_beyond_wave4"
            else:
                continue
            result["event"] = _event(bar, wave5)
            break
    return result
