from datetime import date, datetime, time

import pytest

from elliott_wave.engine.pit_boundaries import BoundaryMonitor, rank_with_ceiling
from elliott_wave.engine.pit_forecast import tilted_triangle_geometry
from elliott_wave.engine.pit_holdout import aggregate_metrics
from elliott_wave.engine.pit_market import Session, aggregate, cutoff_time, freeze_sessions
from elliott_wave.engine.pit_policy import POLICY_098
from elliott_wave.engine.pit_ranking import protected_order, score_terms
from elliott_wave.engine.reference_cases import MARKET_TZ
from elliott_wave.models import Pivot


def boundary_candidate(family="zigzag"):
    return {"family":family,"wave":"B","direction":"up","score":70.0,"component_families":[],
            "detector":"fixture","confirmed_points":[
                {"date":"2024-01-02","kind":"high","price":200.0,"label":"0","confirmation_at":"2024-01-02T15:00:00+08:00"},
                {"date":"2024-01-08","kind":"low","price":100.0,"label":"A","confirmation_at":"2024-01-08T15:00:00+08:00"}],
            "invalidation":{"price":200.0,"operator":">="},"score_terms":{"core":70.0}}


def sample(day,high,low,close):
    stamp=datetime.combine(date.fromisoformat(day),time(9,30),MARKET_TZ)
    return Session(stamp,close,high,low,close)


def test_path_identity_keeps_macro_family_and_other_paths_with_same_origin():
    zig = boundary_candidate()
    flat = boundary_candidate("flat")
    whole = boundary_candidate("wxy")
    distinct = boundary_candidate()
    distinct["confirmed_points"][-1]["date"] = "2024-01-09"
    rows = [zig,flat,whole,distinct,{**zig,"score":69,"detector":"also"}]
    output = protected_order(rows,10)
    assert len(output)==4
    assert {x["family"] for x in output}=={"flat","zigzag","wxy"}
    assert {x["confirmed_points"][-1]["date"] for x in output if x["family"]=="zigzag"}=={"2024-01-08","2024-01-09"}
    assert {x["detector"] for x in output}=={"fixture"}


def test_prewarning_latches_and_only_close_enforces_exclusion():
    raw=(sample("2024-01-02",200,199,199.8),sample("2024-01-08",101,100,100.5),
         sample("2024-02-01",174,169,171),sample("2024-02-02",176,173,175),
         sample("2024-02-05",179,175,177),sample("2024-02-06",180,176,179),
         sample("2024-02-07",181,176,178.8),sample("2024-02-08",178,174,175))
    result=[]
    for session in raw[2:]:
        now=cutoff_time(session.day.isoformat()+"T15:00:00+08:00")
        known,_=freeze_sessions(raw,now,"index_raw")
        bars=aggregate(known,"month",now)
        result.append(BoundaryMonitor(known,POLICY_098,"EXAMPLE",now).apply(boundary_candidate(),bars))
    assert result[0]["risk_state"]=="CLEAR"
    assert [r["risk_state"] for r in result[1:4]]==["PREWARNING"]*3
    assert result[2]["soft_invalidation"][0]["prewarning"]["first_intraday_breach_day"]=="2024-02-05"
    assert all(a["score"]>=b["score"] for a,b in zip(result,result[1:]))
    assert result[4]["status"]=="SOFT_INVALIDATED" and result[5]["status"]=="SOFT_INVALIDATED"
    assert rank_with_ceiling([result[4]],3,protected_order)==[]


def test_scoring_ignores_absolute_price_scale_for_identical_shape():
    daily=(sample("2024-01-02",140,130,134),sample("2024-01-08",123,117,119),sample("2024-01-16",130,124,129))
    bars=aggregate(daily,"week",cutoff_time("2024-01-20"))
    path=[Pivot(i,b.timestamp,b.high if i%2==0 else b.low,"high" if i%2==0 else "low") for i,b in enumerate(bars)]
    enlarged=[Pivot(p.index,p.timestamp,20*p.price,p.kind) for p in path]
    assert score_terms(bars,path,74,None,(),"up")==pytest.approx(score_terms(bars,enlarged,74,None,(),"up"))


def test_tilted_triangle_keeps_channel_convergence_and_bounded_e():
    prices=(150,94,145,89,113,85)
    path=[Pivot(i*3,datetime(2024,1,i+1,tzinfo=MARKET_TZ),p,"high" if i%2==0 else "low")
          for i,p in enumerate(prices)]
    assert tilted_triangle_geometry(path)["convergence"] > 0
    path[-1]=Pivot(15,path[-1].timestamp,30,"low")
    assert tilted_triangle_geometry(path) is None


def test_holdout_uses_matched_directions_and_requires_five_graded_structures():
    win = {"main_direction_top1": True, "main_direction_top_k":True, "main_joint_top_k":True}
    miss = {**win, "main_direction_top1": False}
    report = aggregate_metrics([win]*5, [miss]*5)
    assert report["paired_wins"] == 5 and report["exact_p_one_sided"] == 1/32
    assert all(report["gates"].values())
    report = aggregate_metrics([win]*4+[{**win,"main_joint_top_k":None}],[miss]*5)
    assert report["same_degree_denominator"] == 4
    assert not report["gates"]["same_degree_at_least_60pct"]
