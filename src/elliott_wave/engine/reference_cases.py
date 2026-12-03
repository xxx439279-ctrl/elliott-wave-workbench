"""Replay date-anchored research counts against completed, unadjusted daily bars."""
from __future__ import annotations

from argparse import ArgumentParser
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from elliott_wave.engine.extensions import extension_allocations
from elliott_wave.engine.impulse_evidence import wave3_launch_evidence, wave5_truncation_evidence
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.models import OHLCVBar, Pivot, utc_iso


MARKET_TZ = timezone(timedelta(hours=8))


def load_daily_bars(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        return [
            OHLCVBar(datetime.fromisoformat(row["date"]).replace(tzinfo=MARKET_TZ),
                     *(float(row[field]) for field in ("open", "high", "low", "close", "volume")),
                     source="case:csv")
            for row in csv.DictReader(stream)
        ]


def audit_reference(case, bars, as_of=None):
    source_cutoff = datetime.fromisoformat(case["as_of"])
    if as_of is not None and as_of.tzinfo is None:
        raise ValueError("案例回放截止时间必须包含时区")
    cutoff = min(source_cutoff, as_of) if as_of is not None else source_cutoff
    if any(bar.interval != "1d" for bar in bars):
        raise ValueError("案例端点按交易日定位，请输入日线")
    frozen = sorted((bar for bar in bars if bar.end_time <= cutoff), key=lambda bar: bar.timestamp)
    dates = [bar.timestamp.astimezone(MARKET_TZ).date().isoformat() for bar in frozen]
    if len(set(dates)) != len(dates):
        raise ValueError("案例行情有同日重复 K 线")
    indices = {day: index for index, day in enumerate(dates)}
    parts = []
    for section in case["sections"]:
        references = []
        points = []
        for anchor in section["anchors"]:
            label, kind = anchor["label"], anchor["kind"]
            price_of = (lambda bar: bar.analysis_high) if kind == "high" else (lambda bar: bar.analysis_low)
            if "date" in anchor:
                index = indices.get(anchor["date"])
            else:
                first, last = anchor["date_range"]
                within = [i for i, day in enumerate(dates) if first <= day <= last]
                extreme = max if kind == "high" else min
                whole_window_observed = datetime.fromisoformat(last).replace(tzinfo=MARKET_TZ) + timedelta(days=1) <= cutoff
                index = extreme(within, key=lambda i: price_of(frozen[i])) if within and whole_window_observed else None
            if index is None:
                references.append({"label": label, "input": anchor, "status": "no_completed_match"})
                continue
            bar = frozen[index]
            price = price_of(bar)
            expected = anchor.get("price")
            delta = abs(expected - price) if expected is not None else None
            matched = delta is None or delta <= anchor.get("tolerance", 0.011)
            status = ("date_match" if "date" in anchor else "range_extreme") if matched else "price_mismatch"
            references.append({"label": label, "input": anchor, "status": status,
                               "date": dates[index], "market_price": price, "abs_error": delta})
            if matched:
                points.append(Pivot(index, bar.timestamp, price, kind, True, bar.end_time, bar.end_time))

        # Missing, future, or mismatched points cannot be silently skipped inside a count.
        confirmed = len(points) == len(section["anchors"])
        entry = {"section": section["id"], "purpose": section["purpose"], "anchors": references,
                 "missing_next": section.get("missing_next"), "rule_cases": [], "extension_cases": []}
        if confirmed:
            if section.get("extension_positions"):
                entry["extension_cases"] = extension_allocations(get_pattern("impulse"), points, frozen)
            for family in section.get("families", []):
                spec = get_pattern(family)
                rule = validate_candidate(spec, points, partial=bool(section.get("missing_next")), bars=frozen)
                checked = {"family": family, **rule.to_dict()}
                if family == "impulse" and rule.status != "rejected":
                    checked["wave3_launch"] = wave3_launch_evidence(points, frozen)
                    checked["wave5_truncation"] = wave5_truncation_evidence(points, frozen)
                entry["rule_cases"].append(checked)
        parts.append(entry)
    return {
        "case": case["id"], "symbol": case["symbol"], "source": case["source"],
        "source_basis": case["source_basis"], "as_of": utc_iso(cutoff),
        "market_bars": len(frozen), "first_session": dates[0] if dates else None,
        "last_session": dates[-1] if dates else None, "sections": parts,
    }


def main():
    arguments = ArgumentParser(description=__doc__)
    arguments.add_argument("case", type=Path)
    arguments.add_argument("daily_csv", type=Path)
    arguments.add_argument("--as-of", type=datetime.fromisoformat)
    arguments.add_argument("--output", type=Path)
    args = arguments.parse_args()
    case = json.loads(args.case.read_text(encoding="utf-8"))
    report = audit_reference(case, load_daily_bars(args.daily_csv), args.as_of)
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
