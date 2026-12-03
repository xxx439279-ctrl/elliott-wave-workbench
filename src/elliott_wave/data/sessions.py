from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from collections.abc import Sequence

import pandas_market_calendars as mcal

from elliott_wave.models import OHLCVBar


def cme_gc_calendar():
    return mcal.get_calendar("CMEGlobex_GC")


def _schedule(start: datetime, end: datetime):
    calendar = cme_gc_calendar()
    return calendar.schedule(start_date=start.date().isoformat(), end_date=end.date().isoformat())


def _session_lookup(schedule):
    sessions = [session for session in schedule.index]
    opens = [row["market_open"].to_pydatetime().astimezone(timezone.utc) for _, row in schedule.iterrows()]
    closes = [row["market_close"].to_pydatetime().astimezone(timezone.utc) for _, row in schedule.iterrows()]
    labels = [session.date().isoformat() for session in sessions]

    def lookup(timestamp: datetime) -> str | None:
        stamp = timestamp.astimezone(timezone.utc)
        index = bisect_right(opens, stamp) - 1
        if index >= 0 and stamp < closes[index]:
            return labels[index]
        return None

    return lookup


def session_for_timestamp(timestamp: datetime, schedule) -> str | None:
    return _session_lookup(schedule)(timestamp)


def aggregate_hourly_to_4h(hourly_bars: Sequence[OHLCVBar]) -> list[OHLCVBar]:
    if not hourly_bars:
        return []
    start = min(bar.timestamp for bar in hourly_bars)
    end = max(bar.timestamp for bar in hourly_bars) + timedelta(hours=1)
    schedule = _schedule(start, end)
    hourly_by_time = {bar.timestamp: bar for bar in hourly_bars}
    result: list[OHLCVBar] = []
    for _, row in schedule.iterrows():
        market_open = row["market_open"].to_pydatetime().astimezone(timezone.utc)
        market_close = row["market_close"].to_pydatetime().astimezone(timezone.utc)
        cursor = market_open
        while cursor + timedelta(hours=4) <= market_close:
            boundary = cursor + timedelta(hours=4)
            expected = [cursor + timedelta(hours=i) for i in range(4)]
            group = [hourly_by_time.get(stamp) for stamp in expected]
            if all(bar is not None for bar in group):
                complete_group = [bar for bar in group if bar is not None]
                result.append(
                    OHLCVBar(
                        timestamp=cursor,
                        open=complete_group[0].open,
                        high=max(bar.high for bar in complete_group),
                        low=min(bar.low for bar in complete_group),
                        close=complete_group[-1].close,
                        volume=sum(bar.volume for bar in complete_group),
                        interval="4h",
                        source=complete_group[0].source,
                        contract_id=complete_group[0].contract_id,
                        quality_flags=tuple(sorted({flag for bar in complete_group for flag in bar.quality_flags})),
                        adjustment=complete_group[0].adjustment,
                    )
                )
            cursor = boundary
    return result


def session_labels(bars: Sequence[OHLCVBar]) -> dict[datetime, str | None]:
    if not bars:
        return {}
    schedule = _schedule(min(b.timestamp for b in bars), max(b.timestamp for b in bars) + timedelta(days=1))
    lookup = _session_lookup(schedule)
    return {bar.timestamp: lookup(bar.timestamp) for bar in bars}


def keep_completed_bars(bars: Sequence[OHLCVBar], now: datetime) -> list[OHLCVBar]:
    if not bars:
        return []
    now = now.astimezone(timezone.utc)
    start = min(bar.timestamp for bar in bars)
    end = max(bar.timestamp for bar in bars) + timedelta(days=2)
    schedule = _schedule(start, end)
    lookup = _session_lookup(schedule)
    interval_hours = {"1h": 1, "4h": 4}
    completed: list[OHLCVBar] = []
    for bar in bars:
        # Databento ohlcv-1d is a UTC-date aggregation, not a CME session
        # aggregation. It remains incomplete until the next UTC midnight.
        if bar.interval == "1d":
            if bar.end_time <= now:
                completed.append(bar)
            continue
        session = lookup(bar.timestamp)
        if not session:
            continue
        close = schedule.loc[session]["market_close"].to_pydatetime().astimezone(timezone.utc)
        bar_end = bar.timestamp + timedelta(hours=interval_hours.get(bar.interval, 1))
        if bar_end <= close and bar_end <= now:
            completed.append(bar)
    return completed
