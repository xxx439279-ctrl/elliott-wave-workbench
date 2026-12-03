from copy import deepcopy
import pytest
from elliott_wave.engine.changes import compare_snapshots


def snapshot():
    return {"analysis_id":"old", "symbol":"GC", "interval":"1d", "source":"sina:GC", "as_of":"2024-01-01T00:00:00Z",
            "bars":[{"timestamp":"2024-01-01", "close":100}], "pivot_scales":{"window-2":[{"price":100}]},
            "candidates":[{"candidate_id":"a", "hypothesis_id":"path", "state":"developing", "is_current":True}]}


def test_same_path_extension_is_not_reported_as_alternative_replacement():
    old=snapshot(); new=deepcopy(old);new["analysis_id"]="new"
    new["candidates"][0]["candidate_id"]="b"
    result=compare_snapshots(old,new)
    assert result["same_hypothesis"]
    assert "同一路径继续延伸" in result["observed_changes"]
    assert "首选替代路径更换" not in result["observed_changes"]


def test_revisions_and_nonappend_pivots_are_exposed():
    old=snapshot();new=deepcopy(old)
    new["bars"][0]["close"]=101;new["pivot_scales"]["window-2"][0]["price"]=101
    result=compare_snapshots(old,new)
    assert "重叠行情被修订" in result["observed_changes"]
    assert not result["pivot_scales"]["window-2"]["append_only"]


def test_other_data_source_cannot_be_misread_as_a_daily_recount():
    old=snapshot();new=deepcopy(old);new["source"]="yahoo:GC=F"
    with pytest.raises(ValueError):compare_snapshots(old,new)


def test_replaced_leader_can_remain_a_valid_alternative():
    old=snapshot();new=deepcopy(old)
    new["candidates"].insert(0,{"candidate_id":"other", "hypothesis_id":"alternative", "state":"complete", "is_current":True,
                              "features":{"score":80}, "subdivision":{"supported_legs":4,"observed_legs":5}})
    result=compare_snapshots(old,new)
    assert "原路径仍保留为有效备选" in result["observed_changes"]
    assert "原首选路径已失效" not in result["observed_changes"]
    assert result["ranking_evidence"]["current_top"]["supported_legs"]==4


def test_missing_hypothesis_ids_do_not_match_unrelated_legacy_candidates():
    old=snapshot();new=deepcopy(old)
    old["candidates"][0].pop("hypothesis_id")
    new["candidates"]=[{"candidate_id":"other","state":"invalidated","is_current":True}]
    result=compare_snapshots(old,new)
    assert result["previous_path_status"]=="not_retained_or_absent"
    assert "原首选路径已失效" not in result["observed_changes"]
