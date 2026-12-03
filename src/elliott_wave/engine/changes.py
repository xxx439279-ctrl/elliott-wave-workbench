def _same_hypothesis(previous, current):
    if not previous.get("hypothesis_id") or previous["hypothesis_id"] != current.get("hypothesis_id"):
        return False
    if previous.get("anchor_constraint") or current.get("anchor_constraint"):
        key = ("timestamp", "kind", "price")
        before = [tuple(point[field] for field in key) for point in previous.get("pivots", [])]
        after = [tuple(point[field] for field in key) for point in current.get("pivots", [])]
        return bool(before) and after[:len(before)] == before
    return True


def compare_snapshots(previous, current):
    """Describe observed differences, without inventing a causal explanation."""
    if (previous["symbol"], previous["interval"], previous.get("source")) != (current["symbol"], current["interval"], current.get("source")):
        raise ValueError("只能比较同标的、同周期、同来源快照")
    reasons = []
    old_config = previous.get("quality_summary", {}).get("analysis_config", {})
    new_config = current.get("quality_summary", {}).get("analysis_config", {})
    if old_config != new_config:
        reasons.append("分析配置变化")
    if (previous.get("rules_version"), previous.get("feature_version")) != (current.get("rules_version"), current.get("feature_version")):
        reasons.append("规则或特征版本变化")
    old_bars, new_bars = previous.get("bars", []), current.get("bars", [])
    if old_bars and new_bars and old_bars[0]["timestamp"] != new_bars[0]["timestamp"]:
        reasons.append("历史输入起点变化")
    old_by_time = {row["timestamp"]: row for row in old_bars}
    revised_count = sum(old_by_time[row["timestamp"]] != row for row in new_bars if row["timestamp"] in old_by_time)
    if revised_count:
        reasons.append("重叠行情被修订")
    old_plan = previous.get("quality_summary", {}).get("adopted_plan_state") or {}
    new_plan = current.get("quality_summary", {}).get("adopted_plan_state") or {}
    plan_fields = ("plan_id", "plan_version", "status")
    if any(old_plan.get(field) != new_plan.get(field) for field in plan_fields):
        reasons.append("锁定方案或状态变化")
    scales = {}
    for scale in sorted(set(previous.get("pivot_scales", {})) | set(current.get("pivot_scales", {}))):
        old = previous.get("pivot_scales", {}).get(scale, [])
        new = current.get("pivot_scales", {}).get(scale, [])
        scales[scale] = {"previous_count": len(old), "current_count": len(new),
                         "append_only": new[:len(old)] == old, "changed": old != new}
    if any(row["changed"] for row in scales.values()):
        reasons.append("确认浪点流变化")
    def top(snapshot):
        return next((c for c in snapshot.get("candidates", []) if c.get("is_current") and c.get("state") != "invalidated"), None)
    old_top, new_top = top(previous), top(current)
    same_path = bool(old_top and new_top and (
        _same_hypothesis(old_top, new_top)
        or old_top["candidate_id"] in new_top.get("supersedes_candidate_ids", [])
    ))
    new_candidates = current.get("candidates", [])
    old_followup = None
    if old_top:
        old_followup = next((c for c in new_candidates if c["candidate_id"] == old_top["candidate_id"]), None)
        if old_followup is None and old_top.get("hypothesis_id"):
            old_followup = next((c for c in new_candidates if _same_hypothesis(old_top, c)), None)
        if old_followup is None:
            old_followup = next((c for c in new_candidates
                                 if old_top["candidate_id"] in c.get("supersedes_candidate_ids", [])), None)
    if old_followup and old_followup.get("state") == "invalidated":
        reasons.append("原首选路径已失效")
    elif (old_followup and old_followup.get("count_evidence", {}).get("needs_recount")
          and not old_top.get("count_evidence", {}).get("needs_recount")):
        reasons.append("原首选的最后端点被越过，需复核该浪是否结束")
    if same_path and old_top["candidate_id"] != new_top["candidate_id"]:
        reasons.append("同一路径继续延伸")
    elif old_top and new_top and old_top["candidate_id"] != new_top["candidate_id"]:
        reasons.append("首选替代路径更换")
        if old_followup and old_followup.get("count_evidence", {}).get("needs_recount"):
            reasons.append("原路径仍可查看，最后端点待复核")
        elif old_followup and old_followup.get("state") != "invalidated":
            reasons.append("原路径仍保留为有效备选")
    if old_top and not new_top:
        reasons.append("当前没有有效首选候选")
    elif new_top and not old_top:
        reasons.append("出现有效首选候选")
    def evidence(candidate):
        if not candidate:
            return None
        subdivision = candidate.get("subdivision", {})
        return {"candidate_id": candidate["candidate_id"], "pattern": candidate.get("pattern_type"),
                "scale": candidate.get("scale"), "state": candidate.get("state"),
                "score": candidate.get("features", {}).get("score"),
                "touched_boundaries": [row for row in candidate.get("count_evidence", {}).get("boundaries", [])
                                       if row.get("breached_at")],
                "supported_legs": subdivision.get("supported_legs"),
                "observed_legs": subdivision.get("observed_legs")}
    if not reasons:
        reasons.append("首选结构及输入证据未见变化")
    return {"previous_id": previous["analysis_id"], "current_id": current["analysis_id"],
            "previous_as_of": previous["as_of"], "current_as_of": current["as_of"],
            "revised_bars_count": revised_count,
            "plan_change": {"previous": {field: old_plan[field] for field in plan_fields if field in old_plan},
                            "current": {field: new_plan[field] for field in plan_fields if field in new_plan}},
            "observed_changes": reasons, "pivot_scales": scales, "same_hypothesis": same_path,
            "previous_top_id": old_top["candidate_id"] if old_top else None,
            "current_top_id": new_top["candidate_id"] if new_top else None,
            "previous_path_status": old_followup.get("state") if old_followup else "not_retained_or_absent",
            "ranking_evidence": {"previous_top": evidence(old_top), "current_top": evidence(new_top),
                                 "previous_path_now": evidence(old_followup)},
            "scope": "observed_differences_not_causal_proof"}
