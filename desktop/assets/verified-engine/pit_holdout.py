"""Run a locked batch once. Report aggregate acceptance metrics only."""

from argparse import ArgumentParser
from hashlib import sha256
from math import comb
from pathlib import Path
import json

from elliott_wave.engine.pit_market import cutoff_time, load_sessions
from elliott_wave.engine.pit_replay import initial_metrics, valid_truth, validate_schedule, write_json
from elliott_wave.engine.pit_upgrade import read_policy, run_revised


def check_file(path, expected):
    body = path.read_bytes()
    if sha256(body).hexdigest() != expected:
        raise ValueError(f"Lock mismatch: {path}")
    return body


def aggregate_metrics(engine, baseline):
    size = len(engine)
    joint = [row["main_joint_top_k"] for row in engine if row["main_joint_top_k"] is not None]
    enhanced = [bool(row["main_direction_top1"]) for row in engine]
    reference = [bool(row["main_direction_top1"]) for row in baseline]
    wins = sum(a and not b for a, b in zip(enhanced, reference, strict=True))
    losses = sum(b and not a for a, b in zip(enhanced, reference, strict=True))
    discordant = wins + losses
    p_value = sum(comb(discordant, i) for i in range(wins, discordant + 1)) / 2**discordant
    return {"samples": size, "direction_top1_engine": sum(enhanced), "direction_top1_baseline": sum(reference),
            "direction_top10_engine": sum(bool(row["main_direction_top_k"]) for row in engine),
            "same_degree_top10": sum(joint), "same_degree_denominator": len(joint),
            "paired_wins": wins, "paired_losses": losses, "exact_p_one_sided": p_value,
            "gates": {"direction_majority": sum(enhanced) > size / 2,
                      "direction_improvement_significant": p_value < .05 and wins > losses,
                      "same_degree_at_least_60pct": len(joint) >= 5 and sum(joint) >= .6 * len(joint)}}


def run_once(freeze_path, ledger_path, output):
    freeze = json.loads(freeze_path.read_bytes())
    ledger = json.loads(ledger_path.read_bytes())
    if ledger["freeze_sha256"] != sha256(freeze_path.read_bytes()).hexdigest():
        raise ValueError("Holdout points to a different frozen experiment.")
    for module, expected in freeze["engine_modules"].items():
        check_file(Path(__file__).with_name(module), expected)
    policy_path = freeze_path.with_name("policy.json")
    check_file(policy_path, freeze["policy_json_sha256"])
    policy = read_policy(policy_path)
    if policy.fingerprint != freeze["policy_sha256"]:
        raise ValueError("Policy fingerprint differs.")
    manifest = ledger["samples"]
    if len(manifest) < 5:
        raise ValueError("Holdout needs at least five fresh publication dates.")
    cases = []
    ids, dates = set(), set()
    for item in manifest:
        folder = ledger_path.parent
        sample = item["id"]
        if sample in freeze["development_ids"] or sample in ids or Path(sample).name != sample:
            raise ValueError("Reused or invalid holdout case.")
        ids.add(sample)
        schedule = json.loads(check_file(folder/f"{sample}-schedule.json", item["schedule_sha256"]))
        validate_schedule(schedule)
        if schedule["id"] != sample or schedule.get("top_k") != 10:
            raise ValueError("The locked schedule must match the case and Top-10.")
        observed = cutoff_time(schedule["published"])
        if observed.date() in dates:
            raise ValueError("Holdout counts distinct publication dates.")
        dates.add(observed.date())
        raw = folder/f"{sample}-t0.csv"
        check_file(raw, item["market_sha256"])
        check_file(folder/f"{sample}-truth.json", item["truth_sha256"])
        sessions = load_sessions(raw)
        if sessions[-1].end_time > observed:
            raise ValueError("The input includes a session after publication.")
        cases.append((item, schedule, sessions))
    output.mkdir(parents=True, exist_ok=True)
    with (output/"once.claim").open("x", encoding="utf-8") as guard:
        guard.write(sha256(ledger_path.read_bytes()).hexdigest() + "\n")

    snapshots = []
    for item, schedule, sessions in cases:
        frozen = run_revised(sessions, schedule, "index_raw", policy=policy)
        snapshots.append(frozen)
        write_json(output/f'{item["id"]}-frozen.json', frozen, compact=True)

    results = {"engine": [], "baseline": []}
    for (item, schedule, _), frozen in zip(cases, snapshots, strict=True):
        truth = json.loads(check_file(ledger_path.parent/f'{item["id"]}-truth.json', item["truth_sha256"]))
        if truth["schedule"] != schedule:
            raise ValueError("Detached truth schedule does not match.")
        initial = frozen["initial"]
        valid_truth(truth, initial)
        for name in results:
            measures = initial_metrics(initial[name], truth, schedule["period"])
            if truth.get("direction_only"):
                measures["main_joint_top_k"] = None
            results[name].append(measures)
    report = aggregate_metrics(results["engine"], results["baseline"])
    write_json(output/"holdout-summary.json", report)
    return report


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("freeze", type=Path)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(run_once(args.freeze, args.ledger, args.output), ensure_ascii=False))


if __name__ == "__main__":
    main()
