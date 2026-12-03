"""Compare forum counts with market-only candidates and dated price events."""
from __future__ import annotations

from argparse import ArgumentParser
from datetime import date, datetime, timedelta
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path

from elliott_wave.engine.count_study import (
    Analysis, Turn, chronological, make_part, market_origin, nested_options, observation_sample,
    scan_impulse, strong_turns,
)
from elliott_wave.engine.grammar import subdivision_grammar
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.reference_cases import MARKET_TZ, load_daily_bars
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.models import Pivot, utc_iso


VERSION = "forum-envelope-v1"
ABC_FAMILIES = ("zigzag", "flat")
DIAGONALS = ("leading_diagonal", "ending_diagonal")


def local_date(bar):
    return bar.timestamp.astimezone(MARKET_TZ).date().isoformat()


def subdivisions(market, points, family, leading_convention="33333"):
    grammar, roles = subdivision_grammar(family, leading_convention)
    children = {}
    for index, (pair, allowed) in enumerate(zip(zip(points, points[1:]), roles), 1):
        options = nested_options(market, pair, [f for f in allowed if not get_pattern(f).composite])
        children[str(index)] = {name: candidate["points"] for name, candidate in options.items()}
    return {"grammar": grammar, "supported_legs": [k for k, v in children.items() if v], "children": children}


def envelope_scan(bars, since, as_of, direction):
    selected, digest = observation_sample(bars, since, as_of)
    market = Analysis.from_bars(selected)
    first = market_origin(market, direction)
    result = {"version": VERSION, "since": since.isoformat(), "as_of": utc_iso(as_of), "direction": direction,
              "input_sha256": digest, "bars": len(selected), "families": {}}
    if first is None:
        return {**result, "status": "origin_unconfirmed"}
    highs = direction == "up"
    values = market.high if highs else -market.low
    last_index = first.index + int(values[first.index:].argmax())
    last = next((turn for turn in market.turns if turn.index == last_index
                 and turn.kind == ("high" if highs else "low")), None)
    if last is None:
        return {**result, "status": "end_unconfirmed"}

    pool = strong_turns([turn for turn in market.turns if first.index < turn.index < last.index], 38)
    reversal_pool = strong_turns(pool, 26)
    result["origin"], result["end"] = first.to_dict(), last.to_dict()
    result["status"] = "scanned"
    result["families"]["impulse"] = scan_impulse(market, first, 500, "hierarchical")["candidates"]
    for family in (*ABC_FAMILIES, *DIAGONALS):
        corrections = family in ABC_FAMILIES
        pool_for_family = pool if corrections else reversal_pool
        candidates = []
        for interior in combinations(pool_for_family, 2 if corrections else 4):
            points = (first, *interior, last)
            if not chronological(points):
                continue
            row, _ = make_part(market, points, family)
            if row is not None:
                candidates.append((row, points))
        candidates.sort(key=lambda pair: (-pair[0]["score"], tuple(p.index for p in pair[1])))
        if corrections:
            for row, points in candidates:
                row["subdivision"] = subdivisions(market, points, family)
            candidates.sort(key=lambda pair: -len(pair[0]["subdivision"]["supported_legs"]))
        result["families"][family] = [row for row, _ in candidates[:500]]
    return result


def read_anchor(market, descriptor):
    kind = descriptor["kind"]
    exact = descriptor.get("date")
    earliest, latest = descriptor.get("date_range", (exact, exact))
    matches = [(i, bar) for i, bar in enumerate(market.bars) if earliest <= local_date(bar) <= latest]
    if not matches:
        raise ValueError(f"missing observation for {descriptor['label']}")
    field = "analysis_high" if kind == "high" else "analysis_low"
    index, bar = (max if kind == "high" else min)(matches, key=lambda item: getattr(item[1], field))
    price = getattr(bar, field)
    turn = next((t for t in market.turns if t.index == index and t.kind == kind), None)
    return turn if turn else Turn(Pivot(index, bar.timestamp, price, kind, False, bar.end_time, bar.end_time), 0)


