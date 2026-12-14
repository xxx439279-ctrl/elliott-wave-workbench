"""0.9.9 cross-family scoring of frozen PIT proposals. No label or route inputs."""
from bisect import bisect_left
from math import log
from statistics import median

from elliott_wave.engine.pit_ranking import path_key

VERSION = "0.9.9"


def unit(value):
    return max(0.0, min(1.0, value))


def unified_pool(bars, proposals, knee=.30, scale="arithmetic"):
    """Score evidence on a common 100-point budget, then apply deductions."""
    ends = [bar.last_session.isoformat() for bar in bars]
    price = log if scale == "log" else float
    highs = [price(bar.high) for bar in bars]
    lows = [price(bar.low) for bar in bars]
    contexts = {}
    excursions = {}

    def context(start):
        if start not in contexts:
            left = max(0, start - (len(bars) - start))
            contexts[start] = (max(highs[start:]), min(lows[start:]),
                               max(highs[left:start + 1]), min(lows[left:start + 1]))
        return contexts[start]

    def excursion(start, end, first, last):
        if end <= start + 1 or first == last:
            return 0.0
        key = start, end, first, last
        if key not in excursions:
            above = max(highs[start + 1:end]) - max(first, last)
            below = min(first, last) - min(lows[start + 1:end])
            excursions[key] = max(0.0, above, below) / abs(first - last)
        return excursions[key]

    scored = []
    for row in proposals:
        points = row["confirmed_points"]
        indices = [bisect_left(ends, p["date"]) for p in points]
        values = [price(p["price"]) for p in points]
        origin = values[0]
        high, low, prior_high, prior_low = context(indices[0])
        width = high - low
        from_high = points[0]["kind"] == "high"
        anchor = origin - low if from_high else high - origin
        lead = origin - prior_low if from_high else prior_high - origin
        swings = [abs(log(b["price"] / a["price"])) for a, b in zip(points, points[1:])]
        old = row["score_terms"]
        # A sloping channel is assessed against its rails and the existing
        # missed-extrema penalty. A horizontal segment envelope is inappropriate.
        if "channel_context" in old:
            shape = old["channel_context"] / 10
            overshoot = 0.0
        else:
            shape = old["same_role_component_balance"] / 20 if row["component_families"] else .5
            overshoot = max(excursion(i, j, a, b) for i, j, a, b in
                            zip(indices, indices[1:], values, values[1:]))
        terms = {
            "origin_extreme": 20 * unit(anchor / width) if width else 0.0,
            "preceding_swing": 15 * unit(lead / width) if width else 0.0,
            "first_leg_strength": 10 * unit(swings[0] / .40),
            "price_time_fit": 25 * unit(old["price_time_fit"] / 39),
            "same_degree_balance": 10 * unit(old["same_degree_balance"] / 10),
            "bounded_leg_prominence": 10 * unit(median(swings) / knee),
            "local_recency": 5 * unit(old["local_recency"] / 12),
            "shape_support": 5 * unit(shape),
            "segment_excursion": -12 * unit(overshoot / .12),
        }
        for name in ("flat_band", "missed_role_extrema", "right_edge_buffer", "soft_ceiling", "risk_decay"):
            terms[name] = old.get(name, 0.0)
        score = round(sum(terms.values()), 7)
        before = score - sum(terms[k] for k in ("right_edge_buffer", "soft_ceiling", "risk_decay"))
        scored.append({**row, "score_terms": terms, "score": score,
                       "score_before_monitor": round(before, 7), "display_score": score})
    return scored


def order_key(row):
    return (-row["score"], path_key(row), row["family"], row["wave"], row["direction"], row["detector"])


def ranked(rows):
    """Within a single eligibility set, retain the best score per path/family."""
    seen = set()
    result = []
    for raw_rank, row in enumerate(sorted(rows, key=order_key), 1):
        key = path_key(row)
        if key in seen:
            continue
        seen.add(key)
        rank = len(result) + 1
        result.append({**row, "rank": rank, "deduplicated_score_rank": rank,
                       "before_dedup_rank": raw_rank})
    return result
