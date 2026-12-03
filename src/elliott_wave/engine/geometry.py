"""Chart annotations and conditional price/time projections for wave hypotheses."""
from __future__ import annotations

from datetime import timedelta
from math import exp, isfinite, log

from elliott_wave.models import utc_iso
from elliott_wave.engine.features import leg_amplitude
from elliott_wave.engine.grammar import TRIANGLES
from elliott_wave.engine.impulse_evidence import wave3_launch_evidence, wave5_truncation_evidence
from elliott_wave.engine.structure import build_structure_links


LABELS = {
    "impulse": ["0", "1", "2", "3", "4", "5"],
    "leading_diagonal": ["0", "1", "2", "3", "4", "5"],
    "ending_diagonal": ["0", "1", "2", "3", "4", "5"],
    "zigzag": ["0", "A", "B", "C"], "flat": ["0", "A", "B", "C"],
    "double_zigzag": ["0", "W", "X", "Y"], "double_flat": ["0", "W", "X", "Y"],
    "triple_zigzag": ["0", "W", "X", "Y", "X2", "Z"], "triple_flat": ["0", "W", "X", "Y", "X2", "Z"],
    "contracting_triangle": ["0", "A", "B", "C", "D", "E"],
    "expanding_triangle": ["0", "A", "B", "C", "D", "E"],
}


def _project_price(anchor, movement, scale):
    try:
        value = exp(log(anchor) + movement) if scale == "log" else anchor + movement
    except OverflowError:
        return None
    return value if isfinite(value) and (scale != "log" or value > 0) else None


