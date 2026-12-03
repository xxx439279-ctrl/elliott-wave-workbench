"""Freeze historical forecasts from daily observations before reading author labels."""
from __future__ import annotations

from argparse import ArgumentParser
from datetime import date
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from statistics import mean
import json

from elliott_wave.engine.pit_forecast import OPS, breach, predict
from elliott_wave.engine.pit_market import (PERIODS, PRICE_BASES, aggregate, cutoff_time, freeze_sessions, input_digest,
                                          load_adjustments, load_sessions, period_boundary, period_number)

VERSION = "publication-pit-v1"
METHODS = ("engine", "baseline")


def market_packet(raw, schedule, basis, actions=(), *, predictor=None):
    """The engine can see this schedule and the market prefix, never annotations."""
    validate_schedule(schedule)
    as_of = cutoff_time(schedule["published"])
    horizon = schedule.get("periods", 6)
    interval = schedule["period"]
    origin_period = period_number(as_of.date(), interval)
    target_period = origin_period + horizon
    # Compute the last period boundary from the schedule, not from the
    # existence of a later market row.
    day = as_of.date()
    while period_number(day, interval) < target_period:
        day = day.fromordinal(day.toordinal() + 1)
    limit = period_boundary(day, interval)
    top_k = schedule.get("top_k", 10)

    def snapshot(known_at):
        observed, realized = freeze_sessions(raw, known_at, basis, actions)
        bars = aggregate(observed, interval, known_at, realized)
        if len(bars) < 8:
            raise ValueError("At least eight observed study periods are required.")
        result = (predict(bars, observed, realized, top_k) if predictor is None
                  else predictor(bars, observed, realized, top_k, known_at))
        return {"as_of": known_at.isoformat(), "market_sha256": input_digest(observed, realized),
                "last_bar": bars[-1].summary(), "daily_n": len(observed), "period_n": len(bars),
                "first_session": observed[0].day.isoformat(),
                "adjustments_n": len(realized), **result}

    initial = snapshot(as_of)
    # Any daily range on a trading day with an unknown or pre-close post
    # time straddles the publication. Leave it out of post-event scoring.
    post = [row for row in raw if as_of.date() < row.day and row.end_time <= limit]
    rolling = [snapshot(row.end_time) for row in post]
    return {"version": VERSION, "schedule": schedule, "price_basis": basis, "initial": initial,
            "requested_through": limit.isoformat(), "market_complete_through_horizon": raw[-1].end_time >= limit,
            "rolling": rolling}


def validate_schedule(schedule):
    allowed = {"id", "symbol", "published", "period", "periods", "top_k"}
    if (set(schedule) - allowed or not schedule.get("symbol") or not schedule.get("id")
            or schedule["period"] not in PERIODS or type(schedule.get("periods", 6)) is not int
            or not 3 <= schedule.get("periods", 6) <= 12 or type(schedule.get("top_k", 10)) is not int
            or not 1 <= schedule.get("top_k", 10) <= 25):
        raise ValueError("A market-only schedule requires id, symbol, valid period and horizon of 3 to 12.")


def valid_truth(truth, initial):
    cutoff = date.fromisoformat(initial["last_bar"]["last_session"])
    anchors = truth.get("anchors", [])
    dates = [date.fromisoformat(anchor["date"]) for anchor in anchors]
    if len(dates) != len(set(dates)) or dates != sorted(dates) or any(day > cutoff for day in dates):
        raise ValueError("Truth anchors must be ascending, unique and observable by T0.")
    for anchor in anchors:
        if anchor["kind"] not in ("high", "low"):
            raise ValueError("Historical truth requires an extrema type.")
    boundary = truth.get("invalidation")
    if boundary and (boundary.get("operator") not in OPS or boundary.get("basis") not in ("extreme", "close")
                     or not boundary.get("price", 0) > 0 or not boundary.get("source")):
        raise ValueError("Invalidation requires operator, observation basis, raw price and citation.")


