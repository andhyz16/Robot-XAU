"""Master Consensus Aggregator with Smart Abstention & Higher-Timeframe Anti-Counter-Trend Gate."""

from __future__ import annotations

from typing import List, Tuple

from config import TradingConfig
from core.indicators import adx, atr, ema, rsi
from core.models import Direction, MarketContext, RobotVote, TradeSignal
from engine.risk_manager import RiskManager

# Event-driven robots that naturally abstain (WAIT) when no news/sweep/key-level/macro shock is active
EVENT_DRIVEN_ROBOTS = {
    "fundamental",
    "smc_liquidity",
    "sr_price_action",
    "intermarket",
    "sentiment",
    "volatility_session",
}


class ConsensusEngine:
    """
    Combines votes from all robots with:
      1. Higher-Timeframe Trend Gate (H1/H4): Blocks counter-trend Auto-Trade entries
         against a strong prevailing Gold trend (prevents repeated SELLs into a bull rally).
      2. Smart Abstention Weighting: Abstaining event-driven robots reduce weight to 0.22x.
      3. Weight-Aware Dominance & Conflict Guard: Tiny-weight robots (e.g. Sentiment 4%)
         cannot paralyze a strong Technical + Trend alignment, while genuine heavyweight
         conflicts (Technical vs AI Ensemble) stay safely in WAIT.
    """

    def __init__(self, config: TradingConfig):
        self.config = config
        self.risk_manager = RiskManager(config)

    def _detect_htf_trend(self, context: MarketContext) -> Tuple[str, str]:
        """
        Inspect confirmation & trend timeframes to identify strong macro intraday trend.
        Returns (regime, description) where regime is 'STRONG_BULL', 'STRONG_BEAR', or 'NEUTRAL'.
        """
        confirm_df = context.candles.get(context.confirm_tf)
        trend_df = context.candles.get(context.trend_tf)
        target_df = confirm_df if (confirm_df is not None and len(confirm_df) >= 55) else trend_df
        tf_label = context.confirm_tf if (confirm_df is not None and len(confirm_df) >= 55) else context.trend_tf

        if target_df is None or len(target_df) < 55:
            return "NEUTRAL", "HTF data kurang"

        close = target_df["close"]
        c_now = float(close.iloc[-1])
        e21 = float(ema(close, 21).iloc[-1])
        e50 = float(ema(close, 50).iloc[-1])
        e21_prev = float(ema(close, 21).iloc[-4])
        adx_series, pdi_s, mdi_s = adx(target_df, 14)
        adx_val = float(adx_series.iloc[-1])
        pdi = float(pdi_s.iloc[-1])
        mdi = float(mdi_s.iloc[-1])

        # Also check secondary trend_df confirmation when available
        t_bull = True
        t_bear = True
        if trend_df is not None and len(trend_df) >= 55 and trend_df is not target_df:
            tc = trend_df["close"]
            te21 = float(ema(tc, 21).iloc[-1])
            te50 = float(ema(tc, 50).iloc[-1])
            t_bull = float(tc.iloc[-1]) >= te50 and te21 >= te50
            t_bear = float(tc.iloc[-1]) <= te50 and te21 <= te50

        if c_now > e21 > e50 and e21 >= e21_prev and adx_val >= 19.0 and pdi > mdi and t_bull:
            return "STRONG_BULL", f"{tf_label} UPTREND kuat (EMA21>EMA50, ADX {adx_val:.1f})"
        if c_now < e21 < e50 and e21 <= e21_prev and adx_val >= 19.0 and mdi > pdi and t_bear:
            return "STRONG_BEAR", f"{tf_label} DOWNTREND kuat (EMA21<EMA50, ADX {adx_val:.1f})"
        return "NEUTRAL", f"{tf_label} transisi/ranging (ADX {adx_val:.1f})"

    def _check_primary_entry_timing(self, context: MarketContext, decision: Direction) -> str:
        """
        Short-term M5 execution hygiene guard:
          1. Anti-Falling-Knife / Anti-Spike: never BUY while primary TF is actively dumping
             under EMA9 < EMA21 with consecutive red candles (or SELL into a green rocket).
          2. Anti-FOMO / Exhaustion: never chase an overextended parabolic top/bottom far
             above/below EMA21 when RSI is extreme.
        """
        if decision not in (Direction.BUY, Direction.SELL):
            return ""
        df = context.candles.get(context.primary_tf)
        if df is None or len(df) < 30:
            return ""

        close = df["close"]
        open_s = df["open"]
        e9_s = ema(close, 9)
        e21_s = ema(close, 21)
        atr_s = atr(df, 14)
        rsi_s = rsi(close, 14)

        c_now = float(close.iloc[-1])
        e9_now = float(e9_s.iloc[-1])
        e21_now = float(e21_s.iloc[-1])
        atr_val = max(float(atr_s.iloc[-1]), 0.5)
        rsi_val = float(rsi_s.iloc[-1])

        # Inspect last 2 closed candles (iloc[-2] and iloc[-3]) for live dump / surge confirmation
        c2_open, c2_close = float(open_s.iloc[-2]), float(close.iloc[-2])
        c3_open, c3_close = float(open_s.iloc[-3]), float(close.iloc[-3])
        two_red = (c2_close < c2_open) and (c3_close < c3_open)
        two_green = (c2_close > c2_open) and (c3_close > c3_open)
        strong_red = (c2_open - c2_close) >= (0.85 * atr_val)
        strong_green = (c2_close - c2_open) >= (0.85 * atr_val)

        if decision == Direction.BUY:
            if c_now < e9_now and e9_now < e21_now and (two_red or strong_red):
                return (
                    f"Anti-Pisau Jatuh: {context.primary_tf} sedang turun tajam di bawah EMA9/EMA21 "
                    "(tunggu candle pantulan hijau)"
                )
            if (c_now - e21_now) > (2.2 * atr_val) and rsi_val > 73.0:
                return (
                    f"Anti-Pucuk (FOMO): Harga terlalu jauh di atas EMA21 {context.primary_tf} "
                    f"(RSI {rsi_val:.0f}, tunggu pullback)"
                )
        elif decision == Direction.SELL:
            if c_now > e9_now and e9_now > e21_now and (two_green or strong_green):
                return (
                    f"Anti-Lawan Lonjakan: {context.primary_tf} sedang naik tajam di atas EMA9/EMA21 "
                    "(tunggu candle penolakan merah)"
                )
            if (e21_now - c_now) > (2.2 * atr_val) and rsi_val < 27.0:
                return (
                    f"Anti-Jurang (FOMO): Harga terlalu jauh di bawah EMA21 {context.primary_tf} "
                    f"(RSI {rsi_val:.0f}, tunggu pullback)"
                )
        return ""

    def _check_sideways_chop_guard(
        self,
        context: MarketContext,
        decision: Direction,
        active_votes: List[RobotVote],
    ) -> str:
        """
        Prevents entering repeatedly inside a flat sideways box (like Dec 8 3766-3790 chop):
          1. Dead Sideways Chop (ADX < 18 on trend TF) without confirmed S/R Price Action setup -> WAIT.
          2. Bad Box Location in Weak-Trend Range (ADX < 24): never BUY in upper 32% of the box
             or SELL in lower 32% of the box unless S/R Price Action confirmed a breakout.
        """
        if decision not in (Direction.BUY, Direction.SELL):
            return ""

        tf_lbl = context.trend_tf
        df = context.candles.get(tf_lbl)
        if df is None or len(df) < 40:
            tf_lbl = context.primary_tf
            df = context.candles.get(tf_lbl)
        if df is None or len(df) < 40:
            return ""

        adx_series, _, _ = adx(df, 14)
        adx_val = float(adx_series.iloc[-1])

        sr_vote = next((v for v in active_votes if v.robot_name == "sr_price_action"), None)
        sr_setup = ""
        if sr_vote is not None and sr_vote.direction == decision and isinstance(sr_vote.details, dict):
            sr_setup = str(sr_vote.details.get("setup", ""))
        has_sr_confirmation = sr_setup in (
            "RESISTANCE_BREAKOUT_BUY",
            "SUPPORT_REJECTION_BUY",
            "SUPPORT_BREAKDOWN_SELL",
            "RESISTANCE_REJECTION_SELL",
        )
        has_sr_breakout = sr_setup in ("RESISTANCE_BREAKOUT_BUY", "SUPPORT_BREAKDOWN_SELL")

        if adx_val < 18.0 and not has_sr_confirmation:
            return (
                f"Pasar Sideways/Choppy (ADX {tf_lbl} {adx_val:.1f} < 18) "
                "— tunggu tren kuat atau konfirmasi S/R jelas"
            )

        # In non-trending / weak-trend range (ADX < 24), block buying the ceiling or selling the floor
        if adx_val < 24.0 and not has_sr_breakout:
            recent = df.iloc[-40:]
            box_hi = float(recent["high"].max())
            box_lo = float(recent["low"].min())
            span = box_hi - box_lo
            if span > 1.0:
                c_now = float(df["close"].iloc[-1])
                range_pos = (c_now - box_lo) / span
                if decision == Direction.BUY and range_pos > 0.68:
                    return (
                        f"Area Mahal di Sideways Box ({range_pos * 100:.0f}% rentang {tf_lbl}) "
                        "— hindari BUY di atap kotak"
                    )
                if decision == Direction.SELL and range_pos < 0.32:
                    return (
                        f"Area Murah di Sideways Box ({range_pos * 100:.0f}% rentang {tf_lbl}) "
                        "— hindari SELL di dasar kotak"
                    )
        return ""

    def aggregate(self, context: MarketContext, votes: List[RobotVote]) -> TradeSignal:
        active_votes = [v for v in votes if v.available]
        veto_reasons = [v.veto_reason for v in votes if v.veto_trade and v.veto_reason]

        if not active_votes:
            return TradeSignal(
                signal_id=TradeSignal.new_id(),
                timestamp_utc=context.timestamp_utc.isoformat(),
                epoch_utc=int(context.timestamp_utc.timestamp()),
                symbol=context.symbol,
                timeframe=context.primary_tf,
                decision=Direction.WAIT,
                buy_confidence=0.0,
                sell_confidence=0.0,
                neutral_confidence=100.0,
                final_confidence=100.0,
                composite_score=0.0,
                auto_trade_allowed=False,
                blocked_reason="Tidak ada robot analisa yang aktif.",
                data_source=context.data_source,
                current_price=context.mid_price,
                spread_points=context.spread_points,
                risk_levels=None,
                votes=votes,
                summary_text="Semua robot analisa sedang tidak tersedia.",
            )

        htf_regime, htf_desc = self._detect_htf_trend(context)

        # Smart Abstention Weighting
        effective_weights = {}
        has_any_directional = any(v.direction in (Direction.BUY, Direction.SELL) for v in active_votes)

        for v in active_votes:
            base_w = float(self.config.robot_weights.get(v.robot_name, 0.10))
            if base_w <= 0.0:
                effective_weights[v.robot_name] = 0.0
                continue
            is_abstaining_event = (
                has_any_directional
                and v.robot_name in EVENT_DRIVEN_ROBOTS
                and v.direction == Direction.WAIT
                and abs(v.score) < 0.16
            )
            effective_weights[v.robot_name] = base_w * (0.22 if is_abstaining_event else 1.0)

        w_sum = sum(effective_weights.values()) or 1.0

        buy_acc = 0.0
        sell_acc = 0.0
        neutral_acc = 0.0
        score_acc = 0.0

        for v in active_votes:
            w = effective_weights[v.robot_name] / w_sum
            buy_acc += v.buy_prob * w
            sell_acc += v.sell_prob * w
            neutral_acc += v.neutral_prob * w
            score_acc += v.score * w

        # Agreement / Conflict logic weighted strictly by effective robot weights
        directional_votes = [
            v
            for v in active_votes
            if v.direction in (Direction.BUY, Direction.SELL) and effective_weights[v.robot_name] > 0.0
        ]
        if len(directional_votes) >= 2:
            bull_w = sum(effective_weights[v.robot_name] for v in directional_votes if v.direction == Direction.BUY)
            bear_w = sum(effective_weights[v.robot_name] for v in directional_votes if v.direction == Direction.SELL)
            total_dir_w = max(bull_w + bear_w, 1e-6)
            alignment = abs(bull_w - bear_w) / total_dir_w

            if alignment >= 0.62:
                # Clear weighted majority (tiny 4% sentiment cannot block a 30% Technical trend!)
                boost = 0.24 * alignment
                if bull_w > bear_w:
                    shift = min(neutral_acc * 0.72, boost)
                    buy_acc += shift
                    neutral_acc -= shift
                else:
                    shift = min(neutral_acc * 0.72, boost)
                    sell_acc += shift
                    neutral_acc -= shift
            elif alignment < 0.35:
                # Genuine heavyweight conflict -> stay safely in WAIT
                penalty = 0.28 * (1.0 - alignment)
                buy_acc *= 1.0 - penalty
                sell_acc *= 1.0 - penalty
                neutral_acc = max(0.0, 1.0 - buy_acc - sell_acc)
        elif len(directional_votes) == 1:
            sole = directional_votes[0]
            if abs(sole.score) >= 0.55 and sole.confidence >= 65.0:
                shift = min(neutral_acc * 0.48, 0.16)
                if sole.direction == Direction.BUY:
                    buy_acc += shift
                else:
                    sell_acc += shift
                neutral_acc -= shift

        # Trend-Following Alignment Bonus when consensus matches strong HTF trend
        if htf_regime == "STRONG_BULL" and buy_acc > sell_acc:
            shift = min(neutral_acc * 0.45, 0.12)
            buy_acc += shift
            neutral_acc -= shift
        elif htf_regime == "STRONG_BEAR" and sell_acc > buy_acc:
            shift = min(neutral_acc * 0.45, 0.12)
            sell_acc += shift
            neutral_acc -= shift

        # Normalize to exact 100%
        total_p = max(buy_acc + sell_acc + neutral_acc, 1e-9)
        buy_pct = round((buy_acc / total_p) * 100.0, 2)
        sell_pct = round((sell_acc / total_p) * 100.0, 2)
        neutral_pct = round(max(0.0, 100.0 - buy_pct - sell_pct), 2)

        # Determine directional decision
        min_conf = self.config.min_signal_confidence
        if buy_pct >= min_conf and buy_pct > sell_pct + 8.0:
            decision = Direction.BUY
            final_conf = buy_pct
        elif sell_pct >= min_conf and sell_pct > buy_pct + 8.0:
            decision = Direction.SELL
            final_conf = sell_pct
        else:
            decision = Direction.WAIT
            final_conf = max(neutral_pct, buy_pct, sell_pct)

        risk_levels = self.risk_manager.compute_levels(context, decision)

        # Evaluate Auto-Trade eligibility + HARD Anti-Counter-Trend Guard
        blocked_reasons: List[str] = []
        if decision == Direction.WAIT:
            blocked_reasons.append(
                f"Keyakinan arah belum mencapai ambang minimal ({min_conf:.0f}%)"
            )
        elif final_conf < self.config.auto_trade_min_confidence:
            blocked_reasons.append(
                f"Keyakinan {final_conf:.1f}% < batas auto-trade ({self.config.auto_trade_min_confidence:.0f}%)"
            )

        # Hard Anti-Counter-Trend Protection: NEVER sell into a strong H1 bull rally (or buy into strong bear crash)
        if decision == Direction.SELL and htf_regime == "STRONG_BULL":
            blocked_reasons.append(f"Anti-Lawan Tren: {htf_desc} (dilarang SELL)")
        elif decision == Direction.BUY and htf_regime == "STRONG_BEAR":
            blocked_reasons.append(f"Anti-Lawan Tren: {htf_desc} (dilarang BUY)")

        # S/R Key-Level Ceiling & Floor Guard: never buy directly below unbroken Resistance or sell above unbroken Support
        sr_vote = next((v for v in active_votes if v.robot_name == "sr_price_action"), None)
        if sr_vote is not None and isinstance(sr_vote.details, dict):
            if decision == Direction.BUY and sr_vote.details.get("ceiling_warning"):
                res_lvl = sr_vote.details.get("resistance", "")
                blocked_reasons.append(f"Tepat di bawah Resistance {res_lvl} belum tembus (tunggu breakout)")
            elif decision == Direction.SELL and sr_vote.details.get("floor_warning"):
                sup_lvl = sr_vote.details.get("support", "")
                blocked_reasons.append(f"Tepat di atas Support {sup_lvl} belum jebol (tunggu breakdown)")

        # M5 Anti-Falling-Knife & Anti-FOMO Exhaustion Guard
        timing_block = self._check_primary_entry_timing(context, decision)
        if timing_block:
            blocked_reasons.append(timing_block)

        # Sniper Multi-Robot Quorum Gate: require >= N agreeing robots with combined base weight >= threshold
        if decision in (Direction.BUY, Direction.SELL):
            agreeing = [
                v for v in active_votes
                if v.direction == decision and effective_weights.get(v.robot_name, 0.0) > 0.0
            ]
            agreeing_weight = sum(float(self.config.robot_weights.get(v.robot_name, 0.0)) for v in agreeing)
            if (
                len(agreeing) < self.config.sniper_min_agreeing_robots
                or agreeing_weight < self.config.sniper_min_agreeing_weight - 1e-6
            ):
                blocked_reasons.append(
                    f"Kuorum Sniper belum cukup ({len(agreeing)}/{self.config.sniper_min_agreeing_robots} robot sepakat, "
                    f"bobot {agreeing_weight:.2f}/{self.config.sniper_min_agreeing_weight:.2f})"
                )

        # Sideways Chop & Box-Location Guard (prevents over-trading flat ranges)
        chop_block = self._check_sideways_chop_guard(context, decision, active_votes)
        if chop_block:
            blocked_reasons.append(chop_block)

        if veto_reasons:
            blocked_reasons.extend(veto_reasons)

        if decision in (Direction.BUY, Direction.SELL) and risk_levels is not None:
            if risk_levels.tp2_rr < self.config.min_risk_reward:
                blocked_reasons.append(
                    f"Risk:Reward TP2 ({risk_levels.tp2_rr:.2f}) < minimal {self.config.min_risk_reward:.2f}"
                )

        auto_trade_allowed = (
            decision in (Direction.BUY, Direction.SELL)
            and len(blocked_reasons) == 0
            and risk_levels is not None
        )
        blocked_str = " | ".join(blocked_reasons)

        supporting = [v.display_name for v in active_votes if v.direction == decision]
        mode_tag = self.config.trading_mode.upper()
        if decision == Direction.WAIT:
            summary = (
                f"[{mode_tag}] WAIT ({context.symbol} {context.primary_tf} | {htf_desc}): "
                f"BUY {buy_pct:.1f}% vs SELL {sell_pct:.1f}% (Netral {neutral_pct:.1f}%)."
            )
        else:
            status_lbl = "Siap Auto-Trade MT5" if auto_trade_allowed else f"Ditahan ({blocked_str})"
            summary = (
                f"[{mode_tag}] Sinyal {decision.value} keyakinan {final_conf:.1f}% ({htf_desc}, "
                f"didukung {len(supporting)} robot). Status: {status_lbl}."
            )

        return TradeSignal(
            signal_id=TradeSignal.new_id(),
            timestamp_utc=context.timestamp_utc.isoformat(),
            epoch_utc=int(context.timestamp_utc.timestamp()),
            symbol=context.symbol,
            timeframe=context.primary_tf,
            decision=decision,
            buy_confidence=buy_pct,
            sell_confidence=sell_pct,
            neutral_confidence=neutral_pct,
            final_confidence=round(final_conf, 2),
            composite_score=round(score_acc, 4),
            auto_trade_allowed=auto_trade_allowed,
            blocked_reason=blocked_str,
            data_source=context.data_source,
            current_price=context.mid_price,
            spread_points=context.spread_points,
            risk_levels=risk_levels,
            votes=votes,
            summary_text=summary,
        )
