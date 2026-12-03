from datetime import datetime, timezone
from types import SimpleNamespace

from elliott_wave.engine.ranking import candidate_order


def candidate(identifier, score, supported, observed=5, state="complete"):
    return SimpleNamespace(candidate_id=identifier, features=SimpleNamespace(score=score),
                           subdivision={"supported_legs": supported, "observed_legs": observed},
                           state=state, is_current=True, end=datetime(2024, 1, 1, tzinfo=timezone.utc))


def test_stable_ranking_uses_prior_leg_evidence_without_rewriting_scores():
    supported, alternative = candidate("supported", 70, 4), candidate("alternative", 90, 0)
    assert sorted([alternative, supported], key=lambda c: candidate_order(c, True))[0] is supported
    assert sorted([alternative, supported], key=candidate_order)[0] is alternative
    assert supported.features.score == 70 and alternative.features.score == 90


def test_failed_state_cannot_be_rescued_by_complete_historical_support():
    failed, valid = candidate("failed", 100, 5, state="invalidated"), candidate("valid", 60, 0)
    assert sorted([failed, valid], key=lambda c: candidate_order(c, True))[0] is valid
