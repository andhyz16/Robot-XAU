"""Robot 3: Intermarket & Macro Correlation Robot (DXY, US10Y, Silver, VIX)."""

from __future__ import annotations

from typing import Dict

import numpy as np
import pandas as pd

from core.indicators import ema, rsi
from core.models import MarketContext, RobotVote
from robots.base import BaseRobot


# Expected correlation sign with Gold (XAUUSD) and relative weight
CORRELATION_CONFIG = {
    "DXY": (-1.0, 0.42),    # US Dollar Index falling -> Bullish Gold
    "US10Y": (-1.0, 0.30),  # US 10Y Treasury Yield falling -> Bullish Gold
    "XAG": (+1.0, 0.16),    # Silver rising -> confirms precious-metals rally
    "VIX": (+1.0, 0.12),    # Market fear rising -> safe-haven bid for Gold
}


class IntermarketRobot(BaseRobot):
    """Analyzes intermarket drivers correlated with Gold."""

    name = "intermarket"
    display_name = "Robot Intermarket (DXY/Yield)"

    def _asset_momentum(self, df: pd.DataFrame) -> float:
        close = df["close"]
        e9 = float(ema(close, 9).iloc[-1])
        e21 = float(ema(close, 21).iloc[-1])
        last_c = float(close.iloc[-1])
        ret_6 = float((last_c / close.iloc[-min(7, len(close))]) - 1.0)
        ret_24 = float((last_c / close.iloc[-min(25, len(close))]) - 1.0)
        r = float(rsi(close, 14).iloc[-1])

        ema_signal = 0.5 if e9 > e21 else -0.5
        ret_signal = float(np.tanh((ret_6 * 120.0) + (ret_24 * 60.0)))
        rsi_signal = float(np.clip((r - 50.0) / 25.0, -1.0, 1.0))

        return float(np.clip(0.40 * ema_signal + 0.40 * ret_signal + 0.20 * rsi_signal, -1.0, 1.0))

    def analyze(self, context: MarketContext) -> RobotVote:
        if not context.intermarket:
            return self.build_vote(
                score=0.0,
                strength=0.25,
                available=False,
                summary="Data intermarket (DXY/US10Y/VIX) tidak tersedia.",
            )

        weighted_gold_score = 0.0
        total_weight = 0.0
        details: Dict[str, object] = {}
        notes = []

        for asset, (gold_sign, weight) in CORRELATION_CONFIG.items():
            df = context.intermarket.get(asset)
            if df is None or len(df) < 20:
                continue
            mom = self._asset_momentum(df)
            gold_impact = float(np.clip(mom * gold_sign, -1.0, 1.0))
            weighted_gold_score += gold_impact * weight
            total_weight += weight

            last_price = round(float(df["close"].iloc[-1]), 3)
            pct_24 = round(((float(df["close"].iloc[-1]) / float(df["close"].iloc[-min(24, len(df))])) - 1.0) * 100.0, 2)
            details[asset] = {
                "price": last_price,
                "change_24b_pct": pct_24,
                "asset_momentum": round(mom, 3),
                "gold_impact": round(gold_impact, 3),
            }
            trend_lbl = "naik" if mom > 0.1 else ("turun" if mom < -0.1 else "datar")
            notes.append(f"{asset} {trend_lbl} ({pct_24:+.2f}%)")

        if total_weight == 0.0:
            return self.build_vote(
                score=0.0,
                strength=0.25,
                available=False,
                summary="Data intermarket tidak memadai untuk kalkulasi korelasi.",
            )

        score = float(np.clip(weighted_gold_score / total_weight, -1.0, 1.0))
        strength = min(1.0, 0.55 + 0.45 * total_weight)
        summary = " | ".join(notes[:4])
        return self.build_vote(score=score, strength=strength, summary=summary, details=details)
