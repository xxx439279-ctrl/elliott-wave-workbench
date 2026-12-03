import pytest

from elliott_wave.engine.analyzer import CandidateGenerator, ElliottAnalyzer
from elliott_wave.engine.changes import compare_snapshots
from elliott_wave.engine.patterns import get_pattern
from elliott_wave.engine.ranking import attach_alternate_counts, candidate_order
from test_structure_lifecycle import START, bars, candidate, points


@pytest.mark.parametrize("mirror", [False, True])
def test_third_wave_extension_survives_confirmed_prefix_and_full_count(mirror):
    prices = [100, 110, 104, 116, 110, 132, 120, 140, 122, 148]
    if mirror:
        prices = [300 - value for value in prices]
    market, pivots = bars(prices), points(range(10), prices)

    class Detector:
        def detect(self, rows):
            return pivots[:len(rows)]

    analyzer = ElliottAnalyzer(Detector())
    prefix = analyzer.analyze(market, "GC", "1d", "revision", as_of=market[7].end_time)
    whole = analyzer.analyze(market, "GC", "1d", "revision")
    unfinished, completed = [
        next(row for row in result.candidates if row.start == START and row.count_evidence.get("extension", {}).get("wave") == 3)
        for result in (prefix, whole)
    ]
    assert unfinished.state == "developing" and unfinished.labels[-1] == "3"
    assert completed.state == "complete" and completed.labels[-1] == "5"
    assert unfinished.hypothesis_id == completed.hypothesis_id
    assert [row.index for row in completed.pivots] == [0, 1, 2, 7, 8, 9]
    assert [row["index"] for row in completed.count_evidence["extension"]["pivots"]] == list(range(2, 8))
    assert max(row["index"] for row in unfinished.count_evidence["extension"]["pivots"]) == 7
    assert completed.subdivision["legs"][2]["result"] == "supported"
    assert completed.rule.status == "provisional"


def test_rejects_extension_with_invalid_child():
    prices = [100, 110, 104, 116, 110, 132, 115, 140, 122, 148]
    rows = CandidateGenerator([get_pattern("impulse")]).generate(bars(prices), points(range(10), prices), "1d")
    assert not any(row.start == START and row.count_evidence.get("extension", {}).get("wave") == 3 for row in rows)


@pytest.mark.parametrize("mirror", [False, True])
def test_wave_four_recheck_is_separate_from_hard_invalidation(mirror):
    prices = [100, 110, 105, 125, 116, 113, 108]
    if mirror:
        prices = [300 - value for value in prices]
    market, pivots = bars(prices), points(range(5), prices[:5])
    generator = CandidateGenerator([get_pattern("impulse")])
    before, review, invalid = [
        next(row for row in generator.generate(market[:limit], pivots, "1d") if len(row.pivots) == 5)
        for limit in (5, 6, 7)
    ]
    assert before.state == review.state == "developing" and invalid.state == "invalidated"
    assert before.projections and not review.projections and not invalid.projections
    assert review.count_evidence["needs_recount"] and not invalid.count_evidence["needs_recount"]
    assert review.invalidation.get("breached_at") is None
    assert invalid.invalidation["breached_at"] == market[-1].end_time.isoformat().replace("+00:00", "Z")
    assert review.count_evidence["boundaries"][1]["price"] == prices[4]
    assert review.count_evidence["boundaries"][1]["operator"] == (">" if mirror else "<")
    assert candidate_order(before) < candidate_order(review)
    assert any(len(row.pivots) == 4 for row in generator.generate(market[:6], pivots, "1d"))

    def snapshot(row):
        return {"analysis_id": row.state, "symbol": "GC", "interval": "1d",
                "as_of": row.end.isoformat(), "candidates": [row.to_dict()]}

    changes = compare_snapshots(snapshot(before), snapshot(review))
    assert changes["observed_changes"] == ["原首选的最后端点被越过，需复核该浪是否结束"]
    assert changes["ranking_evidence"]["previous_path_now"]["touched_boundaries"][0]["price"] == prices[4]


def test_zigzag_origin_touch_invalidates_waiting_c_at_equality():
    prices = [100, 90, 96, 98, 99.9]
    rows = CandidateGenerator([get_pattern("zigzag")]).generate(bars(prices), points(range(3), prices[:3]), "1d")
    row = rows[0]
    assert row.state == "invalidated" and row.invalidation["operator"] == ">="
    assert all(boundary["breached_at"] for boundary in row.count_evidence["boundaries"])


def test_distinct_alternates_keep_same_span_and_different_structures_even_below_cutoff():
    # B retraces 95% of A, permitting both a flat and a zigzag by endpoint rules.
    indices, prices = [0, 2, 4, 6], [100, 80, 99, 75]
    first = candidate("flat", indices, prices)
    copy = candidate("flat", indices, prices, scale="window-5")
    alternate = candidate("zigzag", indices, prices)
    other_span = candidate("flat", indices, [101, 80, 100, 75])
    first.rank = 1
    attach_alternate_counts([first, copy, alternate, other_span], [first])
    assert first.count_evidence["alternate_count"] == 1
    item, = first.count_evidence["alternates"]
    assert item["candidate_id"] == alternate.candidate_id and item["rank"] is None
    assert [point["label"] for point in item["pivots"]] == ["0", "A", "B", "C"]
