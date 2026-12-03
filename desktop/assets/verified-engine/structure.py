from __future__ import annotations

from dataclasses import replace

from elliott_wave.engine.grammar import TRIANGLES, subdivision_grammar
from elliott_wave.engine.impulse_evidence import wave5_truncation_evidence


def _endpoint_key(point):
    return point.timestamp, point.price, point.kind


def build_structure_links(candidates, leading_convention="33333"):
    """Keep each parent's hypothesis context and require exact price/time ties."""
    spans = {}
    for candidate in candidates:
        candidate.child_ids = []
        candidate.parent_ids = []
        candidate.parent_id = None
        candidate.degree = "unassigned"
        if candidate.pattern_type in TRIANGLES:
            candidate.count_evidence["triangle_contexts"] = []
        if candidate.state == "complete" and candidate.rule.status != "rejected":
            key = (_endpoint_key(candidate.pivots[0]), _endpoint_key(candidate.pivots[-1]))
            spans.setdefault(key, []).append(candidate)
    edges = []
    by_id = {candidate.candidate_id: candidate for candidate in candidates}

    def evaluate(parent, convention):
        grammar, families = subdivision_grammar(parent.pattern_type, convention)
        legs = []
        for index, (start, end) in enumerate(zip(parent.pivots, parent.pivots[1:])):
            expected = families[index] if index < len(families) else frozenset()
            available = spans.get((_endpoint_key(start), _endpoint_key(end)), [])
            compatible = sorted((child for child in available if child.pattern_type in expected),
                                key=lambda child: (-(child.features.score or 0), child.candidate_id))
            legs.append({"leg": index + 1, "label": parent.labels[index+1] if parent.labels else str(index+1),
                         "expected_families": sorted(expected),
                         "result": "supported" if compatible else "unknown",
                         "child_id": compatible[0].candidate_id if compatible else None,
                         "alternate_child_ids": [child.candidate_id for child in compatible[1:]],
                         "incompatible_child_ids": sorted(child.candidate_id for child in available if child.pattern_type not in expected)})
        return {"grammar": grammar, "supported_legs": sum(leg["result"] == "supported" for leg in legs),
                "observed_legs": len(legs), "required_legs": len(families), "legs": legs}

    for parent in sorted(candidates, key=lambda candidate: candidate.candidate_id):
        evidence = evaluate(parent, leading_convention)
        evidence["status"] = "complete_endpoint_cover" if evidence["supported_legs"] == evidence["required_legs"] and evidence["required_legs"] else "partial" if evidence["supported_legs"] else "unknown"
        evidence["strict_internal_rules_verified"] = False
        if parent.pattern_type == "leading_diagonal":
            evidence["selected_convention"] = leading_convention
            other = "53535" if leading_convention == "33333" else "33333"
            evidence["other_convention"] = evaluate(parent, other)
        parent.subdivision = evidence
        parent.rule = replace(parent.rule, checks=tuple(check for check in parent.rule.checks if check["rule_id"] != "endpoint_subdivision_coverage") + ({
            "rule_id": "endpoint_subdivision_coverage", "result": "pass" if evidence["status"] == "complete_endpoint_cover" else "unknown",
            "observed": evidence["supported_legs"], "expected": evidence["required_legs"],
            "scope": "nested_endpoint_only"},))
        if "wave5_truncation" in parent.count_evidence:
            link_truncated_fifth(parent, evidence["legs"][-1], by_id)
        for leg in evidence["legs"]:
            context = triangle_parent_context(parent, leg["leg"])
            if context:
                compatible_ids = [leg["child_id"], *leg["alternate_child_ids"]]
                for identifier in compatible_ids:
                    if identifier and by_id[identifier].pattern_type in TRIANGLES:
                        by_id[identifier].count_evidence["triangle_contexts"].append(context)
            if not leg["child_id"]:
                continue
            child = by_id[leg["child_id"]]
            parent.child_ids.append(child.candidate_id)
            child.parent_ids.append(parent.candidate_id)
            edges.append({"parent_id": parent.candidate_id, "child_id": child.candidate_id,
                          "leg": leg["leg"], "grammar": evidence["grammar"],
                          "scope": "endpoint_subdivision_support", "strict_internal_rules_verified": False})
    for candidate in candidates:
        candidate.parent_ids = sorted(set(candidate.parent_ids))
        candidate.child_ids = sorted(set(candidate.child_ids))
        candidate.parent_id = candidate.parent_ids[0] if candidate.parent_ids else None
        candidate.degree = "nested" if candidate.parent_ids and candidate.child_ids else "sub" if candidate.parent_ids else "main" if candidate.child_ids else "unassigned"
    return edges


def link_truncated_fifth(parent, leg, by_id):
    truncation = parent.count_evidence["wave5_truncation"]
    identifiers = [leg["child_id"], *leg["alternate_child_ids"]]
    supporter = next(
        (by_id[identifier] for identifier in identifiers if identifier
         and len(by_id[identifier].pivots) == 6
         and wave5_truncation_evidence(by_id[identifier].pivots, ()) is None),
        None,
    )
    truncation["subwaves"] = "five_swing_endpoint_support" if supporter else "unverified"
    truncation["child_id"] = supporter.candidate_id if supporter else None
    parent.rule = replace(parent.rule, checks=tuple(
        check for check in parent.rule.checks if check["rule_id"] != "truncated_fifth_subwaves"
    ) + ({
        "rule_id": "truncated_fifth_subwaves",
        "result": "pass" if supporter else "unknown",
        "observed": supporter.candidate_id if supporter else None,
        "expected": "separate five-swing child with exactly matched wave 4 and wave 5 endpoints",
        "scope": "nested_endpoint_only",
    },))


def triangle_parent_context(parent, leg):
    """A triangle derives an expected thrust direction from a larger count."""
    family = parent.pattern_type
    if family == "impulse" and leg == 4:
        slot, following = "4", "5"
    elif family in ("zigzag", "flat") and leg == 2:
        slot, following = "B", "C"
    elif family.startswith(("double_", "triple_")) and leg == (4 if family.startswith("triple_") else 2):
        slot, following = ("X2", "Z") if family.startswith("triple_") else ("X", "Y")
    else:
        return None
    return {
        "parent_id": parent.candidate_id,
        "parent_family": family,
        "parent_name": parent.pattern_name,
        "slot": slot,
        "next_wave": following,
        "expected_exit": parent.direction,
    }
