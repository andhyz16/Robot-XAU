"""Local FastAPI HTTP Bridge Server + Cozy Trading Agent Office Web UI."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import BASE_DIR, TradingConfig
from core.models import TradeSignal
from integrations.signal_store import SignalStore

WEB_DIR = BASE_DIR / "web"


class ExecutionReport(BaseModel):
    signal_id: str
    status: str
    ticket: int = 0
    action: str = ""
    volume: float = 0.0
    fill_price: float = 0.0
    sl: float = 0.0
    tp: float = 0.0
    message: str = ""


class RobotConfigItem(BaseModel):
    name: str
    enabled: bool
    weight: float


class RobotConfigUpdate(BaseModel):
    robots: List[RobotConfigItem]


class ModeUpdate(BaseModel):
    mode: str


def create_bridge_app(
    config: TradingConfig,
    store: SignalStore,
    scan_callback: Optional[Callable[[], TradeSignal]] = None,
    dashboard_callback: Optional[Callable[[], Dict[str, Any]]] = None,
    train_callback: Optional[Callable[[], Dict[str, Any]]] = None,
    train_status_callback: Optional[Callable[[], Dict[str, Any]]] = None,
    telegram_callback: Optional[Callable[[], Dict[str, Any]]] = None,
    robot_update_callback: Optional[Callable[[List[Dict[str, Any]]], Dict[str, Any]]] = None,
    mode_update_callback: Optional[Callable[[str], Dict[str, Any]]] = None,
) -> FastAPI:
    """Create FastAPI app serving Cozy Trading Office UI + MT5 EA Bridge API."""
    app = FastAPI(
        title="Gold AI Multi-Robot Trading Agent Room & MT5 Bridge",
        version="1.1.0",
    )

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    def _verify_key(x_api_key: Optional[str], api_key_query: Optional[str]) -> None:
        expected = config.bridge_api_key
        if not expected:
            return
        provided = x_api_key or api_key_query
        if provided != expected:
            raise HTTPException(status_code=401, detail="Invalid API key")

    # --- Web UI Entrypoint ---
    @app.get("/", include_in_schema=False)
    def serve_office_ui():
        index_file = WEB_DIR / "index.html"
        if not index_file.exists():
            raise HTTPException(status_code=404, detail="Web UI not found")
        return FileResponse(index_file)

    # --- Localhost Dashboard Endpoints ---
    @app.get("/api/v1/dashboard")
    def get_dashboard() -> Dict[str, Any]:
        if dashboard_callback is not None:
            return dashboard_callback()
        return {
            "signal": store.get_latest_signal_dict(),
            "candles": [],
            "history": store.get_history(limit=10),
            "nn_ready": config.nn_model_path.exists(),
            "nn_metrics": {},
            "robot_configs": [],
            "bridge_info": {
                "http_url": f"http://{config.bridge_host}:{config.bridge_port}/api/v1/signal/latest",
                "common_file": str(store.mt5_signal_file),
            },
        }

    @app.post("/api/v1/dashboard/scan")
    def dashboard_scan() -> Dict[str, Any]:
        if scan_callback is None:
            raise HTTPException(status_code=503, detail="Scan callback not configured")
        scan_callback()
        return get_dashboard()

    @app.post("/api/v1/dashboard/train")
    def dashboard_train() -> Dict[str, Any]:
        if train_callback is None:
            raise HTTPException(status_code=503, detail="Train callback not configured")
        return train_callback()

    @app.get("/api/v1/dashboard/train/status")
    def dashboard_train_status() -> Dict[str, Any]:
        if train_status_callback is None:
            return {"running": False, "error": None, "last_result": None}
        return train_status_callback()

    @app.post("/api/v1/dashboard/telegram")
    def dashboard_send_telegram() -> Dict[str, Any]:
        if telegram_callback is None:
            raise HTTPException(status_code=503, detail="Telegram callback not configured")
        return telegram_callback()

    @app.post("/api/v1/dashboard/robots")
    def dashboard_update_robots(payload: RobotConfigUpdate) -> Dict[str, Any]:
        if robot_update_callback is None:
            raise HTTPException(status_code=503, detail="Robot update callback not configured")
        return robot_update_callback([item.model_dump() for item in payload.robots])

    @app.post("/api/v1/dashboard/mode")
    def dashboard_update_mode(payload: ModeUpdate) -> Dict[str, Any]:
        if mode_update_callback is None:
            raise HTTPException(status_code=503, detail="Mode update callback not configured")
        return mode_update_callback(payload.mode)

    # --- MT5 EA Bridge Endpoints ---
    @app.get("/health")
    def health() -> Dict[str, Any]:
        latest = store.get_latest_mt5_payload()
        return {
            "status": "ok",
            "symbol": config.symbol,
            "timeframe": config.primary_tf,
            "has_signal": latest is not None,
            "latest_signal_id": latest.get("signal_id") if latest else None,
        }

    @app.get("/api/v1/signal/latest")
    def get_latest_mt5_signal(
        x_api_key: Optional[str] = Header(default=None),
        api_key: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        """Flat JSON endpoint consumed directly by GoldAI_MasterBridge_EA.mq5."""
        _verify_key(x_api_key, api_key)
        payload = store.get_latest_mt5_payload()
        if payload is None:
            raise HTTPException(status_code=404, detail="No signal generated yet")
        return payload

    @app.get("/api/v1/signal/full")
    def get_latest_full_signal(
        x_api_key: Optional[str] = Header(default=None),
        api_key: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        _verify_key(x_api_key, api_key)
        payload = store.get_latest_signal_dict()
        if payload is None:
            raise HTTPException(status_code=404, detail="No signal generated yet")
        return payload

    @app.get("/api/v1/signals/history")
    def get_signal_history(
        limit: int = Query(default=20, ge=1, le=200),
        x_api_key: Optional[str] = Header(default=None),
        api_key: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        _verify_key(x_api_key, api_key)
        return {"items": store.get_history(limit=limit)}

    @app.post("/api/v1/scan")
    def trigger_scan(
        x_api_key: Optional[str] = Header(default=None),
        api_key: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        _verify_key(x_api_key, api_key)
        if scan_callback is None:
            raise HTTPException(status_code=503, detail="Scan callback not configured")
        signal = scan_callback()
        return signal.to_mt5_payload()

    @app.post("/api/v1/execution")
    def report_execution(
        report: ExecutionReport,
        x_api_key: Optional[str] = Header(default=None),
        api_key: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        _verify_key(x_api_key, api_key)
        store.record_execution(report.model_dump())
        return {"status": "recorded", "signal_id": report.signal_id}

    return app
