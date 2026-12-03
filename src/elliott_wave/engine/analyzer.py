from __future__ import annotations

import json
from datetime import datetime, timezone
from hashlib import sha256
from importlib.metadata import version
from collections.abc import Sequence

from elliott_wave.config import FEATURE_VERSION, RULES_VERSION
from elliott_wave.engine.extensions import extension_allocations, partition_extension
from elliott_wave.engine.features import FEATURE_COLUMNS, choose_price_scale, extract_feature_vector
from elliott_wave.engine.constrained import generate_constrained_branches
from elliott_wave.engine.patterns import PATTERN_SPECS, PATTERN_REGISTRY, PatternSpec, PatternType
from elliott_wave.engine.geometry import LABELS, decorate, first_breach, link_nested_candidates
from elliott_wave.engine.pivots import ConfirmedFractalDetector, PivotDetector, ScipyExtremaDetector, StableScipyDetector
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.engine.ranking import attach_alternate_counts, candidate_order
from elliott_wave.engine.pivots import DirectionalChangeDetector
from elliott_wave.engine.spacetime import (POLICY_VERSION, DEFAULT_DC_THRESHOLDS,
    validate_selection_settings, attach_selection, add_rank_comparison)
from elliott_wave.engine.time_models import TIME_POLICY_VERSION, gann_time_references, validate_time_settings
from elliott_wave.models import AnalysisSnapshot, OHLCVBar, Pivot, RuleOutcome, WaveCandidate, utc_iso


