"""Market-only forecasts for the historical publication replay."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from functools import lru_cache
from itertools import combinations
from math import log1p
from statistics import mean

from elliott_wave.engine.analyzer import CandidateGenerator
from elliott_wave.engine.features import extract_feature_vector
from elliott_wave.engine.geometry import LABELS
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.pit_market import Session, StudyBar, period_number
from elliott_wave.engine.pit_policy import ForecastPolicy, retracement_ratio
from elliott_wave.engine.pit_ranking import protected_order, score_terms
from elliott_wave.engine.pivots import ConfirmedFractalDetector, DirectionalChangeDetector
from elliott_wave.engine.reference_cases import MARKET_TZ
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.models import Pivot


STANDARD = ("impulse", "zigzag", "flat", "contracting_triangle", "expanding_triangle")
ENHANCED = (*STANDARD, "leading_diagonal", "ending_diagonal", "double_zigzag",
            "double_flat", "triple_zigzag", "triple_flat")
CORRECTIONS = ("zigzag", "flat")
DAILY_CONFIRMATION = (0.08, 0.13, 0.21)
FIBONACCI_CAP = 0.786
OPS = {"<": lambda price, level: price < level, ">": lambda price, level: price > level,
       "<=": lambda price, level: price <= level, ">=": lambda price, level: price >= level}


def bar_trade_date(bar: StudyBar, kind: str):
    return bar.high_session if kind == "high" else bar.low_session


def describe_point(bars, point, label):
    return {"date": bar_trade_date(bars[point.index], point.kind).isoformat(), "label": label,
            "kind": point.kind, "price": point.price, "confirmation_at": point.available_at.isoformat()}


def direction(first, next_point):
    return "up" if next_point.price > first.price else "down"


def reverse(side):
    return "up" if side == "down" else "down"


def level(price, operator, scope):
    return {"price": price, "operator": operator, "scope": scope}


def breach(bar: Session, boundary: dict) -> bool:
    op = boundary["operator"]
    value = bar.close if boundary.get("basis") == "close" else bar.low if op.startswith("<") else bar.high
    return OPS[op](value, boundary["price"])


def structurally_live(bars, after_index, boundary):
    if boundary is None:
        return True
    op = boundary["operator"]
    use_low = op.startswith("<")
    return not any(OPS[op](bar.low if use_low else bar.high, boundary["price"])
                   for bar in bars[after_index+1:])


def forming_point(bars, points, side):
    since = points[-1]
    # Monthly/quarterly bars can contain substantial action before and after
    # a pivot. Without a new daily-derived observation, do not use that
    # same bar's opposite extreme as construction of a later point.
    observations = bars[since.index+1:]
    if not observations:
        return None
    select = max if side == "up" else min
    key = (lambda bar: bar.high) if side == "up" else (lambda bar: bar.low)
    bar = select(observations, key=key)
    price = key(bar)
    if (price - since.price) * (1 if side == "up" else -1) <= 0:
        return None
    return {"date": bar_trade_date(bar, "high" if side == "up" else "low").isoformat(),
            "price": price, "observed_at": bar.end_time.isoformat()}


def forecast_row(bars, points, labels, family, wave, side, boundary, fit, detector,
                 *, components=(), evidence=0.0, watch=None, policy=None, deductions=None):
    if not structurally_live(bars, points[-1].index, boundary):
        return None
    provisional = forming_point(bars, points, side)
    if policy and policy.version == "0.9.8":
        terms = score_terms(bars,points,fit,provisional,components,side)
        terms.update({key:-value for key,value in (deductions or {}).items()})
        return {"family":family,"wave":wave,"direction":side,"score":round(sum(terms.values()),7),
                "score_terms":terms, "confirmed_points":[describe_point(bars,p,label) for p,label in
                                                         zip(points,labels,strict=True)],
                "forming_point":provisional,"invalidation":boundary,"guideline_boundary":watch,
                "component_families":list(components),"detector":detector}
    amplitude = (max(point.price for point in points) / min(point.price for point in points)) - 1
    span = points[-1].index - points[0].index
    lag = len(bars) - 1 - points[-1].index
    # Coverage, recency and ratio-fit are in common units across families.
    # Favor multi-year degrees when sizeable, without selecting an anchor
    # or wave family from the author annotation.
    recency = 10 / (1 + lag / max(2, min(22, span * 0.3)))
    amplitude_score = 45 * amplitude / (1 + amplitude)
    if policy and components:
        # Compare motions at the component's degree. One remote low cannot
        # contribute its entire multi-decade ratio to every component.
        segments = [points[i:i+4] for i in range(0, len(points)-2, 3)]
        amplitude_score = 45 * mean(1-min(p.price for p in segment)/max(p.price for p in segment)
                                    for segment in segments)
    span_bonus = 13 * log1p(span) / log1p(len(bars))
    score = float(fit or 0) * 0.39 + amplitude_score + recency + span_bonus + evidence
    if policy and deductions:
        score -= sum(deductions.values())
    row = {"family": family, "wave": wave, "direction": side, "score": round(score, 7),
            "confirmed_points": [describe_point(bars, p, label) for p, label in zip(points, labels, strict=True)],
            "forming_point": provisional, "invalidation": boundary, "guideline_boundary": watch,
            "component_families": list(components), "detector": detector}
    if policy:
        row["score_terms"] = {"price_time_fit": float(fit or 0)*.39, "role_amplitude": amplitude_score,
                              "recency": recency, "span_bonus": span_bonus, "family_bonus": evidence,
                              **{key: -value for key, value in (deductions or {}).items()}}
    return row


def last_seen_recently(bars, points):
    span = points[-1].index - points[0].index
    lag = len(bars) - 1 - points[-1].index
    return lag <= max(3, min(25, span // 2))


def generic_candidates(bars, pivots, detector, enhanced, policy=None):
    generator = CandidateGenerator([get_pattern(family) for family in (ENHANCED if enhanced else STANDARD)],
                                   flat_band=policy.flat if policy else None)
    price_scale = policy.price_scale if policy else "arithmetic"
    for row in generator.generate(bars, pivots, bars[-1].interval, time_basis="bars", price_scale=price_scale):
        if row.state != "developing":
            if row.pattern_type not in ("contracting_triangle", "expanding_triangle") or not last_seen_recently(bars, row.pivots):
                continue
            points = row.pivots
            # The direction of the terminal thrust is the opposite of the
            # initial leg of an A–E triangle. Parent slot remains unspecified.
            side = reverse(row.direction)
            boundary = level(points[-1].price, "<" if side == "up" else ">", "triangle_e")
            signal = forecast_row(bars, points, row.labels, row.pattern_type, "post-E",
                                  side, boundary, row.features.score, detector, policy=policy)
        elif row.count_evidence.get("pending_component"):
            pending = row.count_evidence["pending_component"]
            points = []
            labels = ["0"]
            components = []
            for component, role in zip(row.components, LABELS[row.pattern_type][1:], strict=False):
                components.append(component["pattern_type"])
                piv = component["pivots"][bool(points):]
                points.extend(Pivot(p["index"], bars[p["index"]].timestamp, p["price"], p["kind"],
                                    True, datetime.fromisoformat(p["available_at"]),
                                    datetime.fromisoformat(p["available_at"])) for p in piv)
                labels.extend(f"{role}-{label}" for label in component["labels"][1:])
            side = direction(points[-3], points[-2])
            if not terminal_still_forming(bars, points, side):
                continue
            signal = forecast_row(bars, points, labels, "wxyxz" if len(components) == 5 else "wxy",
                                  pending["next_label"], side, row.invalidation or None,
                                  row.features.score, detector, components=components, policy=policy,
                                  deductions=generic_flat_deduction(row) if policy else None)
        else:
            points = row.pivots
            if not last_seen_recently(bars, points):
                continue
            wave = LABELS[row.pattern_type][len(points)]
            side = reverse(row.direction) if wave == "4" else row.direction
            if row.count_evidence.get("needs_recount") or not terminal_still_forming(bars, points, side):
                continue
            signal = forecast_row(bars, points, row.labels, row.pattern_type, wave, side,
                                  row.invalidation or None, row.features.score, detector, policy=policy,
                                  deductions=generic_flat_deduction(row) if policy else None)
        if signal is not None:
            yield signal


def generic_flat_deduction(candidate):
    checks = [part["rule"]["checks"] for part in candidate.components] or [candidate.rule.checks]
    return {"flat_band": .39 * mean(sum(rule.get("score_penalty") or 0 for rule in part)
                                    for part in checks)}


def advancing_b(bars, points, detector, enhanced, policy=None):
    """An A endpoint is visible, and the next leg is still a candidate B."""
    origin, a = points
    side = reverse(direction(origin, a))
    forming = forming_point(bars, points, side)
    if forming is None:
        return
    sign = 1 if side == "up" else -1
    amplitude = abs(a.price - origin.price)
    if not structurally_live(bars, a.index, level(a.price, "<" if side == "up" else ">", "extend_a")):
        return
    retracement = abs(forming["price"] - a.price) / amplitude
    if retracement < 0.236 or sign * (bars[-1].close - a.price) < 0.18 * amplitude:
        return
    recent = sign * (bars[-1].close - a.price) / abs(forming["price"] - a.price)
    if recent < 0.65:
        return
    operator = ">=" if side == "up" else "<="
    boundary = level(origin.price, operator, "zigzag_origin")
    # Keep the common Fibonacci reference independently of the hard 100%
    # rule. A watch-level crossing is never a structural invalidation.
    watch = level(a.price + sign * FIBONACCI_CAP * amplitude, ">" if side == "up" else "<",
                  "fibonacci_b_retracement_watch")
    if retracement < 1:
        fit = max(24, 72 - 70 * abs(retracement - 0.618))
        signal = forecast_row(bars, points, ("0", "A"), "zigzag", "B", side, boundary, fit,
                              detector, evidence=3.0 if enhanced else 0.0, watch=watch, policy=policy)
        if signal:
            yield signal
    measured = (retracement_ratio(origin.price, a.price, forming["price"], policy.price_scale)
                if policy else retracement)
    if measured >= (policy.flat.floor if policy else .9):
        signal = forecast_row(bars, points, ("0", "A"), "flat", "B", side, None,
                              max(24, 66 - 60 * abs(measured - 1)), detector, policy=policy,
                              deductions={"flat_band": .39*policy.flat.penalty(measured)} if policy else None)
        if signal:
            yield signal


def daily_confirmed_turns(daily, bars, threshold):
    """Map an observed daily close reversal to the same coarse candle's extremum."""
    lookup = {period_number(bar.first_session, bar.interval): i for i, bar in enumerate(bars)}
    result = []
    for pivot in DirectionalChangeDetector(threshold).detect(daily):
        day = daily[pivot.index].day
        index = lookup[period_number(day, bars[-1].interval)]
        bar = bars[index]
        if bar_trade_date(bar, pivot.kind) != day:
            continue
        mapped = replace(pivot, timestamp=bar.timestamp, index=index)
        if result and result[-1].index == index:
            continue
        ConfirmedFractalDetector._append_alternating(result, mapped)
    return result


