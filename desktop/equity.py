"""Domestic equity raw candles and an effective-date, multiplicative ledger."""
from dataclasses import replace
from datetime import date, datetime, time
from math import isfinite
from elliott_wave.engine.pit_market import Adjustment, MARKET_TZ


def download(code, end, provider="sina", start="19900101"):
    import akshare as ak
    fetch = ak.stock_zh_a_hist_tx if provider=="tx" else ak.stock_zh_a_hist_sina
    args = dict(symbol=code, start_date=start,
                end_date=end.strftime("%Y%m%d"))
    prices = fetch(**args, adjust="")
    factors = ak.stock_zh_a_hist_sina(symbol=code, adjust="hfq-factor")
    return prices.to_dict("records"), factors.to_dict("records")


def ledger(factors, rows):
    sequence = sorted((date.fromisoformat(str(f["date"])[:10]),float(f["hfq_factor"])) for f in factors)
    if not sequence or len(set(d for d,v in sequence))!=len(sequence):
        raise ValueError("复权因子缺失或日期重复")
    if any(not isfinite(v) or v<=0 for d,v in sequence) or sequence[0][0]>min(rows):
        raise ValueError("无效复权因子或未覆盖首日")
    events = []
    for (_,prior),(day,current) in zip(sequence,sequence[1:]):
        if min(rows)<day<=max(rows) and prior!=current:
            if day not in rows:
                raise ValueError(f"缺少除权日行情 {day}")
            events.append((str(day),datetime.combine(day,time(15),MARKET_TZ).isoformat(),prior/current))
    return events


def decode(events):
    return tuple(Adjustment(date.fromisoformat(d),datetime.fromisoformat(t),m) for d,t,m in events)


def aligned(raw, events):
    if not events:
        return raw
    pending = sorted(events,key=lambda a:a.effective)
    factor = 1.
    out = []
    for row in reversed(raw):
        while pending and row.day<pending[-1].effective:
            factor *= pending.pop().historical_multiplier
        out.append(replace(row,**{k:getattr(row,k)*factor for k in ("open","high","low","close")}))
    return tuple(reversed(out))
