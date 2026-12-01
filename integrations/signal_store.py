"""Persistent SQLite storage and atomic MT5 Common\\Files JSON synchronization."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional

from config import BASE_DIR, TradingConfig
from core.models import TradeSignal

logger = logging.getLogger(__name__)


class SignalStore:
    """Stores full signal history in SQLite and exports latest signal for MT5 EA."""

    def __init__(self, config: TradingConfig):
        self.config = config
        self.db_path = config.database_path
        self.local_latest_json = BASE_DIR / "artifacts" / "signals" / "latest_signal.json"
        self.mt5_signal_file = config.mt5_common_files_dir / "gold_ai_signal.json"
        self._init_db()

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS signals (
                    signal_id TEXT PRIMARY KEY,
                    timestamp_utc TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    buy_confidence REAL NOT NULL,
                    sell_confidence REAL NOT NULL,
                    neutral_confidence REAL NOT NULL,
                    final_confidence REAL NOT NULL,
                    auto_trade_allowed INTEGER NOT NULL,
                    current_price REAL NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS executions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    signal_id TEXT NOT NULL,
                    received_utc TEXT NOT NULL,
                    ticket INTEGER,
                    status TEXT NOT NULL,
                    action TEXT,
                    volume REAL,
                    fill_price REAL,
                    sl REAL,
                    tp REAL,
                    message TEXT
                )
                """
            )
            conn.commit()

    def _atomic_write_json(self, path: Path, payload: Dict[str, Any]) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            logger.warning("Failed writing JSON file %s: %s", path, exc)

    def save_signal(self, signal: TradeSignal) -> None:
        full_dict = signal.to_dict()
        mt5_dict = signal.to_mt5_payload()

        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO signals (
                    signal_id, timestamp_utc, symbol, timeframe, decision,
                    buy_confidence, sell_confidence, neutral_confidence,
                    final_confidence, auto_trade_allowed, current_price, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    signal.signal_id,
                    signal.timestamp_utc,
                    signal.symbol,
                    signal.timeframe,
                    signal.decision.value,
                    signal.buy_confidence,
                    signal.sell_confidence,
                    signal.neutral_confidence,
                    signal.final_confidence,
                    1 if signal.auto_trade_allowed else 0,
                    signal.current_price,
                    json.dumps(full_dict, ensure_ascii=False),
                ),
            )
            conn.commit()

        # Write full signal locally and flat signal to MT5 Common\Files
        self._atomic_write_json(self.local_latest_json, full_dict)
        self._atomic_write_json(self.mt5_signal_file, mt5_dict)

    def get_latest_signal_dict(self) -> Optional[Dict[str, Any]]:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT payload_json FROM signals ORDER BY timestamp_utc DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        return json.loads(row[0])

    def get_latest_mt5_payload(self) -> Optional[Dict[str, Any]]:
        if self.mt5_signal_file.exists():
            try:
                return json.loads(self.mt5_signal_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        return None

    def get_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT payload_json FROM signals ORDER BY timestamp_utc DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def record_execution(self, data: Dict[str, Any]) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO executions (
                    signal_id, received_utc, ticket, status, action,
                    volume, fill_price, sl, tp, message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(data.get("signal_id", "")),
                    datetime.now(timezone.utc).isoformat(),
                    int(data.get("ticket", 0) or 0),
                    str(data.get("status", "UNKNOWN")),
                    str(data.get("action", "")),
                    float(data.get("volume", 0.0) or 0.0),
                    float(data.get("fill_price", 0.0) or 0.0),
                    float(data.get("sl", 0.0) or 0.0),
                    float(data.get("tp", 0.0) or 0.0),
                    str(data.get("message", "")),
                ),
            )
            conn.commit()