def terminal_still_forming(bars, points, side):
    tail, prior = points[-1], points[-2]
    lag = len(bars) - 1 - tail.index
    if lag > max(2, min(22, 3 * (tail.index-prior.index))):
        return False
    operator = "<" if side == "up" else ">"
    if not structurally_live(bars, tail.index, level(tail.price, operator, "endpoint_recheck")):
        return False
    provisional = forming_point(bars, points, side)
    if not provisional:
        return True
    advance = abs(provisional["price"] - tail.price)
    remaining = (bars[-1].close - tail.price) * (1 if side == "up" else -1)
    return remaining >= 0.40 * advance


def macro_turns(bars, pivots):
    """Score swings by the observed periods on both sides of their extreme."""
    highs = [bar.high for bar in bars]
    lows = [bar.low for bar in bars]

    def support(point):
        values = highs if point.kind == "high" else lows
        sign = 1 if point.kind == "high" else -1
        index = point.index
        left = next((i for i in range(index-1, -1, -1) if (values[i]-point.price)*sign >= 0), -1)
        right = next((i for i in range(index+1, len(values)) if (values[i]-point.price)*sign > 0), len(values))
        return min(index-left, right-index)

    cap = 24
    recent = pivots[-8:]
    if len(pivots) <= cap:
        return tuple(pivots)
    history = sorted(pivots[:-8], key=lambda point: (-support(point), point.index))[:cap-len(recent)]
    return tuple(sorted([*history, *recent], key=lambda point: point.index))


