from dataclasses import replace
from datetime import date, datetime, time, timedelta

import pytest

from elliott_wave.engine.pit_forecast import describe_point
from elliott_wave.engine.pit_market import Adjustment, Session, aggregate, cutoff_time, freeze_sessions
from elliott_wave.engine.pit_replay import (first_raw_break, initial_metrics, market_packet, rolling_metrics,
                                           score_packet, section_metrics)
from elliott_wave.engine.reference_cases import MARKET_TZ
from elliott_wave.models import OHLCVBar, Pivot


def day(value, price, contract=None):
    stamp = datetime.combine(date.fromisoformat(value), time(9, 30), MARKET_TZ)
    return Session(stamp, price, price+1, price-1, price, 100, contract_id=contract)


@pytest.mark.parametrize("period", ("week", "month", "quarter"))
def test_cutoff_and_partial_coarse_bar(period):
    raw = [day("2024-01-08", 103), day("2024-01-09", 105),
           day("2024-01-10", 900), day("2024-01-11", 10)]
    before_close = cutoff_time("2024-01-10T14:59:59+08:00")
    observed, _ = freeze_sessions(raw, before_close, "index_raw")
    bar, = aggregate(observed, period, before_close)
    assert not bar.closed
    assert (bar.open, bar.high, bar.low, bar.close, bar.volume) == (103, 106, 102, 105, 200)
    assert bar.high_session.isoformat() == "2024-01-09"
    assert (bar.end_time == observed[-1].end_time
            and bar.scheduled_close > before_close)
    with pytest.raises(ValueError, match="beyond"):
        aggregate(raw, period, before_close)
    at_close = cutoff_time("2024-01-10T07:00:00+00:00")
    observed, _ = freeze_sessions(raw, at_close, "index_raw")
    bar, = aggregate(observed, period, at_close)
    assert (bar.high, bar.low, bar.close) == (901, 102, 900)
    assert bar.high_session.isoformat() == "2024-01-10"
    assert not bar.closed


def test_native_bar_pivot_reports_source_trading_day():
    raw = (day("2024-01-08", 80), day("2024-01-09", 110), day("2024-01-11", 90))
    end = cutoff_time("2024-01-13")
    aggregate_bar, = aggregate(raw, "week", end)
    pivot = Pivot(0, aggregate_bar.timestamp, 111, "high", True, raw[-1].end_time, raw[-1].end_time)
    assert aggregate_bar.closed
    assert describe_point([aggregate_bar], pivot, "A")["date"] == "2024-01-09"


def test_t0_adjustment_events_use_both_effective_date_and_knowledge_clock():
    raw = (day("2015-01-05", 24), day("2015-01-06", 12), day("2015-01-07", 11))
    later_known = Adjustment(date(2015, 1, 6), cutoff_time("2015-01-07T12:00:00+08:00"), .5)
    effective_later = Adjustment(date(2015, 1, 8), cutoff_time("2015-01-05T15:00:00+08:00"), .25)
    t0 = cutoff_time("2015-01-06T15:00:00+08:00")
    current, events = freeze_sessions(raw, t0, "equity_raw", (effective_later, later_known))
    assert events == ()
    bar, = aggregate(current, "month", t0, events)
    assert (bar.open, bar.raw_open) == (24, 24)
    t1 = cutoff_time("2015-01-07T15:00:00+08:00")
    current, events = freeze_sessions(raw, t1, "equity_raw", (effective_later, later_known))
    assert events == (later_known,)
    bar, = aggregate(current, "month", t1, events)
    assert (bar.open, bar.raw_open, bar.close, bar.raw_close) == (12, 24, 11, 11)
    author = {"price": 24, "operator": "<", "basis": "extreme"}
    crossing, comparable = first_raw_break(raw[2:], author, raw[0].day, events)
    assert crossing.day.isoformat() == "2015-01-07" and comparable["price"] == 12
    assert author["price"] == comparable["raw_price_at_publication"] == 24


def test_reject_preaggregated_adjusted_and_untracked_continuous_input():
    raw = (day("2024-01-08", 110, "A"), day("2024-01-09", 113, "B"))
    stop = cutoff_time("2024-01-10")
    with pytest.raises(ValueError, match="unadjusted daily"):
        freeze_sessions((OHLCVBar(raw[0].timestamp, 3, 4, 2, 3),), stop, "index_raw")
    with pytest.raises(ValueError, match="unadjusted daily"):
        freeze_sessions((replace(raw[0], adjustment=3),), stop, "index_raw")
    with pytest.raises(ValueError, match="switch"):
        freeze_sessions(raw, stop, "futures_roll_raw")
    ledger = (Adjustment(raw[1].day, raw[1].end_time, 1.02),)
    assert freeze_sessions(raw, stop, "futures_roll_raw", ledger)[1] == ledger
    with pytest.raises(ValueError, match="raw index"):
        freeze_sessions(raw, stop, "forward_adjusted")


