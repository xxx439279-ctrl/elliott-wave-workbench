"""Generate market-only wave candidates, then compare a frozen run to a reference."""
from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from hashlib import sha256
from heapq import nlargest
from itertools import combinations
import json
import math
from pathlib import Path

import numpy as np

from elliott_wave.engine.features import extract_feature_vector
from elliott_wave.engine.extensions import impulse_motive_lengths
from elliott_wave.engine.grammar import subdivision_grammar
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.reference_cases import MARKET_TZ, audit_reference, load_daily_bars
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.models import Pivot, utc_iso


RADII = (2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 377)
CORRECTIONS = ("zigzag", "flat")
VERSION = "market-only-count-study-v2"
BASELINE_VERSION = "market-only-count-study-v1"


@dataclass(frozen=True)
class Turn:
    pivot: Pivot
    radius: int

    @property
    def index(self):
        return self.pivot.index

    @property
    def price(self):
        return self.pivot.price

    @property
    def kind(self):
        return self.pivot.kind

    @property
    def date(self):
        return self.pivot.timestamp.astimezone(MARKET_TZ).date().isoformat()

    def to_dict(self):
        return {"date": self.date, "price": self.price, "kind": self.kind, "radius": self.radius,
                "available_at": utc_iso(self.pivot.available_at), "index": self.index}


@dataclass(frozen=True)
class Analysis:
    bars: tuple
    high: np.ndarray
    low: np.ndarray
    turns: tuple[Turn, ...]

    @classmethod
    def from_bars(cls, bars):
        high = np.array([bar.analysis_high for bar in bars])
        low = np.array([bar.analysis_low for bar in bars])
        turns = []
        for values, kind, sign in ((high, "high", 1), (low, "low", -1)):
            signed = sign * values
            for i in range(2, len(bars) - 2):
                maximum = 0
                for radius in RADII:
                    if (i < radius or i + radius >= len(bars)
                            or signed[i] <= signed[i-radius:i].max()
                            or signed[i] < signed[i+1:i+radius+1].max()):
                        break
                    maximum = radius
                if maximum:
                    available = bars[i + maximum].end_time
                    turns.append(Turn(Pivot(i, bars[i].timestamp, float(values[i]), kind,
                                            True, available, available), maximum))
        return cls(tuple(bars), high, low, tuple(sorted(turns, key=lambda p: (p.index, p.kind))))


def strong_turns(turns, limit):
    picked = nlargest(limit, turns, key=lambda point: (point.radius, -point.index))
    return tuple(sorted(picked, key=lambda point: (point.index, point.kind)))


def chronological(points):
    return all(a.index < b.index and a.kind != b.kind
               and (b.price - a.price) * (1 if b.kind == "high" else -1) > 0
               for a, b in zip(points, points[1:]))


def turn_score(points, market):
    degree = sum(math.log1p(point.radius) for point in points[1:-1]) / max(1, len(points)-2)
    misses = []
    for a, b, c in zip(points, points[1:], points[2:]):
        if b.kind == "high":
            missed = market.high[a.index+1:c.index].max() - b.price
        else:
            missed = b.price - market.low[a.index+1:c.index].min()
        scale = min(abs(a.price-b.price), abs(c.price-b.price))
        misses.append(min(2, max(0, missed) / scale))
    return {"turn_persistence": degree, "nearby_extreme_penalty": sum(misses) / max(1, len(misses))}


def price_rules(market, points, family, partial=False, *, inspect_flat_threshold=False):
    return validate_candidate(get_pattern(family), [point.pivot for point in points],
                              partial=partial, bars=market.bars, inspect_flat_threshold=inspect_flat_threshold)


