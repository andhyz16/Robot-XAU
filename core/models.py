"""Core domain models for the Gold AI Multi-Robot Trading System."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
import uuid

import pandas as pd


class Direction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    WAIT = "WAIT"


@dataclass
class RobotVote:
    """Standardized output produced by every analysis robot."""

    robot_name: str
    display_name: str
    direction: Direction
    buy_prob: float          # 0.0 .. 1.0
    sell_prob: float         # 0.0 .. 1.0
    neutral_prob: float      # 0.0 .. 1.0
    confidence: float        # 0.0 .. 100.0
    score: float             # -1.0 (strong sell) .. +1.0 (strong buy)
    available: bool = True
    veto_trade: bool = False
    veto_reason: str = ""
    summary: str = ""
    details: Dict[str, Any] = field(default_factory=dict)

    def normalized(self) -> "RobotVote":
        total = max(self.buy_prob + self.sell_prob + self.neutral_prob, 1e-9)
        self.buy_prob = round(max(0.0, self.buy_prob) / total, 4)
        self.sell_prob = round(max(0.0, self.sell_prob) / total, 4)
        self.neutral_prob = round(max(0.0, 1.0 - self.buy_prob - self.sell_prob), 4)
        self.score = round(max(-1.0, min(1.0, self.score)), 4)
        self.confidence = round(max(0.0, min(100.0, self.confidence)), 2)
        return self

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["direction"] = self.direction.value
        return data


@dataclass
class RiskLevels:
    """Dynamic trade levels computed from ATR and market structure."""

    entry: float
    stop_loss: float
    tp1: float
    tp2: float
    tp3: float
    sl_distance: float
    tp1_rr: float
    tp2_rr: float
    tp3_rr: float
    atr_value: float
    support_level: float
    resistance_level: float
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class MarketContext:
    """Container holding multi-timeframe Gold data and intermarket data."""

    symbol: str
    resolved_symbol: str
    timestamp_utc: datetime
    data_source: str
    primary_tf: str
    trend_tf: str
    confirm_tf: str
    candles: Dict[str, pd.DataFrame]
    bid: float
    ask: float
    spread_points: float
    intermarket: Dict[str, pd.DataFrame] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def mid_price(self) -> float:
        return round((self.bid + self.ask) / 2.0, 2)


@dataclass
class TradeSignal:
    """Final aggregated trading decision sent to Telegram and MT5 EA."""

    signal_id: str
    timestamp_utc: str
    epoch_utc: int
    symbol: str
    timeframe: str
    decision: Direction
    buy_confidence: float       # 0 .. 100 %
    sell_confidence: float      # 0 .. 100 %
    neutral_confidence: float   # 0 .. 100 %
    final_confidence: float     # 0 .. 100 %
    composite_score: float      # -1.0 .. +1.0
    auto_trade_allowed: bool
    blocked_reason: str
    data_source: str
    current_price: float
    spread_points: float
    risk_levels: Optional[RiskLevels]
    votes: List[RobotVote]
    summary_text: str

    @staticmethod
    def new_id() -> str:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        short = uuid.uuid4().hex[:6].upper()
        return f"XAU-{ts}-{short}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "timestamp_utc": self.timestamp_utc,
            "epoch_utc": self.epoch_utc,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "decision": self.decision.value,
            "buy_confidence": round(self.buy_confidence, 2),
            "sell_confidence": round(self.sell_confidence, 2),
            "neutral_confidence": round(self.neutral_confidence, 2),
            "final_confidence": round(self.final_confidence, 2),
            "composite_score": round(self.composite_score, 4),
            "auto_trade_allowed": self.auto_trade_allowed,
            "blocked_reason": self.blocked_reason,
            "data_source": self.data_source,
            "current_price": round(self.current_price, 2),
            "spread_points": round(self.spread_points, 1),
            "risk_levels": self.risk_levels.to_dict() if self.risk_levels else None,
            "votes": [v.to_dict() for v in self.votes],
            "summary_text": self.summary_text,
        }

    def to_mt5_payload(self) -> Dict[str, Any]:
        """Flat JSON payload optimized for fast, zero-dependency parsing inside MQL5."""
        rl = self.risk_levels
        vote_map = {v.robot_name: v for v in self.votes}

        def _robot_score(name: str) -> float:
            v = vote_map.get(name)
            return round(v.score * 100.0, 1) if v and v.available else 0.0

        def _robot_dir(name: str) -> str:
            v = vote_map.get(name)
            return v.direction.value if v and v.available else "NA"

        return {
            "signal_id": self.signal_id,
            "timestamp_utc": self.timestamp_utc,
            "epoch_utc": self.epoch_utc,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "decision": self.decision.value,
            "buy_confidence": round(self.buy_confidence, 2),
            "sell_confidence": round(self.sell_confidence, 2),
            "neutral_confidence": round(self.neutral_confidence, 2),
            "final_confidence": round(self.final_confidence, 2),
            "auto_trade_allowed": 1 if self.auto_trade_allowed else 0,
            "blocked_reason": self.blocked_reason,
            "data_source": self.data_source,
            "price": round(self.current_price, 2),
            "entry": round(rl.entry, 2) if rl else 0.0,
            "sl": round(rl.stop_loss, 2) if rl else 0.0,
            "tp1": round(rl.tp1, 2) if rl else 0.0,
            "tp2": round(rl.tp2, 2) if rl else 0.0,
            "tp3": round(rl.tp3, 2) if rl else 0.0,
            "atr": round(rl.atr_value, 2) if rl else 0.0,
            "rr_tp2": round(rl.tp2_rr, 2) if rl else 0.0,
            "tech_dir": _robot_dir("technical"),
            "tech_score": _robot_score("technical"),
            "nn_dir": _robot_dir("neural_network"),
            "nn_score": _robot_score("neural_network"),
            "fund_dir": _robot_dir("fundamental"),
            "fund_score": _robot_score("fundamental"),
            "macro_dir": _robot_dir("intermarket"),
            "macro_score": _robot_score("intermarket"),
            "sent_dir": _robot_dir("sentiment"),
            "sent_score": _robot_score("sentiment"),
            "vol_dir": _robot_dir("volatility_session"),
            "vol_score": _robot_score("volatility_session"),
            "smc_dir": _robot_dir("smc_liquidity"),
            "smc_score": _robot_score("smc_liquidity"),
            "sr_dir": _robot_dir("sr_price_action"),
            "sr_score": _robot_score("sr_price_action"),
            "audit_dir": _robot_dir("performance_auditor"),
            "summary": self.summary_text[:220],
        }
