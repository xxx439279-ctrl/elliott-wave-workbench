from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from elliott_wave.models import OHLCVBar


ALIASES = {
    "timestamp": ("timestamp", "time", "datetime", "date", "ts_event"),
    "open": ("open", "o"),
    "high": ("high", "h"),
    "low": ("low", "l"),
    "close": ("close", "c"),
    "volume": ("volume", "vol", "v"),
    "contract_id": ("contract_id", "contract", "symbol", "raw_symbol"),
}


def _field(row: dict[str, Any], key: str, *, required: bool = True) -> Any:
    for alias in ALIASES[key]:
        if alias in row and row[alias] not in (None, ""):
            return row[alias]
    if required:
        raise ValueError(f"CSV is missing required column: {key}")
    return None


def _parse_timestamp(value: Any) -> datetime:
    stamp = pd.Timestamp(value).to_pydatetime()
    if stamp.tzinfo is None:
        return stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


class CSVProvider:
    provider_id = "csv"

    @staticmethod
    def parse_bytes(content: bytes, filename: str, symbol: str, interval: str) -> list[OHLCVBar]:
        suffix = Path(filename).suffix.lower()
        if suffix in (".parquet", ".pq"):
            frame = pd.read_parquet(io.BytesIO(content))
            rows = frame.to_dict(orient="records")
        elif suffix == ".csv":
            text = content.decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(text))
            rows = [{str(k).strip().lower(): v for k, v in row.items() if k} for row in reader]
        else:
            raise ValueError("Upload a CSV or Parquet file")

        bars: list[OHLCVBar] = []
        for row in rows:
            normalized = {str(k).strip().lower(): v for k, v in row.items()}
            bars.append(
                OHLCVBar(
                    timestamp=_parse_timestamp(_field(normalized, "timestamp")),
                    open=float(_field(normalized, "open")),
                    high=float(_field(normalized, "high")),
                    low=float(_field(normalized, "low")),
                    close=float(_field(normalized, "close")),
                    volume=float(_field(normalized, "volume", required=False) or 0.0),
                    interval=interval,
                    source=f"csv:{filename}",
                    contract_id=str(_field(normalized, "contract_id", required=False) or symbol),
                )
            )
        if not bars:
            raise ValueError("The uploaded file has no data rows")
        return bars
