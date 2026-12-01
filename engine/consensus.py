"""Master Consensus Aggregator with Smart Abstention Weighting for Gold (XAUUSD)."""

from __future__ import annotations

from typing import List

from config import TradingConfig
from core.models import Direction, MarketContext, RobotVote, TradeSignal
from engine.risk_manager import RiskManager

# Event-driven robots that naturally abstain (WAIT) when no news/sweep/macro shock is active
EVENT_DRIVEN_ROBOTS = {
    "fundamental",
    "smc_liquidity",
    "intermarket",
    "sentiment",
    "volatility_session",
}


class ConsensusEngine:
    """
    Combines votes from all robots with:
      1. Smart Abstention Weighting: Event-driven robots that have no active event
         reduce their abstention weight so they do not artificially trap signals in WAIT.
      2. Confluence Boost / Conflict Guard: Strong directional alignment raises
         conviction into 60%-85%+; genuine BUY-vs-SELL conflict stays safely in WAIT.
      3. Veto Safety Gates: High-Impact USD News Blackout and Rollover still veto auto-trade.
    """

    def __init__(self, config: TradingConfig):
        self.config = config
        self.risk_manager = RiskManager(config)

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

        # Smart Abstention Weighting:
        # Robots with 0.0 configured weight (e.g., performance_auditor) stay advisory (0.0).
        # Event-driven robots currently abstaining (WAIT & |score| < 0.14) scale down to 0.22x
        # so they don't dilute active directional signals from Technical/AI/SMC.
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

        # Agreement factor among directional voters
        directional_votes = [
            v for v in active_votes
            if v.direction in (Direction.BUY, Direction.SELL) and effective_weights[v.robot_name] > 0.0
        ]
        if len(directional_votes) >= 2:
            bull_w = sum(effective_weights[v.robot_name] for v in directional_votes if v.direction == Direction.BUY)
            bear_w = sum(effective_weights[v.robot_name] for v in directional_votes if v.direction == Direction.SELL)
            total_dir_w = max(bull_w + bear_w, 1e-6)
            alignment = abs(bull_w - bear_w) / total_dir_w  # 1.0 = unanimous, 0.0 = 50/50 conflict

            if alignment >= 0.70:
                # Unanimous or strong majority agreement -> shift neutral mass into consensus direction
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
                # Direct head-to-head conflict between directional robots -> stay safe in WAIT
                penalty = 0.28 * (1.0 - alignment)
                buy_acc *= 1.0 - penalty
                sell_acc *= 1.0 - penalty
                neutral_acc = max(0.0, 1.0 - buy_acc - sell_acc)
        elif len(directional_votes) == 1:
            # Single strong directional voter (e.g., Technical MTF > 68% in scalping) with no opposing voters
            sole = directional_votes[0]
            if abs(sole.score) >= 0.55 and sole.confidence >= 65.0:
                shift = min(neutral_acc * 0.45, 0.14)
                if sole.direction == Direction.BUY:
                    buy_acc += shift
                else:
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

        # Evaluate Auto-Trade eligibility
        blocked_reasons: List[str] = []
        if decision == Direction.WAIT:
            blocked_reasons.append(
                f"Keyakinan arah belum mencapai ambang minimal ({min_conf:.0f}%)"
            )
        elif final_conf < self.config.auto_trade_min_confidence:
            blocked_reasons.append(
                f"Keyakinan {final_conf:.1f}% < batas auto-trade ({self.config.auto_trade_min_confidence:.0f}%)"
            )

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
                f"[{mode_tag}] WAIT ({context.symbol} {context.primary_tf}): BUY {buy_pct:.1f}% vs SELL {sell_pct:.1f}% "
                f"(Netral {neutral_pct:.1f}%). Menunggu konfirmasi lebih kuat."
            )
        else:
            status_lbl = "Siap Auto-Trade MT5" if auto_trade_allowed else f"Ditahan ({blocked_str})"
            summary = (
                f"[{mode_tag}] Sinyal {decision.value} keyakinan {final_conf:.1f}% "
                f"(didukung {len(supporting)} robot). Status: {status_lbl}."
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
