from datetime import date, datetime, time

import pytest

from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.pit_boundaries import BoundaryMonitor, rank_with_ceiling
from elliott_wave.engine.pit_forecast import ranked_unique
from elliott_wave.engine.pit_market import Session, aggregate, cutoff_time, freeze_sessions
from elliott_wave.engine.pit_policy import AuthorVeto, FlatBand, POLICY, retracement_ratio
from elliott_wave.engine.reference_cases import MARKET_TZ
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.models import Pivot


def sessions(*rows):
    return tuple(Session(datetime.combine(date.fromisoformat(day), time(9, 30), MARKET_TZ),
                         close, high, min(close, low), close) for day, close, high, low in rows)


def row(first_date, a_date, first=200, a=100, family="zigzag", wave="B"):
    return {"family": family, "wave": wave, "direction": "up", "score": 99.0,
            "component_families": [], "detector": "fixture",
            "confirmed_points": [
                {"date": first_date, "kind": "high", "price": first, "label": "0",
                 "confirmation_at": first_date+"T15:00:00+08:00"},
                {"date": a_date, "kind": "low", "price": a, "label": "A",
                 "confirmation_at": a_date+"T15:00:00+08:00"}],
            "invalidation": {"price": first, "operator": ">=", "basis": "extreme"}}


def test_flat_band_only_changes_flat_classification():
    def points(prices):
        ts = datetime(2020, 1, 1, tzinfo=MARKET_TZ)
        return [Pivot(i, ts.replace(day=i+1), price, "low" if i%2==0 else "high")
                for i,price in enumerate(prices)]
    spec = get_pattern("flat")
    outcome = validate_candidate(spec, points((100, 200, 116)), True, flat_band=FlatBand())
    assert outcome.status != "rejected"
    assert next(r["score_penalty"] for r in outcome.checks if r["result"] == "soft") == pytest.approx(4.32)
    assert validate_candidate(spec, points((100, 200, 121)), True, flat_band=FlatBand()).status == "rejected"
    assert FlatBand().penalty(.90) == FlatBand().penalty(.99) == 0
    assert FlatBand().penalty(.85) < FlatBand().penalty(.80)
    assert validate_candidate(spec, points((100, 200, 116)), True).status == "rejected"
    for values, rule in [((100, 200, 90), "wave_2_exceeds_wave_1_origin"),
                         ((100, 200, 170, 260, 180, 310), "wave_4_overlaps_wave_1"),
                         ((100, 200, 185, 250, 210, 300), "wave_3_is_shortest")]:
        result = validate_candidate(get_pattern("impulse"), points(values), partial=len(values)<6, flat_band=FlatBand())
        assert result.status == "rejected" and rule in result.reasons
    assert retracement_ratio(2440.907,3731.687,2635.09,"log") == pytest.approx(.8196718041)


def test_ceiling_steps_and_absolute_veto_are_independent_and_not_anticipatory():
    data = sessions(("2024-01-02",190,200,185),("2024-01-08",102,110,100),
                    ("2024-02-01",177,194,175),("2024-02-02",179,181,175),
                    ("2024-02-05",179.5,180,177),("2024-02-06",184,185,180),
                    ("2024-02-07",176,179,170),("2024-02-08",176,200,170))
    veto = AuthorVeto("INDEX","zigzag",date(2024,1,2),cutoff_time("2024-02-06T00:00:00+08:00"),
                      183,">","extreme","public test")
    forecast = row("2024-01-02","2024-01-08")
    def calculate(stamp, rules=(), candidate=forecast):
        now = cutoff_time(stamp)
        raw,_ = freeze_sessions(data,now,"index_raw")
        monitor = BoundaryMonitor(raw,POLICY,"INDEX",now,rules)
        return monitor.apply(candidate, aggregate(raw,"month",now)), monitor
    active,_ = calculate("2024-02-02T15:00:00+08:00",(veto,))
    assert active["status"] == "ACTIVE"  # One qualifying close; high is ignored.
    soft,_ = calculate("2024-02-05T15:00:00+08:00",(veto,))
    assert soft["status"] == "SOFT_INVALIDATED" and soft["score_terms"]["soft_ceiling"] == -45
    assert rank_with_ceiling([soft],3,ranked_unique) == []
    assert rank_with_ceiling([soft],5,ranked_unique)[0]["rank"] == 4
    upper,_ = calculate("2024-02-07T15:00:00+08:00")
    assert upper["score_terms"]["soft_ceiling"] == -67.5  # Confirmation remains after returning.
    absent,monitor = calculate("2024-02-06T15:00:00+08:00",(veto,))
    assert absent is None and monitor.hard_events[0]["event_day"] == "2024-02-06"
    independent,_ = calculate("2024-02-06T15:00:00+08:00",(veto,), {**forecast,"family":"flat"})
    assert independent["status"] == "SOFT_INVALIDATED"
    structural,monitor = calculate("2024-02-08T15:00:00+08:00")
    assert structural is None and monitor.hard_events[0]["event_day"] == "2024-02-08"


def test_unclosed_candle_soft_buffer_uses_observed_trading_sessions():
    data = sessions(("2024-01-02",140,150,139),("2024-02-05",100,101,99),("2024-02-06",104,105,103))
    forecast = row("2024-01-02","2024-02-05",150,99)
    for d,shortfall in [("2024-02-05",1),("2024-02-06",0)]:
        as_of = cutoff_time(d+"T15:00:00+08:00")
        observed,_ = freeze_sessions(data,as_of,"index_raw")
        history = aggregate(observed,"month",as_of)
        result = BoundaryMonitor(observed,POLICY,"INDEX",as_of).apply(forecast,history)
        assert result["right_edge"]["shortfall"] == shortfall
        assert result["score_terms"]["right_edge_buffer"] == -2*shortfall
