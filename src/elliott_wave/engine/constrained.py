"""Resolve a persisted wave prefix and search its causal continuation."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256

from elliott_wave.engine._vendor.taew_fib import evaluate_taew_fib
from elliott_wave.engine.features import extract_feature_vector
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.ranking import candidate_order
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.models import Pivot, utc_iso


def _time(value):
    return datetime.fromisoformat(value)


def _point_key(point):
    return point.timestamp, point.kind, point.price


def _branch_id(plan, family, points, role):
    parts = [str(plan["plan_id"]), str(plan["plan_version"]), family, role]
    parts.extend(f"{utc_iso(point.timestamp)}:{point.kind}:{float(point.price).hex()}" for point in points)
    return sha256("|".join(parts).encode()).hexdigest()[:20]


def _bar_revisions(bar, frozen):
    if not frozen:
        return []
    return [
        {"timestamp": utc_iso(bar.timestamp), "field": name, "frozen": frozen[name], "current": getattr(bar, name)}
        for name in ("open", "high", "low", "close", "volume", "adjustment", "analysis_low", "analysis_high")
        if frozen.get(name) is not None and abs(float(frozen[name]) - getattr(bar, name)) > 1e-8
    ]


def resolve_locked_prefix(bars, plan, as_of=None, plan_observed_at=None):
    as_of = as_of or (bars[-1].end_time if bars else None)
    knowledge_cutoff = plan_observed_at or as_of
    anchors = plan.get("anchor_points") or []
    summary = {
        "plan_id": plan["plan_id"], "plan_version": plan["plan_version"], "annotation_id": plan["annotation_id"],
        "pattern_type": plan["pattern_type"], "status": "active", "reason": "锁定前缀有效",
        "revisions": [], "missing_timestamps": [], "anchor_pivots": [], "invalidation": None, "breached_at": None,
    }
    if knowledge_cutoff is not None and plan.get("effective_from") and _time(plan["effective_from"]) > knowledge_cutoff:
        return {**summary, "status": "not_yet_available", "reason": "该方案在此观察时点尚未建立"}
    if plan.get("locked_status") in ("invalidated", "unlocked", "superseded"):
        return {**summary, "status": plan["locked_status"], "reason": plan.get("invalidation_reason") or "该方案当前不参与分支搜索",
                "breached_at": plan.get("invalidated_at") if plan["locked_status"] == "invalidated" else None}
    if len(anchors) < 2:
        return {**summary, "status": "revision_conflict", "reason": "锁定方案端点数量不足"}
    by_time = {bar.timestamp: (index, bar) for index, bar in enumerate(bars) if as_of is None or bar.end_time <= as_of}
    out_of_range = []
    for anchor in anchors:
        stamp = _time(anchor["timestamp"])
        found = by_time.get(stamp)
        if found is None:
            summary["missing_timestamps"].append(utc_iso(stamp))
            continue
        index, bar = found
        availability = max(bar.end_time, _time(anchor["available_at"])) if anchor.get("available_at") else bar.end_time
        if as_of is not None and availability > as_of:
            return {**summary, "anchor_pivots": [], "status": "not_yet_available", "reason": "锁定端点尚未到可用时点"}
        price = float(anchor["price"])
        if not bar.analysis_low - 1e-8 <= price <= bar.analysis_high + 1e-8:
            out_of_range.append(utc_iso(stamp))
        summary["revisions"].extend(_bar_revisions(bar, anchor.get("frozen_bar")))
        summary["anchor_pivots"].append(Pivot(index, bar.timestamp, price, anchor["kind"], True, bar.end_time, availability))
    if out_of_range:
        return {**summary, "anchor_pivots": [], "status": "revision_conflict",
                "reason": "修订行情超出锁定价格区间 " + "、".join(out_of_range)}
    if summary["missing_timestamps"]:
        return {**summary, "anchor_pivots": [], "status": "coverage_insufficient", "reason": "当前行情未覆盖全部锁定端点"}
    spec = get_pattern(plan["pattern_type"])
    points = summary["anchor_pivots"]
    rule = validate_candidate(spec, points, partial=len(points) < spec.swing_count + 1, bars=bars)
    if rule.status == "rejected":
        return {**summary, "status": "revision_conflict", "reason": "锁定前缀未通过规则 " + "、".join(rule.reasons)}
    if summary["revisions"]:
        summary.update(status="revised_compatible", reason="行情有修订，锁定端点仍通过规则")
    return {**summary, "prefix_rule": rule}


def _bounded_points(points, limit):
    if len(points) <= limit:
        return points
    return [points[i * (len(points) - 1) // (limit - 1)] for i in range(limit)]


def _collect_suffix_pivots(pivot_scales, after_pivot, as_of, max_pool=60):
    if max_pool < 2:
        raise ValueError("分支拐点池至少需要两个名额")
    seen = {}
    ordered_scales = sorted(pivot_scales, key=lambda name: (len(pivot_scales[name]), name))
    for scale in ordered_scales:
        points = sorted(
            (point for point in pivot_scales[scale] if point.confirmed and point.available_at is not None
             and point.available_at <= as_of and point.index > after_pivot.index and point.timestamp > after_pivot.timestamp
             and _point_key(point) not in seen),
            key=_point_key,
        )
        available = max_pool - len(seen)
        if available < 2:
            break
        for point in _bounded_points(points, available):
            seen[_point_key(point)] = point
    return sorted(seen.values(), key=_point_key)


def _followup_boundary(spec, points):
    """Return the price boundary of an unfinished, locked interpretation."""
    sign = 1 if points[1].price > points[0].price else -1
    last = len(points) - 1
    if spec.pattern_type == "impulse":
        if last < 5:
            return points[{1: 0, 2: 2, 3: 1, 4: 4}[last]].price, sign, False
    if spec.pattern_type == "zigzag" and last == 2:
        return points[2].price, sign, False
    if spec.pattern_type == "flat" and last == 2:
        return points[2].price, sign, False
    return None


def _first_boundary_touch(bars, points, boundary):
    if boundary is None:
        return None
    level, direction, equal = boundary
    for index in range(points[-1].index + 1, len(bars)):
        bar = bars[index]
        extreme = bar.analysis_low if direction > 0 else bar.analysis_high
        distance = (extreme - level) * direction
        if distance < 0 or (equal and distance == 0):
            return index, bar
    return None


def _search(spec, initial, pool, bars, time_model, time_basis, price_scale, include_in_progress, beam=24):
    states = [(list(initial), None)]
    complete_count = spec.swing_count + 1
    while states and len(states[0][0]) < complete_count:
        width = len(states[0][0]) + 1
        proposals = {}
        for points, _ in states:
            last = points[-1]
            for point in pool:
                if point.index <= last.index or point.kind == last.kind or (point.price - last.price) * (1 if point.kind == "high" else -1) <= 0:
                    continue
                trial = [*points, point]
                key = tuple(map(_point_key, trial))
                if key in proposals:
                    continue
                evaluation = None if width == 2 else validate_candidate(spec, trial, partial=width < complete_count, bars=bars)
                if evaluation is not None and evaluation.status == "rejected":
                    continue
                features = extract_feature_vector(trial, spec.pattern_type.value, time_model, time_basis, price_scale)
                proposals[key] = (trial, evaluation, features.score if features.score is not None else -1)
        ordered = sorted(proposals.values(), key=lambda entry: (-entry[2], -entry[0][-1].index, tuple(map(_point_key, entry[0]))))
        # Keep both well-scored structures and candidates ending at the most recent confirmed turns.
        recent = sorted(ordered, key=lambda entry: (-entry[0][-1].index, -entry[2]))
        selected = ordered[:beam//2]
        keys = {tuple(map(_point_key, trial)) for trial, _, _ in selected}
        for entry in recent:
            if len(selected) >= beam:
                break
            key = tuple(map(_point_key, entry[0]))
            if key not in keys:
                selected.append(entry)
                keys.add(key)
        states = [(trial, evaluation) for trial, evaluation, _ in selected]
        if width == complete_count or include_in_progress:
            yield from ((trial, outcome) for trial, outcome in states if outcome is not None)


def _branch_tree(prefix, candidates):
    nodes, edges = {}, {}

    def insert(key, point, depth, locked):
        nodes[key] = {"id": key, "depth": depth, "locked": locked, **point.to_dict()}

    prev = None
    for depth, point in enumerate(prefix):
        key = f"L:{depth}"
        insert(key, point, depth, True)
        if prev:
            edges[(prev, key)] = {"source": prev, "target": key, "locked": True}
        prev = key
    for candidate in candidates:
        count = candidate.anchor_constraint["locked_prefix_count"]
        is_correction = candidate.anchor_constraint["branch_role"] == "post_impulse_correction"
        parent = f"L:{len(prefix)-1}"
        for depth, point in enumerate(candidate.pivots[count:], start=len(prefix)):
            key = f"{'C' if is_correction else 'W'}:{depth}:{point.index}:{point.kind}:{float(point.price).hex()}"
            insert(key, point, depth, False)
            edges[(parent, key)] = {"source": parent, "target": key, "locked": False}
            parent = key
    return {"nodes": list(nodes.values()), "edges": list(edges.values())}


def generate_constrained_branches(bars, pivot_scales, plan, as_of, generator,
                                  time_model, time_basis, price_scale, include_in_progress, max_branches=30,
                                  plan_observed_at=None):
    state = resolve_locked_prefix(bars, plan, as_of, plan_observed_at)
    prefix = state.pop("anchor_pivots")
    rule = state.pop("prefix_rule", None)
    state["locked_prefix_count"] = len(prefix)
    if rule is None:
        return [], {**state, "branch_count": 0, "branch_tree": _branch_tree(prefix, [])}

    spec = get_pattern(plan["pattern_type"])
    partial = len(prefix) < spec.swing_count + 1
    boundary = _followup_boundary(spec, prefix)
    breach = _first_boundary_touch(bars, prefix, boundary)
    search_bars = bars if breach is None else bars[:breach[0]]
    search_end = as_of if breach is None else min(as_of, search_bars[-1].end_time)
    pool = _collect_suffix_pivots(pivot_scales, prefix[-1], search_end)
    latest = max((point.index for points in pivot_scales.values() for point in points), default=prefix[-1].index)
    result = []

    def build(family_spec, points, outcome, role, locked_count):
        in_progress = len(points) < family_spec.swing_count + 1
        row = generator._make(family_spec, search_bars, points, outcome, "constrained", points, in_progress,
                              time_model, time_basis, price_scale)
        row.candidate_id = _branch_id(plan, family_spec.pattern_type.value, points, role)
        row.hypothesis_id = _branch_id(plan, family_spec.pattern_type.value, prefix, "family")
        row.supersedes_candidate_ids = []
        row.is_current = points[-1].index >= latest and row.state != "invalidated"
        row.anchor_constraint = {"plan_id": plan["plan_id"], "plan_version": plan["plan_version"],
                                 "annotation_id": plan["annotation_id"],
                                 "locked_prefix_count": locked_count, "branch_role": role,
                                 "taew_fib": evaluate_taew_fib(points, family_spec.pattern_type.value)}
        return row

    if partial and spec.pattern_type in {"impulse", "zigzag", "flat"}:
        for points, outcome in _search(spec, prefix, pool, search_bars, time_model, time_basis, price_scale,
                                       include_in_progress and breach is None):
            result.append(build(spec, points, outcome,
                                "locked_extension" if len(points) == spec.swing_count + 1 else "locked_developing", len(prefix)))
    elif not partial and spec.pattern_type == "impulse":
        for family in ("zigzag", "flat"):
            correction = get_pattern(family)
            # A single anchor is shared with the locked impulse. The first possible ABC hypothesis needs A and B.
            for points, outcome in _search(correction, prefix[-1:], pool, search_bars, time_model, time_basis, price_scale,
                                           include_in_progress):
                result.append(build(correction, points, outcome, "post_impulse_correction", 1))

    if boundary:
        level, direction, inclusive = boundary
        operator = "<" if direction > 0 else ">"
        state["invalidation"] = {"price": level, "operator": operator + ("=" if inclusive else "")}
    if breach is not None:
        state["breached_at"] = utc_iso(breach[1].end_time)
        if not (partial and result):
            state.update(status="invalidated", reason="后续行情越过锁定方案边界")
            return [], {**state, "branch_count": 0, "branch_tree": _branch_tree(prefix, [])}
        state.update(status="completion_before_breach", reason="边界触发前已经观察到完成分支，保留该段历史计数")
    result.sort(key=candidate_order)
    keep_root = not partial or include_in_progress
    result = result[:max(0, max_branches-int(keep_root))]
    if keep_root:
        result.insert(0, build(spec, prefix, rule, "locked_prefix", len(prefix)))
    return result, {**state, "branch_count": len(result), "branch_tree": _branch_tree(prefix, result)}
