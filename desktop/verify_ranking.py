"""Reproduce development ranks and a separate fixed-horizon direction benchmark."""
from datetime import date
from hashlib import sha256
from pathlib import Path
import json

from elliott_wave.engine.pit_market import aggregate, cutoff_time, freeze_sessions, load_sessions
from elliott_wave.engine.pit_replay import matches_call
from elliott_wave.engine.pit_ranking import path_key
from market import checked
from research import trace_engine, verified_policy
from ranking import ranked, unified_pool


ASSETS = Path(__file__).resolve().parent / "assets"
ARCHIVE = json.loads((ASSETS / "archive.json").read_bytes())
POLICY = verified_policy(ASSETS)
DEV = ("sse-2015-01-05", "sse-2015-04-29", "sse-2024-02-12",
       "szse-2014-08-16", "sse-2015-07-15")


def sessions(item):
    path = ASSETS / item["file"]
    checked(path, item["sha256"])
    return load_sessions(path)


def forecast(prefix, symbol, stamp, period):
    known = cutoff_time(stamp)
    daily, actions = freeze_sessions(prefix, known, "index_raw")
    bars = aggregate(daily, period, known, actions)
    original, _, pool = trace_engine(bars, daily, actions, 25, POLICY, symbol, known, ())
    active = [row for row in pool if row["status"] == "ACTIVE"]
    scored = unified_pool(bars, active)
    ordered = ranked(scored)
    assert len({path_key(r) for r in ordered}) == len(ordered)
    assert all(round(sum(r["score_terms"].values()), 7) == r["score"] for r in ordered)
    assert all(a["score"] >= b["score"] for a, b in zip(ordered, ordered[1:]))
    # Independent ordering oracle, without the production ranking function.
    best = {}
    for row in scored:
        key = path_key(row)
        best[key] = max(best.get(key, float("-inf")), row["score"])
    assert [row["score"] for row in ordered] == sorted(best.values(), reverse=True)
    flipped = [{**row, "recovery_route": None if row.get("recovery_route") else "test"}
               for row in reversed(active)]
    assert [(path_key(r), r["score"]) for r in ranked(unified_pool(bars, flipped))] == [
        (path_key(r), r["score"]) for r in ordered]
    return ordered, ranked(active), original, bars, active


def development():
    predicted = {}
    for key in DEV:
        spec = ARCHIVE["cases"][key]
        predicted[key] = forecast(sessions(spec["market"]), spec["symbol"], spec["published"], spec["period"])
    results = {}
    for key, (ordered, raw, old, bars, active) in predicted.items():
        entry = ARCHIVE["cases"][key]["truth"]
        label = json.loads(checked(ASSETS / entry["file"], entry["sha256"]))
        anchors = label["anchors"] + label.get("tentative_anchors", [])

        def position(rows, exact=False):
            for row in rows:
                if not matches_call(row, label["main"]):
                    continue
                if not exact or [p["date"] for p in row["confirmed_points"]] == [p["date"] for p in anchors]:
                    return row["rank"]
            return None

        ranks = []
        for knee in (.27, .285, .30, .315, .33):
            candidates = unified_pool(bars, active, knee)
            for factor in (.90, .95, .98, 1, 1.05, 1.10):
                varied = [{**r, "score": r["score"] + (factor - 1) * r["score_terms"]["preceding_swing"]}
                          for r in candidates]
                ranks.append(position(ranked(varied)))
        assert all(rank is not None and rank <= 3 for rank in ranks)
        results[key] = dict(perturbations=len(ranks), worst=max(ranks), old_published=position(old["engine"]), old_score=position(raw),
                            unified=position(ordered), exact_dates=position(ordered, True))
    return results


def direction_benchmark():
    forecasts = []
    outcomes = []
    for symbol in ("399006.SZ", "000905.SH"):
        raw = sessions(ARCHIVE["long"][symbol])
        for year in range(2020, 2026):
            end = date(year, 6, 30)
            prefix = tuple(bar for bar in raw if bar.day <= end)
            stamp = f"{end}T15:00:00+08:00"
            ordered, _, old, _, _ = forecast(prefix, symbol, stamp, "month")
            predictions = {name: rows[0]["direction"] if rows else None for name, rows in
                           (("unified", ordered), ("old", old["engine"]), ("classic", old["baseline"]))}
            forecasts.append(dict(symbol=symbol, cutoff=str(end), predictions=predictions))
            outcomes.append((raw, len(prefix) - 1))
    for item, (raw, start) in zip(forecasts, outcomes):
        change = raw[start + 63].close - raw[start].close
        item["actual"] = "up" if change > 0 else "down" if change < 0 else "flat"
        item["end"] = str(raw[start + 63].day)
    hits = {name: sum(row["predictions"][name] == row["actual"] for row in forecasts)
            for name in ("unified", "old", "classic")}
    return {"hits": hits, "cases": forecasts}


if __name__ == "__main__":
    fingerprint = sha256(Path(__file__).with_name("ranking.py").read_bytes()).hexdigest()
    print(json.dumps(dict(ranking_sha256=fingerprint, development=development(),
                          direction=direction_benchmark()), indent=2))
