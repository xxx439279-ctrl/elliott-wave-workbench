def candidate_order(candidate, structural=False, score_mode=None):
    """Prefer observed historical decomposition in the stable extraction mode.

    This is an evidence ordering, not a probability or a proof of wave degree.
    Unknown subdivisions remain eligible alternatives, with no score rewrite.
    """
    evidence = candidate.subdivision or {}
    supported = evidence.get("supported_legs", 0)
    observed = evidence.get("observed_legs", 0)
    coverage = supported / observed if observed else 0
    selection = getattr(candidate, "selection", {})
    counting = getattr(candidate, "count_evidence", {})
    truncated = counting.get("wave5_truncation", {})
    score = (candidate.features.space_score * 100 if candidate.features.space_score is not None else None) if score_mode == "price_only" else candidate.features.score if score_mode == "relative" else selection.get("selected_score", candidate.features.score)
    return (not candidate.is_current, candidate.state == "invalidated",
            counting.get("needs_recount", False), truncated.get("subwaves") == "unverified",
            -coverage if structural else 0, -supported if structural else 0,
            -(score if score is not None else -1), -candidate.end.timestamp(), candidate.candidate_id)


def attach_alternate_counts(ranked, retained):
    """Show competing counts on identical endpoints, collapsing copies across scales."""
    def span(candidate):
        first, last = candidate.pivots[0], candidate.pivots[-1]
        return first.timestamp, first.price, last.timestamp, last.price

    def structure(candidate):
        return candidate.pattern_type, tuple((point.timestamp, point.price) for point in candidate.pivots)

    groups = {span(candidate): {} for candidate in retained}
    for candidate in ranked:
        group = groups.get(span(candidate))
        if group is not None and candidate.state != "invalidated":
            group.setdefault(structure(candidate), candidate)

    for candidate in retained:
        group = groups[span(candidate)]
        own_structure = structure(candidate)
        alternatives = []
        for signature, other in group.items():
            if signature == own_structure:
                continue
            alternatives.append({
                "candidate_id": other.candidate_id,
                "pattern_name": other.pattern_name,
                "state": other.state,
                "scale": other.scale,
                "rank": other.rank or None,
                "needs_recount": other.count_evidence.get("needs_recount", False),
                "extended_wave": other.count_evidence.get("extension", {}).get("wave"),
                "pivots": [{"label": label, "price": point.price, "timestamp": point.timestamp.isoformat()}
                           for label, point in zip(other.labels, other.pivots)],
            })
            if len(alternatives) == 3:
                break
        if alternatives:
            candidate.count_evidence["alternates"] = alternatives
            candidate.count_evidence["alternate_count"] = len(group) - (own_structure in group)
