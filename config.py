"""Centralized configuration for Gold AI Multi-Robot Trading System."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _env_bool(key: str, default: bool) -> bool:
    raw = os.getenv(key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_float(key: str, default: float) -> float:
    raw = os.getenv(key)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(key: str, default: int) -> int:
    raw = os.getenv(key)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def detect_mt5_common_files_dir() -> Path:
    """Detect MetaTrader 5 Terminal Common\\Files folder on Windows."""
    explicit = os.getenv("MT5_COMMON_FILES_DIR", "").strip()
    if explicit:
        return Path(explicit)

    appdata = os.getenv("APPDATA", "")
    if appdata:
        candidate = Path(appdata) / "MetaQuotes" / "Terminal" / "Common" / "Files"
        if candidate.exists():
            return candidate
    return BASE_DIR / "artifacts" / "mt5_common"


@dataclass
class TradingConfig:
    symbol: str = field(default_factory=lambda: os.getenv("GOLD_SYMBOL", "XAUUSD"))
    mt5_symbol_aliases: List[str] = field(
        default_factory=lambda: [
            s.strip()
            for s in os.getenv(
                "MT5_SYMBOL_ALIASES",
                "XAUUSD,XAUUSD.vx,XAUUSDm,XAUUSD.a,XAUUSDc,XAUUSD.pro,GOLD,GOLDm",
            ).split(",")
            if s.strip()
        ]
    )
    primary_tf: str = field(default_factory=lambda: os.getenv("PRIMARY_TIMEFRAME", "M15"))
    trend_tf: str = field(default_factory=lambda: os.getenv("TREND_TIMEFRAME", "H1"))
    confirm_tf: str = field(default_factory=lambda: os.getenv("CONFIRMATION_TIMEFRAME", "H4"))
    scan_interval_seconds: int = field(default_factory=lambda: _env_int("SCAN_INTERVAL_SECONDS", 300))

    # Confidence & Risk Settings
    min_signal_confidence: float = field(default_factory=lambda: _env_float("MIN_SIGNAL_CONFIDENCE", 65.0))
    auto_trade_min_confidence: float = field(default_factory=lambda: _env_float("AUTO_TRADE_MIN_CONFIDENCE", 72.0))
    min_risk_reward: float = field(default_factory=lambda: _env_float("MIN_RISK_REWARD", 1.5))
    atr_sl_multiplier: float = field(default_factory=lambda: _env_float("ATR_SL_MULTIPLIER", 1.5))
    tp1_rr: float = field(default_factory=lambda: _env_float("TP1_RR", 1.2))
    tp2_rr: float = field(default_factory=lambda: _env_float("TP2_RR", 2.0))
    tp3_rr: float = field(default_factory=lambda: _env_float("TP3_RR", 3.2))
    news_blackout_minutes: int = field(default_factory=lambda: _env_int("NEWS_BLACKOUT_MINUTES", 30))

    # Robot Base Weights (7 voting robots sum = 1.00; performance_auditor = 0.00 advisory coach)
    robot_weights: Dict[str, float] = field(
        default_factory=lambda: {
            "technical": 0.24,
            "neural_network": 0.23,
            "smc_liquidity": 0.15,
            "intermarket": 0.13,
            "fundamental": 0.10,
            "sentiment": 0.08,
            "volatility_session": 0.07,
            "performance_auditor": 0.00,
        }
    )

    # MT5 Configuration
    mt5_enabled: bool = field(default_factory=lambda: _env_bool("MT5_ENABLED", True))
    mt5_terminal_path: str = field(default_factory=lambda: os.getenv("MT5_TERMINAL_PATH", "").strip())
    mt5_login: str = field(default_factory=lambda: os.getenv("MT5_LOGIN", "").strip())
    mt5_password: str = field(default_factory=lambda: os.getenv("MT5_PASSWORD", "").strip())
    mt5_server: str = field(default_factory=lambda: os.getenv("MT5_SERVER", "").strip())
    mt5_common_files_dir: Path = field(default_factory=detect_mt5_common_files_dir)

    # Telegram Configuration
    telegram_enabled: bool = field(default_factory=lambda: _env_bool("TELEGRAM_ENABLED", False))
    telegram_bot_token: str = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", "").strip())
    telegram_chat_id: str = field(default_factory=lambda: os.getenv("TELEGRAM_CHAT_ID", "").strip())
    telegram_cooldown_minutes: int = field(default_factory=lambda: _env_int("TELEGRAM_COOLDOWN_MINUTES", 15))
    telegram_send_wait_signals: bool = field(default_factory=lambda: _env_bool("TELEGRAM_SEND_WAIT_SIGNALS", False))

    # Bridge Server Configuration
    bridge_host: str = field(default_factory=lambda: os.getenv("BRIDGE_HOST", "127.0.0.1"))
    bridge_port: int = field(default_factory=lambda: _env_int("BRIDGE_PORT", 8787))
    bridge_api_key: str = field(default_factory=lambda: os.getenv("BRIDGE_API_KEY", "gold-ai-local-secret-change-me"))

    # Neural Network Configuration
    nn_model_path: Path = field(
        default_factory=lambda: BASE_DIR / os.getenv("NN_MODEL_PATH", "artifacts/models/gold_hybrid_nn.pt")
    )
    nn_sequence_length: int = field(default_factory=lambda: _env_int("NN_SEQUENCE_LENGTH", 32))
    nn_device: str = field(default_factory=lambda: os.getenv("NN_DEVICE", "cpu"))

    # General Data & Storage
    use_public_fallback: bool = field(default_factory=lambda: _env_bool("USE_PUBLIC_FALLBACK", True))
    database_path: Path = field(
        default_factory=lambda: BASE_DIR / os.getenv("DATABASE_PATH", "artifacts/signals.db")
    )
    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO"))

    def ensure_directories(self) -> None:
        self.nn_model_path.parent.mkdir(parents=True, exist_ok=True)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        (BASE_DIR / "artifacts" / "signals").mkdir(parents=True, exist_ok=True)
        try:
            self.mt5_common_files_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass


def load_config() -> TradingConfig:
    cfg = TradingConfig()
    cfg.ensure_directories()
    return cfg
