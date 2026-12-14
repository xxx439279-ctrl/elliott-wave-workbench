"""Daily evidence below the frozen proposal layer. All caches are cutoff-local."""
from functools import lru_cache
from statistics import mean
from math import log

VERSION = "0.10.0"
BUDGET = 2
DEPTH = 3


def grammar(row, index, label):
    family = row["family"]
    if family in ("wxy", "wxyxz"):
        family = row["component_families"][index // 3]
        label = label.split("-")[-1]
    if family == "impulse":
        drive = label in ("1", "3", "5")
    elif family == "flat":
        drive = label == "C"
    elif "triangle" in family:
        drive = label == "post-E"
    else:
        drive = label in ("A", "C")
    return 5 if drive else 3


def recursive_pool(rows, daily, scale="arithmetic"):
    days = [str(d.day) for d in daily]
    indices = {d: i for i, d in enumerate(days)}
    transform = log if scale == "log" else float
    values = {1: [d.high for d in daily], -1: [d.low for d in daily]}
    signed = {s: [s * transform(x) for x in values[s]] for s in (1, -1)}

    def point(i, sign):
        return dict(date=days[i], price=values[sign][i], kind="high" if sign == 1 else "low")

    @lru_cache(None)
    def reversal(left, right, sign):
        # Largest peak-to-trough pullback in oriented prices. Both turns must
        # have a session on either side. Never infer intraday high/low order.
        hi, lo = signed[sign], signed[-sign]
        best = (0., 0, 0)
        peak = left + 1
        for j in range(left + 2, right):
            if hi[j-1] > hi[peak]:
                peak = j-1
            size = hi[peak] + lo[j]
            if size > best[0]:
                best = size, peak, j
        return best

    @lru_cache(None)
    def solve(left, right, sign, count, opened, depth):
        hi, lo = signed[sign], signed[-sign]
        origin = -lo[left]
        finish = right
        if opened and right > left:
            finish = max(range(left+1, right+1), key=hi.__getitem__)

        def node(state, children=(), quality=0.):
            return dict(start=point(left, -sign), end=None if opened and state == "pending" else point(finish, sign),
                        open=opened, expected=count, state=state,
                        quality=round(quality, 6), children=children)

        if right <= left or hi[finish] <= origin:
            return node("pending")
        if right-left > 1 and ((count == 5 and max(lo[left+1:right]) > -origin) or (not opened and max(hi[left+1:right]) > hi[right])):
            return node("outside")
        if not depth:
            return node("limit")
        if right-left < count:
            return node("short")

        size, a, b = reversal(left, right, sign)
        if not size:
            return node("unresolved")
        pairs = [(a, b)]
        if count == 5:
            # Search either assignment of the dominant retracement to 2 or 4.
            pairs = []
            for first, last in ((left, a), (b, right)):
                strength, c, d = reversal(first, last, sign)
                if strength:
                    pairs.append(tuple(sorted((a, b, c, d))))
        choices = []
        for turns in pairs:
            last = turns[-1]
            end = max(range(last+1, right+1), key=hi.__getitem__) if opened else right
            pts = (left, *turns, end)
            z = [-lo[i] if k % 2 == 0 else hi[i] for k, i in enumerate(pts)]
            spans = [abs(y-x) for x, y in zip(z, z[1:])]
            if any((y-x)*(-1)**k <= 0 for k, (x,y) in enumerate(zip(z,z[1:]))):
                continue
            flat = count == 3 and .90 <= spans[1]/spans[0] <= 1.38
            if (z[2] <= origin and not flat) or (not opened and z[-1] <= z[-3]):
                continue
            if count == 5 and (z[3] <= z[1] or z[4] <= z[1] or
                               (spans[2] < min(spans[0], spans[4]))):
                continue
            # Reject tiny fluctuations masquerading as a full substructure.
            if min(spans[:-1]) < .05 * max(spans):
                continue
            labels = "12345" if count == 5 else "abc"
            children = []
            for k, (i, j) in enumerate(zip(pts, pts[1:])):
                tail = opened and k == count-1
                child = solve(i, j, sign*(-1)**k, 3 if k%2 or (flat and k == 0) else 5, tail, depth-1)
                if child["state"] in ("outside", "pending") or child["end"]["date"] != days[j]:
                    break
                children.append(dict(child, label=labels[k]))
            if len(children) == count:
                finish = end
                local = (count-1)/count if opened else 1.
                quality = local if depth == 1 else .7*local + .3*mean(c["quality"] for c in children)
                pattern = "impulse" if count == 5 else "flat" if flat else "zigzag"
                choices.append(dict(node("partial" if opened else "split", children, quality), pattern=pattern))
        return max(choices, key=lambda c: c["quality"]) if choices else node("unresolved")

    result = []
    for row in rows:
        points = row["confirmed_points"]
        tree = []
        for k, start in enumerate(points):
            opened = k == len(points)-1
            label = row["wave"] if opened else points[k+1]["label"]
            sign = 1 if (row["direction"] == "up" if opened else points[k+1]["kind"] == "high") else -1
            right = len(days)-1 if opened else indices[points[k+1]["date"]]
            left = indices[start["date"]]
            count = grammar(row, k, label)
            if right <= left or start["kind"] == ("high" if sign == 1 else "low"):
                branch = dict(start=start, end=None if opened else points[k+1], open=opened,
                              expected=count, state="pending", quality=0., children=[])
            else:
                branch = solve(left, right, sign, count, opened, DEPTH)
            tree.append(dict(branch, label=label))
        terms = {k: v*(1-BUDGET/100) if v > 0 else v for k,v in row["score_terms"].items()}
        terms["child_structure"] = BUDGET * mean(b["quality"] for b in tree)
        score = round(sum(terms.values()), 7)
        before = score - sum(terms[k] for k in ("right_edge_buffer", "soft_ceiling", "risk_decay"))
        result.append(dict(row, subdivisions=tree, score_terms=terms, score=score,
                           score_before_monitor=round(before, 7), display_score=score))
    solve.cache_clear()
    reversal.cache_clear()
    return result