class CandidateGenerator:
    """Generate contiguous pivot windows according to the registered grammars.

    Endpoint and observed interior-bar rules are checked before scoring.
    Required internal subdivisions remain explicit, hypothesis-local evidence.
    """

    def __init__(self, specs: Sequence[PatternSpec] = PATTERN_SPECS, *, flat_band=None):
        self.specs = tuple(specs)
        self.flat_band = flat_band

    @staticmethod
    def _candidate_id(pattern: str, pivots: Sequence[Pivot], scale: str) -> str:
        content = pattern + "|" + scale + "|" + "|".join(
            f"{pivot.timestamp.isoformat()}:{pivot.kind}:{pivot.price:.8f}" for pivot in pivots
        )
        return sha256(content.encode("utf-8")).hexdigest()[:20]

    def generate(
        self,
        bars: Sequence[OHLCVBar],
        pivots: Sequence[Pivot],
        interval: str,
        degree: str = "unassigned",
        scale: str = "window-2",
        include_in_progress: bool = True,
        time_model: str = "fibonacci",
        time_basis: str = "calendar_days",
        price_scale: str = "arithmetic",
    ) -> list[WaveCandidate]:
        candidates: list[WaveCandidate] = []
        for spec in self.specs:
            if spec.composite:
                candidates.extend(self._composites(spec, bars, pivots, scale, time_model, time_basis, include_in_progress, price_scale))
                continue
            width = spec.swing_count + 1
            impulse_children = {}
            for start in range(max(0, len(pivots) - width + 1)):
                window = list(pivots[start : start + width])
                rule = validate_candidate(spec, window, bars=bars, flat_band=self.flat_band, price_scale=price_scale)
                if rule.status == "rejected":
                    continue
                candidate = self._make(spec, bars, window, rule, scale, pivots, False, time_model, time_basis, price_scale)
                candidates.append(candidate)
                if spec.pattern_type == PatternType.IMPULSE:
                    impulse_children[start] = candidate
            if include_in_progress and spec.pattern_type in {PatternType.IMPULSE, PatternType.ZIGZAG, PatternType.FLAT}:
                widths = (3, 4, 5) if spec.pattern_type == PatternType.IMPULSE else (3,)
                for width in widths:
                    for start in range(max(0, len(pivots)-width-6), max(0, len(pivots)-width+1)):
                        window = list(pivots[start:start+width])
                        rule = validate_candidate(spec, window, partial=True, bars=bars,
                                                  flat_band=self.flat_band, price_scale=price_scale)
                        if rule.status != "rejected":
                            candidates.append(self._make(spec, bars, window, rule, scale, pivots, True, time_model, time_basis, price_scale))
            if impulse_children:
                candidates.extend(self._single_extensions(
                    spec, bars, pivots, scale, impulse_children, include_in_progress, time_model, time_basis, price_scale
                ))
        superseded = {identifier for candidate in candidates if candidate.state != "invalidated"
                      and not candidate.count_evidence.get("needs_recount")
                      for identifier in candidate.supersedes_candidate_ids}
        candidates = [candidate for candidate in candidates if candidate.candidate_id not in superseded]
        candidates.sort(
            key=lambda candidate: (
                candidate.features.score if candidate.features.score is not None else -1,
            ),
            reverse=True,
        )
        for rank, candidate in enumerate(candidates, start=1):
            candidate.rank = rank
        return candidates

    def _single_extensions(self, spec, bars, pivots, scale, children, include_in_progress, time_model, time_basis, price_scale):
        """Test a five-swing child inside one actionary leg of a larger impulse."""
        widths = (8, 9, 10) if include_in_progress else (10,)
        for width in widths:
            partial = width < 10
            last_start = len(pivots) - width
            first_start = max(0, last_start - 6) if partial else 0
            for start in range(first_start, last_start + 1):
                fine_window = pivots[start:start+width]
                allocations = None
                for leg in range(1, width - 4, 2):
                    child = children.get(start + leg - 1)
                    if child is None:
                        continue
                    child_prices = [point.price for point in child.pivots]
                    if (child_prices[-1] - child_prices[3]) * (child_prices[1] - child_prices[0]) <= 0:
                        continue
                    # Keep the child endpoints and treat the four internal pivots as lower degree.
                    parent_points, _ = partition_extension(fine_window, leg)
                    rule = validate_candidate(spec, parent_points, partial=partial, bars=bars)
                    if rule.status == "rejected":
                        continue
                    parent = self._make(spec, bars, parent_points, rule, scale, pivots, partial, time_model, time_basis, price_scale)
                    if allocations is None:
                        allocations = extension_allocations(spec, fine_window, bars)
                    parent.count_evidence["extension"] = {
                        "wave": leg,
                        "child_id": child.candidate_id,
                        "pivots": [point.to_dict() for point in child.pivots],
                        "allocations": allocations,
                    }
                    yield parent

    def _make(self, spec, bars, window, rule, scale, all_pivots, partial, time_model="fibonacci", time_basis="calendar_days",
              price_scale="arithmetic"):
        candidate = WaveCandidate(
            candidate_id=self._candidate_id(spec.pattern_type.value, window, scale),
            pattern_type=spec.pattern_type.value, pattern_name=spec.label_zh,
            direction="up" if window[1].price > window[0].price else "down",
            start=window[0].timestamp, end=window[-1].timestamp, pivots=window,
            features=extract_feature_vector(window, spec.pattern_type.value, time_model, time_basis, price_scale), rule=rule,
            state="developing" if partial else "complete", scale=scale,
            is_current=bool(all_pivots and window[-1].index == all_pivots[-1].index),
        )
        is_abc = spec.pattern_type in (PatternType.ZIGZAG, PatternType.FLAT)
        prefix_width = 4 if spec.pattern_type == PatternType.IMPULSE else 3 if is_abc else len(window)
        candidate.hypothesis_id = self._candidate_id(spec.pattern_type.value, window[:prefix_width], scale)
        prefix_sizes = (3, 4, 5) if spec.pattern_type == PatternType.IMPULSE else (3,) if is_abc else ()
        candidate.supersedes_candidate_ids = [self._candidate_id(spec.pattern_type.value, window[:size], scale)
                                             for size in prefix_sizes if size < len(window) and validate_candidate(
                                                 spec, window[:size], partial=True, bars=bars,
                                                 flat_band=self.flat_band, price_scale=price_scale).status != "rejected"]
        decorate(candidate, bars)
        candidate.time_references = gann_time_references(candidate, bars, time_model, time_basis)
        return candidate

    def _composites(self, spec, bars, pivots, scale, time_model, time_basis, include_in_progress, price_scale):
        component_count = spec.swing_count
        full_width = component_count * 3 + 1
        base_type = PatternType.ZIGZAG if "zigzag" in spec.pattern_type else PatternType.FLAT
        prefix_type = f"{spec.pattern_type}:awaiting_c"
        widths = (full_width, full_width - 1) if include_in_progress else (full_width,)
        for width in widths:
            pending = width < full_width
            last_start = len(pivots) - width
            first_start = max(0, last_start - 6) if pending else 0
            for start in range(first_start, last_start + 1):
                whole = list(pivots[start:start+width])
                components = self._match_composite_parts(whole, base_type, component_count, bars, pending,
                                                         flat_band=self.flat_band, price_scale=price_scale)
                if len(components) != component_count:
                    continue
                summary = whole[::3]
                if not pending and validate_candidate(spec, summary).status == "rejected":
                    continue
                reason = "composite_last_component_developing" if pending else "composite_component_endpoints_passed"
                rule = RuleOutcome("provisional", (reason,), (
                    {"rule_id": "component_families", "result": "pass", "observed": [c["pattern_type"] for c in components],
                     "expected": spec.grammar, "scope": "nested_endpoint"},
                    {"rule_id": "component_internal_subdivision", "result": "unknown", "observed": None,
                     "expected": "verify internal motive/corrective subdivisions", "scope": "nested_structure"},
                ))
                candidate = self._make(spec, bars, summary, rule, scale, pivots, False, time_model, time_basis, price_scale)
                candidate.components = components
                prefix = whole if pending else whole[:-1]
                candidate.hypothesis_id = self._candidate_id(prefix_type, prefix, scale)
                if pending:
                    candidate.candidate_id = candidate.hypothesis_id
                    self._mark_pending_component(candidate, whole, pivots, bars)
                else:
                    candidate.supersedes_candidate_ids.append(candidate.hypothesis_id)
                yield candidate

    @staticmethod
    def _match_composite_parts(whole, base_type, count, bars, pending, *, flat_band=None, price_scale="arithmetic"):
        components = []
        for part in range(count):
            points = whole[part*3:part*3+4]
            partial = pending and part == count - 1
            families = (base_type,) if part % 2 == 0 else (PatternType.ZIGZAG, PatternType.FLAT)
            matches = []
            for family in families:
                outcome = validate_candidate(PATTERN_REGISTRY[family], points, partial=partial, bars=bars,
                                             flat_band=flat_band, price_scale=price_scale)
                if outcome.status != "rejected":
                    matches.append((family.value, outcome))
            if not matches:
                break
            family, outcome = matches[0]
            components.append({
                "pattern_type": family,
                "alternate_pattern_types": [other for other, _ in matches[1:]],
                "pivots": [p.to_dict() for p in points],
                "rule": outcome.to_dict(),
                "labels": ["0", "A", "B"] if partial else ["0", "A", "B", "C"],
                "state": "developing" if partial else "complete",
            })
        return components

    @staticmethod
    def _mark_pending_component(candidate, whole, pivots, bars):
        last = whole[-1]
        component_label = LABELS[candidate.pattern_type][-1]
        candidate.state = "developing"
        candidate.stage = f"已观察至 {component_label}-B，待 {component_label}-C"
        candidate.is_current = last.index == pivots[-1].index
        candidate.projections = []
        candidate.target_zone = None
        candidate.invalidation = {}
        candidate.time_references = []
        candidate.count_evidence["pending_component"] = {
            "label": component_label,
            "last_observed": last.to_dict(),
            "next_label": f"{component_label}-C",
        }
        origin, a_end = whole[-3], whole[-2]
        direction = 1 if a_end.price > origin.price else -1
        later = bars[last.index+1:] if 0 <= last.index < len(bars) and bars[last.index].timestamp == last.timestamp else [
            row for row in bars if row.timestamp > last.timestamp
        ]
        broken = first_breach(later, last.price, direction)
        operator = "<" if direction > 0 else ">"
        boundaries = [{
            "scope": "recheck_endpoint", "price": last.price, "operator": operator,
            "label": f"越过 {component_label}-B 端点，重新核对 B 是否结束",
            "breached_at": utc_iso(broken.end_time) if broken else None,
        }]
        if candidate.components[-1]["pattern_type"] == "zigzag":
            invalid = first_breach(later, origin.price, direction, inclusive=True)
            candidate.invalidation = {
                "scope": "in_progress_structure", "price": origin.price, "operator": operator + "=",
                "label": f"触及 {component_label}-A 起点，末段锯齿计数失效",
                "breached_at": utc_iso(invalid.end_time) if invalid else None,
            }
            boundaries.append({**candidate.invalidation, "scope": "invalidate_count"})
            if invalid:
                candidate.state = "invalidated"
                candidate.is_current = False
                candidate.stage = f"{component_label} 段锯齿计数失效"
        if broken and candidate.state != "invalidated":
            candidate.count_evidence["needs_recount"] = True
            candidate.stage = f"{component_label}-B 端点待复核"
        candidate.count_evidence["boundaries"] = boundaries


