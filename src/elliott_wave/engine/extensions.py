from __future__ import annotations

from math import isclose

from elliott_wave.engine.validator import validate_candidate


def partition_extension(points, wave):
    child = points[wave - 1:wave + 5]
    parent = [*points[:wave], *points[wave + 4:]]
    return parent, child


def impulse_motive_lengths(points):
    if len(points) != 6:
        return {"points": None, "percent": None, "points_pass": None, "percent_pass": None}
    legs = [(points[index - 1].price, points[index].price) for index in (1, 3, 5)]
    points_lengths = [abs(end - start) for start, end in legs]
    percent_lengths = (
        [100 * abs(end - start) / start for start, end in legs]
        if all(start > 0 and end > 0 for start, end in legs) else None
    )

    def third_is_not_shortest(lengths):
        if lengths is None:
            return None
        threshold = min(lengths[0], lengths[2])
        return lengths[1] >= threshold or isclose(lengths[1], threshold, rel_tol=1e-12)

    return {
        "points": points_lengths,
        "percent": percent_lengths,
        "points_pass": third_is_not_shortest(points_lengths),
        "percent_pass": third_is_not_shortest(percent_lengths),
    }


def extension_allocations(spec, points, bars):
    """Keep every allocation of a single extended actionary wave, including rule failures."""
    if len(points) not in (8, 9, 10):
        raise ValueError("单处延伸比较需要已观察的 8、9 或 10 个端点")
    partial = len(points) < 10
    result = []
    for wave in range(1, len(points) - 4, 2):
        parent, child = partition_extension(points, wave)
        parent_rule = validate_candidate(spec, parent, partial=partial, bars=bars)
        child_rule = validate_candidate(spec, child, bars=bars)
        parent_lengths, child_lengths = impulse_motive_lengths(parent), impulse_motive_lengths(child)
        direction = 1 if child[1].price > child[0].price else -1
        child_advances = (child[5].price - child[3].price) * direction > 0
        valid = parent_rule.status != "rejected" and child_rule.status != "rejected" and child_advances
        percent_checks = (parent_lengths["percent_pass"], child_lengths["percent_pass"])
        result.append({
            "wave": wave,
            "parent_rejections": list(parent_rule.reasons) if parent_rule.status == "rejected" else [],
            "child_rejections": list(child_rule.reasons) if child_rule.status == "rejected" else [],
            "child_advances": child_advances,
            "parent_lengths": parent_lengths,
            "child_lengths": child_lengths,
            "eligible": valid,
            "passes_both": False if not valid or False in percent_checks else
            None if None in percent_checks else True,
        })
    return result
