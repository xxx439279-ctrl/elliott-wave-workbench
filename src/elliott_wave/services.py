from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from elliott_wave.data.csv_provider import CSVProvider
from elliott_wave.data.databento_provider import DatabentoProvider
from elliott_wave.data.normalize import QualityReport, normalize_bars
from elliott_wave.data.public_providers import SinaGoldProvider, YahooGoldProvider
from elliott_wave.engine.analyzer import ElliottAnalyzer
from elliott_wave.engine.manual import preview_count, restore_bars
from elliott_wave.engine.timeframes import INTERVAL_SECONDS, compare_timeframes
from elliott_wave.models import OHLCVBar
from elliott_wave.storage.sqlite import SQLiteStore


class WorkbenchService:
    def __init__(self, store: SQLiteStore, databento_key: str | None):
        self.store = store
        self.databento = DatabentoProvider(databento_key)
        self.csv = CSVProvider()
        self.analyzer = ElliottAnalyzer()
        self.market_providers = {"databento": self.databento, "sina": SinaGoldProvider(), "yahoo": YahooGoldProvider()}

    def fetch_market_data(self, provider, symbol, interval, start, end):
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("行情请求时间必须包含时区")
        adapter = self.market_providers[provider]
        normalized, report = normalize_bars(adapter.fetch_bars(symbol, interval, start, end))
        if not normalized:
            raise ValueError("所选区间没有可用的已完成K线；请扩大日期范围或切换数据源")
        self.store.save_bars(symbol, normalized)
        return {"symbol": symbol, "interval": interval, "source": normalized[0].source,
                "stored": len(normalized), "quality": report.to_dict()}

    @staticmethod
    def quality_payload(report: QualityReport) -> dict[str, Any]:
        return report.to_dict()

    def fetch_databento(self, symbol: str, interval: str, start: datetime, end: datetime) -> dict[str, Any]:
        bars = self.databento.fetch_bars(symbol, interval, start, end)
        normalized, report = normalize_bars(bars)
        if not normalized:
            raise ValueError("The provider returned no completed, valid bars for the requested range")
        self.store.save_bars(symbol, normalized)
        return {
            "symbol": symbol,
            "interval": interval,
            "source": "databento:GC.v.0",
            "stored": len(normalized),
            "quality": self.quality_payload(report),
        }

    def import_file(self, filename: str, content: bytes, symbol: str, interval: str) -> dict[str, Any]:
        bars = self.csv.parse_bytes(content, filename, symbol, interval)
        normalized, report = normalize_bars(bars)
        if not normalized:
            raise ValueError("The file contains no valid OHLCV rows")
        self.store.save_bars(symbol, normalized)
        return {
            "symbol": symbol,
            "interval": interval,
            "source": f"csv:{filename}",
            "stored": len(normalized),
            "quality": self.quality_payload(report),
        }

    def seed_demo(self, count: int = 260) -> dict[str, Any]:
        from datetime import timedelta

        start = datetime(2024, 1, 2, tzinfo=timezone.utc)
        bars: list[OHLCVBar] = []
        price = 2050.0
        for i in range(count):
            cycle = math.sin(i / 8.0) * 12 + math.sin(i / 24.0) * 28
            drift = i * 0.14
            close = 2050 + cycle + drift
            open_price = price
            high = max(open_price, close) + 2.5 + abs(math.sin(i))
            low = min(open_price, close) - 2.0 - abs(math.cos(i))
            bars.append(
                OHLCVBar(
                    timestamp=start + timedelta(days=i),
                    open=open_price,
                    high=high,
                    low=low,
                    close=close,
                    volume=10000 + (i % 17) * 450,
                    interval="1d",
                    source="demo:synthetic",
                    contract_id="DEMO",
                )
            )
            price = close
        normalized, report = normalize_bars(bars)
        self.store.save_bars("GC.v.0", normalized)
        return {
            "symbol": "GC.v.0",
            "interval": "1d",
            "source": "demo:synthetic",
            "stored": len(normalized),
            "quality": report.to_dict(),
        }

    def analyze(
        self, symbol: str, interval: str, source: str | None, limit: int,
        pivot_method: str = "scipy", pivot_windows: tuple[int, ...] = (2, 5, 13),
        as_of: datetime | None = None,
        include_in_progress: bool = True,
        leading_convention: str = "33333",
        time_model: str = "fibonacci", time_basis: str = "calendar_days",
        history_start: datetime | None = None,
        ranking_mode: str = "relative", dc_thresholds: tuple[float, ...] = (0.005, 0.01, 0.02),
        use_adopted_plan: bool = True, plan_id: str | None = None, price_scale: str = "arithmetic",
    ) -> dict[str, Any]:
        if as_of is not None and as_of.tzinfo is None:
            raise ValueError("as_of must include a timezone")
        cutoff = as_of or datetime.now(timezone.utc)
        if history_start is not None and (history_start.tzinfo is None or history_start >= cutoff):
            raise ValueError("历史起点须包含时区且早于观察截止时间")
        bars = self.store.get_bars(symbol, interval, 20000 if history_start else limit, source, before=cutoff, after=history_start)
        if history_start is not None and len(bars) >= 20000:
            raise ValueError("固定历史达到20000根上限，请选择更近的历史起点")
        if len({bar.source for bar in bars}) > 1:
            raise ValueError("Select one data source before analysis; mixing cached providers is ambiguous")
        bars = [bar for bar in bars if bar.end_time <= cutoff]
        if any("roll_overlap_missing" in bar.quality_flags for bar in bars):
            raise ValueError("Roll adjustment is incomplete; fetch contract overlap before analysis")
        normalized, report = normalize_bars(bars)
        if report.gaps:
            raise ValueError(f"交易时段内检测到{report.gaps}根缺失K线，请补齐该区间行情后再分析")
        if len(normalized) < 12:
            raise ValueError("At least 12 valid bars are required; import or fetch more history")
        resolved_source = source or normalized[0].source
        plan = None
        if use_adopted_plan and plan_id:
            plan = self._plan_input(plan_id, live=as_of is None)
        elif use_adopted_plan and as_of is None:
            selected = self.store.get_active_plan(symbol, interval, resolved_source)
            if selected:
                plan = self._plan_input(selected["plan_id"], live=True)
        snapshot = self.analyzer.analyze(
            normalized, symbol, interval, report.revision, source=resolved_source,
            pivot_method=pivot_method, pivot_windows=pivot_windows, as_of=as_of,
            include_in_progress=include_in_progress,
            leading_convention=leading_convention,
            time_model=time_model, time_basis=time_basis,
            history_start=history_start,
            ranking_mode=ranking_mode, dc_thresholds=dc_thresholds, adopted_plan=plan, price_scale=price_scale,
            plan_observed_at=cutoff,
        )
        snapshot.quality_summary.update(report.to_dict())
        self.store.save_snapshot(snapshot)
        state = snapshot.quality_summary["adopted_plan_state"]
        if as_of is None and plan and state:
            if state["revisions"]:
                self.store.record_plan_event(plan["plan_id"], "revision_detected", snapshot.analysis_id,
                                             {"revisions": state["revisions"]})
            if state["status"] == "invalidated" and state["breached_at"] and not plan.get("locked_status"):
                self.store.mark_plan_invalidated(plan["plan_id"], state["breached_at"], state["reason"], snapshot.analysis_id)
        return snapshot.to_dict()

    def _plan_input(self, plan_id, *, live=False):
        plan = self.store.get_plan(plan_id)
        if plan is None:
            raise ValueError("指定的锁定方案不存在")
        origin = self.store.get_snapshot(plan["origin_analysis_id"])
        if not origin:
            raise ValueError("锁定方案的来源快照不存在")
        fields = ("plan_id", "plan_version", "annotation_id", "symbol", "interval", "source", "pattern_type", "anchor_points")
        result = {field: plan[field] for field in fields}
        result["effective_from"] = max(
            datetime.fromisoformat(origin["as_of"]), datetime.fromisoformat(plan["created_at"])
        ).isoformat()
        if live and plan["status"] != "active":
            result.update(locked_status=plan["status"], invalidated_at=plan["invalidated_at"],
                          invalidation_reason=plan["invalidation_reason"])
        return result

    def annotate(
        self,
        analysis_id: str,
        candidate_id: str,
        verdict: str,
        note: str,
        corrected_payload: dict[str, Any],
    ) -> dict[str, Any]:
        snapshot = self.store.get_snapshot(analysis_id)
        if snapshot is None:
            raise KeyError("analysis_not_found")
        if not any(candidate.get("candidate_id") == candidate_id for candidate in snapshot.get("candidates", [])):
            raise KeyError("candidate_not_found")
        return self.store.save_annotation(analysis_id, candidate_id, verdict, note, corrected_payload)

    def related_timeframe(self, analysis_id, interval, limit=5000):
        base = self.store.get_snapshot(analysis_id)
        if base is None:
            raise KeyError("analysis_not_found")
        if interval not in INTERVAL_SECONDS or interval == base["interval"]:
            raise ValueError("请选择不同的有效周期")
        if not 12 <= limit <= 20000:
            raise ValueError("对照K线数量须在12至20000之间")
        if not base.get("source") or not base.get("bars"):
            raise ValueError("此快照没有明确来源或冻结行情，无法联动")
        saved = self.store.get_timeframe_link(analysis_id, interval, limit)
        if saved:
            return {"snapshot": self.store.get_snapshot(saved["related_analysis_id"]),
                    "comparison": saved["comparison"], "reused_frozen_link": True}
        config = base.get("quality_summary", {}).get("analysis_config", {})
        method = config.get("pivot_method", "scipy")
        if method not in {"scipy", "fractal", "stable", "directional_change"}:
            raise ValueError("自定义转折适配器的快照无法自动重建另一周期")
        cutoff = datetime.fromisoformat(base["as_of"].replace("Z", "+00:00"))
        try:
            related = self.analyze(base["symbol"], interval, base["source"], limit,
                                   method, tuple(config.get("pivot_windows", [2, 5, 13])), cutoff,
                                   config.get("include_in_progress", True), config.get("leading_convention", "33333"),
                                   config.get("time_model", "fibonacci"), config.get("time_basis", "calendar_days"),
                                   datetime.fromisoformat(config["history_start"]) if config.get("history_start") else None,
                                   config.get("ranking_mode", "relative"), tuple(config.get("dc_thresholds", [0.005, 0.01, 0.02])),
                                   use_adopted_plan=False, price_scale=config.get("price_scale", "arithmetic"))
        except ValueError as exc:
            raise ValueError(f"同来源{interval}对照不可用：{exc}；请先拉取该来源、标的与周期的行情") from exc
        comparison = compare_timeframes(base, related)
        # First link freezes both revisions. Concurrent creators return the
        # winning immutable pair, never a mix of one snapshot and another report.
        saved = self.store.save_timeframe_link(analysis_id, interval, limit, related["analysis_id"], comparison)
        return {"snapshot": self.store.get_snapshot(saved["related_analysis_id"]),
                "comparison": saved["comparison"], "reused_frozen_link": False}

    def manual_count(self, analysis_id, pattern_type, points, note="", save=False, adopt=False):
        snapshot = self.store.get_snapshot(analysis_id)
        if snapshot is None:
            raise KeyError("analysis_not_found")
        candidate = preview_count(snapshot, pattern_type, points)
        if not save:
            return candidate
        if candidate["rule"]["status"] == "rejected":
            raise ValueError("修正后的计数未通过硬规则，请先修正违规端点")
        if not adopt:
            return self.store.save_annotation(analysis_id, candidate["candidate_id"], "corrected", note, candidate)
        if not snapshot.get("source"):
            raise ValueError("锁定浪点需要快照的明确行情来源")
        anchors = []
        for pivot in candidate["pivots"]:
            bar = snapshot["bars"][pivot["index"]]
            anchors.append({**{field: pivot[field] for field in ("timestamp", "price", "kind", "available_at")},
                            "frozen_bar": {field: bar.get(field) for field in
                                           ("open", "high", "low", "close", "volume", "adjustment",
                                            "analysis_low", "analysis_high")}})
        config = snapshot.get("quality_summary", {}).get("analysis_config", {})
        annotation_id = uuid4().hex
        created_at = datetime.now(timezone.utc).isoformat()
        plan = self.store.adopt_plan(snapshot["symbol"], snapshot["interval"], snapshot["source"], annotation_id,
                                     analysis_id, pattern_type, anchors, config.get("history_start"), note,
                                     candidate=candidate, annotation_created_at=created_at)
        return {"annotation_id": annotation_id, "analysis_id": analysis_id, "candidate_id": candidate["candidate_id"],
                "verdict": "corrected", "note": note, "corrected_payload": candidate, "created_at": created_at,
                "adopted_plan": plan}

    def historical_analogs(self, analysis_id, candidate_id, max_results=5, pool_limit=2000):
        from elliott_wave.engine.analogs import historical_analogs

        snapshot = self.store.get_snapshot(analysis_id)
        if snapshot is None:
            raise KeyError("analysis_not_found")
        candidate = next((c for c in snapshot.get("candidates", []) if c["candidate_id"] == candidate_id), None)
        if candidate is None:
            raise KeyError("candidate_not_found")
        return historical_analogs(snapshot, candidate, max_results, pool_limit)

    def replay(self, analysis_id, as_of, pivot_method=None, pivot_windows=None, include_in_progress=None,
               leading_convention=None, time_model=None, time_basis=None, ranking_mode=None, dc_thresholds=None,
               use_adopted_plan=True, plan_id=None, price_scale=None):
        if as_of.tzinfo is None:
            raise ValueError("回放截止时间必须包含时区")
        base = self.store.get_snapshot(analysis_id)
        if base is None:
            raise KeyError("analysis_not_found")
        bars = [bar for bar in restore_bars(base) if bar.end_time <= as_of]
        config = base.get("quality_summary", {}).get("analysis_config", {})
        pivot_method = pivot_method if pivot_method is not None else config.get("pivot_method", "scipy")
        pivot_windows = pivot_windows if pivot_windows is not None else tuple(config.get("pivot_windows", [2, 5, 13]))
        include_in_progress = include_in_progress if include_in_progress is not None else config.get("include_in_progress", True)
        leading_convention = leading_convention if leading_convention is not None else config.get("leading_convention", "33333")
        time_model = time_model if time_model is not None else config.get("time_model", "fibonacci")
        time_basis = time_basis if time_basis is not None else config.get("time_basis", "calendar_days")
        ranking_mode = ranking_mode if ranking_mode is not None else config.get("ranking_mode", "relative")
        dc_thresholds = dc_thresholds if dc_thresholds is not None else tuple(config.get("dc_thresholds", [0.005, 0.01, 0.02]))
        price_scale = price_scale if price_scale is not None else config.get("price_scale", "arithmetic")
        plan = None
        if use_adopted_plan:
            frozen = base.get("quality_summary", {}).get("adopted_plan_input")
            if plan_id:
                plan = self._plan_input(plan_id)
            elif frozen is not None:
                plan = {key: value for key, value in frozen.items()
                        if key not in {"locked_status", "invalidated_at", "invalidation_reason"}}
            elif config.get("adopted_plan_id"):
                plan = self._plan_input(config["adopted_plan_id"])
        normalized, report = normalize_bars(bars)
        if report.gaps:
            raise ValueError(f"冻结行情在交易时段内有{report.gaps}根缺失K线，无法进行可靠回放；请补齐后建立新快照")
        if len(normalized) < 12:
            raise ValueError("回放至少需要12根已完成K线")
        snapshot = self.analyzer.analyze(normalized, base["symbol"], base["interval"], report.revision,
                                         source=base["source"], pivot_method=pivot_method,
                                         pivot_windows=pivot_windows, as_of=as_of,
                                         include_in_progress=include_in_progress, leading_convention=leading_convention,
                                         time_model=time_model, time_basis=time_basis,
                                         history_start=datetime.fromisoformat(config["history_start"]) if config.get("history_start") else None,
                                         ranking_mode=ranking_mode, dc_thresholds=dc_thresholds,
                                         adopted_plan=plan, price_scale=price_scale)
        snapshot.quality_summary.update(report.to_dict())
        self.store.save_snapshot(snapshot)
        return snapshot.to_dict()