def make_part(market, points, family, partial=False, *, inspect_flat_threshold=False):
    rule = price_rules(market, points, family, partial, inspect_flat_threshold=inspect_flat_threshold)
    if rule.status == "rejected":
        return None, rule.reasons
    evidence = turn_score(points, market)
    features = extract_feature_vector([point.pivot for point in points], family, time_basis="bars")
    fit = features.score or 0.0
    evidence["ratio_time_fit"] = fit
    score = evidence["turn_persistence"] - 1.8 * evidence["nearby_extreme_penalty"] + 0.008 * fit
    ratio = abs((points[2].price-points[1].price) / (points[1].price-points[0].price))
    if family == "flat" and inspect_flat_threshold and ratio < 0.9:
        evidence["flat_screen"] = {"status": "below_default_requires_subdivision", "b_a": ratio, "default_minimum": 0.9}
    if family in CORRECTIONS and not partial:
        p0, a, b, c = points
        evidence["c_to_a"] = {"points": abs(c.price-b.price)/abs(a.price-p0.price),
                              "bars": (c.index-b.index)/(a.index-p0.index),
                              "average_slope": (abs(c.price-b.price)/(c.index-b.index))
                              / (abs(a.price-p0.price)/(a.index-p0.index))}
    return {"family": family, "state": "developing" if partial else "endpoint_complete",
            "rule_status": rule.status, "points": [point.to_dict() for point in points], "score": score,
            "evidence": evidence, "b_a" if family in CORRECTIONS else "wave2_wave1": ratio}, ()


def market_origin(market, direction):
    values = market.low if direction == "up" else -market.high
    index = int(np.argmin(values))
    kind = "low" if direction == "up" else "high"
    return next((point for point in market.turns if point.index == index and point.kind == kind), None)


