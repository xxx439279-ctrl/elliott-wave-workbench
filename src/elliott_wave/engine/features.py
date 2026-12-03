from __future__ import annotations

import math
from collections.abc import Sequence

from elliott_wave.models import FeatureVector, Pivot
from elliott_wave.engine.time_models import GANN_CYCLES, GANN_RATIOS, TIME_POLICY_VERSION, duration_units, validate_time_settings


FEATURE_COLUMNS = (
    "price_fibonacci_fit",
    "price_role_fit",
    "time_cycle_fit",
    "time_role_fit",
)
PRICE_RATIOS = (0.236, 0.382, 0.5, 0.618, 0.786, 1.0, 1.272, 1.618, 2.0, 2.618)
TIME_RATIOS = (0.382, 0.5, 0.618, 1.0, 1.618, 2.0, 2.618, 4.236)
from elliott_wave.engine.patterns import PatternType


def choose_price_scale(prices, requested):
    if requested not in {"arithmetic", "log", "auto"}:
        raise ValueError("未知价格尺度")
    if requested == "arithmetic":
        return requested
    prices = list(prices)
    if not prices or any(not math.isfinite(price) or price <= 0 for price in prices):
        return "arithmetic"
    if requested == "log" or max(prices) / 1.5 >= min(prices):
        return "log"
    return "arithmetic"


def leg_amplitude(first, last, scale):
    if scale == "log":
        return abs(math.log(last) - math.log(first))
    return abs(last - first)


def _similarity_to_targets(value: float, targets: Sequence[float]) -> float | None:
    if not math.isfinite(value) or value <= 0 or not targets:
        return None
    distance = min(abs(math.log(value / target)) for target in targets)
    return max(0.0, min(1.0, math.exp(-distance / 0.32)))


def _mean(values: Sequence[float | None]) -> float | None:
    available = [value for value in values if value is not None]
    if not available:
        return None
    return sum(available) / len(available)


def _role_profile(pattern_type):
    """Declared research preferences, not additional Elliott hard rules.

    Roles derive from the registered grammar. Numeric target sets are a
    transparent, uncalibrated policy; the common time set never assumes that
    contracting prices imply contracting durations.
    """
    family = PatternType(pattern_type)
    retrace = (0.382, 0.5, 0.618, 0.786)
    equality = (0.618, 1.0, 1.618)
    if family == PatternType.IMPULSE:
        return [(1, 0, retrace, "2/1"), (2, 0, equality + (2.618,), "3/1"),
                (3, 2, retrace, "4/3"), (4, 0, equality, "5/1")]
    if family in {PatternType.LEADING_DIAGONAL, PatternType.ENDING_DIAGONAL}:
        wedge = (0.618, 0.786, 1.272, 1.618)
        return [(1, 0, retrace, "2/1"), (2, 0, wedge, "3/1"),
                (3, 1, wedge, "4/2"), (4, 2, wedge, "5/3")]
    if family in {PatternType.ZIGZAG, PatternType.FLAT}:
        return [(1, 0, retrace if family == PatternType.ZIGZAG else (1.0, 1.272, 1.618), "B/A"),
                (2, 0, equality, "C/A")]
    if family in {PatternType.CONTRACTING_TRIANGLE, PatternType.EXPANDING_TRIANGLE}:
        targets = (0.618, 0.786) if family == PatternType.CONTRACTING_TRIANGLE else (1.272, 1.618)
        return [(i, i-1, targets, f"{'ABCDE'[i]}/{'ABCDE'[i-1]}") for i in range(1, 5)]
    triple = family in {PatternType.TRIPLE_ZIGZAG, PatternType.TRIPLE_FLAT}
    zigzag = family in {PatternType.DOUBLE_ZIGZAG, PatternType.TRIPLE_ZIGZAG}
    connector = retrace if zigzag else equality
    roles = [(1, 0, connector, "X₁/W"), (2, 0, equality, "Y/W")]
    if triple:
        roles += [(3, 2, connector, "X₂/Y"), (4, 2, equality, "Z/Y"), (4, 0, equality, "Z/W")]
    return roles


