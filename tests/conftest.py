from datetime import datetime, timedelta, timezone

import pytest

from elliott_wave.models import OHLCVBar


@pytest.fixture
def make_bars():
    def build(prices, interval="1d", start=None):
        base = start or datetime(2024, 1, 2, tzinfo=timezone.utc)
        rows = []
        previous = prices[0]
        for index, close in enumerate(prices):
            open_price = previous
            rows.append(
                OHLCVBar(
                    timestamp=base + timedelta(days=index),
                    open=open_price,
                    high=max(open_price, close) + 1,
                    low=min(open_price, close) - 1,
                    close=close,
                    volume=1000 + index,
                    interval=interval,
                    contract_id="GCZ4",
                )
            )
            previous = close
        return rows

    return build