def decorate(candidate, bars):
    pivots = candidate.pivots
    direction = 1 if pivots[1].price > pivots[0].price else -1
    candidate.direction = "up" if direction > 0 else "down"
    candidate.labels = LABELS[candidate.pattern_type][:len(pivots)]
    count = len(pivots) - 1
    partial = candidate.state == "developing"
    candidate.stage = f"已观察至 {candidate.labels[-1]}，待 {LABELS[candidate.pattern_type][len(pivots)]}" if partial else "端点形态完成，内部子浪待核验"
    level = pivots[1].price if candidate.pattern_type == "impulse" and partial and count >= 3 else pivots[0].price
    manual_impulse = candidate.scale == "manual" and candidate.pattern_type == "impulse"
    flat_partial = partial and candidate.pattern_type == "flat"
    if manual_impulse:
        level = pivots[{1: 0, 2: 2, 3: 1, 4: 4, 5: 5}[count]].price
    breach_direction = -direction if manual_impulse and count == 5 else direction
    candidate.invalidation = {
        "price": level, "operator": "<" if breach_direction > 0 else ">",
        "scope": "in_progress_structure" if partial else "continuation_hypothesis",
        "label": "当前未完成计数失效线" if partial else "同向延续假设边界（不否定已完成历史形态）",
    }
    if flat_partial:
        candidate.invalidation = {}
    later = ()
    if partial or (manual_impulse and count == 5):
        end = pivots[-1]
        indexed = 0 <= end.index < len(bars) and bars[end.index].timestamp == end.timestamp
        later = bars[end.index+1:] if indexed else [bar for bar in bars if bar.timestamp > end.timestamp]
    inclusive = partial and candidate.pattern_type == "zigzag"
    if inclusive:
        candidate.invalidation["operator"] += "="
    broken = None if flat_partial else first_breach(later, level, breach_direction, inclusive)
    if manual_impulse and count == 5:
        candidate.invalidation["label"] = "突破浪5端点使当前调整情景失效"
        if broken:
            candidate.invalidation["breached_at"] = utc_iso(broken.end_time)
    if partial and broken:
        candidate.state = "invalidated"
        candidate.is_current = False
        candidate.invalidation["breached_at"] = utc_iso(broken.end_time)
    if partial and candidate.scale != "manual":
        track_count_boundaries(candidate, later, direction, count)
        if candidate.state == "invalidated":
            candidate.stage = "当前结构失效"
        elif candidate.count_evidence.get("needs_recount"):
            candidate.stage = f"{candidate.labels[-1]} 浪端点待复核"
    if partial and later and candidate.state != "invalidated" and not candidate.count_evidence.get("needs_recount"):
        next_direction = -direction if candidate.pattern_type == "impulse" and count in (1, 3) else direction
        forming = max(later, key=lambda bar: bar.analysis_high) if next_direction > 0 else min(later, key=lambda bar: bar.analysis_low)
        forming_price = forming.analysis_high if next_direction > 0 else forming.analysis_low
        if (forming_price - pivots[-1].price) * next_direction > 0:
            candidate.forming_point = {"timestamp": utc_iso(forming.timestamp),
                                       "price": forming_price,
                                       "kind": "high" if next_direction > 0 else "low",
                                       "confirmed": False, "state": "suspected", "label": LABELS[candidate.pattern_type][len(pivots)] + "?"}
    last = pivots[-1]
    duration = max(1.0, (last.timestamp - pivots[-2].timestamp).total_seconds())
    scale = candidate.features.price_scale
    basis = leg_amplitude(pivots[0].price, pivots[1].price, scale)
    ratios, sign, wave = (0.382, 0.5, 0.618), -direction, "后续回撤参考"
    if partial and candidate.pattern_type == "impulse" and count == 2:
        ratios, sign, wave = (1.0, 1.618), direction, "3"
    elif partial and candidate.pattern_type == "impulse" and count == 3:
        basis = leg_amplitude(pivots[2].price, pivots[3].price, scale)
        ratios, sign, wave = (0.236, 0.382, 0.5), -direction, "4"
    elif partial and candidate.pattern_type == "impulse" and count == 4:
        ratios, sign, wave = (0.618, 1.0, 1.618), direction, "5"
    elif partial and candidate.pattern_type in {"zigzag", "flat"}:
        ratios, sign, wave = (0.618, 1.0, 1.618), direction, "C"
    else:
        basis = leg_amplitude(pivots[0].price, last.price, scale)
    anchor_time = last.available_at or last.timestamp
    targets = [(ratio, basis) for ratio in ratios]
    if manual_impulse:
        first_leg = leg_amplitude(pivots[0].price, pivots[1].price, scale)
        if count == 1:
            wave, sign, targets = "2", -direction, [(r, first_leg) for r in (0.5, 0.618)]
        elif count == 2:
            wave, sign, targets = "3", direction, [(r, first_leg) for r in (1.0, 1.618)]
        elif count == 3:
            targets = [(r, basis) for r in (0.236, 0.382)]
        elif count == 4:
            targets = [(1.0, first_leg), (0.618, leg_amplitude(pivots[0].price, pivots[3].price, scale))]
        else:
            wave, targets = "ABC 调整", [(r, basis) for r in (0.382, 0.618)]
    if candidate.count_evidence.get("needs_recount") or candidate.state == "invalidated":
        targets = []
    for ratio, basis in targets:
        price = _project_price(last.price, sign * basis * ratio, scale)
        if price is None:
            continue
        if partial and candidate.pattern_type == "impulse" and count == 2 and (price - pivots[1].price) * direction <= 0:
            continue
        if partial and candidate.pattern_type == "impulse" and count == 3 and (price - level) * direction <= 0:
            continue
        if partial and candidate.pattern_type == "zigzag" and (price - pivots[1].price) * direction <= 0:
            continue
        candidate.projections.append({
            "wave": wave, "ratio": ratio, "price": price,
            "label": f"{wave} · {ratio:g}", "observed": False,
            "anchor_price": last.price, "anchor_time": utc_iso(last.timestamp),
            "time": utc_iso(anchor_time + timedelta(seconds=duration)),
            "time_window": [utc_iso(anchor_time + timedelta(seconds=duration*0.618)), utc_iso(anchor_time + timedelta(seconds=duration*1.618))],
            "basis": {"amplitude": basis, "price_scale": scale,
                      "price_relation": "exp(log(anchor) + direction × amplitude × ratio)" if scale == "log" else "anchor + direction × amplitude × ratio",
                      "time_relation": "previous_swing_duration × [0.618,1.618]"},
        })
    if candidate.projections:
        candidate.target_zone = {
            "wave": wave, "price_scale": scale, "observed": False,
            "price_min": min(row["price"] for row in candidate.projections),
            "price_max": max(row["price"] for row in candidate.projections),
            "time_start": min(row["time_window"][0] for row in candidate.projections),
            "time_end": max(row["time_window"][1] for row in candidate.projections),
            "basis": "space_and_time_range",
        }
    if candidate.pattern_type in {"impulse", "leading_diagonal", "ending_diagonal"} and len(pivots) >= 5:
        first, second, parallel = pivots[2], pivots[4], pivots[3]
        seconds = (second.timestamp - first.timestamp).total_seconds()
        slope = (log(second.price) - log(first.price) if scale == "log" else second.price - first.price) / seconds
        end = max(bars[-1].end_time if bars else last.timestamp, last.timestamp) + timedelta(seconds=duration)
        for title, anchor in (("2–4 通道基线", first), ("过3浪平行线", parallel)):
            line = [{"time": utc_iso(stamp), "value": _project_price(
                anchor.price, slope * (stamp - anchor.timestamp).total_seconds(), scale
            )} for stamp in (pivots[0].timestamp, end)]
            if all(point["value"] is not None for point in line):
                candidate.channels.append({"label": title, "points": line})
    if candidate.pattern_type in TRIANGLES:
        record_triangle_exit(candidate, bars)
    if candidate.pattern_type == "zigzag" and len(pivots) >= 3 and pivots[1].price != pivots[0].price:
        ratio = abs(pivots[2].price - pivots[1].price) / abs(pivots[1].price - pivots[0].price)
        if 0.8 <= ratio < 0.9:
            candidate.count_evidence["flat_borderline"] = {"b_a": ratio, "platform_reference_floor": 0.9}
    if candidate.pattern_type == "impulse":
        launch = wave3_launch_evidence(pivots, bars)
        if launch:
            candidate.count_evidence["wave3_launch"] = launch
        truncation = wave5_truncation_evidence(pivots, bars)
        if truncation:
            candidate.count_evidence["wave5_truncation"] = truncation
    record_role_comparisons(candidate)
    return candidate


