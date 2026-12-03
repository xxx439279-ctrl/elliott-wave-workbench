from datetime import datetime, timedelta, timezone

import pytest

from elliott_wave.data.normalize import normalize_bars
from elliott_wave.engine.analyzer import CandidateGenerator, ElliottAnalyzer
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.validator import validate_candidate
from elliott_wave.models import OHLCVBar, Pivot
from elliott_wave.services import WorkbenchService
from elliott_wave.storage.sqlite import SQLiteStore


CASES = {
    "impulse": [100,110,105,125,115,130],
    "leading_diagonal": [100,120,110,125,117,127],
    "ending_diagonal": [100,120,110,125,117,127],
    "zigzag": [100,90,96,82],
    "flat": [100,90,100,85],
    "contracting_triangle": [100,120,105,115,108,112],
    "expanding_triangle": [100,110,95,115,90,120],
    "double_zigzag": [150,130,140,120,135,127,142,120,130,100],
    "triple_zigzag": [150,130,140,120,135,127,142,120,130,100,116,108,122,100,110,80],
    "double_flat": [150,130,150,125,145,125,148,128,148,120],
    "triple_flat": [150,130,150,125,145,125,148,128,148,120,140,120,145,125,145,115],
}


def data(prices):
    start=datetime(2024,1,2,tzinfo=timezone.utc)
    bars=[OHLCVBar(start+timedelta(days=i),price,price+0.1,price-0.1,price,100,source="fixture:gold") for i,price in enumerate(prices)]
    first_up=prices[1]>prices[0]
    pivots=[Pivot(i,bar.timestamp,bar.close,"high" if (i%2==1)==first_up else "low",True,bar.end_time,bar.end_time) for i,bar in enumerate(bars)]
    return bars,pivots


@pytest.mark.parametrize("family", list(CASES))
@pytest.mark.parametrize("sign", [1,-1])
def test_all_eleven_families_generate_rule_checked_candidates(family, sign):
    prices=[value if sign==1 else 300-value for value in CASES[family]]
    bars,pivots=data(prices)
    candidates=CandidateGenerator([get_pattern(family)]).generate(bars,pivots,"1d")
    matching=[item for item in candidates if item.pattern_type==family and item.state=="complete"]
    assert matching, family
    assert all(item.rule.status=="provisional" for item in matching)
    assert all(item.labels[0]=="0" for item in matching)
    assert all(any(check["result"]=="unknown" for check in item.rule.checks) for item in matching)
    if "double" in family or "triple" in family:
        assert len(matching[0].components) == (5 if "triple" in family else 3)


@pytest.mark.parametrize("family,prices,rule", [
    ("impulse",[100,110,99,125,115,130],"wave_2_exceeds_wave_1_origin"),
    ("impulse",[100,110,105,109,106,120],"wave_3_must_extend_beyond_wave_1"),
    ("impulse",[100,120,115,125,121,140],"wave_3_is_shortest"),
    ("impulse",[100,110,105,125,109,130],"wave_4_overlaps_wave_1"),
    ("zigzag",[100,90,100,82],"zigzag_b_retraces_entire_a"),
    ("zigzag",[100,90,96,93],"zigzag_c_must_extend_beyond_a"),
    ("flat",[100,90,96,82],"flat_b_retracement_below_90_percent"),
    ("leading_diagonal",[100,120,115,130,125,135],"diagonal_requires_overlap"),
    ("contracting_triangle",[100,120,105,125,108,112],"triangle_boundaries_not_contracting"),
])
def test_hard_rule_violations_cannot_be_rescued_by_scores(family,prices,rule):
    _,pivots=data(prices)
    result=validate_candidate(get_pattern(family),pivots)
    assert result.status=="rejected"
    assert rule in result.reasons


