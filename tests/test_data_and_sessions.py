from dataclasses import replace
from datetime import datetime, timedelta, timezone

from elliott_wave.data.normalize import normalize_bars
from elliott_wave.data.roll_adjustment import back_adjust_volume_front
from elliott_wave.data.sessions import aggregate_hourly_to_4h
from elliott_wave.models import OHLCVBar


def bar(timestamp, contract, close, source="test"):
    return OHLCVBar(
        timestamp=timestamp,
        open=close - 1,
        high=close + 1,
        low=close - 2,
        close=close,
        volume=100,
        interval="1h",
        source=source,
        contract_id=contract,
    )


def test_normalizer_sorts_deduplicates_and_drops_invalid_rows():
    t0 = datetime(2024, 1, 1, tzinfo=timezone.utc)
    first = bar(t0, "GCZ4", 2000)
    later = replace(first, close=2001, high=2002)
    invalid = replace(first, timestamp=t0.replace(hour=1), high=1990)
    normalized, report = normalize_bars([first, later, invalid])
    assert len(normalized) == 1
    assert normalized[0].close == 2001
    assert report.duplicates == 1
    assert report.invalid == 1


def test_cme_hourly_bars_aggregate_only_complete_four_hour_groups():
    start = datetime(2025, 1, 5, 23, tzinfo=timezone.utc)
    hourly = [bar(start.replace(hour=23) + timedelta(hours=i), "GCZ4", 2000 + i) for i in range(5)]
    result = aggregate_hourly_to_4h(hourly)
    assert len(result) == 1
    assert result[0].interval == "4h"
    assert result[0].open == hourly[0].open
    assert result[0].close == hourly[3].close
    assert result[0].high == max(row.high for row in hourly[:4])


def test_roll_adjustment_keeps_raw_prices_and_adds_history_factor():
    old_session_open = datetime(2025, 1, 5, 23, tzinfo=timezone.utc)
    roll_session_open = datetime(2025, 1, 6, 23, tzinfo=timezone.utc)
    old_front = [bar(old_session_open, "GCZ4", 2000), bar(roll_session_open, "GCG5", 2007)]
    next_rank = [bar(old_session_open, "GCG5", 2005)]
    adjusted, rolls = back_adjust_volume_front(old_front, next_rank)
    assert rolls[0]["status"] == "adjusted"
    assert adjusted[0].adjustment == 5
    assert adjusted[0].close == 2000
    assert adjusted[0].analysis_close == 2005
    assert adjusted[1].adjustment == 0
