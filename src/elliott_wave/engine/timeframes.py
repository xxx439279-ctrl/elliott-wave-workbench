from __future__ import annotations

import math
from datetime import datetime

from elliott_wave.engine.grammar import subdivision_grammar


INTERVAL_SECONDS = {"1h": 3600, "4h": 14400, "1d": 86400}


def _time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def compare_timeframes(base, related):
    """Report conservative cross-period endpoint evidence, never strict proof.

    A daily pivot is known only to its daily candle. A smaller-period anchor
    must be wholly inside that candle, at the same price and extremum kind.
    Overlapping candles and a shared date alone cannot establish a tie.
    """
    if base["symbol"] != related["symbol"] or base["source"] != related["source"]:
        raise ValueError("跨周期对照必须使用同一标的与同一数据序列")
    if _time(base["as_of"]) != _time(related["as_of"]):
        raise ValueError("跨周期对照必须使用同一观察截止时间")
    if base["interval"] == related["interval"]:
        raise ValueError("请选择不同周期")
    coarse, fine = sorted((base, related), key=lambda snap: -INTERVAL_SECONDS[snap["interval"]])
    coarse_bars, fine_bars = coarse["bars"], fine["bars"]
    coarse_by_time = {_time(bar["timestamp"]): bar for bar in coarse_bars}
    fine_by_time = {_time(bar["timestamp"]): bar for bar in fine_bars}

    def anchor_matches(parent_point, child_point):
        parent_bar = coarse_by_time.get(_time(parent_point["timestamp"]))
        child_bar = fine_by_time.get(_time(child_point["timestamp"]))
        if not parent_bar or not child_bar or parent_point["kind"] != child_point["kind"]:
            return False
        if not (_time(parent_bar["timestamp"]) <= _time(child_bar["timestamp"])
                and _time(child_bar["end_time"]) <= _time(parent_bar["end_time"])):
            return False
        if not math.isclose(parent_point["price"], child_point["price"], abs_tol=1e-8, rel_tol=0):
            return False
        # Equal adjusted prices must not conceal different roll offsets.
        if not math.isclose(parent_bar.get("adjustment", 0), child_bar.get("adjustment", 0), abs_tol=1e-8, rel_tol=0):
            return False
        parent_contract, child_contract = parent_bar.get("contract_id"), child_bar.get("contract_id")
        return not (parent_contract and child_contract and parent_contract != child_contract)

    convention = coarse.get("quality_summary", {}).get("analysis_config", {}).get("leading_convention", "33333")
    children = [candidate for candidate in fine["candidates"]
                if candidate["state"] == "complete" and candidate["rule"]["status"] != "rejected"]
    evidence, edges = [], []
    for parent in coarse["candidates"]:
        grammar, families = subdivision_grammar(parent["pattern_type"], convention)
        legs = []
        for index, (start, end) in enumerate(zip(parent["pivots"], parent["pivots"][1:])):
            allowed = families[index] if index < len(families) else frozenset()
            compatible = sorted(
                (child for child in children if child["pattern_type"] in allowed
                 and anchor_matches(start, child["pivots"][0])
                 and anchor_matches(end, child["pivots"][-1])),
                key=lambda child: (-(child["features"].get("score") or 0), child["candidate_id"]),
            )
            identifiers = [child["candidate_id"] for child in compatible]
            legs.append({"leg": index + 1, "expected_families": sorted(allowed),
                         "result": "supported" if compatible else "unknown", "child_ids": identifiers})
            edges.extend({"parent_id": parent["candidate_id"], "child_id": identifier, "leg": index + 1,
                          "parent_analysis_id": coarse["analysis_id"], "child_analysis_id": fine["analysis_id"],
                          "scope": "cross_timeframe_endpoint_support", "strict_internal_rules_verified": False}
                         for identifier in identifiers)
        evidence.append({"candidate_id": parent["candidate_id"], "grammar": grammar, "legs": legs,
                         "supported_legs": sum(leg["result"] == "supported" for leg in legs),
                         "observed_legs": len(legs), "required_legs": len(families)})
    shared_start = max(_time(coarse_bars[0]["timestamp"]), _time(fine_bars[0]["timestamp"]))
    shared_end = min(_time(coarse_bars[-1]["end_time"]), _time(fine_bars[-1]["end_time"]))
    return {
        "comparison_version": "cross-timeframe-endpoints-v1",
        "as_of": base["as_of"], "symbol": base["symbol"], "source": base["source"],
        "coarse_analysis_id": coarse["analysis_id"], "fine_analysis_id": fine["analysis_id"],
        "coarse_interval": coarse["interval"], "fine_interval": fine["interval"],
        "windows": [{"analysis_id": snap["analysis_id"], "interval": snap["interval"],
                     "start": snap["bars"][0]["timestamp"], "end": snap["bars"][-1]["end_time"],
                     "bars": len(snap["bars"]), "data_revision": snap.get("data_revision"),
                     "rules_version": snap.get("rules_version"), "feature_version": snap.get("feature_version")}
                    for snap in (coarse, fine)],
        "shared_window": {"start": shared_start.isoformat(), "end": shared_end.isoformat()} if shared_start < shared_end else None,
        "edges": edges, "parents": evidence, "strict_internal_rules_verified": False,
        "scope": "frozen_local_revisions_at_shared_observation_cutoff",
        "vendor_historical_revision_verified": False,
    }
