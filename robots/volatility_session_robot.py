"""Robot 5: Volatility, Market Regime & Trading Session Quality Robot."""

from __future__ import annotations

import numpy as np

from core.indicators import enrich_dataframe
from core.models import MarketContext, RobotVote
from robots.base import BaseRobot


class VolatilitySessionRobot(BaseRobot):
    """Evaluates Gold trading session liquidity, volatility regime, and breakout expansion."""

    name = "volatility_session"
    display_name = "Robot Volatilitas & Sesi"

    def _classify_session(self, hour_utc: int):
        if 12 <= hour_utc < 16:
            return "LONDON_NY_OVERLAP", 1.0, False
        if 7 <= hour_utc < 12:
            return "LONDON", 0.90, False
        if 16 <= hour_utc < 21:
            return "NEW_YORK", 0.85, False
        if 0 <= hour_utc < 7:
            return "ASIAN", 0.65, False
        return "ROLLOVER_LOW_LIQUIDITY", 0.35, True

    def analyze(self, context: MarketContext) -> RobotVote:
        df = context.candles.get(context.primary_tf)
        if df is None or len(df) < 40:
            return self.build_vote(
                score=0.0,
                strength=0.25,
                available=False,
                summary="Data volatilitas tidak cukup.",
            )

        enriched = enrich_dataframe(df)
        last = enriched.iloc[-1]
        atr_now = float(last["atr_14"])
        atr_avg = float(enriched["atr_14"].tail(50).mean())
        atr_ratio = atr_now / max(atr_avg, 1e-6)

        bb_width = float(last["bb_width"])
        bb_width_avg = float(enriched["bb_width"].tail(50).mean())
        squeeze = bb_width < (bb_width_avg * 0.72)

        hour_utc = context.timestamp_utc.hour
        session_name, session_quality, is_rollover = self._classify_session(hour_utc)

        # Directional bias from volatility breakout / momentum impulse
        ret_3 = float(last["ret_3"])
        body = float(last["body_ratio"])
        vol_ratio = float(last["vol_ratio"])

        impulse = float(np.tanh(ret_3 * 220.0) * 0.65 + body * 0.35)
        if vol_ratio > 1.25:
            impulse *= 1.15
        if squeeze:
            # In a squeeze, avoid over-committing until expansion occurs
            impulse *= 0.45

        score = float(np.clip(impulse * session_quality, -1.0, 1.0))

        veto = False
        veto_reason = ""
        if is_rollover and not self.config.allow_24h_trading:
            veto = True
            veto_reason = "Jam rollover pasar (21:00-23:59 UTC): spread melebar & likuiditas rendah"
        elif atr_ratio > 2.8:
            veto = True
            veto_reason = f"Volatilitas ekstrem (ATR {atr_ratio:.1f}x rata-rata): risiko slippage tinggi"

        regime = "SQUEEZE" if squeeze else ("HIGH_VOL" if atr_ratio > 1.4 else "NORMAL_VOL")
        summary = (
            f"Sesi {session_name} | Rezim {regime} (ATR {atr_now:.2f}, {atr_ratio:.2f}x avg) "
            f"| Spread {context.spread_points:.0f} pts"
        )

        return self.build_vote(
            score=score,
            strength=session_quality,
            available=True,
            veto_trade=veto,
            veto_reason=veto_reason,
            summary=summary,
            details={
                "session": session_name,
                "session_quality": session_quality,
                "regime": regime,
                "atr_14": round(atr_now, 2),
                "atr_ratio": round(atr_ratio, 2),
                "bb_squeeze": squeeze,
                "vol_ratio": round(vol_ratio, 2),
                "spread_points": context.spread_points,
            },
        )
