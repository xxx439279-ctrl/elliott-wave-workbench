"""Run the versioned 0.9.7 PIT experiment without opening any truth ledger."""
from __future__ import annotations

from argparse import ArgumentParser
import json
from pathlib import Path

from elliott_wave.engine.pit_forecast import observe_revised
from elliott_wave.engine.pit_market import PRICE_BASES, cutoff_time, load_adjustments, load_sessions
from elliott_wave.engine.pit_policy import AuthorVeto, FlatBand, ForecastPolicy, POLICY
from elliott_wave.engine.pit_replay import market_packet, write_json


def read_policy(path):
    if path is None:
        return POLICY
    data = json.loads(path.read_bytes())
    data["flat"] = FlatBand(**data.get("flat", {}))
    for field in ("reversal_thresholds", "coarse_thresholds", "ceiling_ratios"):
        if field in data:
            data[field] = tuple(data[field])
    return ForecastPolicy(**data)


def run_revised(raw, schedule, basis, actions=(), *, policy=POLICY, vetoes=(), detectors_only=False):
    def predictor(bars, observed, realized, top_k, known_at):
        return observe_revised(bars, observed, realized, top_k, policy, schedule["symbol"], known_at, vetoes,
                               detectors_only=detectors_only)

    packet = market_packet(raw, schedule, basis, actions, predictor=predictor)
    return {**packet, "engine_policy": policy.to_dict(), "engine_policy_sha256": policy.fingerprint,
            "mode": "extrema_only" if detectors_only else "revised",
            "author_veto_sources": sorted({veto.source for veto in vetoes})}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("daily_csv", type=Path)
    parser.add_argument("schedule", type=Path)
    parser.add_argument("--basis", choices=PRICE_BASES, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--adjustments", type=Path)
    parser.add_argument("--author-vetoes", type=Path)
    parser.add_argument("--static-only", action="store_true")
    parser.add_argument("--detectors-only", action="store_true")
    args = parser.parse_args()
    schedule = json.loads(args.schedule.read_bytes())
    raw = load_sessions(args.daily_csv)
    if args.static_only:
        stop = cutoff_time(schedule["published"])
        raw = tuple(row for row in raw if row.end_time <= stop)
    actions = load_adjustments(args.adjustments) if args.adjustments else ()
    vetoes = (tuple(AuthorVeto.from_dict(row) for row in json.loads(args.author_vetoes.read_bytes()))
              if args.author_vetoes else ())
    result = run_revised(raw, schedule, args.basis, actions, policy=read_policy(args.policy),
                         vetoes=vetoes, detectors_only=args.detectors_only)
    write_json(args.output, result, compact=True)


if __name__ == "__main__":
    main()