def macro_pairs(bars, pivots):
    """Find complete first legs without matching any forum origin or side."""
    selected = macro_turns(bars, pivots)
    for i, origin in enumerate(selected[:-1]):
        for a in selected[i+1:]:
            if a.kind == origin.kind or abs(a.price/origin.price - 1) < 0.28:
                continue
            between = bars[origin.index+1:a.index]
            if origin.kind == "high" and (any(bar.high > origin.price for bar in between)
                                          or any(bar.low < a.price for bar in between)):
                continue
            if origin.kind == "low" and (any(bar.low < origin.price for bar in between)
                                         or any(bar.high > a.price for bar in between)):
                continue
            yield origin, a


def omitted_extrema(bars, points):
    misses = []
    for a, b, c in zip(points, points[1:], points[2:]):
        window = bars[a.index+1:c.index]
        extra = (max(row.high for row in window)-b.price if b.kind == "high"
                 else b.price-min(row.low for row in window))
        scale = min(abs(a.price-b.price), abs(c.price-b.price))
        misses.append(min(1.0, max(0.0, extra)/scale))
    return mean(misses) if misses else 0.0


def macro_terminal_abc(bars, points, detector, policy):
    """Find broad A/B endpoints while leaving their lower-degree turns intact."""
    choices = macro_turns(bars, points)
    for origin, a in macro_pairs(bars, points):
        for b in choices[-8:]:
            if b.index <= a.index or b.kind != origin.kind:
                continue
            path = origin, a, b
            if not last_seen_recently(bars,path):
                continue
            for family in CORRECTIONS:
                rule = validate_candidate(get_pattern(family),path,partial=True,bars=bars,
                                          flat_band=policy.flat,price_scale=policy.price_scale)
                if rule.status == "rejected":
                    continue
                side = direction(origin,a)
                if not terminal_still_forming(bars,path,side):
                    continue
                forming = forming_point(bars,path,side)
                if (forming and abs(forming["price"]-b.price) <
                        .382*abs(a.price-origin.price)):
                    # A shallow inferred C remains eligible in the ordinary
                    # contiguous captures. The macro branch skips many turns
                    # and needs meaningful displacement to compete.
                    continue
                boundary = (level(origin.price,"<=" if side=="up" else ">=","zigzag_origin")
                            if family=="zigzag" else None)
                fit = extract_feature_vector(path,family,time_basis="bars",price_scale=policy.price_scale)
                deductions = {"missed_role_extrema":policy.turn_omission_weight*omitted_extrema(bars,path),
                              "flat_band":.39*sum(r.get("score_penalty") or 0 for r in rule.checks)}
                signal = forecast_row(bars,path,("0","A","B"),family,"C",side,boundary,fit.score,
                                      detector,policy=policy,deductions=deductions)
                if signal:
                    yield {**signal,"recovery_route":"noncontiguous_terminal_abc","subdivision":"unverified"}