class ElliottAnalyzer:
    def __init__(self, pivot_detector: PivotDetector | None = None):
        self.pivot_detector = pivot_detector
        self.generator = CandidateGenerator()

    def analyze(
        self,
        bars: Sequence[OHLCVBar],
        symbol: str,
        interval: str,
        data_revision: str,
        source: str | None = None,
        top_n: int = 200,
        pivot_method: str = "scipy",
        pivot_windows: Sequence[int] = (2, 5, 13),
        as_of: datetime | None = None,
        include_in_progress: bool = True,
        leading_convention: str = "33333",
        time_model: str = "fibonacci",
        time_basis: str = "calendar_days",
        history_start: datetime | None = None,
        ranking_mode: str = "relative",
        dc_thresholds: Sequence[float] = DEFAULT_DC_THRESHOLDS,
        adopted_plan: dict | None = None,
        price_scale: str = "arithmetic",
        plan_observed_at: datetime | None = None,
    ) -> AnalysisSnapshot:
        # Explicit history origins are part of snapshot identity.
        if not bars:
            raise ValueError("No bars are available for analysis")
        validate_time_settings(time_model, time_basis)
        validate_selection_settings(ranking_mode, dc_thresholds)
        ordered = sorted(bars, key=lambda bar: bar.timestamp)
        if as_of is not None and as_of.tzinfo is None:
            raise ValueError("as_of must include a timezone")
        boundary = as_of.astimezone(timezone.utc) if as_of else max(bar.end_time for bar in ordered)
        if history_start is not None:
            if history_start.tzinfo is None or history_start >= boundary:
                raise ValueError("历史起点须包含时区且早于观察截止时间")
            ordered = [bar for bar in ordered if bar.timestamp >= history_start]
        ordered = [bar for bar in ordered if bar.end_time <= boundary]
        if not ordered:
            raise ValueError("No completed bars are available at as_of")
        effective_scale = choose_price_scale(
            (value for bar in ordered for value in (bar.analysis_low, bar.analysis_high)), price_scale
        )
        if adopted_plan is not None and (adopted_plan["symbol"], adopted_plan["interval"], adopted_plan["source"]) != (
            symbol, interval, source or ordered[0].source
        ):
            raise ValueError("锁定方案与标的、周期或行情来源不一致")
        if pivot_method not in {"scipy", "fractal", "stable", "directional_change"}:
            raise ValueError("Unknown pivot method")
        if leading_convention not in {"33333", "53535"}:
            raise ValueError("Unknown leading diagonal convention")
        windows = tuple(sorted(set(pivot_windows)))
        if not windows or len(windows) > 5 or any(not isinstance(window, int) or not 1 <= window <= 50 for window in windows):
            raise ValueError("Use one to five pivot windows between 1 and 50")
        pivot_scales: dict[str, list[Pivot]] = {}
        if self.pivot_detector is not None:
            pivot_scales["custom"] = self.pivot_detector.detect(ordered)
        elif pivot_method == "directional_change":
            for threshold in sorted(set(dc_thresholds)):
                pivot_scales[f"dc-{threshold:.8g}"] = DirectionalChangeDetector(threshold).detect(ordered)
        else:
            for window in windows:
                detector = StableScipyDetector(window) if pivot_method == "stable" else ScipyExtremaDetector(window) if pivot_method == "scipy" else ConfirmedFractalDetector(window, window)
                pivot_scales[f"window-{window}"] = detector.detect(ordered)
        for scale_pivots in pivot_scales.values():
            for pivot in scale_pivots:
                clocks = (pivot.timestamp, pivot.confirmed_at, pivot.available_at)
                if (not pivot.confirmed or any(not isinstance(stamp, datetime) or stamp.tzinfo is None for stamp in clocks)
                        or not pivot.timestamp <= pivot.confirmed_at <= pivot.available_at <= boundary
                        or not isinstance(pivot.index, int) or not 0 <= pivot.index < len(ordered)
                        or ordered[pivot.index].timestamp != pivot.timestamp
                        or not ordered[pivot.index].analysis_low <= pivot.price <= ordered[pivot.index].analysis_high):
                    raise ValueError("Pivot adapter returned unconfirmed or unavailable pivots, or inconsistent pivot metadata")
        candidates: list[WaveCandidate] = []
        for scale, scale_pivots in pivot_scales.items():
            candidates.extend(self.generator.generate(ordered, scale_pivots, interval, scale=scale,
                                                      include_in_progress=include_in_progress,
                                                      time_model=time_model, time_basis=time_basis, price_scale=effective_scale))
        plan_state = None
        locked = []
        if adopted_plan is not None:
            locked, plan_state = generate_constrained_branches(
                ordered, pivot_scales, adopted_plan, boundary, self.generator, time_model, time_basis,
                effective_scale, include_in_progress, max_branches=min(30, max(1, top_n)),
                plan_observed_at=plan_observed_at,
            )
            candidates.extend(locked)
        edges = link_nested_candidates(candidates, leading_convention)
        path_cache = {}
        for candidate in candidates:
            attach_selection(candidate, ordered, ranking_mode, time_basis, path_cache)
        structural = pivot_method in {"stable", "directional_change"}
        add_rank_comparison(candidates, structural)
        candidates.sort(key=lambda item: candidate_order(item, structural=structural))
        generated_count = len(candidates)
        for candidate in candidates:
            candidate.rank = 0
        all_candidates = {item.candidate_id: item for item in candidates}
        locked_ids = {item.candidate_id for item in locked}
        ordinary = [item for item in candidates if item.candidate_id not in locked_ids]
        candidates = (locked + ordinary)[:max(1, top_n)]
        retained = {item.candidate_id for item in candidates}
        for rank, candidate in enumerate(candidates, 1):
            candidate.rank = rank
        attach_alternate_counts(all_candidates.values(), candidates)
        tree = [{**edge, "child": all_candidates[edge["child_id"]].to_dict()} for edge in edges if edge["parent_id"] in retained]
        pivots = next(iter(pivot_scales.values()))
        config = {
            "engine_version": "wave-workbench-0.9.1",
            "history_start": history_start.isoformat() if history_start else None,
            "ranking_policy": "historical_endpoint_support_then_relative_score" if structural else "relative_score",
            "ranking_mode": ranking_mode,
            "dc_thresholds": sorted(set(dc_thresholds)),
            "selection_policy_version": POLICY_VERSION,
            "tslearn_version": version("tslearn") if ranking_mode == "spatiotemporal" else None,
            "pivot_method": pivot_method if self.pivot_detector is None else type(self.pivot_detector).__name__,
            "pivot_windows": list(windows),
            "top_n": top_n,
            "scipy_version": version("scipy"),
            "include_in_progress": include_in_progress,
            "leading_convention": leading_convention,
            "time_model": time_model,
            "time_basis": time_basis,
            "time_policy_version": TIME_POLICY_VERSION,
            "price_scale": price_scale,
            "effective_price_scale": effective_scale,
            "adopted_plan_id": adopted_plan["plan_id"] if adopted_plan else None,
            "adopted_plan_version": adopted_plan["plan_version"] if adopted_plan else None,
        }
        pivot_identity = {scale: [pivot.to_dict() for pivot in rows] for scale, rows in pivot_scales.items()}
        identity = json.dumps([symbol, interval, source, data_revision, RULES_VERSION, FEATURE_VERSION, boundary.isoformat(),
                               config, pivot_identity, adopted_plan if plan_state and plan_state["status"] != "not_yet_available" else None], sort_keys=True)
        return AnalysisSnapshot(
            analysis_id=sha256(identity.encode()).hexdigest()[:24],
            symbol=symbol,
            interval=interval,
            as_of=boundary,
            rules_version=RULES_VERSION,
            feature_version=FEATURE_VERSION,
            data_revision=data_revision,
            source=source,
            pivots=pivots,
            candidates=candidates,
            bars=list(ordered),
            pivot_scales=pivot_scales,
            feature_columns=FEATURE_COLUMNS,
            wave_tree=tree,
            quality_summary={
                "bars": len(ordered),
                "pivots": len(pivots),
                "candidates": len(candidates),
                "feature_columns": list(FEATURE_COLUMNS),
                "rule_status": "endpoint_rules_and_explicit_unknown_internal_subdivisions",
                "definition_mode": "swing_proxy",
                "degree_status": "conditional_main_sub_nesting_when_endpoints_match",
                "availability_basis": "nominal_bar_close_zero_delivery_delay_assumed",
                "point_in_time_scope": "bar_confirmation_only_current_cached_revision",
                "vendor_revision_available_at": "unknown",
                "generated_candidates": generated_count,
                "retained_candidates": len(candidates),
                "analysis_config": config,
                "adopted_plan_state": plan_state,
                "adopted_plan_input": adopted_plan if plan_state and plan_state["status"] != "not_yet_available" else None,
                "constrained_candidates": len(locked),
            },
        )