def compare_forum(frozen, case, bars):
    cutoff = datetime.fromisoformat(frozen["as_of"])
    if cutoff > datetime.fromisoformat(case["published_cutoff"]):
        raise ValueError("frozen observation exceeds publication cutoff")
    selected, digest = observation_sample(bars, date.fromisoformat(frozen["since"]), cutoff)
    if frozen["version"] != VERSION or frozen["input_sha256"] != digest:
        raise ValueError("the comparison requires the original frozen market input")
    market = Analysis.from_bars(selected)
    records = []
    for path in case["paths"]:
        points = [read_anchor(market, descriptor) for descriptor in path["anchors"]]
        dated_prices = []
        for descriptor, point in zip(path["anchors"], points, strict=True):
            known = descriptor.get("published_price")
            row = {**point.to_dict(), "label": descriptor["label"], "source_date": descriptor.get("date"),
                   "source_window": descriptor.get("date_range"), "published_price": known,
                   "published_price_matches": None if known is None else abs(point.price-known) <= 0.011,
                   "deviation_from_published_price": None if known is None else round(point.price-known, 6)}
            dated_prices.append(row)
        partial = path.get("awaiting_wave5", False)
        outcomes = []
        for family in path["families"]:
            rule = validate_candidate(get_pattern(family), [point.pivot for point in points],
                                      partial=partial, bars=selected)
            for_ranking = frozen["families"].get(family, [])
            actual_key = [(pt.date, pt.kind, pt.price) for pt in points]
            ranks = [i for i, candidate in enumerate(for_ranking, 1)
                     if [(pt["date"], pt["kind"], pt["price"]) for pt in candidate["points"]] == actual_key]
            row = {"family": family, "rule": rule.to_dict(), "exact_market_only_ranks": ranks}
            if family == "zigzag":
                b, c = points[-2:]
                direction = 1 if c.price > b.price else -1
                adverse = "analysis_low" if direction > 0 else "analysis_high"
                breach = next((bar for bar in selected[b.index+1:c.index]
                               if (getattr(bar, adverse)-b.price)*direction < 0), None)
                row["first_c_origin_breach"] = observation(breach, adverse)
            if rule.status != "rejected":
                conventions = ("33333", "53535") if family == "leading_diagonal" else ("33333",)
                row["subdivision"] = {name: subdivisions(market, points, family, name) for name in conventions}
            outcomes.append(row)
        records.append({"id": path["id"], "source_basis": path["source_basis"],
                        "awaiting_wave5": partial, "points": dated_prices, "outcomes": outcomes})

    return {"reference": case["id"], "source": case["source"], "as_of": frozen["as_of"],
            "market_input_sha256": digest, "status": frozen["status"],
            "counts_by_family": {name: len(rows) for name, rows in frozen["families"].items()},
            "market_first_paths": {name: rows[0] if rows else None for name, rows in frozen["families"].items()},
            "paths": records}


def observation(bar, field):
    return {"date": local_date(bar), "price": getattr(bar, field)} if bar else None


def replay_levels(bars, case):
    release = datetime.fromisoformat(case["published_cutoff"])
    events = []
    for spec in case["levels"]:
        level = spec["price"]
        limit = date.fromisoformat(spec["through"]) + timedelta(days=1)
        observed = sorted((bar for bar in bars if bar.timestamp >= release
                           and bar.end_time <= datetime.combine(limit, datetime.min.time(), MARKET_TZ)),
                          key=lambda bar: bar.timestamp)
        if not observed:
            raise ValueError(f"no post-publication bars for {spec['label']}")
        field, sign = ("analysis_low", -1) if spec["direction"] == "below" else ("analysis_high", 1)
        intraday = [bar for bar in observed if sign*(getattr(bar, field)-level) > 0]
        close = next((bar for bar in observed if sign*(bar.analysis_close-level) > 0), None)
        pair = next((b for a, b in zip(observed, observed[1:])
                     if sign*(a.analysis_close-level) > 0 and sign*(b.analysis_close-level) > 0), None)
        last_observed = max((bar for bar in bars if bar.end_time <= release), key=lambda bar: bar.end_time)
        events.append({**spec, "observed_bars": len(observed), "last_observed_session": local_date(observed[-1]),
                       "publication_session": {"date": local_date(last_observed),
                                               "intraday": getattr(last_observed, field), "close": last_observed.analysis_close},
                       "most_extreme": observation(max(observed, key=lambda bar: sign*getattr(bar, field)), field),
                       "first_intraday_cross": observation(intraday[0] if intraday else None, field),
                       "first_close_cross": observation(close, "analysis_close"),
                       "first_second_consecutive_close": observation(pair, "analysis_close")})
    return {"reference": case["id"], "events": events}


def main():
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("scan")
    scan.add_argument("--since", required=True, type=date.fromisoformat)
    scan.add_argument("--as-of", required=True, type=datetime.fromisoformat)
    scan.add_argument("--direction", choices=("up", "down"), required=True)
    compare = commands.add_parser("compare")
    events = commands.add_parser("levels")
    for command in (scan, compare, events):
        command.add_argument("daily_csv", type=Path)
        command.add_argument("--output", required=True, type=Path)
    compare.add_argument("candidate_json", type=Path)
    for command in (compare, events):
        command.add_argument("case_json", type=Path)
    args = parser.parse_args()
    bars = load_daily_bars(args.daily_csv)
    if args.command == "scan":
        output = envelope_scan(bars, args.since, args.as_of, args.direction)
    else:
        reference = json.loads(args.case_json.read_bytes())
        if args.command == "compare":
            raw = args.candidate_json.read_bytes()
            output = compare_forum(json.loads(raw), reference, bars)
            output["frozen_scan_sha256"] = sha256(raw).hexdigest()
        else:
            output = replay_levels(bars, reference)
    args.output.write_bytes((json.dumps(output, ensure_ascii=False, indent=2)+"\n").encode("utf-8"))


if __name__ == "__main__":
    main()