def tilted_triangle_geometry(path):
    """Optional geometry for a tilted A–E whose two lines converge."""
    origin, a, b, c, d, e = path
    if any(x.kind==y.kind or x.index>=y.index or x.price==y.price for x,y in zip(path,path[1:])):
        return None
    if any((y.price-x.price)*(1 if y.kind=="high" else -1)<=0 for x,y in zip(path,path[1:])):
        return None
    sign = 1 if a.kind=="low" else -1
    if sign*(e.price-origin.price)>=0:
        return None
    ac = (c.price-a.price)/(c.index-a.index)
    bd = (d.price-b.price)/(d.index-b.index)
    if ac*bd <= 0:
        return None
    def gap(at):
        return sign*((b.price+bd*(at-b.index))-(a.price+ac*(at-a.index)))
    first, last = gap(b.index), gap(e.index)
    a_line = a.price+ac*(e.index-a.index)
    # E may overshoot A–C, but the geometry must still enclose a visibly
    # narrowing price region and E must stay near that extrapolation.
    if not 0 < last < first*.75 or abs(e.price-a_line) > first*.382:
        return None
    return {"convergence":1-last/first,"relative_e_overshoot":abs(e.price-a_line)/first}


def macro_tilted_triangles(bars, points, detector, policy):
    """Research geometry. Subdivision and parent slot remain unverified."""
    choices = tuple(points[-36:])
    previous = {right:left for left,right in zip(choices,choices[1:])}
    for i, end in enumerate(choices):
        if i < 5 or len(bars)-1-end.index > 5:
            continue
        present = choices[max(0,i-14):i]
        for history in combinations(present,5):
            path = (*history,end)
            geometry = tilted_triangle_geometry(path)
            if not geometry:
                continue
            side = "up" if end.kind=="low" else "down"
            if not terminal_still_forming(bars,path,side):
                continue
            if not last_seen_recently(bars,path):
                continue
            fit = extract_feature_vector(path,"contracting_triangle",time_basis="bars",price_scale=policy.price_scale)
            boundary = level(end.price,"<" if side=="up" else ">","triangle_e")
            origin,a = path[:2]
            lead = previous.get(origin)
            lead_ratio = min(1.0,abs(origin.price-lead.price)/abs(origin.price-a.price)) if lead else 0.0
            channel_fit = 8.0*geometry["convergence"]+2.0*lead_ratio
            row = forecast_row(bars,path,("0","A","B","C","D","E"),"contracting_triangle","post-E",
                               side,boundary,fit.score,detector,policy=policy,
                               deductions={"missed_role_extrema":policy.turn_omission_weight*omitted_extrema(bars,path),
                                           "channel_context":-channel_fit})
            if row:
                yield {**row,"geometry":"tilted_converging_research","subdivision":"unverified",
                       "channel_geometry":geometry,"recovery_route":"tilted_triangle"}


