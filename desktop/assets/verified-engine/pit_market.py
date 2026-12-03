"""Build point-in-time bars from completed Chinese equity-market sessions."""
from __future__ import annotations

import calendar
import csv
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from itertools import groupby
from math import isfinite
from pathlib import Path
from collections.abc import Sequence

from elliott_wave.engine.reference_cases import MARKET_TZ
from elliott_wave.models import OHLCVBar


PERIODS = ("week", "month", "quarter")
PRICE_BASES = ("index_raw", "equity_raw", "futures_contract_raw", "futures_roll_raw")
PRICES = ("open", "high", "low", "close")
SESSION_CLOSE = time(15)


def session_close(day: date) -> datetime:
    return datetime.combine(day, SESSION_CLOSE, MARKET_TZ)


def cutoff_time(day_or_time: str) -> datetime:
    """Date-only posts use the beginning of the local publication date."""
    value = datetime.fromisoformat(day_or_time)
    if len(day_or_time) == 10:
        return value.replace(tzinfo=MARKET_TZ)
    if value.utcoffset() is None:
        raise ValueError("Intraday cutoffs require an explicit timezone.")
    return value.astimezone(MARKET_TZ)


def period_number(day: date, period: str) -> int:
    if period == "week":
        return (day.toordinal() - 1) // 7
    if period in ("month", "quarter"):
        return (day.year * 12 + day.month - 1) // (3 if period == "quarter" else 1)
    raise ValueError(f"Unknown study period: {period}")