def test_wave5_projection_uses_wave1_and_shows_time_window():
    bars,pivots=data([100,110,105,125,115])
    result=CandidateGenerator([get_pattern("impulse")]).generate(bars,pivots,"1d")
    partial=next(item for item in result if item.state=="developing" and len(item.pivots)==5)
    assert [round(point["price"],2) for point in partial.projections]==[121.18,125,131.18]
    assert all(point["wave"]=="5" and point["observed"] is False for point in partial.projections)
    assert partial.invalidation["price"]==110
    assert partial.projections[0]["time_window"][0] < partial.projections[0]["time_window"][1]


def test_later_bar_invalidates_in_progress_count():
    bars,pivots=data([100,110,105,125,120,108])
    result=CandidateGenerator([get_pattern("impulse")]).generate(bars,pivots[:4],"1d")
    partial=next(item for item in result if len(item.pivots)==4)
    assert partial.state=="invalidated" and not partial.is_current
    assert "breached_at" in partial.invalidation


def test_manual_preview_save_and_replay_use_frozen_snapshot(tmp_path):
    prices=CASES["impulse"]+[128,126,127,129,128,126,128,130,129,132,130,133,132,134]
    bars,_=data(prices)
    store=SQLiteStore(tmp_path/"wave.db")
    service=WorkbenchService(store,None)
    store.save_bars("GC.TEST",bars)
    snapshot=service.analyze("GC.TEST","1d","fixture:gold",100)
    points=[{"index":i,"price":price} for i,price in enumerate(CASES["impulse"])]
    preview=service.manual_count(snapshot["analysis_id"],"impulse",points)
    assert preview["rule"]["status"]=="provisional"
    saved=service.manual_count(snapshot["analysis_id"],"impulse",points,"manual",True)
    assert saved["corrected_payload"]["labels"]==["0","1","2","3","4","5"]
    assert store.get_snapshot(snapshot["analysis_id"])==snapshot
    replay=service.replay(snapshot["analysis_id"],bars[12].end_time)
    assert len(replay["bars"])==13
    assert replay["as_of"]==bars[12].to_dict()["end_time"]
    store.save_bars("GC.TEST",[OHLCVBar(bar.timestamp,900,901,899,900,100,source=bar.source) for bar in bars])
    assert service.replay(snapshot["analysis_id"],bars[12].end_time)==replay


def test_price_and_time_changes_affect_relative_score_independently():
    from elliott_wave.engine.features import extract_feature_vector
    bars,pivots=data([100,110,100,110])
    baseline=extract_feature_vector(pivots)
    _,changed=data([100,110,103,118])
    price_changed=extract_feature_vector(changed)
    time_changed=[Pivot(i,bars[0].timestamp+timedelta(days=day),p.price,p.kind) for i,(day,p) in enumerate(zip([0,1,3,6],pivots))]
    temporal=extract_feature_vector(time_changed)
    assert baseline.score>price_changed.score and baseline.score>temporal.score
    assert baseline.time_score==price_changed.time_score
    assert baseline.space_score==temporal.space_score


def test_unconfirmed_forming_leg_is_never_reported_as_a_confirmed_pivot():
    bars,pivots=data([100,110,105,125,115,120,124])
    result=CandidateGenerator([get_pattern("impulse")]).generate(bars,pivots[:5],"1d")
    candidate=next(item for item in result if len(item.pivots)==5 and item.state=="developing")
    assert candidate.forming_point["confirmed"] is False
    assert candidate.forming_point["label"]=="5?"
    assert len(candidate.pivots)==5
    assert candidate.forming_point["price"]==124.1


def test_nested_wave_link_requires_exact_endpoints_and_compatible_family():
    from elliott_wave.engine.geometry import link_nested_candidates
    bars,_=data([100]*24)
    def make_points(indices,prices):
        return [Pivot(i,bars[i].timestamp,price,"high" if j%2 else "low",True,bars[i].end_time,bars[i].end_time) for j,(i,price) in enumerate(zip(indices,prices))]
    parent_points=make_points([0,5,8,15,18,23],CASES["impulse"])
    child_points=make_points([0,1,2,3,4,5],[100,105,103,108,106,110])
    generator=CandidateGenerator()
    spec=get_pattern("impulse")
    parent=generator._make(spec,bars,parent_points,validate_candidate(spec,parent_points),"window-13",parent_points,False)
    child=generator._make(spec,bars,child_points,validate_candidate(spec,child_points),"window-2",child_points,False)
    edges=link_nested_candidates([parent,child])
    assert len(edges)==1 and edges[0]["leg"]==1
    assert parent.degree=="main" and child.degree=="sub"
    assert edges[0]["strict_internal_rules_verified"] is False


