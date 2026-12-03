from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from elliott_wave import __version__
from elliott_wave.config import DATABENTO_API_KEY, DEFAULT_DB_PATH, STATIC_ROOT
from elliott_wave.data.databento_provider import ProviderError
from elliott_wave.services import WorkbenchService
from elliott_wave.storage.sqlite import SQLiteStore
from elliott_wave.engine.patterns import PATTERN_SPECS
from elliott_wave.engine.changes import compare_snapshots

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("elliott_wave")
store = SQLiteStore(DEFAULT_DB_PATH)
service = WorkbenchService(store, DATABENTO_API_KEY)
app = FastAPI(title="Elliott Wave Workbench", version=__version__)
app.mount("/static", StaticFiles(directory=STATIC_ROOT), name="static")


class FetchRequest(BaseModel):
    provider: Literal["databento", "sina", "yahoo"] = "sina"
    symbol: str = "GC.SINA"
    interval: Literal["1d", "1h", "4h"] = "1d"
    start: datetime
    end: datetime


class AnalysisRequest(BaseModel):
    history_start: datetime | None = None
    symbol: str = "GC.v.0"
    interval: Literal["1d", "4h", "1h"] = "1d"
    source: str | None = None
    limit: int = Field(default=600, ge=12, le=20000)
    pivot_method: Literal["scipy", "fractal", "stable", "directional_change"] = "scipy"
    ranking_mode: Literal["relative", "price_only", "spatiotemporal"] = "relative"
    dc_thresholds: list[Annotated[float, Field(ge=0.0001, le=0.5)]] = Field(default=[0.005, 0.01, 0.02], min_length=1, max_length=5)
    pivot_windows: list[Annotated[int, Field(ge=1, le=50)]] = Field(default=[2, 5, 13], min_length=1, max_length=5)
    as_of: datetime | None = None
    include_in_progress: bool = True
    leading_convention: Literal["33333", "53535"] = "33333"
    time_model: Literal["fibonacci", "gann", "hybrid"] = "fibonacci"
    time_basis: Literal["calendar_days", "bars"] = "calendar_days"
    use_adopted_plan: bool = True
    plan_id: str | None = None
    price_scale: Literal["arithmetic", "log", "auto"] = "arithmetic"


class AnnotationRequest(BaseModel):
    candidate_id: str
    verdict: Literal["accepted", "rejected", "corrected"]
    note: str = Field(default="", max_length=2000)
    corrected_payload: dict[str, Any] = Field(default_factory=dict)


class ManualPoint(BaseModel):
    index: int = Field(ge=0)
    price: float
    kind: Literal["high", "low"] | None = None


class ManualCountRequest(BaseModel):
    pattern_type: str
    points: list[ManualPoint] = Field(min_length=2, max_length=6)
    note: str = Field(default="", max_length=2000)
    adopt: bool = True


class UnlockPlanRequest(BaseModel):
    reason: str = Field(default="", max_length=2000)


class ReplayRequest(BaseModel):
    as_of: datetime
    pivot_method: Literal["scipy", "fractal", "stable", "directional_change"] | None = None
    ranking_mode: Literal["relative", "price_only", "spatiotemporal"] | None = None
    dc_thresholds: list[Annotated[float, Field(ge=0.0001, le=0.5)]] | None = Field(default=None, min_length=1, max_length=5)
    pivot_windows: list[Annotated[int, Field(ge=1, le=50)]] | None = Field(default=None, min_length=1, max_length=5)
    include_in_progress: bool | None = None
    leading_convention: Literal["33333", "53535"] | None = None
    time_model: Literal["fibonacci", "gann", "hybrid"] | None = None
    time_basis: Literal["calendar_days", "bars"] | None = None
    use_adopted_plan: bool = True
    plan_id: str | None = None
    price_scale: Literal["arithmetic", "log", "auto"] | None = None


class TimeframeRequest(BaseModel):
    interval: Literal["1d", "4h", "1h"]
    limit: int = Field(default=5000, ge=12, le=20000)


class AnalogRequest(BaseModel):
    max_results: int = Field(default=5, ge=1, le=10)
    pool_limit: int = Field(default=2000, ge=100, le=5000)


@app.get("/", include_in_schema=False)
def home() -> FileResponse:
    return FileResponse(STATIC_ROOT / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "as_of": datetime.now(timezone.utc).isoformat(),
            "version": __version__, "schema_version": store.get_schema_version(), "database": str(DEFAULT_DB_PATH)}


