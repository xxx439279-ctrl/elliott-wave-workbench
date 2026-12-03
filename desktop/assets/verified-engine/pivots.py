from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Protocol

import numpy as np
from scipy.signal import argrelextrema

from elliott_wave.models import OHLCVBar, Pivot


class ConfirmedFractalDetector:
    """A deterministic, confirmed local-extrema detector.

    A pivot is emitted only after `right_window` later bars exist, so the
    detector does not silently use the unfinished right edge as a confirmed
    turning point. This is a starter adapter, not an Elliott rule engine.
    """

    def __init__(self, left_window: int = 2, right_window: int = 2):
        if left_window < 1 or right_window < 1:
            raise ValueError("Pivot windows must be positive")
        self.left_window = left_window
        self.right_window = right_window

    def detect(self, bars: Sequence[OHLCVBar]) -> list[Pivot]:
        pivots: list[Pivot] = []
        left, right = self.left_window, self.right_window
        for i in range(left, len(bars) - right):
            neighborhood = bars[i - left : i + right + 1]
            highs = [bar.analysis_high for bar in neighborhood]
            lows = [bar.analysis_low for bar in neighborhood]
            center_high = bars[i].analysis_high
            center_low = bars[i].analysis_low
            is_high = center_high == max(highs) and any(center_high > x for j, x in enumerate(highs) if j != left)
            is_low = center_low == min(lows) and any(center_low < x for j, x in enumerate(lows) if j != left)

            if is_high and is_low:
                close = bars[i].analysis_close
                is_high = close - center_low >= center_high - close
                is_low = not is_high
            if is_high:
                self._append_alternating(pivots, self._confirmed_pivot(bars, i, i + right, center_high, "high"))
            elif is_low:
                self._append_alternating(pivots, self._confirmed_pivot(bars, i, i + right, center_low, "low"))
        return pivots

    @staticmethod
    def _confirmed_pivot(bars, index, confirmation_index, price, kind) -> Pivot:
        confirmation_close = bars[confirmation_index].end_time
        return Pivot(index, bars[index].timestamp, price, kind, True, confirmation_close, confirmation_close)

    @staticmethod
    def _append_alternating(pivots: list[Pivot], pivot: Pivot) -> None:
        if not pivots:
            pivots.append(pivot)
            return
        previous = pivots[-1]
        if previous.kind != pivot.kind:
            pivots.append(pivot)
            return
        more_extreme = (
            pivot.price > previous.price if pivot.kind == "high" else pivot.price < previous.price
        )
        if more_extreme:
            pivots[-1] = pivot


class ScipyExtremaDetector(ConfirmedFractalDetector):
    """Bounded strict extrema using SciPy; equal-price plateaus are omitted.

    Full left/right windows are required. Confirmation and earliest availability
    use the confirming bar's close, assuming no vendor delivery delay. Scale is
    an extraction parameter and is not an Elliott degree assignment.
    """

    def __init__(self, window: int = 2):
        super().__init__(window, window)

    def detect(self, bars: Sequence[OHLCVBar]) -> list[Pivot]:
        window = self.right_window
        if len(bars) < 2 * window + 1:
            return []
        highs = np.asarray([bar.analysis_high for bar in bars], dtype=float)
        lows = np.asarray([bar.analysis_low for bar in bars], dtype=float)
        high_indices = set(argrelextrema(highs, np.greater, order=window, mode="clip")[0])
        low_indices = set(argrelextrema(lows, np.less, order=window, mode="clip")[0])
        pivots: list[Pivot] = []
        for index in sorted(high_indices | low_indices):
            i = int(index)
            if i < window or i + window >= len(bars):
                continue
            is_high, is_low = i in high_indices, i in low_indices
            if is_high and is_low:
                is_high = bars[i].analysis_close - lows[i] >= highs[i] - bars[i].analysis_close
            kind = "high" if is_high else "low"
            price = float(highs[i] if is_high else lows[i])
            self._append_alternating(pivots, self._confirmed_pivot(bars, i, i + window, price, kind))
        return pivots


class PivotDetector(Protocol):
    """Structural interface for Chan or other pivot adapters."""

    def detect(self, bars: Sequence[OHLCVBar]) -> list[Pivot]:
        ...


class DirectionalChangeDetector:
    """MIT-adapted OHLC reversal detection; confirms only at bar close."""

    def __init__(self, threshold: float = 0.01):
        self.threshold = threshold

    def detect(self, bars: Sequence[OHLCVBar]) -> list[Pivot]:
        from elliott_wave.engine._vendor.directional_change import directional_events

        events = directional_events([b.analysis_high for b in bars],
                                    [b.analysis_low for b in bars],
                                    [b.analysis_close for b in bars], self.threshold)
        return [ConfirmedFractalDetector._confirmed_pivot(bars, i, confirmed, price, kind)
                for i, confirmed, kind, price in events]


class StableScipyDetector(ScipyExtremaDetector):
    """Commit an extremum only once an opposite confirmed extremum arrives.

    The last extremum is a pending endpoint, excluded from the committed stream.
    A same-kind extension can replace that endpoint, never an earlier one.
    Availability is the opposite extremum's confirmation close.
    """

    @staticmethod
    def _append_alternating(pivots, pivot):
        if pivots and pivots[-1].kind != pivot.kind:
            pivots[-1] = replace(pivots[-1], confirmed_at=pivot.available_at, available_at=pivot.available_at)
            pivots.append(pivot)
        else:
            ConfirmedFractalDetector._append_alternating(pivots, pivot)

    def detect(self, bars):
        return super().detect(bars)[:-1]