def impulse_paths(market, start, end, pool_size):
    pool = strong_turns([point for point in market.turns if start.index < point.index < end.index], pool_size)
    minimum = max(2, (end.index - start.index) // 105)
    sign = 1 if start.kind == "low" else -1
    paths, rejected = [], Counter()
    for middle in combinations(pool, 4):
        points = (start, *middle, end)
        if any(b.index - a.index < minimum for a, b in zip(points, points[1:])) or not chronological(points):
            continue
        p = [sign * point.price for point in points]
        if p[2] < p[0] or p[3] <= p[1] or p[4] < p[1] or p[3] - p[2] < min(p[1]-p[0], p[5]-p[4]):
            rejected["impulse_endpoint_prefilter"] += 1
            continue
        part, reasons = make_part(market, points, "impulse")
        if part:
            paths.append((part, points))
        else:
            rejected.update(reasons)
    paths.sort(key=lambda pair: (-pair[0]["score"], tuple(point.index for point in pair[1])))
    return paths, rejected, pool


def nested_options(market, parent, required, limit=14):
    a, b = parent
    required = set(required)
    nearby = [point for point in market.turns if a.index < point.index < b.index]
    options = {}
    if "impulse" in required:
        paths, _, _ = impulse_paths(market, a, b, limit)
        if paths:
            top, child = paths[0]
            options["impulse"] = {**top, "motive_lengths": impulse_motive_lengths([p.pivot for p in child])}
    trial_pool = strong_turns(nearby, limit)
    for family in sorted(required - {"impulse"}):
        best = None
        legs = get_pattern(family).swing_count
        for inside in combinations(trial_pool, legs - 1):
            points = (a, *inside, b)
            if chronological(points):
                part, _ = make_part(market, points, family)
                if part and (best is None or part["score"] > best["score"]):
                    best = part
        if best:
            options[family] = best
    return options


def scan_impulse(market, start, limit, ranking="baseline"):
    after = market.high if start.kind == "low" else -market.low
    finish = start.index + int(np.argmax(after[start.index:]))
    end_kind = "high" if start.kind == "low" else "low"
    end = next((point for point in market.turns if point.index == finish and point.kind == end_kind), None)
    if end is None:
        return {"status": "envelope_end_unconfirmed", "considered": 0, "candidates": []}
    paths, rejected, pool = impulse_paths(market, start, end, 38)
    _, grammar = subdivision_grammar("impulse")

    @lru_cache(maxsize=None)
    def local_support(first, last, families):
        return nested_options(market, (first, last), families)

    comparable = [tuple(family for family in sorted(families) if not get_pattern(family).composite)
                  for families in grammar]

    def subdivisions(points):
        return {str(i): local_support(first, last, families)
                for i, (first, last, families) in enumerate(zip(points, points[1:], comparable), 1)}

    def examine(row, points):
        row["motive_lengths"] = impulse_motive_lengths([p.pivot for p in points])
        leg = max((1, 3, 5), key=lambda i: abs(points[i].price-points[i-1].price))
        child = local_support(points[leg-1], points[leg], ("impulse",)).get("impulse")
        child_pass = child["motive_lengths"]["percent_pass"] if child else None
        parent_pass = row["motive_lengths"]["percent_pass"]
        status = "fail" if False in (parent_pass, child_pass) else "unknown" if None in (parent_pass, child_pass) else "pass"
        return {"longest_actionary_leg": leg, "status": status,
                "parent_percent_pass": parent_pass, "preferred_child_percent_pass": child_pass}

    if ranking != "baseline":
        for baseline_rank, (row, points) in enumerate(paths, 1):
            row["baseline_rank"] = baseline_rank
            row["dual_scale_evidence"] = examine(row, points)
            if ranking == "hierarchical":
                support = subdivisions(points)
                row["supported_parent_legs"] = [leg for leg, options in support.items() if options]
        order = {"pass": 0, "unknown": 1, "fail": 2}
        paths.sort(key=lambda pair: (order[pair[0]["dual_scale_evidence"]["status"]],
                                    -len(pair[0].get("supported_parent_legs", ())), pair[0]["baseline_rank"]))

    dual_scale_review = []
    for rank, (row, points) in enumerate(paths[:8], 1):
        review = row.get("dual_scale_evidence") or examine(row, points)
        row["lower_degree_support"] = subdivisions(points)
        dual_scale_review.append({"rank": rank, "baseline_rank": row.get("baseline_rank", rank), **review})
    return {"status": "scanned", "considered": len(paths), "rejected_by_rule": dict(rejected),
            "first_eight_dual_scale_review": dual_scale_review,
            "turn_pool": [point.to_dict() for point in (start, *pool, end)],
            "candidates": [row for row, _ in paths[:limit]]}


def scan_wxy(market, start, limit, *, flat_review_floor=0.9):
    pool = strong_turns([point for point in market.turns if point.index > start.index], 32)
    tail_start = max(start.index+1, len(market.bars) - max(24, len(market.bars)//50))
    tail = strong_turns([point for point in market.turns if point.index >= tail_start and point.kind == start.kind], 10)
    minimum = max(3, (len(market.bars)-start.index) // 130)
    rejected = Counter()

    @lru_cache(maxsize=None)
    def parts(a, b, partial=False):
        rows = []
        inner = [point for point in pool if a.index + minimum <= point.index <= b.index - minimum]
        for middle in combinations(inner, 1 if partial else 2):
            points = (a, *middle, b)
            if not chronological(points) or any(q.index-p.index < minimum for p, q in zip(points, points[1:])):
                continue
            for family in CORRECTIONS:
                if family == "flat" and flat_review_floor < 0.9:
                    ratio = abs((points[2].price-points[1].price)/(points[1].price-points[0].price))
                    if ratio < flat_review_floor:
                        rejected["flat_b_below_research_floor"] += 1
                        continue
                row, reasons = make_part(market, points, family, partial,
                                         inspect_flat_threshold=flat_review_floor < 0.9)
                if row:
                    rows.append(row)
                else:
                    rejected.update(reasons)
        ranked = sorted(rows, key=lambda row: (-row["score"], tuple(p["index"] for p in row["points"])))
        return tuple(row for family in CORRECTIONS for row in [r for r in ranked if r["family"] == family][:5])

    def candidate_paths():
        working = market.low if start.kind == "low" else -market.high
        for w in pool:
            if w.kind == start.kind:
                continue
            w_parts = parts(start, w)
            if not w_parts:
                continue
            for x in pool:
                if x.kind != start.kind or x.index <= w.index or (x.price-start.price)*(1 if start.kind == "low" else -1) <= 0:
                    continue
                x_parts = parts(w, x)
                if not x_parts:
                    continue
                for b in tail:
                    if b.index <= x.index or (working[b.index+1:] < working[b.index]).any():
                        continue
                    y_parts = parts(x, b, True)
                    for w_part in w_parts:
                        for x_part in x_parts:
                            for y_part in y_parts:
                                roles = {"W": w_part, "X": x_part, "Y": y_part}
                                families = "-".join(row["family"] for row in roles.values())
                                degree = (math.log1p(w.radius) + math.log1p(x.radius)) / 2
                                score = sum(row["score"] for row in roles.values()) / 3 + 0.35 * degree
                                yield {"family": "wxy", "component_families": families, "state": "developing",
                                       "missing_next": "Y-C", "roles": roles, "score": score,
                                       "points": w_part["points"] + x_part["points"][1:] + y_part["points"][1:],
                                       "rule_status": "component_endpoints_only"}

    considered = 0
    def counted_paths():
        nonlocal considered
        for path in candidate_paths():
            considered += 1
            yield path

    candidates = nlargest(limit, counted_paths(), key=lambda row: row["score"])
    turn_pool = sorted(set((start, *pool, *tail)), key=lambda point: (point.index, point.kind))
    return {"status": "scanned", "considered": considered, "candidates": candidates,
            "turn_pool": [point.to_dict() for point in turn_pool], "rejected_by_rule": dict(rejected)}


def observation_sample(bars, since, as_of):
    if as_of.tzinfo is None:
        raise ValueError("as-of must be timezone-aware")
    selected = sorted((bar for bar in bars if bar.timestamp.astimezone(MARKET_TZ).date() >= since
                       and bar.end_time <= as_of), key=lambda bar: bar.timestamp)
    if len(selected) < 30 or any(bar.interval != "1d" for bar in selected):
        raise ValueError("at least 30 daily bars are required")
    if len({bar.timestamp for bar in selected}) != len(selected):
        raise ValueError("duplicate daily bars")
    for bar in selected:
        quotes = (bar.analysis_open, bar.analysis_high, bar.analysis_low, bar.analysis_close)
        if (any(not math.isfinite(v) or v <= 0 for v in quotes)
                or bar.analysis_high != max(quotes) or bar.analysis_low != min(quotes)
                or not math.isfinite(bar.volume) or bar.volume < 0):
            raise ValueError("positive, finite and consistent index OHLCV is required")
    input_rows = [f"{bar.timestamp.isoformat()},{bar.end_time.isoformat()},"
                  f"{bar.open},{bar.high},{bar.low},{bar.close},{bar.volume},{bar.adjustment}" for bar in selected]
    digest = sha256("\n".join(input_rows).encode()).hexdigest()
    return selected, digest


def scan_market(bars, since, as_of, family, direction="up", limit=200, ranking="baseline", *, flat_review_floor=0.9):
    if family not in {"impulse", "wxy"} or direction not in {"up", "down"} or not 1 <= limit <= 500:
        raise ValueError("unsupported count study settings")
    if ranking not in {"baseline", "dual-scale", "hierarchical"} or (ranking != "baseline" and family != "impulse"):
        raise ValueError("dual-scale and hierarchical rankings apply to impulse studies")
    if not math.isfinite(flat_review_floor) or not 0 <= flat_review_floor <= 0.9 or (family != "wxy" and flat_review_floor != 0.9):
        raise ValueError("alternate flat review thresholds are available only for WXY studies")
    selected, digest = observation_sample(bars, since, as_of)
    market = Analysis.from_bars(selected)
    start = market_origin(market, direction)
    result = ({"status": "envelope_origin_unconfirmed", "considered": 0, "candidates": []}
              if start is None else scan_impulse(market, start, limit, ranking) if family == "impulse"
              else scan_wxy(market, start, limit, flat_review_floor=flat_review_floor))
    return {"version": VERSION, "family": family, "direction": direction,
            "since": since.isoformat(), "as_of": utc_iso(as_of), "first_bar": selected[0].timestamp.date().isoformat(),
            "last_bar": selected[-1].timestamp.date().isoformat(), "bars": len(selected),
            "market_sha256": digest, "total_turns": len(market.turns),
            "limit": limit, "ranking": ranking,
            **({"flat_review_floor": flat_review_floor} if flat_review_floor != 0.9 else {}), **result}


def check_wxy_followup(frozen, bars, since, as_of):
    """Check later observations against levels derived from a frozen market-only WXY count."""
    if frozen["family"] != "wxy" or not frozen["candidates"]:
        raise ValueError("a frozen WXY scan with at least one candidate is required")
    batch_start = datetime.fromisoformat(frozen["as_of"])
    if since.tzinfo is None or as_of.tzinfo is None or not batch_start <= since < as_of:
        raise ValueError("follow-up interval must start after the frozen observation and include timezones")
    _, digest = observation_sample(bars, date.fromisoformat(frozen["since"]), batch_start)
    if frozen["version"] not in {VERSION, BASELINE_VERSION} or frozen["market_sha256"] != digest:
        raise ValueError("the frozen run and follow-up must use the same historical input")
    followup, observed_digest = observation_sample(bars, since.astimezone(MARKET_TZ).date(), as_of)
    if any(bar.timestamp < since for bar in followup):
        raise ValueError("follow-up start must be a local midnight or the first daily session")
    top = frozen["candidates"][0]
    x_end = top["roles"]["X"]["points"][-1]
    y_a = top["roles"]["Y"]["points"][1]
    upward_y = y_a["price"] > x_end["price"]

    def observation(bar, field):
        return {"date": bar.timestamp.astimezone(MARKET_TZ).date().isoformat(), "price": getattr(bar, field)}

    def first_cross(field, level, direction):
        crossed = next((bar for bar in followup if (getattr(bar, field)-level)*direction > 0), None)
        return observation(crossed, field) if crossed else None

    direction = 1 if upward_y else -1
    adverse = "analysis_low" if upward_y else "analysis_high"
    advance = "analysis_high" if upward_y else "analysis_low"
    adverse_extreme = min(followup, key=lambda bar: direction*getattr(bar, adverse))
    return {"family": "wxy", "reference_scan_as_of": frozen["as_of"], "sample_since": utc_iso(since),
            "as_of": utc_iso(as_of), "bars": len(followup), "historical_input_sha256": digest,
            "followup_input_sha256": observed_digest, "x_end": x_end, "y_a": y_a,
            "first_adverse_intraday_cross": first_cross(adverse, x_end["price"], -direction),
            "first_adverse_close_cross": first_cross("analysis_close", x_end["price"], -direction),
            "adverse_extreme": observation(adverse_extreme, adverse),
            "first_price_beyond_y_a": first_cross(advance, y_a["price"], direction),
            "last_session_close": observation(followup[-1], "analysis_close"),
            "completion_status": "unverified_without_c_structure"}


def reference_support(market, sections):
    by_day = {bar.timestamp.astimezone(MARKET_TZ).date().isoformat(): i for i, bar in enumerate(market.bars)}
    by_turn = {(point.index, point.kind): point for point in market.turns}

    def anchor(point):
        index, kind = by_day[point["date"]], point["input"]["kind"]
        bar = market.bars[index]
        return by_turn.get((index, kind)) or Turn(Pivot(index, bar.timestamp, point["market_price"], kind,
                                                        True, bar.end_time, bar.end_time), 0)

    result = {}
    for section in sections:
        points = [anchor(point) for point in section["anchors"]]
        if section["section"] == "main_impulse":
            ranges = {str(i): pair for i, pair in enumerate(zip(points, points[1:]), 1)}
            grammar = dict(zip(ranges, subdivision_grammar("impulse")[1]))
        else:
            p0, a, b = points[:3]
            result[section["section"]] = {
                "point_b_a": abs(b.price-a.price)/abs(a.price-p0.price),
                "log_b_a": abs(math.log(b.price/a.price))/abs(math.log(a.price/p0.price)),
                "a_leg_nested_endpoints": nested_options(market, (p0, a), ("impulse", "leading_diagonal", *CORRECTIONS)),
            }
            continue
        result[section["section"]] = {
            label: nested_options(market, pair, [family for family in grammar[label] if not get_pattern(family).composite])
            for label, pair in ranges.items()
        }
    return result


def compare_reference(frozen, case, bars):
    cutoff = datetime.fromisoformat(frozen["as_of"])
    if cutoff > datetime.fromisoformat(case["as_of"]):
        raise ValueError("automatic observation ends later than the reference")
    selected, digest = observation_sample(bars, date.fromisoformat(frozen["since"]), cutoff)
    if frozen["version"] not in {VERSION, BASELINE_VERSION} or frozen["market_sha256"] != digest:
        raise ValueError("the frozen run and review must use the same input and engine version")
    audit = audit_reference(case, bars, cutoff)
    main_impulse = frozen["family"] == "impulse"
    sections = audit["sections"][:1] if main_impulse else audit["sections"]
    if any(anchor["status"] not in {"range_extreme", "date_match"}
           for section in sections for anchor in section["anchors"]):
        raise ValueError("some reference points cannot be checked by the frozen observation time")
    expected = [a for i, section in enumerate(sections) for a in section["anchors"][bool(i):]]
    expected_families = "impulse" if main_impulse else "-".join(section["families"][0] for section in case["sections"])
    labels = [a["label"] for a in expected] if main_impulse else ["0", "W-A", "W-B", "W-C", "X-A", "X-B", "X-C", "Y-A", "Y-B"]
    exact, closest = [], []
    for rank, candidate in enumerate(frozen["candidates"], 1):
        points = candidate["points"]
        details = []
        for label, anchor, point in zip(labels, expected, points, strict=True):
            day_error = (date.fromisoformat(point["date"]) - date.fromisoformat(anchor["date"])).days
            delta = point["price"] - anchor["market_price"]
            details.append({"label": label, "expected_date": anchor["date"], "observed_date": point["date"],
                            "expected_price": anchor["market_price"], "observed_price": point["price"],
                            "price_match": abs(delta) <= 0.011 and point["kind"] == anchor["input"]["kind"],
                            "calendar_day_error": day_error, "point_error": round(delta, 4)})
        matched = sum(row["calendar_day_error"] == 0 and row["price_match"] for row in details)
        row = {"rank": rank, "families": candidate.get("component_families", candidate["family"]),
               "exact_points": matched, "mean_calendar_day_error": sum(abs(d["calendar_day_error"]) for d in details)/len(details),
               "mean_absolute_point_error": sum(abs(d["point_error"]) for d in details)/len(details), "points": details}
        if "baseline_rank" in candidate:
            row.update(baseline_rank=candidate["baseline_rank"], dual_scale_evidence=candidate["dual_scale_evidence"])
        if "supported_parent_legs" in candidate:
            row["supported_parent_legs"] = candidate["supported_parent_legs"]
        if matched == len(details):
            exact.append(row)
        closest.append(row)
    closest.sort(key=lambda item: (-item["exact_points"], item["mean_calendar_day_error"], item["rank"]))
    pool_keys = {(row["date"], row["kind"]) for row in frozen.get("turn_pool", [])}
    return {"case": case["id"], "as_of": frozen["as_of"], "market_sha256": frozen["market_sha256"],
            "ranking": frozen.get("ranking", "baseline"),
            "exact_anchor_ranks": [row["rank"] for row in exact], "exact_anchor_families": sorted({row["families"] for row in exact}),
            "reference_families": expected_families,
            "exact_structure_ranks": [row["rank"] for row in exact if row["families"] == expected_families],
            "first_eight_dual_scale_review": frozen.get("first_eight_dual_scale_review", []),
            "target_points": len(expected), "generated": frozen["considered"], "retained": len(frozen["candidates"]),
            "target_turns_in_candidate_pool": [label for label, anchor in zip(labels, expected)
                                                 if (anchor["date"], anchor["input"]["kind"]) in pool_keys],
            "top": next((row for row in closest if row["rank"] == 1), None), "closest": closest[:5],
            "anchored_audit": audit, "anchored_lower_degree_support": reference_support(Analysis.from_bars(selected), sections)}


def main():
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("scan")
    scan.add_argument("daily_csv", type=Path)
    scan.add_argument("--since", required=True, type=date.fromisoformat)
    scan.add_argument("--as-of", required=True, type=datetime.fromisoformat)
    scan.add_argument("--family", choices=("impulse", "wxy"), required=True)
    scan.add_argument("--direction", choices=("up", "down"), default="up")
    scan.add_argument("--ranking", choices=("baseline", "dual-scale", "hierarchical"), default="baseline")
    scan.add_argument("--flat-review-floor", type=float, default=0.9)
    scan.add_argument("--limit", type=int, choices=range(1, 501), default=200, metavar="1..500")
    comparison = commands.add_parser("compare")
    comparison.add_argument("daily_csv", type=Path)
    comparison.add_argument("scan_json", type=Path)
    comparison.add_argument("reference_json", type=Path)
    followup = commands.add_parser("followup")
    followup.add_argument("daily_csv", type=Path)
    followup.add_argument("scan_json", type=Path)
    followup.add_argument("--since", required=True, type=datetime.fromisoformat)
    followup.add_argument("--as-of", required=True, type=datetime.fromisoformat)
    for subcommand in (scan, comparison, followup):
        subcommand.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    bars = load_daily_bars(args.daily_csv)
    if args.command == "scan":
        result = scan_market(bars, args.since, args.as_of, args.family, args.direction, args.limit, args.ranking,
                             flat_review_floor=args.flat_review_floor)
    else:
        raw = args.scan_json.read_bytes()
        frozen = json.loads(raw)
        if args.command == "compare":
            result = compare_reference(frozen, json.loads(args.reference_json.read_text(encoding="utf-8")), bars)
        else:
            result = check_wxy_followup(frozen, bars, args.since, args.as_of)
        result["frozen_candidate_file_sha256"] = sha256(raw).hexdigest()
    args.output.write_bytes((json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
