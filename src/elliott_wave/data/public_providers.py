"""Public research feeds. Sina endpoint contract reviewed in AKShare (MIT).

Reference: akfamily/akshare, akshare/futures/futures_foreign.py.
Vendor continuous prices have no auditable contract/roll map and are never
represented as Databento's volume-ranked GC.v.0 series.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import requests

from elliott_wave.data.databento_provider import ProviderError
from elliott_wave.data.sessions import aggregate_hourly_to_4h
from elliott_wave.models import OHLCVBar


class SinaGoldProvider:
    provider_id = "sina"
    symbol = "GC.SINA"

    def fetch_bars(self, symbol, interval, start, end):
        if symbol != self.symbol or interval != "1d":
            raise ProviderError("新浪黄金源仅支持 GC.SINA 日线；小时线请选择 Yahoo 或 Databento")
        url = "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_gold=/GlobalFuturesService.getGlobalFuturesDailyKLine"
        try:
            response = requests.get(url, params={"symbol": "GC", "source": "web"}, timeout=(5, 20))
            response.raise_for_status()
            text = response.text
            rows = json.loads(text[text.index("["):text.rindex("]") + 1])
        except (requests.RequestException, ValueError, KeyError) as exc:
            raise ProviderError(f"新浪行情暂不可用：{type(exc).__name__}；可重试或切换其他源") from exc
        now = datetime.now(timezone.utc)
        bars = []
        for row in rows:
            try:
                stamp = datetime.fromisoformat(str(row["date"])).replace(tzinfo=timezone.utc)
                open_price,high,low,close = [float(row[name]) for name in ("open","high","low","close")]
                volume = float(row.get("volume") or 0)
            except (ValueError,KeyError,TypeError) as exc:
                raise ProviderError("新浪响应字段或价格格式发生变化，请切换数据源并保留错误日志") from exc
            if not start <= stamp < end:
                continue
            flags = ["vendor_continuous_contract_map_unavailable", "vendor_date_assumed_utc"]
            if volume == 0:
                flags.append("volume_not_provided")
            bar = OHLCVBar(stamp, open_price, high, low, close, volume, "1d", "sina:GC", None, tuple(flags))
            if bar.end_time <= now:
                bars.append(bar)
        return bars


class YahooGoldProvider:
    provider_id = "yahoo"
    symbol = "GC=F"

    def fetch_bars(self, symbol, interval, start, end):
        if symbol != self.symbol or interval not in {"1d", "1h", "4h"}:
            raise ProviderError("Yahoo 黄金源支持 GC=F 的日线、小时线和合成4小时线")
        now = datetime.now(timezone.utc)
        if interval != "1d" and (now - start).days > 729:
            raise ProviderError("Yahoo 小时历史通常限最近730天，请缩短开始日期或选择日线")
        try:
            import yfinance as yf
            frame = yf.Ticker(symbol).history(start=start, end=end, interval="1h" if interval == "4h" else interval,
                                             auto_adjust=False, actions=False, timeout=20, raise_errors=True)
        except Exception as exc:
            raise ProviderError(f"Yahoo 行情请求失败（{type(exc).__name__}），可切换新浪日线或稍后重试") from exc
        rows = []
        for stamp, values in frame.iterrows():
            stamp = stamp.to_pydatetime().astimezone(timezone.utc)
            bar = OHLCVBar(stamp, float(values["Open"]), float(values["High"]), float(values["Low"]),
                           float(values["Close"]), float(values.get("Volume", 0) or 0),
                           "1h" if interval == "4h" else interval, "yahoo:GC=F", None,
                           ("vendor_continuous_contract_map_unavailable",))
            if bar.end_time <= now:
                rows.append(bar)
        return aggregate_hourly_to_4h(rows) if interval == "4h" else rows
