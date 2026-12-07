"""Robot 1: Multi-Timeframe Technical & Price Action Analysis Robot."""

from __future__ import annotations

from typing import Dict, Tuple

import numpy as np
import pandas as pd

from core.indicators import (
    detect_candlestick_signal,
    detect_market_structure,
    detect_swing_levels,
    enrich_dataframe,
)
from core.models import MarketContext, RobotVote
from robots.base import BaseRobot


class TechnicalRobot(BaseRobot):
    """Analyzes multi-timeframe trend, momentum, oscillators, and market structure."""

    name = "technical"
    display_name = "Robot Teknikal (MTF)"

    def _score_single_tf(self, df: pd.DataFrame) -> Tuple[float, Dict[str, object]]:
        enriched = enrich_dataframe(df)
        last = enriched.iloc[-1]
        prev = enriched.iloc[-2]

        close = float(last["close"])
        ema9 = float(last["ema_9"])
        ema21 = float(last["ema_21"])
        ema50 = float(last["ema_50"])
        ema200 = float(last["ema_200"])

        # 1. EMA Trend Stack (-1 .. +1)
        ema_pts = 0.0
        ema_pts += 0.28 if ema9 > ema21 else -0.28
        ema_pts += 0.28 if ema21 > ema50 else -0.28
        ema_pts += 0.24 if close > ema50 else -0.24
        ema_pts += 0.20 if close > ema200 else -0.20

        # 2. MACD Momentum (-1 .. +1)
        macd_h = float(last["macd_hist"])
        prev_h = float(prev["macd_hist"])
        macd_l = float(last["macd"])
        macd_s = float(last["macd_signal"])
        macd_score = 0.0
        macd_score += 0.50 if macd_l > macd_s else -0.50
        macd_score += 0.30 if macd_h > 0 else -0.30
        macd_score += 0.20 if macd_h > prev_h else -0.20

        # 3. RSI Regime + Exhaustion Protection (-1 .. +1)
        rsi_val = float(last["rsi_14"])
        if 52.0 <= rsi_val <= 68.0:
            rsi_score = 0.70
        elif 32.0 <= rsi_val <= 48.0:
            rsi_score = -0.70
        elif rsi_val > 76.0:
            rsi_score = -0.35  # Overbought pullback risk
        elif rsi_val < 24.0:
            rsi_score = 0.35   # Oversold bounce potential
        elif rsi_val > 68.0:
            rsi_score = 0.30
        elif rsi_val < 32.0:
            rsi_score = -0.30
        else:
            rsi_score = (rsi_val - 50.0) / 25.0

        # 4. ADX & Directional Index (-1 .. +1)
        adx_val = float(last["adx_14"])
        pdi = float(last["plus_di"])
        mdi = float(last["minus_di"])
        di_diff = (pdi - mdi) / max(pdi + mdi, 1.0)
        trend_amp = min(1.0, max(0.35, adx_val / 30.0))
        adx_score = float(np.clip(di_diff * 1.4 * trend_amp, -1.0, 1.0))

        # 5. Stochastic & Bollinger Position (-1 .. +1)
        stoch_k = float(last["stoch_k"])
        stoch_d = float(last["stoch_d"])
        bb_pos = float(last["bb_pos"])
        osc_score = 0.0
        if stoch_k > stoch_d and stoch_k < 82.0:
            osc_score += 0.55
        elif stoch_k < stoch_d and stoch_k > 18.0:
            osc_score -= 0.55
        if bb_pos > 0.55 and bb_pos < 0.92:
            osc_score += 0.25
        elif bb_pos < 0.45 and bb_pos > 0.08:
            osc_score -= 0.25

        # 6. Market Structure & Candlestick Pattern
        struct = detect_market_structure(enriched, lookback=32)
        candle = detect_candlestick_signal(enriched)
        support, resistance = detect_swing_levels(enriched, lookback=45)

        total_score = (
            0.30 * ema_pts
            + 0.20 * macd_score
            + 0.14 * rsi_score
            + 0.14 * adx_score
            + 0.08 * osc_score
            + 0.10 * float(struct["score"])
            + 0.04 * float(candle["score"])
        )
        total_score = float(np.clip(total_score, -1.0, 1.0))

        meta = {
            "score": round(total_score, 3),
            "rsi_14": round(rsi_val, 1),
            "adx_14": round(adx_val, 1),
            "ema_trend": "BULL" if ema_pts > 0.15 else ("BEAR" if ema_pts < -0.15 else "FLAT"),
            "structure": struct["structure"],
            "candle_pattern": candle["pattern"],
            "support": support,
            "resistance": resistance,
            "atr_14": round(float(last["atr_14"]), 2),
        }
        return total_score, meta

    def analyze(self, context: MarketContext) -> RobotVote:
        tf_weights = [
            (context.primary_tf, 0.35),
            (context.trend_tf, 0.40),
            (context.confirm_tf, 0.25),
        ]

        weighted_sum = 0.0
        weight_total = 0.0
        tf_scores = []
        details: Dict[str, object] = {}

        for tf, w in tf_weights:
            df = context.candles.get(tf)
            if df is None or len(df) < 40:
                continue
            sc, meta = self._score_single_tf(df)
            weighted_sum += sc * w
            weight_total += w
            tf_scores.append(sc)
            details[tf] = meta

        if weight_total == 0.0:
            return self.build_vote(
                score=0.0,
                strength=0.2,
                available=False,
                summary="Data candle teknikal tidak mencukupi.",
            )

        composite = weighted_sum / weight_total

        primary_score = details.get(context.primary_tf, {}).get("score", 0.0) if isinstance(details.get(context.primary_tf), dict) else 0.0

        # Multi-timeframe confluence boost or conflict damping
        all_bull = all(s > 0.15 for s in tf_scores)
        all_bear = all(s < -0.15 for s in tf_scores)
        if len(tf_scores) >= 2 and (all_bull or all_bear):
            composite = float(np.clip(composite * 1.18, -1.0, 1.0))
            confluence_note = "Selaras penuh antar-timeframe"
            strength = 1.0
        elif primary_score < -0.22 and composite > 0.0:
            # Primary TF (e.g. M5) is actively dumping while lagging H1/M15 EMAs still look bullish
            composite *= 0.30
            confluence_note = "M5 sedang koreksi turun (tahan BUY, tunggu reversal selesai)"
            strength = 0.55
        elif primary_score > 0.22 and composite < 0.0:
            # Primary TF (e.g. M5) is actively spiking up while lagging H1/M15 EMAs still look bearish
            composite *= 0.30
            confluence_note = "M5 sedang rebound naik (tahan SELL, tunggu koreksi selesai)"
            strength = 0.55
        elif len(tf_scores) >= 2 and (max(tf_scores) > 0.20 and min(tf_scores) < -0.20):
            composite *= 0.72
            confluence_note = "Ada konflik arah antar-timeframe"
            strength = 0.70
        else:
            confluence_note = "Konfluensi moderat"
            strength = 0.85

        primary_meta = details.get(context.primary_tf, {})
        trend_meta = details.get(context.trend_tf, {})
        summary = (
            f"{confluence_note} | {context.primary_tf}: {primary_meta.get('ema_trend', '?')} "
            f"(RSI {primary_meta.get('rsi_14', '?')}, ADX {primary_meta.get('adx_14', '?')}), "
            f"{context.trend_tf}: {trend_meta.get('ema_trend', '?')} ({trend_meta.get('structure', '')})"
        )
        details["confluence"] = confluence_note
        return self.build_vote(score=composite, strength=strength, summary=summary, details=details)
