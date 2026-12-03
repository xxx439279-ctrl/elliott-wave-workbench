from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from collections.abc import Sequence

from elliott_wave.data.sessions import session_labels
from elliott_wave.models import OHLCVBar


def back_adjust_volume_front(
    front_bars: Sequence[OHLCVBar], next_rank_bars: Sequence[OHLCVBar]
) -> tuple[list[OHLCVBar], list[dict[str, object]]]:
    """Apply additive back-adjustments where the next-rank contract is available.

    The continuous source remains the raw series. At each front-contract change,
    the prior session's same-time front/next rank closes define the adjustment.
    Missing overlap is kept visible on bars as a quality flag.
    """
    if not front_bars:
        return [], []
    front = sorted(front_bars, key=lambda bar: bar.timestamp)
    next_rank = sorted(next_rank_bars, key=lambda bar: bar.timestamp)
    labels = session_labels(front)
    next_labels = session_labels(next_rank)
    front_by_session: dict[str, list[OHLCVBar]] = defaultdict(list)
    next_by_session: dict[str, list[OHLCVBar]] = defaultdict(list)
    for bar in front:
        label = labels.get(bar.timestamp)
        if label:
            front_by_session[label].append(bar)
    for bar in next_rank:
        label = next_labels.get(bar.timestamp)
        if label:
            next_by_session[label].append(bar)

    sessions = sorted(front_by_session)
    rolls: list[dict[str, object]] = []
    for index in range(1, len(sessions)):
        previous, current = sessions[index - 1], sessions[index]
        old_id = front_by_session[previous][-1].contract_id
        new_id = front_by_session[current][0].contract_id
        if not old_id or not new_id or old_id == new_id:
            continue
        prior_front = {bar.timestamp: bar for bar in front_by_session[previous]}
        prior_next = {bar.timestamp: bar for bar in next_by_session.get(previous, [])}
        shared = sorted(set(prior_front) & set(prior_next))
        matching = [stamp for stamp in shared if prior_next[stamp].contract_id == new_id]
        if not matching:
            rolls.append({"session": current, "old_contract": old_id, "new_contract": new_id, "adjustment": None, "status": "missing_overlap"})
            continue
        stamp = matching[-1]
        gap = prior_next[stamp].close - prior_front[stamp].close
        rolls.append({"session": current, "old_contract": old_id, "new_contract": new_id, "adjustment": gap, "status": "adjusted"})

    adjusted: list[OHLCVBar] = []
    for bar in front:
        label = labels.get(bar.timestamp)
        factor = sum(
            float(roll["adjustment"])
            for roll in rolls
            if roll["status"] == "adjusted" and label and str(roll["session"]) > label
        )
        missing_roll = any(roll["status"] == "missing_overlap" and label and str(roll["session"]) > label for roll in rolls)
        flags = set(bar.quality_flags)
        if missing_roll:
            flags.add("roll_overlap_missing")
        adjusted.append(replace(bar, adjustment=factor, quality_flags=tuple(sorted(flags))))
    return adjusted, rolls
