"""Trace chart-reference misses through extraction, search and rule decisions."""
from __future__ import annotations

from argparse import ArgumentParser
import calendar
from datetime import date, datetime, timedelta
from hashlib import sha256
from itertools import combinations, groupby
import json
from pathlib import Path

from elliott_wave.engine.count_study import (
    Analysis, chronological, compare_reference, impulse_paths, make_part, observation_sample, scan_market, strong_turns,
)
from elliott_wave.engine.forum_replay import envelope_scan
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.pivots import ConfirmedFractalDetector, DirectionalChangeDetector, StableScipyDetector
from elliott_wave.engine.reference_cases import MARKET_TZ, audit_reference, load_daily_bars
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.models import OHLCVBar, Pivot, utc_iso


VERSION = "diagram-granularity-v1"
WINDOWS = (1, 2, 3, 5, 8, 13, 21)
THRESHOLDS = (0.01, 0.02, 0.04, 0.06, 0.08, 0.10, 0.15, 0.20, 0.25, 0.30)
FLOORS = (0.9, 0.895, 0.85, 0.84, 0.8)
SETTINGS = {
    "old": (date(2005, 1, 1), date(2007, 11, 2)),
    "new": (date(1990, 12, 19), date(2024, 2, 13)),
}


def local_day(bar):
    return bar.timestamp.astimezone(MARKET_TZ).date()


def midnight(day):
    return datetime.combine(day, datetime.min.time(), MARKET_TZ)


def period_end(day, period):
    if period == "day":
        return day + timedelta(days=1)
    if period == "week":
        return day + timedelta(days=7-day.weekday())
    return day.replace(day=calendar.monthrange(day.year, day.month)[1]) + timedelta(days=1)


def calendar_bars(bars, period, as_of):
    members = []
    candles = []
    for ending, group in groupby(bars, key=lambda bar: period_end(local_day(bar), period)):
        rows = list(group)
        known = midnight(ending)
        if known > as_of:
            continue
        high = max(rows, key=lambda bar: bar.analysis_high)
        low = min(rows, key=lambda bar: bar.analysis_low)
        candles.append(OHLCVBar(known-timedelta(days=1), rows[0].analysis_open, high.analysis_high,
                                low.analysis_low, rows[-1].analysis_close, sum(bar.volume for bar in rows),
                                source=rows[0].source))
        members.append({"high": high, "low": low})
    return candles, members


def detector_experiment(bars, as_of):
    output = {}
    for period in ("day", "week", "month"):
        candles, members = calendar_bars(bars, period, as_of)
        settings = [(f"fractal-{w}", ConfirmedFractalDetector(w, w)) for w in WINDOWS]
        settings += [(f"stable-{w}", StableScipyDetector(w)) for w in WINDOWS]
        settings += [(f"zigzag-{t:g}", DirectionalChangeDetector(t)) for t in THRESHOLDS]
        for key, detector in settings:
            points = []
            for pivot in detector.detect(candles):
                source = members[pivot.index][pivot.kind]
                points.append([local_day(source).isoformat(), pivot.kind, pivot.price, utc_iso(pivot.available_at)])
            output[f"{period}/{key}"] = points
    return output


def scan_early_flats(bars):
    selected, _ = observation_sample(bars, date(1992, 1, 1), midnight(date(1994, 10, 1)))
    market = Analysis.from_bars(selected)
    pool = strong_turns(market.turns, 34)
    rows = []
    for points in combinations(pool, 4):
        if points[0].kind != "high" or not chronological(points):
            continue
        result, _ = make_part(market, points, "flat")
        if result is None:
            continue
        origin, a, b, c = (p.price for p in points)
        result["shape"] = ("expanded" if c < a else "running") if b > origin else "regular_side"
        rows.append(result)
    rows.sort(key=lambda row: (-row["score"], tuple(point["index"] for point in row["points"])))
    return {"count": len(rows), "candidates": rows[:1000]}


