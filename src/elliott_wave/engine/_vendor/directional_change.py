"""Adapted reversal state machine; see DC-LICENSE and dc-provenance.json.

Changes from upstream dc_calculator.compute_dc_variables: OHLC extrema with
close-confirmed reversals, neutral initialization, immutable confirmed events,
explicit confirmation indices; plotting, smoothing and retrospective colors
are deliberately absent. No event may confirm its own bar's extremum.
"""
from __future__ import annotations

import math


def directional_events(highs, lows, closes, threshold):
    if not math.isfinite(threshold) or not 0 < threshold < 1:
        raise ValueError("DC reversal threshold must be between zero and one")
    if not (len(highs) == len(lows) == len(closes)):
        raise ValueError("OHLC arrays must have equal length")
    if not closes:
        return []
    if any(not math.isfinite(x) or x <= 0 for seq in (highs, lows, closes) for x in seq):
        raise ValueError("百分比方向变化要求调整后价格均为正数且有限")
    high, low = highs[0], lows[0]
    high_index = low_index = 0
    trend = None
    events = []
    for i, close in enumerate(closes):
        if trend is None:
            if highs[i] > high:
                high, high_index = highs[i], i
            if lows[i] < low:
                low, low_index = lows[i], i
            if i > low_index and close > (1 + threshold) * low:
                events.append((low_index, i, "low", low))
                trend = "up"
                # Preserve extrema between event and confirmation, excluding
                # the event bar because OHLC does not reveal intrabar order.
                high_index = max(range(low_index + 1, i + 1), key=lambda j: highs[j])
                high = highs[high_index]
            elif i > high_index and close < (1 - threshold) * high:
                events.append((high_index, i, "high", high))
                trend = "down"
                low_index = min(range(high_index + 1, i + 1), key=lambda j: lows[j])
                low = lows[low_index]
        elif trend == "up":
            if highs[i] > high:
                high, high_index = highs[i], i
            if i > high_index and close < (1 - threshold) * high:
                events.append((high_index, i, "high", high))
                trend = "down"
                low_index = min(range(high_index + 1, i + 1), key=lambda j: lows[j])
                low = lows[low_index]
        else:
            if lows[i] < low:
                low, low_index = lows[i], i
            if i > low_index and close > (1 + threshold) * low:
                events.append((low_index, i, "low", low))
                trend = "up"
                high_index = max(range(low_index + 1, i + 1), key=lambda j: highs[j])
                high = highs[high_index]
    return events
