"""Master Consensus Aggregator combining all Gold analysis robots into % BUY/SELL/WAIT."""

from __future__ import annotations

from typing import List

from config import TradingConfig
from core.models import Direction, MarketContext, RobotVote, TradeSignal
from engine.risk_manager import RiskManager


class ConsensusEngine:
    """Combines votes from all robots with adaptive weighting, conflict penalty, and veto rules."""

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

        # Adaptive weight re-normalization across available robots
        raw_weights = {
            v.robot_name: float(self.config.robot_weights.get(v.robot_name, 0.10))
            for v in active_votes
        }
        w_sum = sum(raw_weights.values()) or 1.0

        buy_acc = 0.0
        sell_acc = 0.0
        neutral_acc = 0.0
        score_acc = 0.0

        for v in active_votes:
            w = raw_weights[v.robot_name] / w_sum
            buy_acc += v.buy_prob * w
            sell_acc += v.sell_prob * w
            neutral_acc += v.neutral_prob * w
            score_acc += v.score * w

        # Agreement factor: reward strong consensus among directional robots, dampen heavy conflict
        directional_votes = [v for v in active_votes if v.direction in (Direction.BUY, Direction.SELL)]
        if len(directional_votes) >= 2:
            bull_w = sum(raw_weights[v.robot_name] for v in directional_votes if v.direction == Direction.BUY)
            bear_w = sum(raw_weights[v.robot_name] for v in directional_votes if v.direction == Direction.SELL)
            total_dir_w = max(bull_w + bear_w, 1e-6)
            alignment = abs(bull_w - bear_w) / total_dir_w  # 1.0 = unanimous, 0.0 = 50/50 split

            if alignment >= 0.75:
                # Boost conviction slightly toward consensus side
                boost = 0.14 * alignment
                if bull_w > bear_w:
                    shift = min(neutral_acc * 0.55, boost)
                    buy_acc += shift
                    neutral_acc -= shift
                else:
                    shift = min(neutral_acc * 0.55, boost)
                    sell_acc += shift
                    neutral_acc -= shift
            elif alignment < 0.35:
                # Heavy conflict between robots -> move probability mass to WAIT/NEUTRAL
                penalty = 0.25 * (1.0 - alignment)
                buy_acc *= 1.0 - penalty
                sell_acc *= 1.0 - penalty
                neutral_acc = max(0.0, 1.0 - buy_acc - sell_acc)

        # Normalize to exact 100%
        total_p = max(buy_acc + sell_acc + neutral_acc, 1e-9)
        buy_pct = round((buy_acc / total_p) * 100.0, 2)
        sell_pct = round((sell_acc / total_p) * 100.0, 2)
        neutral_pct = round(max(0.0, 100.0 - buy_pct - sell_pct), 2)

        # Determine directional decision
        min_conf = self.config.min_signal_confidence
        if buy_pct >= min_conf and buy_pct > sell_pct:
            decision = Direction.BUY
            final_conf = buy_pct
        elif sell_pct >= min_conf and sell_pct > buy_pct:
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

        # Build concise Indonesian summary
        supporting = [v.display_name for v in active_votes if v.direction == decision]
        if decision == Direction.WAIT:
            summary = (
                f"WAIT ({context.symbol} {context.primary_tf}): BUY {buy_pct:.1f}% vs SELL {sell_pct:.1f}% "
                f"(Netral {neutral_pct:.1f}%). Menunggu konfirmasi lebih kuat."
            )
        else:
            status_lbl = "Siap Auto-Trade MT5" if auto_trade_allowed else f"Ditahan ({blocked_str})"
            summary = (
                f"Sinyal {decision.value} dengan keyakinan {final_conf:.1f}% "
                f"(didukung {len(supporting)}/{len(active_votes)} robot aktif). Status: {status_lbl}."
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