def test_real_prediction_static_prefix_is_invariant_to_future_poisoning():
    start = date(2019, 1, 7)
    pattern = (100, 127, 113, 152, 132, 170, 130, 151, 110, 139, 119, 145)
    dates = [start+timedelta(days=weekday+period*7) for period in range(len(pattern)) for weekday in range(3)]
    raw = tuple(day(d.isoformat(), pattern[index//3] + index % 3) for index, d in enumerate(dates))
    schedule = {"id": "fixture", "symbol": "ZZ", "published": "2019-03-06T14:55:00+08:00",
                "period": "week", "periods": 3, "top_k": 5}
    observed, _ = freeze_sessions(raw, cutoff_time(schedule["published"]), "index_raw")
    poisoned = observed+tuple(day(bar.day.isoformat(), 10_000+3*i) for i, bar in enumerate(raw[len(observed):]))
    first = market_packet(observed, schedule, "index_raw")
    second = market_packet(poisoned, schedule, "index_raw")
    assert first["initial"] == second["initial"]
    assert first["initial"]["engine"] and first["initial"]["baseline"]
    assert first["rolling"] == [] and second["rolling"]
    assert all(point["confirmation_at"] <= first["initial"]["as_of"]
               for candidate in first["initial"]["engine"] for point in candidate["confirmed_points"])


def test_scoring_requires_correct_origin_and_one_to_one_anchors():
    point = {"date": "2015-01-05", "kind": "low", "price": 3000, "label": "X-C"}
    alternate_point = {**point, "date": "2015-01-06"}
    row = {"family": "wxy", "wave": "Y-C", "direction": "up", "rank": 1,
           "confirmed_points": [point, alternate_point], "component_families": ["zigzag", "zigzag", "zigzag"]}
    metrics = section_metrics(row, [point], "week", tolerance_periods=1)
    assert (metrics["tp"], metrics["fp"], metrics["fn"], metrics["f1"]) == (1, 1, 0, 2/3)
    truth = {"main": {"families": ["wxy"], "wave": "Y-C", "direction": "up", "context_start": "2016-01-05"},
             "anchors": [point]}
    scored = initial_metrics([row], truth, "week")
    assert scored["main_direction_top1"]
    assert not scored["main_joint_top_k"] and scored["unanchored_main_ranks"] == [1]
    assert scored["level_top1"]["status"] == "author_unspecified"


def test_dynamic_switch_requires_active_author_count_and_inclusive_period_clock():
    dates = ["2015-06-05", "2015-06-08", "2015-06-09", "2015-06-15"]
    after = {d: day(d, p) for d, p in zip(dates, (106, 140, 100, 110), strict=True)}
    lead = {"family": "zigzag", "wave": "B", "direction": "up", "rank": 1, "component_families": [],
            "confirmed_points": [{"label": "0", "date": "2007-10-16", "kind": "high"}],
            "invalidation": {"price": 200, "operator": ">"}}
    changed = {**lead, "wave": "C", "direction": "down"}
    spec = {"main": {"families": ["zigzag"], "wave": "B", "direction": "up", "context_start": "2007-10-16"},
            "invalidation": {"price": 120, "operator": ">", "basis": "extreme"}}
    packet = {"initial": {"as_of": "2015-06-04T00:00:00+08:00", "engine": [lead]},
              "schedule": {"period": "week"}, "requested_through": "2015-06-19T15:00:00+08:00"}

    def frames(rows):
        return [{"as_of": after[d].end_time.isoformat(), "engine": [r]} for d, r in zip(dates, rows, strict=True)]

    packet["rolling"] = frames((lead, changed, changed, changed))
    one = rolling_metrics(packet, list(after.values()), spec, "engine")
    assert one["same_stage_fraction"] == 1
    assert one["author_first_breach"]["date"] == dates[1]
    assert one["switch_status"] == "same_period" and one["switch_delay_periods"] == 0
    assert one["model_initial_first_breach"] is None
    packet["rolling"] = frames((lead, lead, lead, changed))
    assert rolling_metrics(packet, list(after.values()), spec, "engine")["switch_status"] == "next_period"
    packet["rolling"] = frames((changed, changed, changed, changed))
    assert rolling_metrics(packet, list(after.values()), spec, "engine")["switch_status"] == "departed_before_author_breach"
    packet["initial"]["engine"] = [changed]
    assert rolling_metrics(packet, list(after.values()), spec, "engine")["switch_status"] == "not_tracking_author_at_t0"


def test_no_truth_annotations_in_market_schedule():
    schedule = {"id": "fixture", "symbol": "ZZ", "published": "2019-03-06",
                "period": "week", "periods": 3, "main": {"wave": "C"}}
    with pytest.raises(ValueError, match="market-only"):
        market_packet((), schedule, "index_raw")
