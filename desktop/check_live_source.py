"""Verify a real history sync, an offline cache reopen and historical PIT fitting."""

from argparse import ArgumentParser
from datetime import date
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from catalog import SYMBOLS
from market import MarketStore
from research import Research


def audit(source, symbols, work, cutoff):
    root = Path(__file__).resolve().parent
    store = MarketStore(root / "assets", work)
    results = []

    for symbol in symbols:
        entry = {"symbol": symbol, "provider_symbol": SYMBOLS[symbol].codes[source]}
        try:
            online = store.sync(source, symbol, full=True)
            request = {
                "source": source, "symbol": symbol, "period": "quarter",
                "date": cutoff.isoformat(), "scale": "arithmetic", "top": 10,
            }
            with patch.dict("market.ONLINE", {source: None}):
                reopened = MarketStore(root / "assets", work)
                cached = reopened.load(source, symbol)
                fitted, prefix = Research(reopened).analyze(request)
            assert online.fingerprint == cached.fingerprint == fitted["file_sha256"]
            assert online.rows == cached.rows and len(prefix) > 0
            assert max(bar.day for bar in prefix) <= cutoff
            assert len(fitted["bars"]) >= 8
            entry.update(status="passed", observations=len(cached.rows), first_day=str(min(cached.rows)),
                         last_day=str(max(cached.rows)), cutoff=str(cutoff), fitted_sessions=len(prefix),
                         fitted_quarters=len(fitted["bars"]), candidates=len(fitted["engine"]),
                         cache_sha256=cached.fingerprint, pit_sha256=fitted["pit_sha256"])
        except Exception as error:
            # A lower-layer HTTP exception can contain the query URL and its key.
            entry.update(status="failed", error_type=type(error).__name__)
        results.append(entry)
        print(json.dumps(entry, ensure_ascii=True), flush=True)
    return {"source": source, "results": results}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("stooq", "yahoo", "ak", "bao", "tdx"))
    parser.add_argument("symbols", nargs="+")
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--cutoff", type=date.fromisoformat, default=date(2024, 12, 31))
    args = parser.parse_args()

    if args.source == "stooq" and not os.environ.get("STOOQ_API_KEY", "").strip():
        parser.exit(2, "STOOQ_API_KEY is required for the authenticated live check.\n")
    for symbol in args.symbols:
        if symbol not in SYMBOLS or args.source not in SYMBOLS[symbol].codes:
            parser.error(f"{symbol} is not supported by {args.source}.")
    report = audit(args.source, args.symbols, args.work, args.cutoff)
    (args.work / "acceptance.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return int(any(entry["status"] != "passed" for entry in report["results"]))


if __name__ == "__main__":
    sys.exit(main())
