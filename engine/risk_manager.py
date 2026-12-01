"""Dynamic Entry, Stop Loss, and Multi-Target Take Profit calculator for XAUUSD."""

from __future__ import annotations

from typing import Optional

from config import TradingConfig
from core.indicators import atr, detect_swing_levels
from core.models import Direction, MarketContext, RiskLevels


class RiskManager:
    """Computes volatility- and market-structure-aware SL and TP1/TP2/TP3 levels."""

    def __init__(self, config: TradingConfig):
        self.config = config

    def compute_levels(self, context: MarketContext, direction: Direction) -> Optional[RiskLevels]:
        primary_df = context.candles.get(context.primary_tf)
        trend_df = context.candles.get(context.trend_tf)
        if primary_df is None or len(primary_df) < 25:
            return None

        atr_primary = float(atr(primary_df, 14).iloc[-1])
        atr_trend = float(atr(trend_df, 14).iloc[-1]) if (trend_df is not None and len(trend_df) >= 20) else atr_primary * 1.4
        # Blend primary ATR with scaled trend ATR for crisp scalping/intraday stop placement
        if self.config.trading_mode == "scalping":
            blended_atr = max(0.8, 0.78 * atr_primary + 0.22 * (atr_trend * 0.55))
            min_sl = max(1.2, blended_atr * 0.90)
            max_sl = max(3.5, blended_atr * 2.10)
        else:
            blended_atr = max(1.0, 0.70 * atr_primary + 0.30 * (atr_trend * 0.55))
            min_sl = max(1.5, blended_atr * 1.0)
            max_sl = max(4.0, blended_atr * 2.5)

        support, resistance = detect_swing_levels(primary_df, lookback=45)
        base_sl_dist = blended_atr * self.config.atr_sl_multiplier

        if direction == Direction.BUY:
            entry = round(context.ask, 2)
            struct_dist = (entry - support) + (0.25 * blended_atr)
            if min_sl <= struct_dist <= max_sl:
                sl_dist = struct_dist
                notes = "SL mengikuti struktur Swing Low + buffer ATR"
            else:
                sl_dist = max(min_sl, min(max_sl, base_sl_dist))
                notes = "SL berbasis ATR intraday dinamis"

            stop_loss = round(entry - sl_dist, 2)
            tp1 = round(entry + sl_dist * self.config.tp1_rr, 2)
            tp2 = round(entry + sl_dist * self.config.tp2_rr, 2)
            tp3 = round(entry + sl_dist * self.config.tp3_rr, 2)

            # Slight tuck below strong nearby resistance if TP1 is just beyond it
            if resistance > entry + sl_dist * 0.9 and tp1 > resistance and (tp1 - resistance) < 0.4 * blended_atr:
                tp1 = round(resistance - 0.15 * blended_atr, 2)

        elif direction == Direction.SELL:
            entry = round(context.bid, 2)
            struct_dist = (resistance - entry) + (0.25 * blended_atr)
            if min_sl <= struct_dist <= max_sl:
                sl_dist = struct_dist
                notes = "SL mengikuti struktur Swing High + buffer ATR"
            else:
                sl_dist = max(min_sl, min(max_sl, base_sl_dist))
                notes = "SL berbasis ATR intraday dinamis"

            stop_loss = round(entry + sl_dist, 2)
            tp1 = round(entry - sl_dist * self.config.tp1_rr, 2)
            tp2 = round(entry - sl_dist * self.config.tp2_rr, 2)
            tp3 = round(entry - sl_dist * self.config.tp3_rr, 2)

            if support < entry - sl_dist * 0.9 and tp1 < support and (support - tp1) < 0.4 * blended_atr:
                tp1 = round(support + 0.15 * blended_atr, 2)

        else:
            # WAIT: return reference monitoring levels around current mid price
            entry = round(context.mid_price, 2)
            sl_dist = round(max(min_sl, min(max_sl, base_sl_dist)), 2)
            return RiskLevels(
                entry=entry,
                stop_loss=0.0,
                tp1=0.0,
                tp2=0.0,
                tp3=0.0,
                sl_distance=sl_dist,
                tp1_rr=self.config.tp1_rr,
                tp2_rr=self.config.tp2_rr,
                tp3_rr=self.config.tp3_rr,
                atr_value=round(blended_atr, 2),
                support_level=support,
                resistance_level=resistance,
                notes="Mode WAIT - menunggu konfirmasi keyakinan lebih tinggi",
            )

        actual_tp1_rr = round(abs(tp1 - entry) / max(sl_dist, 1e-6), 2)
        actual_tp2_rr = round(abs(tp2 - entry) / max(sl_dist, 1e-6), 2)
        actual_tp3_rr = round(abs(tp3 - entry) / max(sl_dist, 1e-6), 2)

        return RiskLevels(
            entry=entry,
            stop_loss=stop_loss,
            tp1=tp1,
            tp2=tp2,
            tp3=tp3,
            sl_distance=round(sl_dist, 2),
            tp1_rr=actual_tp1_rr,
            tp2_rr=actual_tp2_rr,
            tp3_rr=actual_tp3_rr,
            atr_value=round(blended_atr, 2),
            support_level=support,
            resistance_level=resistance,
            notes=notes,
        )