def test_broken_composite_component_is_rejected():
    prices=CASES["double_zigzag"].copy()
    prices[3]=132
    bars,pivots=data(prices)
    result=CandidateGenerator([get_pattern("double_zigzag")]).generate(bars,pivots,"1d")
    assert result==[]


def test_impulse_boundary_touch_matches_declared_not_beyond_rule():
    _,pivots=data([100,110,100,125,110,130])
    assert validate_candidate(get_pattern("impulse"),pivots).status=="provisional"


def test_manual_composite_keeps_unknown_internal_status(tmp_path):
    bars,_=data(CASES["double_zigzag"]+[105,108,106])
    store=SQLiteStore(tmp_path/"manual.db")
    snapshot=ElliottAnalyzer().analyze(bars,"GC.TEST","1d","fixture")
    store.save_snapshot(snapshot)
    result=WorkbenchService(store,None).manual_count(snapshot.analysis_id,"double_zigzag",[
        {"index":i,"price":bars[i].close} for i in [0,3,6,9]],save=True)
    assert result["corrected_payload"]["rule"]["status"]=="pending_structure"
    assert result["corrected_payload"]["definition_mode"]=="manual_structure"


def test_manual_and_replay_http_contracts(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from elliott_wave import api
    bars,_=data(CASES["impulse"]+[128,126,127,129,128,126,128,130,129,132])
    store=SQLiteStore(tmp_path/"http.db")
    service=WorkbenchService(store,None)
    store.save_bars("GC.TEST",bars)
    base=service.analyze("GC.TEST","1d","fixture:gold",100)
    monkeypatch.setattr(api,"store",store)
    monkeypatch.setattr(api,"service",service)
    monkeypatch.setattr(api,"DATABENTO_API_KEY",None)
    body={"pattern_type":"impulse","points":[{"index":i,"price":p} for i,p in enumerate(CASES["impulse"])]}
    with TestClient(api.app) as client:
        providers=client.get("/api/providers").json()["providers"]
        assert providers[0]["id"]=="sina" and providers[0]["intervals"]==["1d"]
        assert next(p for p in providers if p["id"]=="databento")["enabled"] is False
        assert client.get("/api/data/catalog").json()["series"][0]["count"]==len(bars)
        root=f"/api/analysis/{base['analysis_id']}"
        preview=client.post(root+"/preview",json=body)
        assert preview.status_code==200 and preview.json()["rule"]["status"]=="provisional"
        saved=client.post(root+"/manual-counts",json=body)
        assert saved.status_code==200
        assert client.get(root+"/annotations").json()["annotations"][0]["candidate_id"]==saved.json()["candidate_id"]
        invalid={**body,"points":[dict(point) for point in body["points"]]}
        invalid["points"][0]["price"]=99999
        assert client.post(root+"/preview",json=invalid).status_code==422
        replay=client.post(root+"/replay",json={"as_of":bars[12].to_dict()["end_time"]})
        assert replay.status_code==200 and len(replay.json()["bars"])==13
        alternate=client.post("/api/analysis",json={"symbol":"GC.TEST","source":"fixture:gold","leading_convention":"53535"})
        assert alternate.status_code==200
        assert alternate.json()["quality_summary"]["analysis_config"]["leading_convention"]=="53535"
        alternate_replay=client.post(root+"/replay",json={"as_of":bars[12].to_dict()["end_time"],"leading_convention":"53535"})
        assert alternate_replay.status_code==200
        assert alternate_replay.json()["quality_summary"]["analysis_config"]["leading_convention"]=="53535"
        assert client.post("/api/analysis",json={"leading_convention":"mixed"}).status_code==422
        assert client.get(root).json()==base
