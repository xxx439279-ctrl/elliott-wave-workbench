from __future__ import annotations

import math
import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
from collections.abc import Iterable

from elliott_wave.models import OHLCVBar


@dataclass(frozen=True, slots=True)
class QualityReport:
    received: int
    accepted: int
    duplicates: int
    invalid: int
    naive_timestamps: int
    gaps: int
    flags: tuple[str, ...]
    revision: str

    def to_dict(self) -> dict[str, object]:
        return {
            "received": self.received,
            "accepted": self.accepted,
            "duplicates": self.duplicates,
            "invalid": self.invalid,
            "naive_timestamps": self.naive_timestamps,
            "gaps": self.gaps,
            "flags": list(self.flags),
            "revision": self.revision,
        }


def _bar_is_valid(bar: OHLCVBar) -> bool:
    numbers = (bar.open, bar.high, bar.low, bar.close, bar.volume, bar.adjustment)
    if not all(isinstance(value, (int, float)) for value in numbers):
        return False
    try:
        finite = all(math.isfinite(float(value)) for value in numbers)
    except (OverflowError, TypeError, ValueError):
        return False
    return (
        finite
        and bar.low <= min(bar.open, bar.close)
        and bar.high >= max(bar.open, bar.close)
        and bar.low <= bar.high
        and bar.volume >= 0
    )


def normalize_bars(bars: Iterable[OHLCVBar]) -> tuple[list[OHLCVBar], QualityReport]:
    received = list(bars)
    valid: list[OHLCVBar] = []
    invalid = 0
    naive = 0
    flags: set[str] = set()

    for bar in received:
        timestamp = bar.timestamp
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
            naive += 1
            flags.add("naive_timestamp_interpreted_as_utc")
        else:
            timestamp = timestamp.astimezone(timezone.utc)
        normalized = replace(bar, timestamp=timestamp)
        if not _bar_is_valid(normalized):
            invalid += 1
            continue
        if normalized.quality_flags:
            flags.update(normalized.quality_flags)
        valid.append(normalized)

    valid.sort(key=lambda row: row.timestamp)
    deduped: dict[datetime, OHLCVBar] = {}
    duplicates = 0
    for bar in valid:
        if bar.timestamp in deduped:
            duplicates += 1
            flags.add("duplicate_timestamp_latest_record_kept")
        deduped[bar.timestamp] = bar

    normalized = list(deduped.values())
    gaps = 0
    if len(normalized) > 1:
        expected_seconds = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400}
        interval = normalized[0].interval.lower()
        seconds = expected_seconds.get(interval)
        if seconds:
            # Intraday bars outside the same GC session are separated by
            # scheduled maintenance, weekends, and holidays; those are not
            # missing data. Only count oversized spacing within one session.
            session_by_timestamp: dict[datetime, str | None] = {}
            if interval in {"1h", "4h"}:
                from elliott_wave.data.sessions import session_labels

                session_by_timestamp = session_labels(normalized)
            for a, b in zip(normalized, normalized[1:]):
                if interval in {"1h", "4h"}:
                    left_session = session_by_timestamp.get(a.timestamp)
                    right_session = session_by_timestamp.get(b.timestamp)
                    if left_session is None or left_session != right_session:
                        continue
                delta = (b.timestamp - a.timestamp).total_seconds()
                if delta > seconds * 1.5:
                    gaps += max(1, int(round(delta / seconds)) - 1)
            if gaps:
                flags.add("timestamp_gaps_within_exchange_session")

    digest_input = json.dumps([bar.to_dict() for bar in normalized], sort_keys=True, allow_nan=False)
    revision = sha256(digest_input.encode("utf-8")).hexdigest()[:20]
    return normalized, QualityReport(
        received=len(received),
        accepted=len(normalized),
        duplicates=duplicates,
        invalid=invalid,
        naive_timestamps=naive,
        gaps=gaps,
        flags=tuple(sorted(flags)),
        revision=revision,
    )