@app.get("/api/providers")
def providers() -> dict[str, Any]:
    catalog = {
        "providers": [
            {"id": "sina", "label": "新浪 COMEX 黄金 · AKShare接口", "enabled": True, "intervals": ["1d"],
             "instruments": [{"symbol": "GC.SINA", "label": "COMEX 黄金 · 新浪连续序列"}],
             "description": "无需密钥；供应商连续价格，缺少逐合约换月映射，成交量可能缺失"},
            {"id": "yahoo", "label": "Yahoo Finance · yfinance", "enabled": True, "intervals": ["1d", "4h", "1h"],
             "instruments": [{"symbol": "GC=F", "label": "黄金期货 · Yahoo GC=F"}],
             "description": "无需密钥；可用性受Yahoo限制，小时历史通常限最近730天"},
            {"id": "databento", "label": "Databento GLBX.MDP3", "enabled": bool(DATABENTO_API_KEY), "intervals": ["1d", "4h", "1h"],
             "instruments": [{"symbol": "GC.v.0", "label": "COMEX 黄金 · 成交量连续合约"}],
             "description": "已配置密钥" if DATABENTO_API_KEY else "需先在本机配置 DATABENTO_API_KEY"},
            {"id": "csv", "label": "导入 CSV / Parquet", "enabled": True, "intervals": ["1d", "4h", "1h"],
             "instruments": [{"symbol": "GC.CSV", "label": "黄金 · 自有行情文件"}], "description": "时间戳使用K线区间开始时间"},
            {"id": "demo", "label": "合成演示数据", "enabled": True, "intervals": ["1d"],
             "instruments": [{"symbol": "GC.v.0", "label": "合成演示 · 非真实行情"}], "description": "仅用于体验功能"},
        ]
    }

    if os.getenv("EWA_EDITION") == "commercial":
        catalog["providers"] = sorted(
            (p for p in catalog["providers"] if p["id"] in {"demo", "csv", "databento"}),
            key=lambda p: ("demo", "csv", "databento").index(p["id"]),
        )
    return catalog


@app.get("/api/instruments")
def instruments() -> dict[str, Any]:
    return {"instruments": [{**instrument, "provider": provider["id"], "intervals": provider["intervals"]}
                            for provider in providers()["providers"] for instrument in provider["instruments"]]}


@app.get("/api/data/catalog")
def data_catalog():
    return {"series": store.list_series()}


@app.get("/api/patterns")
def patterns():
    return {"patterns": [{"id": spec.pattern_type.value, "label": spec.label_zh,
                          "grammar": spec.grammar, "composite": spec.composite} for spec in PATTERN_SPECS]}


@app.post("/api/data/fetch")
def fetch_data(request: FetchRequest) -> dict[str, Any]:
    if os.getenv("EWA_EDITION") == "commercial" and request.provider in {"sina", "yahoo"}:
        raise HTTPException(status_code=403, detail="商业发行版仅支持自有授权行情与 Databento")
    if request.end <= request.start:
        raise HTTPException(status_code=422, detail="end must be after start")
    try:
        logger.info("market_data_fetch provider=%s symbol=%s interval=%s", request.provider, request.symbol, request.interval)
        return service.fetch_market_data(request.provider, request.symbol, request.interval, request.start, request.end)
    except ProviderError as exc:
        logger.warning("provider_error %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/data/import")
async def import_data(
    file: UploadFile = File(...),
    symbol: str = Form("GC.v.0"),
    interval: Literal["1d", "1h", "4h"] = Form("1d"),
) -> dict[str, Any]:
    try:
        content = await file.read()
        if len(content) > 100 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Upload limit is 100 MB")
        result = service.import_file(file.filename or "upload.csv", content, symbol, interval)
        logger.info("market_data_import symbol=%s interval=%s rows=%s", symbol, interval, result["stored"])
        return result
    except HTTPException:
        raise
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/demo/seed")
def seed_demo() -> dict[str, Any]:
    return service.seed_demo()


@app.get("/api/bars")
def get_bars(
    symbol: str = "GC.v.0",
    interval: Literal["1d", "1h", "4h"] = "1d",
    source: str | None = None,
    limit: int = 1500,
) -> dict[str, Any]:
    bars = store.get_bars(symbol, interval, max(1, min(limit, 20000)), source)
    return {"symbol": symbol, "interval": interval, "source": source, "count": len(bars), "bars": [bar.to_dict() for bar in bars]}