def period_boundary(day: date, period: str) -> datetime:
    if period == "week":
        return session_close(day + timedelta(days=4 - day.weekday()))
    if period not in ("month", "quarter"):
        raise ValueError(f"Unknown study period: {period}")
    month = day.month if period == "month" else 3 * ((day.month + 2) // 3)
    last = date(day.year, month, calendar.monthrange(day.year, month)[1])
    # With daily data alone, a weekday holiday stays conservatively open until
    # the period boundary. A weekend cannot contribute an extra exchange session.
    return session_close(last - timedelta(days=max(0, last.weekday() - 4)))


@dataclass(frozen=True, slots=True)
class Session(OHLCVBar):
    @property
    def day(self) -> date:
        return self.timestamp.astimezone(MARKET_TZ).date()

    @property
    def end_time(self) -> datetime:
        return session_close(self.day)


@dataclass(frozen=True, slots=True)
class StudyBar(OHLCVBar):
    observed_through: datetime | None = None
    scheduled_close: datetime | None = None
    high_session: date | None = None
    low_session: date | None = None
    first_session: date | None = None
    last_session: date | None = None
    sessions: int = 0
    raw_open: float = 0.0
    raw_high: float = 0.0
    raw_low: float = 0.0
    raw_close: float = 0.0
    closed: bool = False

    @property
    def end_time(self) -> datetime:
        return self.observed_through

    def summary(self) -> dict:
        return {"first_session": self.first_session.isoformat(), "last_session": self.last_session.isoformat(),
                "scheduled_close": self.scheduled_close.isoformat(), "observed_through": self.end_time.isoformat(),
                "closed": self.closed, "sessions": self.sessions,
                "high_session": self.high_session.isoformat(), "low_session": self.low_session.isoformat(),
                "ohlc": [self.open, self.high, self.low, self.close],
                "raw_ohlc": [self.raw_open, self.raw_high, self.raw_low, self.raw_close]}


@dataclass(frozen=True, slots=True)
class Adjustment:
    effective: date
    available_at: datetime
    historical_multiplier: float


def load_adjustments(path: Path) -> tuple[Adjustment, ...]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = [Adjustment(date.fromisoformat(r["effective"]), cutoff_time(r["available_at"]),
                           float(r["historical_multiplier"])) for r in csv.DictReader(stream)]
    if any(not isfinite(r.historical_multiplier) or r.historical_multiplier <= 0 for r in rows):
        raise ValueError("Adjustment multipliers must be finite and positive.")
    if len({r.effective for r in rows}) != len(rows):
        raise ValueError("Supply one combined adjustment multiplier per effective session.")
    return tuple(sorted(rows, key=lambda row: row.effective))


def load_sessions(path: Path) -> tuple[Session, ...]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        output = []
        previous = None
        for row in csv.DictReader(stream):
            day = date.fromisoformat(row["date"])
            if day.weekday() >= 5 or (previous is not None and day <= previous):
                raise ValueError(f"Expected unique, ascending exchange sessions, got {day}.")
            prices = [float(row[name]) for name in PRICES]
            op, hi, lo, cl = prices
            volume = float(row["volume"])
            if (not all(map(isfinite, (*prices, volume))) or lo <= 0 or volume < 0
                    or not lo <= min(op, cl) <= max(op, cl) <= hi):
                raise ValueError(f"Inconsistent raw OHLC or volume on {day}.")
            output.append(Session(datetime.combine(day, time(9, 30), MARKET_TZ), *prices,
                                  volume, source="pit:raw", contract_id=row.get("contract_id") or None))
            previous = day
    if not output:
        raise ValueError("The daily history is empty.")
    return tuple(output)


def freeze_sessions(raw: Sequence[Session], as_of: datetime, basis: str,
                    actions: Sequence[Adjustment] = ()) -> tuple[tuple[Session, ...], tuple[Adjustment, ...]]:
    if as_of.utcoffset() is None:
        raise ValueError("The observation cutoff must carry an explicit timezone.")
    as_of = as_of.astimezone(MARKET_TZ)
    if basis not in PRICE_BASES or (actions and basis not in ("equity_raw", "futures_roll_raw")):
        raise ValueError("Supply raw index, equity or contemporaneous contract prices with a compatible event ledger.")
    if any(type(row) is not Session or row.interval != "1d" or row.adjustment != 0 for row in raw):
        raise ValueError("PIT starts with unadjusted daily sessions, not vendor weekly or monthly bars.")
    observed = tuple(row for row in raw if row.end_time <= as_of)
    if not observed:
        raise ValueError("No exchange session has closed at this cutoff.")
    realized = tuple(row for row in actions if row.effective <= observed[-1].day and row.available_at <= as_of)
    changes = [b.day for a, b in zip(observed, observed[1:]) if a.contract_id != b.contract_id]
    if basis == "futures_roll_raw" and (any(not row.contract_id for row in observed)
                                      or set(changes) != {a.effective for a in realized
                                                          if observed[0].day < a.effective}):
        raise ValueError("Each observed contract switch requires its own available, effective roll adjustment.")
    if basis == "futures_contract_raw" and (changes or observed[0].contract_id is None):
        raise ValueError("Single-contract input must carry one stable contract ID.")
    return observed, realized


def aggregate(observed: Sequence[Session], period: str, as_of: datetime,
              actions: Sequence[Adjustment] = ()) -> tuple[StudyBar, ...]:
    if as_of.tzinfo is None or any(row.end_time > as_of for row in observed):
        raise ValueError("Refusing to aggregate days beyond the as-of boundary.")
    if any(action.available_at > as_of or action.effective > observed[-1].day for action in actions):
        raise ValueError("Refusing to use an unobservable adjustment.")
    multiplier = 1.0
    adjusted = []
    pending = list(sorted(actions, key=lambda row: row.effective))
    for row in reversed(observed):
        while pending and row.day < pending[-1].effective:
            multiplier *= pending.pop().historical_multiplier
        adjusted.append((row, replace(row, **{key: getattr(row, key) * multiplier for key in PRICES})))
    groups = groupby(reversed(adjusted), lambda pair: period_number(pair[0].day, period))
    result = []
    for _, iterator in groups:
        group = list(iterator)
        first_raw, first = group[0]
        last_raw, last = group[-1]
        raw_rows, rows = zip(*group, strict=True)
        highest = max(rows, key=lambda row: row.high)
        lowest = min(rows, key=lambda row: row.low)
        scheduled = period_boundary(first.day, period)
        result.append(StudyBar(first.timestamp, first.open, highest.high, lowest.low, last.close,
                               sum(row.volume for row in rows), period, "pit:aggregate",
                               observed_through=last.end_time, scheduled_close=scheduled,
                               high_session=highest.day, low_session=lowest.day,
                               first_session=first.day, last_session=last.day, sessions=len(rows),
                               raw_open=first_raw.open, raw_close=last_raw.close,
                               raw_high=max(row.high for row in raw_rows), raw_low=min(row.low for row in raw_rows),
                               closed=as_of >= scheduled))
    return tuple(result)


def input_digest(observed: Sequence[Session], actions: Sequence[Adjustment]) -> str:
    digest = sha256()
    for row in observed:
        digest.update(repr((row.day.isoformat(), row.open, row.high, row.low, row.close, row.volume,
                            row.contract_id)).encode("ascii") + b"\n")
    for row in actions:
        digest.update(repr((row.effective.isoformat(), row.available_at.isoformat(),
                            row.historical_multiplier)).encode("ascii") + b"\n")
    return digest.hexdigest()