def section_metrics(candidate, anchors, period, tolerance_periods=0):
    if not anchors:
        return None
    points = candidate["confirmed_points"] if candidate else []
    first = date.fromisoformat(anchors[0]["date"])
    start_scope = period_number(first, period) - tolerance_periods
    points = [p for p in points if period_number(date.fromisoformat(p["date"]), period) >= start_scope]
    # Use a one-to-one chronological match. Prioritize more pairs, then
    # lower calendar/price error. No known qualifying point is used twice.
    def match(p, a):
        pday, aday = date.fromisoformat(p["date"]), date.fromisoformat(a["date"])
        duration = abs(period_number(pday, period) - period_number(aday, period))
        close_enough = (pday == aday) if tolerance_periods == 0 else (duration <= tolerance_periods)
        price_error = abs(a["price"] - p["price"])
        if p["kind"] == a["kind"] and close_enough and price_error <= max(0.02, a["price"] * .001):
            return abs((pday-aday).days), price_error
        return None

    @lru_cache(maxsize=None)
    def best(i, j):
        if i == len(points) or j == len(anchors):
            return 0, 0, 0.0, ()
        choices = [best(i+1, j), best(i, j+1)]
        error = match(points[i], anchors[j])
        if error is not None:
            n, days, price, pairs = best(i+1, j+1)
            choices.append((n+1, days-error[0], price-error[1], ((i, j), *pairs)))
        return max(choices, key=lambda item: item[:3])

    tp, _, _, indices = best(0, 0)
    return {"tp": tp, "fp": len(points)-tp, "fn": len(anchors)-tp,
            "precision": tp/len(points) if points else 0, "recall": tp/len(anchors),
            "f1": 2*tp/(len(points)+len(anchors)),
            "matches": [{"author_date": anchors[j]["date"], "model_date": points[i]["date"],
                         "author_label": anchors[j]["label"], "model_label": points[i]["label"]}
                        for i, j in indices]}


def matches_call(row, call, joint=True):
    if not row or not call or row["direction"] != call["direction"]:
        return False
    if not joint:
        return True
    origin = call.get("context_start")
    return (row["wave"] == call["wave"] and row["family"] in call["families"]
            and (origin is None or row["confirmed_points"][0]["date"] == origin))


def level_error(candidate, truth):
    if truth is None:
        return {"status": "author_unspecified"}
    core = candidate.get("invalidation") if candidate else None
    watch = candidate.get("guideline_boundary") if candidate else None
    result = {"author": truth, "model": core, "model_watch": watch}
    if watch and watch["operator"][0] == truth["operator"][0]:
        result["watch_absolute_error"] = abs(watch["price"]-truth["price"])
    if core is None:
        return {**result, "status": "model_unspecified"}
    if core["operator"][0] != truth["operator"][0]:
        return {**result, "status": "incompatible_breach_side"}
    error = core["price"] - truth["price"]
    return {**result, "status": "same_side", "point_error": error, "absolute_error": abs(error),
            "relative_error": abs(error)/truth["price"], "same_operator": core["operator"] == truth["operator"],
            "same_basis": truth["basis"] == core.get("basis", "extreme")}


def initial_metrics(rows, truth, interval):
    lead = rows[0] if rows and rows[0]["rank"] == 1 else None
    anchors = truth.get("anchors", [])
    primary = truth.get("main")
    alt = truth.get("alternatives", [])
    ranked = [section_metrics(row, anchors, interval) for row in rows]
    affected = truth.get("invalidation")
    primary_rows = [row for row in rows if matches_call(row, primary)]
    components = primary.get("components") if primary else None
    component_ranks = ([row["rank"] for row in primary_rows if row["component_families"] == components]
                       if components else None)
    return {"pivot_top1": section_metrics(lead, anchors, interval),
            "pivot_top_k_best": max(ranked, key=lambda row: row["f1"],
                                   default=section_metrics(None, anchors, interval)) if anchors else None,
            "pivot_top1_neighbor_period": section_metrics(lead, anchors, interval, 1),
            "main_direction_top1": matches_call(lead, primary, False) if primary else None,
            "main_direction_top_k": any(matches_call(row, primary, False) for row in rows) if primary else None,
            "main_joint_top1": matches_call(lead, primary) if primary else None,
            "main_joint_top_k": bool(primary_rows) if primary else None,
            "first_main_rank": primary_rows[0]["rank"] if primary_rows else None,
            "main_component_family_ranks": component_ranks,
            "unanchored_main_ranks": [row["rank"] for row in rows
                                      if primary and matches_call(row, {**primary, "context_start": None})],
            "alternative_ranks": [{"id": call["id"], "ranks": [row["rank"] for row in rows
                                   if matches_call(row, call)]} for call in alt],
            "level_top1": level_error(lead, affected),
            "level_first_matching_main": level_error(primary_rows[0] if primary_rows else None, affected)}


def identity(candidate):
    if not candidate:
        return None
    return (candidate["family"], candidate["wave"], candidate["direction"],
            tuple(candidate["component_families"]),
            tuple((p["label"], p["date"], p["kind"]) for p in candidate["confirmed_points"]))


def stage(candidate):
    return (candidate["family"], candidate["wave"], candidate["direction"]) if candidate else None


def first_row(frame, method):
    rows = frame[method]
    return rows[0] if rows and rows[0]["rank"] == 1 else None