def record_role_comparisons(candidate):
    family = candidate.pattern_type
    if family == "impulse":
        pairs = (("1", "3"), ("1", "5"), ("3", "5"), ("2", "4"))
    elif family in ("zigzag", "flat"):
        pairs = (("A", "C"),)
    elif family.startswith("triple_"):
        pairs = (("X", "X2"),)
    else:
        return
    legs = dict(zip(candidate.labels[1:], zip(candidate.pivots, candidate.pivots[1:])))
    comparisons = []
    for base, compared in pairs:
        if base not in legs or compared not in legs:
            continue
        start, end = legs[base]
        other_start, other_end = legs[compared]
        amplitude = abs(end.price - start.price)
        duration = end.index - start.index
        if amplitude and duration > 0:
            comparisons.append({
                "base": base,
                "compared": compared,
                "price_ratio": abs(other_end.price - other_start.price) / amplitude,
                "bar_ratio": (other_end.index - other_start.index) / duration,
            })
    if comparisons:
        candidate.count_evidence["role_comparisons"] = comparisons


def record_triangle_exit(candidate, bars):
    """Read the first completed close outside A–C and B–D while both lines are usable."""
    origin, a, b, c, d, e = candidate.pivots
    if not all(0 <= point.index < len(bars) and bars[point.index].timestamp == point.timestamp
               for point in candidate.pivots):
        return

    def at(start, end, index):
        return start.price + (end.price - start.price) * (index - start.index) / (end.index - start.index)

    upper, lower = ((a, c), (b, d)) if candidate.direction == "up" else ((b, d), (a, c))
    limit = e.index + (e.index - origin.index)
    state = "watching"
    breakout = None
    last_index = e.index
    for index in range(e.index + 1, min(limit, len(bars) - 1) + 1):
        high, low = at(*upper, index), at(*lower, index)
        if high <= low:
            state = "apex_reached"
            break
        last_index = index
        bar = bars[index]
        close = bar.analysis_close
        if close > high or close < low:
            state = "closed_outside"
            breakout = {
                "direction": "up" if close > high else "down",
                "price": close,
                "boundary": high if close > high else low,
                "bar_closed_at": utc_iso(bar.end_time),
                "available_at": utc_iso(max(bar.end_time, e.available_at or e.timestamp)),
            }
            break
    if state == "watching" and last_index == limit:
        state = "window_elapsed"
    candidate.count_evidence["triangle_exit"] = {
        "state": state,
        "running": (b.price - origin.price) * (a.price - origin.price) < 0,
        "bars_checked": last_index - e.index,
        "max_bars": limit - e.index,
        "breakout": breakout,
    }
    for label, line in (("三角形上沿", upper), ("三角形下沿", lower)):
        candidate.channels.append({"label": label, "points": [
            {"time": utc_iso(line[0].timestamp), "value": line[0].price},
            {"time": utc_iso(bars[last_index].timestamp), "value": at(*line, last_index)},
        ]})


def first_breach(bars, level, direction, inclusive=False):
    for bar in bars:
        extreme = bar.analysis_low if direction > 0 else bar.analysis_high
        distance = (extreme - level) * direction
        if distance < 0 or (inclusive and distance == 0):
            return bar
    return None


def track_count_boundaries(candidate, later, direction, count):
    if candidate.pattern_type == "zigzag":
        hard_label = "触及 A 浪起点，当前锯齿假设失效"
        recount_label = "越过 B 浪端点，重新核对 B 是否结束"
    elif candidate.pattern_type == "flat":
        hard_label = ""
        recount_label = "越过 B 浪端点，重新核对 B 是否结束"
    elif count == 2:
        hard_label = "越过 1 浪起点，当前标准推动浪假设失效"
        recount_label = "越过 2 浪端点，重新核对 2 是否结束"
    else:
        hard_label = "进入 1 浪价格区间，当前标准推动浪假设失效"
        recount_label = "越过 4 浪端点，重新核对 4 是否结束" if count == 4 else None

    boundaries = [{**candidate.invalidation, "scope": "invalidate_count", "label": hard_label}] if hard_label else []
    if recount_label:
        price = candidate.pivots[-1].price
        touched = first_breach(later, price, direction)
        boundaries.append({
            "scope": "recheck_endpoint",
            "price": price,
            "operator": "<" if direction > 0 else ">",
            "label": recount_label,
            "breached_at": utc_iso(touched.end_time) if touched else None,
        })
        candidate.count_evidence["needs_recount"] = bool(touched and candidate.state != "invalidated")
    candidate.count_evidence["boundaries"] = boundaries


def link_nested_candidates(candidates, leading_convention="33333"):
    return build_structure_links(candidates, leading_convention)
