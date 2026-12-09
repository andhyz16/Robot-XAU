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
    trading_mode: str = field(default_factory=lambda: os.getenv("TRADING_MODE", "scalping").strip().lower())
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
    primary_tf: str = field(default_factory=lambda: os.getenv("PRIMARY_TIMEFRAME", "M5"))
    trend_tf: str = field(default_factory=lambda: os.getenv("TREND_TIMEFRAME", "M15"))
    confirm_tf: str = field(default_factory=lambda: os.getenv("CONFIRMATION_TIMEFRAME", "H1"))
    scan_interval_seconds: int = field(default_factory=lambda: _env_int("SCAN_INTERVAL_SECONDS", 60))

    # Confidence & Risk Settings (Sniper >= 70% default for Auto-Trade & Telegram)
    min_signal_confidence: float = field(default_factory=lambda: _env_float("MIN_SIGNAL_CONFIDENCE", 55.0))
    auto_trade_min_confidence: float = field(default_factory=lambda: _env_float("AUTO_TRADE_MIN_CONFIDENCE", 70.0))
    require_user_approval: bool = field(default_factory=lambda: _env_bool("REQUIRE_USER_APPROVAL", True))
    sniper_min_agreeing_robots: int = field(default_factory=lambda: _env_int("SNIPER_MIN_AGREEING_ROBOTS", 2))
    sniper_min_agreeing_weight: float = field(default_factory=lambda: _env_float("SNIPER_MIN_AGREEING_WEIGHT", 0.30))
    min_risk_reward: float = field(default_factory=lambda: _env_float("MIN_RISK_REWARD", 1.2))
    atr_sl_multiplier: float = field(default_factory=lambda: _env_float("ATR_SL_MULTIPLIER", 1.25))
    tp1_rr: float = field(default_factory=lambda: _env_float("TP1_RR", 1.0))
    tp2_rr: float = field(default_factory=lambda: _env_float("TP2_RR", 1.6))
    tp3_rr: float = field(default_factory=lambda: _env_float("TP3_RR", 2.4))
    news_blackout_minutes: int = field(default_factory=lambda: _env_int("NEWS_BLACKOUT_MINUTES", 30))
    allow_24h_trading: bool = field(default_factory=lambda: _env_bool("ALLOW_24H_TRADING", True))

    def apply_trading_mode(self, mode: str) -> str:
        """Apply preset timeframes, scan speed, and SL/TP geometry for scalping or intraday."""
        m = mode.strip().lower()
        if m == "scalping":
            self.trading_mode = "scalping"
            self.primary_tf = "M5"
            self.trend_tf = "M15"
            self.confirm_tf = "H1"
            self.scan_interval_seconds = 60
            self.min_signal_confidence = 55.0
            self.auto_trade_min_confidence = 70.0
            self.min_risk_reward = 1.2
            self.atr_sl_multiplier = 1.25
            self.tp1_rr = 1.0
            self.tp2_rr = 1.6
            self.tp3_rr = 2.4
        else:
            self.trading_mode = "intraday"
            self.primary_tf = "M15"
            self.trend_tf = "H1"
            self.confirm_tf = "H4"
            self.scan_interval_seconds = 300
            self.min_signal_confidence = 60.0
            self.auto_trade_min_confidence = 70.0
            self.min_risk_reward = 1.5
            self.atr_sl_multiplier = 1.5
            self.tp1_rr = 1.2
            self.tp2_rr = 2.0
            self.tp3_rr = 3.2
        return self.trading_mode

    # Robot Base Weights (8 voting robots sum = 1.00; performance_auditor = 0.00 advisory coach)
    robot_weights: Dict[str, float] = field(
        default_factory=lambda: {
            "technical": 0.25,
            "sr_price_action": 0.20,
            "neural_network": 0.18,
            "smc_liquidity": 0.13,
            "intermarket": 0.09,
            "fundamental": 0.07,
            "volatility_session": 0.05,
            "sentiment": 0.03,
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
    telegram_min_confidence: float = field(default_factory=lambda: _env_float("TELEGRAM_MIN_CONFIDENCE", 70.0))
    telegram_silent_while_in_trade: bool = field(default_factory=lambda: _env_bool("TELEGRAM_SILENT_WHILE_IN_TRADE", True))

    # Bridge Server Configuration
    bridge_host: str = field(default_factory=lambda: os.getenv("BRIDGE_HOST", "127.0.0.1"))
    bridge_port: int = field(default_factory=lambda: _env_int("BRIDGE_PORT", 8787))
    bridge_api_key: str = field(default_factory=lambda: os.getenv("BRIDGE_API_KEY", "gold-ai-local-secret-change-me"))

    # Neural Network & Smart Auto-Retrain Configuration
    nn_model_path: Path = field(
        default_factory=lambda: BASE_DIR / os.getenv("NN_MODEL_PATH", "artifacts/models/gold_hybrid_nn.pt")
    )
    nn_sequence_length: int = field(default_factory=lambda: _env_int("NN_SEQUENCE_LENGTH", 32))
    nn_device: str = field(default_factory=lambda: os.getenv("NN_DEVICE", "cpu"))
    auto_retrain_enabled: bool = field(default_factory=lambda: _env_bool("AUTO_RETRAIN_ENABLED", True))
    auto_retrain_interval_hours: float = field(default_factory=lambda: _env_float("AUTO_RETRAIN_INTERVAL_HOURS", 24.0))
    auto_retrain_bars: int = field(default_factory=lambda: _env_int("AUTO_RETRAIN_BARS", 6000))
    auto_retrain_epochs: int = field(default_factory=lambda: _env_int("AUTO_RETRAIN_EPOCHS", 24))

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