def macro_corrections(bars, points, detector, *, flat_floor=.90, policy=None):
    """Join non-contiguous confirmed ABC legs with an A/B-only terminal leg."""
    if len(points) < 9:
        return
    choices = macro_turns(bars, points)
    starts = [point for point in choices if point.index < choices[-5].index]
    tails = [point for point in choices[-4:] if len(bars) - 1 - point.index <= 5]
    if not tails:
        return

    @lru_cache(maxsize=None)
    def parts(a, b, partial):
        rows = []
        interior = [point for point in choices if a.index < point.index < b.index]
        for middle in combinations(interior, 1 if partial else 2):
            path = (a, *middle, b)
            if a.price == middle[0].price:
                continue
            price_scale = policy.price_scale if policy else "arithmetic"
            ratio = retracement_ratio(path[0].price, path[1].price, path[2].price, price_scale)
            for family in CORRECTIONS:
                if family == "flat" and ratio < (policy.flat.floor if policy else flat_floor):
                    continue
                rule = validate_candidate(get_pattern(family), path, partial, bars,
                                          inspect_flat_threshold=flat_floor < .90,
                                          flat_band=policy.flat if policy else None, price_scale=price_scale)
                if rule.status == "rejected":
                    continue
                vector = extract_feature_vector(path, family, time_basis="bars", price_scale=price_scale)
                fit = vector.score if vector.score is not None else 62
                flat = ((policy.flat.penalty(ratio) if policy else 5) if family == "flat" and ratio < .9 else 0)
                omission = policy.turn_omission_weight*omitted_extrema(bars, path) if policy else 0.0
                rows.append((path, family, fit, flat, omission))
        rows.sort(key=lambda row: -(row[2]-row[3]-row[4]/.39))
        return tuple(row for family in CORRECTIONS for row in [r for r in rows if r[1] == family][:1])

    for tail in tails:
        for x in choices:
            if x.kind != tail.kind or x.index >= tail.index:
                continue
            y_parts = parts(x, tail, True)
            if not y_parts:
                continue
            for w in choices:
                if w.kind == x.kind or w.index >= x.index:
                    continue
                x_parts = parts(w, x, False)
                if not x_parts:
                    continue
                for start in starts:
                    if start.kind != x.kind or start.index >= w.index:
                        continue
                    side = "up" if start.kind == "low" else "down"
                    sign = 1 if side == "up" else -1
                    if sign * (x.price - start.price) <= 0 or sign * (tail.price - x.price) <= 0:
                        continue
                    for w_path, wf, w_fit, w_flat, w_gap in parts(start, w, False):
                        for x_path, xf, x_fit, x_flat, x_gap in x_parts:
                            for y_path, yf, y_fit, y_flat, y_gap in y_parts:
                                path = (*w_path, *x_path[1:], *y_path[1:])
                                boundary = (level(x.price, "<=" if side == "up" else ">=", "zigzag_origin")
                                            if yf == "zigzag" else None)
                                if not terminal_still_forming(bars, path, side):
                                    continue
                                flat = (w_flat+x_flat+y_flat)/3
                                score_fit = (w_fit+x_fit+y_fit)/3 - (0 if policy else flat)
                                signal = forecast_row(
                                    bars, path, ("0", "W-A", "W-B", "W-C", "X-A", "X-B", "X-C", "Y-A", "Y-B"),
                                    "wxy", "Y-C", side, boundary, score_fit, detector, components=(wf, xf, yf),
                                    evidence=4.0, policy=policy,
                                    deductions={"flat_band": .39*flat, "missed_role_extrema": (w_gap+x_gap+y_gap)/3}
                                    if policy else None)
                                if signal:
                                    yield signal