def first_raw_break(observed, boundary, boundary_date, actions):
    if not boundary:
        return None, None
    for row in observed:
        # Check against observed raw high/low or close in that session's
        # units. The originally posted raw value is kept alongside it.
        equivalent = boundary["price"]
        for action in actions:
            if boundary_date < action.effective <= row.day and action.available_at <= row.end_time:
                equivalent *= action.historical_multiplier
        point = boundary if equivalent == boundary["price"] else {
            **boundary, "raw_price_at_publication": boundary["price"], "price": equivalent}
        if breach(row, point):
            return row, point
    return None, None


def rolling_metrics(packet, observed, truth, method, actions=()):
    first = first_row(packet["initial"], method)
    start = identity(first)
    original_stage = stage(first)
    original_call = truth.get("main")
    boundary = truth.get("invalidation")
    first_day = cutoff_time(packet["initial"]["as_of"]).date()
    earliest_break, event_boundary = first_raw_break(observed, boundary, first_day, actions)
    close_break, close_boundary = first_raw_break(
        observed, {**boundary, "basis": "close"} if boundary else None, first_day, actions)
    own_boundary = first.get("invalidation") if first else None
    own_break, own_event_boundary = first_raw_break(observed, own_boundary, first_day, actions)
    frames = packet["rolling"]
    period = packet["schedule"]["period"]
    eligible_through = (period_number(earliest_break.day, period)+1) if earliest_break else None
    states = []
    for frame in frames:
        day = cutoff_time(frame["as_of"]).date()
        if eligible_through is not None and period_number(day, period) > eligible_through:
            break
        lead = first_row(frame, method)
        states.append({"day": day.isoformat(), "stage_same": original_stage is not None and stage(lead) == original_stage,
                       "exact_same": start is not None and identity(lead) == start,
                       "exact_present_top_k": start is not None and any(identity(row) == start for row in frame[method]),
                       "author_main_same": matches_call(lead, original_call) if original_call else None,
                       "lead": stage(lead),
                       "rank_of_initial": next((row["rank"] for row in frame[method] if start is not None
                                                and identity(row) == start), None)})
    before = [row for row in states if earliest_break is None or row["day"] < earliest_break.day.isoformat()]
    after = states[len(before):]
    departure = next((row for row in states if row["lead"] is not None and not row["stage_same"]), None) if first else None
    last_pre = before[-1] if before else {
        "author_main_same": matches_call(first, original_call), "stage_same": True, "exact_same": True}
    switch = next((row for row in after if row["lead"] is not None and not row["stage_same"]), None)
    # A pre-existing alternative, an empty row, or a renamed endpoint
    # cannot count as an independent response to the author's break.
    if not (earliest_break and original_call and matches_call(first, original_call)
            and last_pre["author_main_same"] and last_pre["stage_same"]):
        switch = None
    delay = (period_number(date.fromisoformat(switch["day"]), period)-period_number(earliest_break.day, period)
             if switch else None)
    if earliest_break is None:
        switch_status = "author_unspecified" if boundary is None else "no_author_breach_in_window"
    elif not matches_call(first, original_call):
        switch_status = "not_tracking_author_at_t0"
    elif not last_pre["author_main_same"] or not last_pre["stage_same"]:
        switch_status = "departed_before_author_breach"
    elif switch:
        switch_status = "same_period" if delay == 0 else "next_period"
    elif cutoff_time(packet["requested_through"]) < period_boundary(
            earliest_break.day, period) or (observed and period_number(observed[-1].day, period) < eligible_through):
        switch_status = "next_period_not_observed"
    else:
        switch_status = "no_switch_in_observed_deadline"
    stable_period_ends = {}
    for row in before:
        stable_period_ends[period_number(date.fromisoformat(row["day"]), period)] = row
    aligned_at_t0 = next((row for row in packet["initial"][method] if matches_call(row, original_call)), None)
    aligned_break = None
    aligned_event_level = None
    if aligned_at_t0:
        aligned_break, aligned_event_level = first_raw_break(
            observed, aligned_at_t0["invalidation"], first_day, actions)
    around_break = []
    if earliest_break:
        dates = [frame["as_of"] for frame in frames]
        edge = next(i for i, stamp in enumerate(dates) if cutoff_time(stamp).date() == earliest_break.day)
        for frame in frames[max(0, edge-1):edge+3]:
            around_break.append({"as_of": frame["as_of"], "author_context_ranks": [
                row["rank"] for row in frame[method] if matches_call(row, original_call)]})
    return {"pre_breach_sessions": len(before), "same_stage_fraction": mean(row["stage_same"] for row in before) if before and first else None,
            "same_exact_fraction": mean(row["exact_same"] for row in before) if before and first else None,
            "initial_in_top_k_fraction": mean(row["exact_present_top_k"] for row in before) if before and first else None,
            "same_stage_at_period_ends": {str(key): row["stage_same"] for key, row in stable_period_ends.items()},
            "first_stage_departure": departure, "switch_status": switch_status,
            "first_independent_stage_switch": switch, "switch_delay_periods": delay,
            "author_first_breach": market_event(earliest_break, event_boundary),
            "author_first_close_breach": market_event(close_break, close_boundary),
            "model_initial_first_breach": market_event(own_break, own_event_boundary),
            "aligned_candidate_own_breach": market_event(aligned_break, aligned_event_level),
            "author_context_ranks_around_breach": around_break,
            "timeline": states}