def freeze_study(bars, study):
    since, ending = SETTINGS[study]
    as_of = midnight(ending)
    selected, digest = observation_sample(bars, since, as_of)
    frozen = {"version": VERSION, "study": study, "as_of": utc_iso(as_of), "since": since.isoformat(),
              "market_sha256": digest, "first_session": local_day(selected[0]).isoformat(),
              "last_session": local_day(selected[-1]).isoformat(),
              "bars": len(selected), "detectors": detector_experiment(selected, as_of)}
    if study == "old":
        market = Analysis.from_bars(selected)
        father = scan_market(bars, since, as_of, "impulse", limit=500, ranking="hierarchical")
        nested = {}
        if father["candidates"]:
            subset = father["candidates"][0]["points"][2:4]
            lookup = {(point.date, point.kind): point for point in market.turns}
            start, end = (lookup[(point["date"], point["kind"])] for point in subset)
            for size in (14, 20, 28, 38):
                paths, rejected, retained = impulse_paths(market, start, end, size)
                nested[str(size)] = {"count": len(paths), "candidates": [row for row, _ in paths[:1500]],
                                     "pool": [point.to_dict() for point in retained], "rejected": dict(rejected)}
        return {**frozen, "solver": father, "nested": nested}
    experiments = {
        str(floor): scan_market(bars, date(2008, 1, 1), as_of, "wxy", limit=500, flat_review_floor=floor)
        for floor in FLOORS
    }
    early = {}
    if local_day(selected[0]) <= date(1991, 1, 1):
        early["wave4"] = envelope_scan(bars, date(2000, 1, 1), midnight(date(2005, 9, 1)), "down")
        early["wave34"] = scan_early_flats(bars)
    early["wave_A"] = scan_market(bars, date(2007, 9, 1), midnight(date(2008, 11, 11)),
                                  "impulse", direction="down", limit=500, ranking="hierarchical")
    return {**frozen, "solver": experiments, "early": early}


def pivot_evidence(detectors, sections):
    result = {}
    for section in sections:
        seen = [anchor for anchor in section["anchors"] if anchor.get("date")]
        if not seen:
            continue
        needed = [(anchor["date"], anchor["input"]["kind"]) for anchor in seen]
        details = []
        for name, points in detectors.items():
            by_key = {(point[0], point[1]): point for point in points}
            hits = [anchor["label"] for anchor, key in zip(seen, needed) if key in by_key]
            first, last = seen[0]["date"], seen[-1]["date"]
            window_count = sum(first <= point[0] <= last for point in points)
            details.append({"detector": name, "exact_market_dates": hits, "inside_reference_span": window_count,
                            "other_points_in_span": window_count-len(hits),
                            "anchor_confirmation": {anchor["label"]: by_key[key][3]
                                                    for anchor, key in zip(seen, needed) if key in by_key}})
        reference_status = []
        for anchor, key in zip(seen, needed):
            interval = anchor["input"].get("date_range")
            profiles = [row["detector"] for row in details if anchor["label"] in row["exact_market_dates"]]
            matches_window = ([name for name, points in detectors.items()
                               if any(interval[0] <= point[0] <= interval[1] and point[1] == key[1] for point in points)]
                              if interval else None)
            reference_status.append({"label": anchor["label"], "date": key[0], "kind": key[1],
                                     "price": anchor["market_price"], "source_window": interval,
                                     "source_confidence": "chart_window" if interval else "dated_market_match",
                                     "exact_detected_by": profiles, "same_window_detected_by": matches_window,
                                     "source_price_status": anchor["status"]})
        result[section["section"]] = {"target_points": len(seen), "anchors": reference_status, "profiles": details}
    return result


def validate_chart_anchors(case_audit, selected):
    by_day = {local_day(bar).isoformat(): (i, bar) for i, bar in enumerate(selected)}
    outcomes = {}
    for section in case_audit["sections"]:
        if section["section"] not in {"W", "X", "Y"}:
            continue
        if any(anchor.get("date") not in by_day for anchor in section["anchors"]):
            outcomes[section["section"]] = {"status": "reference_points_unobserved"}
            continue
        pivots = []
        for anchor in section["anchors"]:
            index, bar = by_day[anchor["date"]]
            pivots.append(Pivot(index, bar.timestamp, anchor["market_price"], anchor["input"]["kind"],
                                True, bar.end_time, bar.end_time))
        family = "zigzag" if section["section"] == "X" else "flat"
        options = {mode: validate_candidate(get_pattern(family), pivots, partial=bool(section["missing_next"]),
                                            bars=selected, inspect_flat_threshold=mode == "review").to_dict()
                   for mode in ("default", "review")}
        outcomes[section["section"]] = options
    return outcomes


def matching_paths(candidates, anchors):
    key = [(a["date"], a["input"]["kind"]) for a in anchors]
    return [i for i, row in enumerate(candidates, 1)
            if [(point["date"], point["kind"]) for point in row["points"]] == key]