@app.post("/api/analysis")
def analyze(request: AnalysisRequest) -> dict[str, Any]:
    try:
        result = service.analyze(
            request.symbol, request.interval, request.source, request.limit,
            request.pivot_method, tuple(request.pivot_windows), request.as_of,
            request.include_in_progress,
            request.leading_convention,
            request.time_model, request.time_basis,
            request.history_start,
            request.ranking_mode, tuple(request.dc_thresholds),
            request.use_adopted_plan, request.plan_id, request.price_scale,
        )
        logger.info(
            "analysis_complete id=%s symbol=%s interval=%s candidates=%s",
            result["analysis_id"], request.symbol, request.interval, len(result["candidates"]),
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/analysis/{analysis_id}")
def get_analysis(analysis_id: str) -> dict[str, Any]:
    result = store.get_snapshot(analysis_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Analysis snapshot not found")
    return result


@app.get("/api/analysis/{analysis_id}/annotations")
def get_annotations(analysis_id: str) -> dict[str, Any]:
    if store.get_snapshot(analysis_id) is None:
        raise HTTPException(status_code=404, detail="Analysis snapshot not found")
    return {"annotations": store.list_annotations(analysis_id)}


@app.get("/api/analysis/{analysis_id}/changes")
def analysis_changes(analysis_id: str, previous_id: str):
    previous, current = store.get_snapshot(previous_id), store.get_snapshot(analysis_id)
    if previous is None or current is None:
        raise HTTPException(404, "比较快照不存在")
    try:
        return compare_snapshots(previous, current)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/analysis/{analysis_id}/annotations")
def add_annotation(analysis_id: str, request: AnnotationRequest) -> dict[str, Any]:
    try:
        annotation = service.annotate(
            analysis_id,
            request.candidate_id,
            request.verdict,
            request.note,
            request.corrected_payload,
        )
        logger.info("annotation_saved analysis=%s candidate=%s verdict=%s", analysis_id, request.candidate_id, request.verdict)
        return annotation
    except KeyError as exc:
        message = str(exc).strip("'")
        raise HTTPException(status_code=404, detail=message) from exc


@app.get("/api/history")
def history(limit: int = 50) -> dict[str, Any]:
    return {"history": store.list_history(limit)}


@app.post("/api/analysis/{analysis_id}/preview")
def preview_manual_count(analysis_id: str, request: ManualCountRequest):
    return _manual_response(analysis_id, request, False)


@app.post("/api/analysis/{analysis_id}/manual-counts")
def save_manual_count(analysis_id: str, request: ManualCountRequest):
    return _manual_response(analysis_id, request, True)


def _manual_response(analysis_id, request, save):
    try:
        return service.manual_count(analysis_id, request.pattern_type, [point.model_dump() for point in request.points],
                                    request.note, save, adopt=save and request.adopt)
    except KeyError as exc:
        raise HTTPException(404, "分析快照不存在") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/analysis/{analysis_id}/adopt-plan")
def adopt_plan(analysis_id: str, request: ManualCountRequest):
    return _manual_response(analysis_id, request.model_copy(update={"adopt": True}), True)


@app.get("/api/plans/active")
def active_plan(symbol: str, interval: Literal["1d", "4h", "1h"], source: str):
    return {"plan": store.get_active_plan(symbol, interval, source)}


@app.get("/api/plans")
def plans(symbol: str | None = None, interval: str | None = None, source: str | None = None, limit: int = 20):
    return {"plans": store.list_plans(symbol, interval, source, limit)}


@app.post("/api/plans/{plan_id}/unlock")
def unlock_plan(plan_id: str, request: UnlockPlanRequest | None = None):
    try:
        return {"plan": store.unlock_plan(plan_id, request.reason if request else "")}
    except KeyError as exc:
        raise HTTPException(404, "锁定方案不存在") from exc


@app.get("/api/plans/{plan_id}/events")
def plan_events(plan_id: str, limit: int = 50):
    if store.get_plan(plan_id) is None:
        raise HTTPException(404, "锁定方案不存在")
    return {"events": store.list_plan_events(plan_id, limit)}


@app.post("/api/analysis/{analysis_id}/replay")
def replay_snapshot(analysis_id: str, request: ReplayRequest):
    try:
        return service.replay(analysis_id, request.as_of, request.pivot_method,
                              tuple(request.pivot_windows) if request.pivot_windows is not None else None,
                              request.include_in_progress, request.leading_convention, request.time_model, request.time_basis,
                              request.ranking_mode, tuple(request.dc_thresholds) if request.dc_thresholds is not None else None,
                              request.use_adopted_plan, request.plan_id, request.price_scale)
    except KeyError as exc:
        raise HTTPException(404, "分析快照不存在") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/analysis/{analysis_id}/candidates/{candidate_id}/analogs")
def candidate_analogs(analysis_id: str, candidate_id: str, request: AnalogRequest):
    try:
        return service.historical_analogs(analysis_id, candidate_id, request.max_results, request.pool_limit)
    except KeyError as exc:
        raise HTTPException(404, "分析快照或候选不存在") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/analysis/{analysis_id}/timeframes")
def linked_timeframe(analysis_id: str, request: TimeframeRequest):
    try:
        return service.related_timeframe(analysis_id, request.interval, request.limit)
    except KeyError as exc:
        raise HTTPException(404, "分析快照不存在") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
