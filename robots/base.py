"""Base interface and shared probability calibration helpers for all robots."""

from __future__ import annotations

from abc import ABC, abstractmethod
import math
from typing import Any, Dict

from config import TradingConfig
from core.models import Direction, MarketContext, RobotVote


class BaseRobot(ABC):
    """Abstract base class for every specialized Gold analysis robot."""

    name: str = "base"
    display_name: str = "Base Robot"

    def __init__(self, config: TradingConfig):
        self.config = config

    @abstractmethod
    def analyze(self, context: MarketContext) -> RobotVote:
        """Analyze the market context and return a calibrated RobotVote."""

    def build_vote(
        self,
        score: float,
        strength: float = 1.0,
        summary: str = "",
        details: Dict[str, Any] | None = None,
        available: bool = True,
        veto_trade: bool = False,
        veto_reason: str = "",
    ) -> RobotVote:
        """Convert a continuous directional score (-1..+1) into calibrated BUY/SELL/NEUTRAL probabilities."""
        clipped = max(-1.0, min(1.0, float(score)))
        strength = max(0.15, min(1.0, float(strength)))

        # Temperature-controlled logistic mapping for smooth, realistic probabilities
        abs_s = abs(clipped) * strength
        neutral_prob = max(0.08, min(0.84, math.exp(-2.3 * abs_s)))
        directional_mass = 1.0 - neutral_prob

        # Split directional mass asymmetrically based on sign & magnitude
        buy_share = 1.0 / (1.0 + math.exp(-4.2 * clipped))
        buy_prob = directional_mass * buy_share
        sell_prob = directional_mass * (1.0 - buy_share)

        if abs(clipped) < 0.12 or (buy_prob < 0.42 and sell_prob < 0.42):
            direction = Direction.WAIT
            confidence = neutral_prob * 100.0
        elif buy_prob >= sell_prob:
            direction = Direction.BUY
            confidence = buy_prob * 100.0
        else:
            direction = Direction.SELL
            confidence = sell_prob * 100.0

        return RobotVote(
            robot_name=self.name,
            display_name=self.display_name,
            direction=direction,
            buy_prob=buy_prob,
            sell_prob=sell_prob,
            neutral_prob=neutral_prob,
            confidence=confidence,
            score=clipped,
            available=available,
            veto_trade=veto_trade,
            veto_reason=veto_reason,
            summary=summary,
            details=details or {},
        ).normalized()
