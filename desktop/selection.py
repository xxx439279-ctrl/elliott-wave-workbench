"""Compare competing counts on exactly the same PIT tape, before deduplication."""
from collections import defaultdict
from math import log
from statistics import mean

from ranking import order_key, unit

VERSION = "0.11.0"


def path(points):
    return tuple((p["date"], p["kind"], p["price"]) for p in points)


def support(row, index):
    """A standalone count may corroborate the parent's final component once."""
    tree = row["subdivisions"]
    tail = tree[-1]
    if tail["children"]:
        prefix = [tail["start"]] + [c["end"] for c in tail["children"][:-1]]
        yield from evidence(index, row, prefix, tail["pattern"],
                            tail["children"][-1]["label"].upper(), tree[:-1], "nested")
    if row["component_families"]:
        label = row["wave"].split("-")[-1]
        if label in ("B", "C"):
            size = 2 if label == "B" else 3
            yield from evidence(index, row, row["confirmed_points"][-size:],
                                row["component_families"][-1], label, tree[:-size], "component")


def evidence(index, row, prefix, pattern, wave, previous, mode):
    if not previous:
        return
    key = path(prefix), pattern, wave, row["direction"]
    other = index.get(key)
    if not other:
        return
    # Only supported earlier legs count. Neither a long history nor detector
    # duplicates are evidence on their own. Ignore weak standalone fragments.
    confidence = mean(b["quality"] for b in previous) * unit(other["score_before_monitor"]/100)
    if confidence:
        yield dict(mode=mode, family=pattern, wave=wave, start=prefix[0]["date"],
                   confidence=confidence)


def imbalance(branch, sessions):
    """Compare durations within role, excluding unfinished legs."""
    completed = [b for b in branch["children"] if not b["open"]]
    lengths = [sessions[b["end"]["date"]]-sessions[b["start"]["date"]] for b in completed]
    return max((max(group)/min(group) for group in (lengths[::2], lengths[1::2])
                if len(group)>1), default=1.)


def choose(rows, daily):
    sessions = {str(d.day): i for i,d in enumerate(daily)}
    groups = defaultdict(list)
    for r in rows:
        if r["status"] == "ACTIVE":
            groups[path(r["confirmed_points"]),r["family"],r["wave"],r["direction"]].append(r)
    index = {key:min(group,key=order_key) for key,group in groups.items()}
    out = []
    for r in rows:
        explanation = max(support(r,index), key=lambda e:e["confidence"], default=None)
        confidence = explanation["confidence"] if explanation else 0.
        tree = r["subdivisions"]
        ratio, leg = max((imbalance(b,sessions),b["label"]) for b in tree)
        # Compare peer legs, grouping each completed A-B-C as one component.
        peers = tree
        if r["component_families"]:
            peers = [dict(start=tree[i]["start"],end=tree[i+2]["end"],open=tree[i+2]["open"])
                     for i in range(0,len(tree)-2,3)]
        peer_ratio = imbalance(dict(children=peers),sessions)
        # Reallocate ten of the original 98 positive points. Preserve the
        # two-point subdivision budget and all absolute risk deductions.
        terms = {k:v*88/98 if v>0 and k!="child_structure" else v
                 for k,v in r["score_terms"].items()}
        terms["nested_support"] = 10*confidence
        terms["duration_conflict"] = -3*unit(log(ratio/10,10))
        terms["peer_timing"] = -min(3.,log(max(1.,peer_ratio/2),2))
        terms["extra_links"] = -max(0,len(r["component_families"])//2-1)
        score = round(sum(terms.values()),7)
        before = score-sum(terms[k] for k in ("risk_decay","right_edge_buffer","soft_ceiling"))
        out.append(dict(r,score=score,score_terms=terms,display_score=score,
                        score_before_monitor=round(before,7),support=explanation,
                        timing=dict(leg=leg,ratio=ratio,peer_ratio=peer_ratio)))
    return out