def ranked_unique(rows, top_k):
    variants = {}
    for row in rows:
        points = tuple((p["date"], p["kind"], p["price"]) for p in row["confirmed_points"])
        key = row["family"], row["wave"], row["direction"], tuple(row["component_families"]), points
        if key not in variants or row["score"] > variants[key]["score"]:
            variants[key] = row
    ranked = sorted(variants.values(), key=lambda row: (-row["score"], row["family"], row["wave"],
                                                        row["confirmed_points"][0]["date"], row["detector"]))
    diverse = []
    seen = set()
    for row in ranked:
        scenario = row["family"], row["wave"], row["direction"], row["confirmed_points"][0]["date"]
        if scenario in seen:
            continue
        diverse.append(row)
        seen.add(scenario)
    return [{**row, "rank": n} for n, row in enumerate(diverse[:top_k], 1)]


def predict(bars, observed, actions, top_k):
    # A short holiday period can have its final observed print before the
    # conservative period-closing clock. The latter gates native confirmation.
    closed = tuple(replace(bar, observed_through=bar.scheduled_close) for bar in bars if bar.closed)
    classic = [("classic-fractal", ConfirmedFractalDetector(1, 1).detect(closed)),
               ("classic-reversal-8%", DirectionalChangeDetector(.08).detect(closed))]
    streams = list(classic)
    # The vendor's raw series is never reused to detect adjusted turns.
    # For unadjusted indices this daily child stream confirms the right edge;
    # on adjusted instruments the coarse streams remain the source of turns.
    if not actions:
        streams.extend((f"daily-reversal-{threshold:.0%}", daily_confirmed_turns(observed, bars, threshold))
                       for threshold in DAILY_CONFIRMATION)
    streams.extend((f"coarse-reversal-{threshold:.0%}", DirectionalChangeDetector(threshold).detect(closed))
                   for threshold in (.13, .21))

    def signals(layers, enhanced):
        for name, pivots in layers:
            yield from generic_candidates(bars, pivots[-32:], name, enhanced)
            recent = pivots[-10:]
            for pair in zip(recent, recent[1:]):
                if last_seen_recently(bars, pair):
                    yield from advancing_b(bars, pair, name, enhanced)
            if enhanced and name.startswith(("daily-reversal-8", "daily-reversal-13", "coarse-reversal-13")):
                for pair in macro_pairs(bars, pivots):
                    yield from advancing_b(bars, pair, name, enhanced)
                yield from macro_corrections(bars, pivots, name)

    return {"engine": ranked_unique(signals(streams, True), top_k),
            "baseline": ranked_unique(signals(classic, False), top_k)}