def compare_study(frozen, case, bars, full_chart=None):
    since, as_of = date.fromisoformat(frozen["since"]), datetime.fromisoformat(frozen["as_of"])
    selected, digest = observation_sample(bars, since, as_of)
    if frozen["version"] != VERSION or frozen["market_sha256"] != digest:
        raise ValueError("diagram review requires the frozen market input")
    if as_of > datetime.fromisoformat(case["as_of"]):
        raise ValueError("diagram scan exceeds reference cutoff")
    audit = audit_reference(case, bars, as_of)
    result = {"study": frozen["study"], "market_sha256": digest, "as_of": frozen["as_of"],
              "first_session": frozen["first_session"], "bars": len(selected),
              "pivot_evidence": pivot_evidence(frozen["detectors"], audit["sections"]),
              "reference_rule_checks": audit["sections"]}
    if frozen["study"] == "old":
        result["main_reference"] = compare_reference(frozen["solver"], case, bars)
        anchors = audit["sections"][1]["anchors"][2:8]
        result["child_reference"] = {}
        for size, entry in frozen["nested"].items():
            pool = {(p["date"], p["kind"]) for p in entry["pool"]}
            result["child_reference"][size] = {
                "candidate_count": entry["count"], "rank_exact": matching_paths(entry["candidates"], anchors),
                "missing_from_pool": [a["label"] for a in anchors[1:-1] if (a["date"], a["input"]["kind"]) not in pool],
                "top_points": entry["candidates"][0]["points"] if entry["candidates"] else [],
                "pool_rejections": entry["rejected"]}
    else:
        result["threshold_ablation"] = {}
        for floor, outcome in frozen["solver"].items():
            checked = compare_reference(outcome, case, bars)
            result["threshold_ablation"][floor] = {field: checked[field] for field in (
                "exact_anchor_ranks", "exact_anchor_families", "exact_structure_ranks",
                "target_turns_in_candidate_pool", "generated", "retained", "top")}
            if floor == "0.9":
                result["reference_lower_degree_support"] = checked["anchored_lower_degree_support"]
        result["hard_rule_comparison"] = validate_chart_anchors(audit, selected)
        result["missing_future"] = [section["missing_next"] for section in audit["sections"] if section["missing_next"]]
        if full_chart:
            early_audit = audit_reference(full_chart, bars, as_of)
            result["early_chart"] = {"extractors": pivot_evidence(frozen["detectors"], early_audit["sections"]),
                                     "reference_sections": early_audit["sections"]}
            early = frozen["early"].get("wave4")
            if early and early["status"] == "scanned":
                zigzags = early["families"]["zigzag"]
                reference = next(s["anchors"] for s in early_audit["sections"] if s["section"] == "early_wave4")
                result["early_chart"]["wave4"] = {"rank_exact": matching_paths(zigzags, reference),
                                                    "count": len(zigzags), "top": zigzags[0] if zigzags else None}
            early_flat = frozen["early"].get("wave34")
            if early_flat:
                reference = next(s["anchors"] for s in early_audit["sections"] if s["section"] == "early_wave34")
                observed_dates = [anchor["date"] for anchor in reference]
                matching = [(rank, row) for rank, row in enumerate(early_flat["candidates"], 1)
                            if [row["points"][0]["date"], row["points"][-1]["date"]] == observed_dates]
                result["early_chart"]["wave34"] = {"count": early_flat["count"],
                                                      "rank_exact_boundary": [rank for rank, _ in matching],
                                                      "top_match": matching[0][1] if matching else None}
            falling = frozen["early"]["wave_A"]["candidates"]
            result["early_chart"]["wave_A"] = {"top": falling[0]["points"] if falling else []}
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("scan")
    review = commands.add_parser("compare")
    for command in (scan, review):
        command.add_argument("daily_csv", type=Path)
        command.add_argument("--output", type=Path, required=True)
    scan.add_argument("--study", choices=tuple(SETTINGS), required=True)
    review.add_argument("frozen_json", type=Path)
    review.add_argument("reference_json", type=Path)
    review.add_argument("--full-chart", type=Path)
    args = parser.parse_args()
    bars = load_daily_bars(args.daily_csv)
    if args.command == "scan":
        result = freeze_study(bars, args.study)
    else:
        raw = args.frozen_json.read_bytes()
        result = compare_study(json.loads(raw), json.loads(args.reference_json.read_bytes()), bars,
                               json.loads(args.full_chart.read_bytes()) if args.full_chart else None)
        result["frozen_scan_sha256"] = sha256(raw).hexdigest()
    args.output.write_bytes((json.dumps(result, ensure_ascii=False, separators=(",", ":"))+"\n").encode("utf-8"))


if __name__ == "__main__":
    main()
