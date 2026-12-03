from __future__ import annotations

from datetime import datetime
from typing import Protocol, Sequence

from elliott_wave.models import OHLCVBar


class MarketDataProvider(Protocol):
    provider_id: str

    def fetch_bars(
        self,
        symbol: str,
        interval: str,
        start: datetime,
        end: datetime,
    ) -> Sequence[OHLCVBar]: ...
