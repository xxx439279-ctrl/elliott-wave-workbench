"""Inspectable endpoint rules; missing internal subdivisions stay unknown.

Primary reference: TradingView, Elliott wave theory and tools. Other families
use declared endpoint geometry, without claiming exact V5 compatibility.
"""
from __future__ import annotations

import math
from collections.abc import Sequence

from elliott_wave.engine.patterns import PatternSpec, PatternType
from elliott_wave.engine.pit_policy import FlatBand, retracement_ratio
from elliott_wave.engine.grammar import subdivision_grammar
from elliott_wave.models import Pivot, RuleOutcome


def validate_candidate(spec: PatternSpec, pivots: Sequence[Pivot], partial: bool = False, bars=None,
                       *, inspect_flat_threshold: bool = False, flat_band: FlatBand | None = None,
                       price_scale: str = "arithmetic") -> RuleOutcome:
    checks = []

    def check(rule_id, passed, observed, expected, scope="endpoint"):
        checks.append({"rule_id": rule_id, "result": "pass" if passed else "fail",
                       "observed": observed, "expected": expected, "scope": scope})

    def outcome():
        failed = tuple(row["rule_id"] for row in checks if row["result"] == "fail")
        if failed:
            return RuleOutcome("rejected", failed, tuple(checks))
        checks.append({"rule_id": "internal_subdivision", "result": "unknown",
                       "observed": None, "expected": "3-3-3-3-3 or declared 5-3-5-3-5" if spec.pattern_type == PatternType.LEADING_DIAGONAL else subdivision_grammar(spec.pattern_type)[0], "scope": "nested_structure"})
        return RuleOutcome("provisional", ("endpoint_rules_passed_internal_structure_unverified",), tuple(checks))

    count = len(pivots)
    diagonal = spec.pattern_type in (PatternType.LEADING_DIAGONAL, PatternType.ENDING_DIAGONAL)
    allowed = (2, 3, 4, 5) if spec.pattern_type == PatternType.IMPULSE else (
        (5,) if diagonal else (3,) if spec.pattern_type in (PatternType.ZIGZAG, PatternType.FLAT) else ()
    )
    if (partial and count not in allowed) or (not partial and count != spec.swing_count + 1):
        return RuleOutcome("rejected", ("incorrect_pivot_count",))
    if any(not math.isfinite(p.price) for p in pivots):
        return RuleOutcome("rejected", ("non_finite_price",))
    if any(a.timestamp >= b.timestamp or a.index >= b.index for a, b in zip(pivots, pivots[1:])):
        return RuleOutcome("rejected", ("timestamps_not_increasing",))
    if any(a.kind == b.kind for a, b in zip(pivots, pivots[1:])):
        return RuleOutcome("rejected", ("pivots_do_not_alternate",))
    if any((b.price - a.price) * (1 if b.kind == "high" else -1) <= 0 for a, b in zip(pivots, pivots[1:])):
        return RuleOutcome("rejected", ("swing_direction_inconsistent_with_extrema",))
    if spec.composite:
        if spec.pattern_type in (PatternType.DOUBLE_ZIGZAG, PatternType.TRIPLE_ZIGZAG) and not partial:
            direction = 1 if pivots[1].price > pivots[0].price else -1
            if (pivots[-1].price - pivots[0].price) * direction <= 0:
                return RuleOutcome("rejected", ("multiple_zigzag_lacks_net_progress",))
        return RuleOutcome("pending_structure", ("nested_components_not_supplied",), ({
            "rule_id": "nested_components", "result": "unknown", "expected": spec.grammar,
            "observed": None, "scope": "nested_structure"},))

    prices = [pivot.price for pivot in pivots]
    direction = 1 if prices[1] > prices[0] else -1
    p = [value * direction for value in prices]
    lengths = [abs(b - a) for a, b in zip(prices, prices[1:])]
    family = spec.pattern_type

    def check_interior(rule_id, start, end, boundary, strict=False):
        if bars is None:
            return
        indexed = (0 <= start.index < end.index < len(bars)
                   and bars[start.index].timestamp == start.timestamp and bars[end.index].timestamp == end.timestamp)
        observed = list(bars[start.index+1:end.index]) if indexed else [bar for bar in bars if start.timestamp < bar.timestamp < end.timestamp]
        extreme = (min(bar.analysis_low for bar in observed) if direction > 0 else max(bar.analysis_high for bar in observed)) if observed else None
        passed = extreme is None or ((extreme > boundary if strict else extreme >= boundary) if direction > 0 else (extreme < boundary if strict else extreme <= boundary))
        check(rule_id, passed, {"interior_bars": len(observed), "price_extreme": extreme},
              {"boundary": boundary, "operator": (">" if strict else ">=") if direction > 0 else ("<" if strict else "<=")}, "observed_interior_bar_range")

    if family == PatternType.IMPULSE:
        if count >= 3:
            check("wave_2_exceeds_wave_1_origin", p[2] >= p[0], prices[2], "wave2 must not retrace more than 100% of wave1")
            check_interior("wave_2_interior_origin_breach", pivots[1], pivots[2], prices[0])
        if count >= 4:
            check("wave_3_must_extend_beyond_wave_1", p[3] > p[1], prices[3], f"beyond {prices[1]}")
            check_interior("wave_3_interior_crosses_wave_2_end", pivots[2], pivots[3], prices[2])
        if count >= 5:
            check("wave_4_overlaps_wave_1", p[4] >= p[1], prices[4], f"must not pass wave1 boundary at {prices[1]}")
            check_interior("wave_4_interior_overlap", pivots[3], pivots[4], prices[1])
        if count == 6:
            check("wave_3_is_shortest", lengths[2] >= min(lengths[0], lengths[4]), lengths[2], min(lengths[0], lengths[4]))
            check_interior("wave_5_interior_crosses_wave_4_end", pivots[4], pivots[5], prices[4])
        else:
            checks.append({"rule_id": "wave_3_not_shortest", "result": "unknown", "observed": None,
                           "expected": "requires completed wave5", "scope": "endpoint"})
    elif family in (PatternType.ZIGZAG, PatternType.FLAT):
        ratio = lengths[1] / lengths[0]
        check_interior("abc_a_interior_crosses_origin", pivots[0], pivots[1], prices[0])
        if not partial:
            check_interior("abc_c_interior_crosses_b_end", pivots[2], pivots[3], prices[2])
        if family == PatternType.ZIGZAG:
            check("zigzag_b_retraces_entire_a", ratio < 1, ratio, "B/A < 1")
            check_interior("zigzag_b_interior_origin_breach", pivots[1], pivots[2], prices[0], strict=True)
            if not partial:
                check("zigzag_c_must_extend_beyond_a", p[3] > p[1], prices[3], f"beyond {prices[1]}")
        else:
            if flat_band is not None:
                measured = retracement_ratio(*prices[:3], price_scale)
                check("flat_classification_floor", measured >= flat_band.floor, measured,
                      flat_band.floor, "classification_floor")
                checks.append({"rule_id": "flat_continuous_penalty", "result": "soft",
                               "observed": measured, "expected": flat_band.no_penalty_at,
                               "score_penalty": flat_band.penalty(measured) if measured >= flat_band.floor else None,
                               "scope": "shape_preference", "price_scale": price_scale})
            elif inspect_flat_threshold and ratio < 0.9:
                checks.append({"rule_id": "flat_b_retracement_below_90_percent", "result": "unknown",
                               "observed": ratio, "expected": "B/A >= 0.9 in the standard screen",
                               "scope": "research_screen"})
            else:
                check("flat_b_retracement_below_90_percent", ratio >= 0.9, ratio, "B/A >= 0.9")
    elif diagonal:
        check("diagonal_wave2_origin", p[2] > p[0], prices[2], "wave2 must not pass wave1 origin")
        check("diagonal_wave3_advances", p[3] > p[1], prices[3], "wave3 beyond wave1")
        check("diagonal_wave4_progresses", p[4] > p[2], prices[4], "wave4 beyond wave2 in trend direction")
        check("diagonal_requires_overlap", p[4] <= p[1], prices[4], "wave4 overlaps wave1")
        contracting = lengths[0] > lengths[2] and lengths[1] > lengths[3]
        expanding = lengths[0] < lengths[2] and lengths[1] < lengths[3]
        if partial:
            check("diagonal_prefix_wedge_geometry", contracting or expanding, lengths,
                  "observed motive and corrective legs contract together or expand together")
            checks.append({"rule_id": "diagonal_wave5_pending", "result": "unknown", "observed": None,
                           "expected": "wave5 is required to classify the completed wedge", "scope": "endpoint"})
            return outcome()
        contracting = contracting and lengths[2] > lengths[4]
        expanding = expanding and lengths[2] < lengths[4]
        check("diagonal_wedge_geometry", contracting or expanding, lengths, "motive and corrective legs contract together or expand together")
        if family == PatternType.LEADING_DIAGONAL:
            check("leading_diagonal_wave5_advances", p[5] > p[3], prices[5], "wave5 beyond wave3")
    elif family in (PatternType.CONTRACTING_TRIANGLE, PatternType.EXPANDING_TRIANGLE):
        # Compare A/C/E and B/D. The start of A is outside those trendlines.
        contracting = p[1] > p[3] > p[5] and p[2] < p[4] and p[5] > p[0]
        expanding = p[1] < p[3] < p[5] and p[0] > p[2] > p[4]
        expect_contract = family == PatternType.CONTRACTING_TRIANGLE
        check("triangle_boundaries_not_contracting" if expect_contract else "triangle_boundaries_not_expanding",
              contracting if expect_contract else expanding,
              {"A_C_E": prices[1::2], "B_D": prices[2::2], "B_exceeds_A_origin": p[2] < p[0]},
              "A–C–E and B–D form the declared boundaries, with net retracement at E")
    return outcome()