def extract_feature_vector(pivots: Sequence[Pivot], pattern_type: str | None = None,
                           time_model: str = "fibonacci", time_basis: str = "calendar_days",
                           price_scale: str = "arithmetic") -> FeatureVector:
    """Build one fixed-width candidate row and its equal-family relative score.

    The price and time columns are intentionally kept separate. An eventual
    calibrated probability must be introduced as a separately versioned model.
    """
    profile = str(pattern_type) if pattern_type else "generic"
    validate_time_settings(time_model, time_basis)
    effective_scale = choose_price_scale((point.price for point in pivots), price_scale)
    price_basis = "log_adjusted_price" if effective_scale == "log" else "absolute_adjusted_price"
    if len(pivots) < 3:
        values: tuple[float | None, ...] = (None, None, None, None)
        return FeatureVector(FEATURE_COLUMNS, values, None, None, None, 0.0, profile=profile, price_scale=effective_scale)

    price_lengths = [leg_amplitude(a.price, b.price, effective_scale) for a, b in zip(pivots, pivots[1:])]
    durations = duration_units(pivots, time_basis)
    role_specs = _role_profile(pattern_type) if pattern_type else [(i, i-1, (0.5, 1.0, 1.618), f"{i+1}/{i}") for i in range(1, len(price_lengths))]
    adjacent_specs = [(i, i-1, PRICE_RATIOS, f"{i+1}/{i}") for i in range(1, len(price_lengths))]
    measurements = []

    def measure(family, column, lengths, specs, common_targets=None, model="shared_price"):
        fits = []
        for numerator, denominator, targets, role in specs:
            targets = common_targets or targets
            observed = (numerator < len(lengths) and denominator < len(lengths)
                        and math.isfinite(lengths[denominator]) and math.isfinite(lengths[numerator])
                        and lengths[denominator] > 0 and lengths[numerator] > 0)
            ratio = lengths[numerator] / lengths[denominator] if observed else None
            if ratio is not None and (not math.isfinite(ratio) or ratio <= 0):
                ratio = None
            fit = _similarity_to_targets(ratio, targets) if ratio is not None else None
            measurements.append({"family": family, "column": column, "profile": profile,
                                 "relationship": role, "swing_pair": [denominator+1, numerator+1],
                                 "observed_ratio": ratio, "tested_targets": list(targets),
                                 "nearest_target": min(targets, key=lambda target: abs(math.log(ratio/target))) if ratio is not None else None,
                                 "fit": fit, "status": "observed" if fit is not None else "unavailable",
                                 "basis": price_basis if family == "price" else time_basis,
                                 "model": model, "measurement": "ratio", "unit": "ratio",
                                 "policy": "soft_uncalibrated_preference"})
            fits.append(fit)
        return _mean(fits)

    price_fit = measure("price", FEATURE_COLUMNS[0], price_lengths, adjacent_specs)
    price_role = measure("price", FEATURE_COLUMNS[1], price_lengths, role_specs)
    fib_fit = fib_role = gann_fit = gann_role = None
    if time_model in {"fibonacci", "hybrid"}:
        fib_fit = measure("time", FEATURE_COLUMNS[2], durations, adjacent_specs, TIME_RATIOS, "fibonacci")
        fib_role = measure("time", FEATURE_COLUMNS[3], durations, role_specs, TIME_RATIOS if pattern_type else (0.5, 1.0, 2.0), "fibonacci")
    if time_model in {"gann", "hybrid"}:
        cycle_fits = []
        for index, duration in enumerate(durations):
            fit = _similarity_to_targets(duration, GANN_CYCLES)
            cycle_fits.append(fit)
            measurements.append({"family": "time", "column": FEATURE_COLUMNS[2], "profile": profile,
                                 "relationship": f"duration_{index+1}", "swing_pair": [index+1],
                                 "observed_ratio": None, "observed_value": duration if fit is not None else None,
                                 "tested_targets": list(GANN_CYCLES),
                                 "nearest_target": min(GANN_CYCLES, key=lambda target: abs(math.log(duration/target))) if fit is not None else None,
                                 "fit": fit, "status": "observed" if fit is not None else "unavailable",
                                 "basis": time_basis, "unit": time_basis, "model": "gann", "measurement": "duration",
                                 "policy": "soft_uncalibrated_preference"})
        gann_fit = _mean(cycle_fits)
        gann_role = measure("time", FEATURE_COLUMNS[3], durations, role_specs, GANN_RATIOS, "gann")
    time_fit = _mean((fib_fit, gann_fit))
    time_role = _mean((fib_role, gann_role))
    space_score = _mean((price_fit, price_role))
    time_score = _mean((time_fit, time_role))
    score = None if space_score is None or time_score is None else 100.0 * (0.5 * space_score + 0.5 * time_score)
    values = (price_fit, price_role, time_fit, time_role)
    coverage = sum(row["status"] == "observed" for row in measurements) / len(measurements) if measurements else 0
    time_models = {"selected": time_model, "basis": time_basis, "policy_version": TIME_POLICY_VERSION,
                   "weights": {"fibonacci": 0.5 if time_model == "hybrid" else int(time_model == "fibonacci"),
                               "gann": 0.5 if time_model == "hybrid" else int(time_model == "gann")},
                   "fibonacci": {"cycle_fit": fib_fit, "role_fit": fib_role, "score": _mean((fib_fit, fib_role))},
                   "gann": {"cycle_fit": gann_fit, "role_fit": gann_role, "score": _mean((gann_fit, gann_role)),
                            "cycles": list(GANN_CYCLES), "ratios": list(GANN_RATIOS)}}
    return FeatureVector(FEATURE_COLUMNS, values, space_score, time_score, score, coverage, tuple(measurements), profile,
                         time_models, price_scale=effective_scale)
