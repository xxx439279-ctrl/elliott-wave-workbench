from datetime import datetime, timedelta, timezone
import math

from elliott_wave.engine.pivots import StableScipyDetector
from elliott_wave.models import OHLCVBar


def test_appended_daily_bars_never_rewrite_committed_history():
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    bars = []
    for i in range(180):
        price = 2000 + 20*math.sin(i/3) + 10*math.sin(i/11)
        bars.append(OHLCVBar(start+timedelta(days=i), price, price+1, price-1, price))
    for window in (1, 2, 5, 13):
        previous = []
        detector = StableScipyDetector(window)
        for cutoff in range(20, len(bars)+1):
            current = detector.detect(bars[:cutoff])
            assert current[:len(previous)] == previous
            assert all(p.available_at <= bars[cutoff-1].end_time for p in current)
            previous = current
        assert previous