def observe_revised(bars, observed, actions, top_k, policy: ForecastPolicy, symbol, as_of, vetoes=(),
                    *, detectors_only=False):
    from elliott_wave.engine.pit_boundaries import BoundaryMonitor, rank_with_ceiling

    closed = tuple(replace(bar, observed_through=bar.scheduled_close) for bar in bars if bar.closed)
    classic = [("classic-fractal", ConfirmedFractalDetector(1, 1).detect(closed)),
               ("classic-reversal-8%", DirectionalChangeDetector(.08).detect(closed))]
    layers = [(name, rows, False) for name, rows in classic]
    if not actions:
        layers.extend((f"daily-reversal-{threshold:.1%}", daily_confirmed_turns(observed, bars, threshold), index < 2)
                      for index, threshold in enumerate(policy.reversal_thresholds))
    layers.extend((f"coarse-reversal-{threshold:.1%}", DirectionalChangeDetector(threshold).detect(closed), index == 0)
                  for index, threshold in enumerate(policy.coarse_thresholds))

    def signals(streams, enhanced, active_policy=None):
        for name, pivots, macro in streams:
            yield from generic_candidates(bars, pivots[-32:], name, enhanced, active_policy)
            recent = pivots[-10:]
            for pair in zip(recent, recent[1:]):
                if last_seen_recently(bars, pair):
                    yield from advancing_b(bars, pair, name, enhanced, active_policy)
            if macro:
                for pair in macro_pairs(bars, pivots):
                    yield from advancing_b(bars, pair, name, enhanced, active_policy)
                yield from macro_corrections(bars, pivots, name, policy=active_policy)
                if active_policy and active_policy.version == "0.9.8":
                    yield from macro_terminal_abc(bars,pivots,name,active_policy)
                    yield from macro_tilted_triangles(bars,pivots,name,active_policy)

    baseline = ranked_unique(signals(layers[:2], False), top_k)
    if detectors_only:
        return {"engine": ranked_unique(signals(layers, True), top_k), "baseline": baseline}
    monitor = BoundaryMonitor(observed, policy, symbol, as_of, vetoes, actions)
    candidates = [candidate for row in signals(layers, True, policy)
                  if (candidate := monitor.apply(row, bars)) is not None]
    ranker = protected_order if policy.version=="0.9.8" else ranked_unique
    soft_audit = ranker((candidate for candidate in candidates if candidate["status"] == "SOFT_INVALIDATED"), 8)
    for candidate in soft_audit:
        candidate["diagnostic_order"] = candidate.pop("rank")
    return {"engine": rank_with_ceiling(candidates, top_k, ranker),
            "baseline": baseline, "hard_veto_events": monitor.hard_events,
            "soft_invalidation_events": soft_audit,
            "candidate_count_before_ranking": len(candidates)}