def market_event(row, boundary):
    if row is None:
        return None
    return {"date": row.day.isoformat(), "observed_at": row.end_time.isoformat(), "low": row.low,
            "high": row.high, "close": row.close, "condition": boundary}


def gains(engine, baseline):
    result = {}
    for key in ("main_direction_top1", "main_direction_top_k", "main_joint_top1", "main_joint_top_k"):
        result[key] = int(engine[key]) - int(baseline[key]) if engine[key] is not None else None
    for key in ("pivot_top1", "pivot_top_k_best"):
        result[key] = engine[key]["f1"] - baseline[key]["f1"] if engine[key] and baseline[key] else None
    for key in ("level_top1", "level_first_matching_main"):
        first, second = engine[key], baseline[key]
        result[key] = second["absolute_error"] - first["absolute_error"] if first["status"] == second["status"] == "same_side" else None
    return result


def score_packet(packet, truth, raw, actions=()):
    if packet["version"] != VERSION or packet["schedule"] != truth["schedule"]:
        raise ValueError("Truth is for a different frozen market schedule.")
    if packet["price_basis"] != truth["price_basis"]:
        raise ValueError("Truth uses a different raw price basis.")
    valid_truth(truth, packet["initial"])
    known_at = cutoff_time(packet["initial"]["as_of"])
    observed, realized = freeze_sessions(raw, known_at, packet["price_basis"], actions)
    if known_at != cutoff_time(packet["schedule"]["published"]):
        raise ValueError("The market packet uses a different publication cutoff.")
    if input_digest(observed, realized) != packet["initial"]["market_sha256"]:
        raise ValueError("The market prefix differs from the frozen run.")
    limit = cutoff_time(packet["requested_through"])
    post = [row for row in raw if known_at.date() < row.day and row.end_time <= limit]
    if [row.end_time.isoformat() for row in post] != [frame["as_of"] for frame in packet["rolling"]]:
        raise ValueError("The post-publication trading calendar differs from the frozen run.")
    for frame in packet["rolling"]:
        known = cutoff_time(frame["as_of"])
        prefix, realized = freeze_sessions(raw, known, packet["price_basis"], actions)
        if input_digest(prefix, realized) != frame["market_sha256"]:
            raise ValueError(f"The rolling market prefix differs at {frame['as_of']}.")
    static = {method: initial_metrics(packet["initial"][method], truth, packet["schedule"]["period"])
              for method in METHODS}
    dynamic = {method: rolling_metrics(packet, post, truth, method, actions) for method in METHODS}
    return {"schedule": packet["schedule"], "truth": truth, "static": static,
            "gains_engine_over_baseline": gains(static["engine"], static["baseline"]),
            "dynamic": dynamic}


def write_json(path, payload, compact=False):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(payload, indent=None if compact else 2, ensure_ascii=False, allow_nan=False) + "\n",
                    encoding="utf-8", newline="\n")


def main():
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("scan")
    score = commands.add_parser("score")
    for sub in (scan, score):
        sub.add_argument("daily_csv", type=Path)
        sub.add_argument("--adjustments", type=Path)
        sub.add_argument("--output", required=True, type=Path)
    scan.add_argument("schedule", type=Path)
    scan.add_argument("--basis", choices=PRICE_BASES, required=True)
    scan.add_argument("--static-only", action="store_true")
    score.add_argument("frozen", type=Path)
    score.add_argument("truth", type=Path)
    args = parser.parse_args()
    daily = load_sessions(args.daily_csv)
    actions = load_adjustments(args.adjustments) if args.adjustments else ()
    if args.command == "scan":
        schedule = json.loads(args.schedule.read_bytes())
        if args.static_only:
            as_of = cutoff_time(schedule["published"])
            daily = tuple(row for row in daily if row.end_time <= as_of)
        packet = market_packet(daily, schedule, args.basis, actions)
        write_json(args.output, packet, compact=True)
    else:
        frozen = args.frozen.read_bytes()
        truth = json.loads(args.truth.read_bytes())
        result = score_packet(json.loads(frozen), truth, daily, actions)
        write_json(args.output, {**result, "frozen_file_sha256": sha256(frozen).hexdigest()})


if __name__ == "__main__":
    main()
