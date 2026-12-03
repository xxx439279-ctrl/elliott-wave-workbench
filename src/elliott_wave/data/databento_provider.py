from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd

from elliott_wave.data.normalize import normalize_bars
from elliott_wave.data.roll_adjustment import back_adjust_volume_front
from elliott_wave.data.sessions import aggregate_hourly_to_4h, keep_completed_bars
from elliott_wave.models import OHLCVBar


class ProviderError(RuntimeError):
    pass


class DatabentoProvider:
    provider_id = "databento"
    dataset = "GLBX.MDP3"

    def __init__(self, api_key: str | None = None):
        self.api_key = api_key

    @staticmethod
    def _timestamp(value: Any) -> datetime:
        if isinstance(value, (int, float)):
            stamp = pd.to_datetime(value, unit="ns", utc=True)
        else:
            stamp = pd.to_datetime(value, utc=True)
        return stamp.to_pydatetime().astimezone(timezone.utc)

    def _request_rank(self, client: Any, rank: int, schema: str, start: datetime, end: datetime) -> list[OHLCVBar]:
        symbol = f"GC.v.{rank}"
        try:
            result = client.timeseries.get_range(
                dataset=self.dataset,
                schema=schema,
                symbols=[symbol],
                stype_in="continuous",
                start=start.isoformat(),
                end=end.isoformat(),
            )
            frame = result.to_df()
        except Exception as exc:
            message = str(exc)
            if "401" in message or "403" in message or "unauthorized" in message.lower():
                raise ProviderError("Databento rejected the API key or account permissions") from exc
            if "429" in message or "rate" in message.lower():
                raise ProviderError("Databento rate limit reached; retry the request later") from exc
            raise ProviderError(f"Databento request failed for {symbol}: {message}") from exc

        if frame.empty:
            return []
        if isinstance(frame.index, pd.MultiIndex) or frame.index.name is not None:
            frame = frame.reset_index()
        frame.columns = [str(column).strip().lower() for column in frame.columns]
        time_column = next((name for name in ("ts_event", "timestamp", "time", "index") if name in frame.columns), None)
        if time_column is None:
            raise ProviderError("Databento response did not include an event timestamp")
        required = {"open", "high", "low", "close", "volume"}
        if not required.issubset(frame.columns):
            missing = ", ".join(sorted(required - set(frame.columns)))
            raise ProviderError(f"Databento response is missing OHLCV fields: {missing}")
        contract_column = next((name for name in ("raw_symbol", "symbol", "instrument_id") if name in frame.columns), None)

        rows: list[OHLCVBar] = []
        for row in frame.to_dict(orient="records"):
            contract = str(row.get(contract_column)) if contract_column else None
            rows.append(
                OHLCVBar(
                    timestamp=self._timestamp(row[time_column]),
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=float(row["volume"]),
                    interval=schema.replace("ohlcv-", ""),
                    source=f"databento:{symbol}",
                    contract_id=contract,
                )
            )
        return rows

    def fetch_bars(self, symbol: str, interval: str, start: datetime, end: datetime) -> list[OHLCVBar]:
        if symbol not in ("GC.v.0", "GC"):
            raise ProviderError("The first release supports COMEX Gold continuous symbol GC.v.0")
        if not self.api_key:
            raise ProviderError("Set DATABENTO_API_KEY to enable Databento history requests")
        try:
            import databento as db
        except ImportError as exc:
            raise ProviderError("Install the project dependencies to enable Databento") from exc

        requested_interval = interval.lower()
        schema = {"1d": "ohlcv-1d", "1h": "ohlcv-1h", "4h": "ohlcv-1h"}.get(requested_interval)
        if schema is None:
            raise ProviderError("Supported intervals are 1d, 1h, and 4h")
        client = db.Historical(self.api_key)
        front = self._request_rank(client, 0, schema, start, end)
        next_rank = self._request_rank(client, 1, schema, start - timedelta(days=5), end)
        if not front:
            return []
        adjusted, _rolls = back_adjust_volume_front(front, next_rank)
        base_interval = "1h" if requested_interval == "4h" else requested_interval
        adjusted = [replace(bar, interval=base_interval) for bar in adjusted]
        completed = keep_completed_bars(adjusted, datetime.now(timezone.utc))
        if requested_interval == "4h":
            completed = aggregate_hourly_to_4h(completed)
        result, _ = normalize_bars(completed)
        return result
