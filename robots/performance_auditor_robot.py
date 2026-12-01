"""Robot 8: Walk-Forward Performance Auditor & Adaptive Coach for Multi-Robot System."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import sqlite3
from typing import Any, Dict, List

import numpy as np

from core.models import MarketContext, RobotVote
from robots.base import BaseRobot


class PerformanceAuditorRobot(BaseRobot):
    """
    Audits recent historical robot votes stored in SQLite against actual subsequent
    XAUUSD price movement, providing:
      - Per-robot walk-forward directional hit-rate
      - Recommended weight adjustments
      - Gentle regime-persistence / caution signal based on recent accuracy
    """

    name = "performance_auditor"
    display_name = "Robot Auditor Performa"

    def _evaluate_recent_signals(self, current_price: float, now_utc: datetime) -> Dict[str, Any]:
        db_path = self.config.database_path
        if not db_path.exists():
            return {"evaluated_signals": 0, "per_robot": {}, "recommended_weights": {}}

        try:
            with sqlite3.connect(db_path) as conn:
                rows = conn.execute(
                    "SELECT timestamp_utc, current_price, payload_json FROM signals "
                    "ORDER BY timestamp_utc DESC LIMIT 80"
                ).fetchall()
        except Exception:
            return {"evaluated_signals": 0, "per_robot": {}, "recommended_weights": {}}

        robot_stats: Dict[str, Dict[str, int]] = {}
        evaluated_count = 0
        recent_consensus_hits = 0
        recent_consensus_total = 0

        for ts_str, old_price, payload_json in rows:
            try:
                ts = datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                age_min = (now_utc - ts).total_seconds() / 60.0
                # Evaluate signals at least 30 minutes old so outcome has materialized
                if age_min < 30.0 or age_min > 4320.0:
                    continue
                price_diff = current_price - float(old_price)
                if abs(price_diff) < 1.0:
                    continue

                actual_dir = "BUY" if price_diff > 0 else "SELL"
                payload = json.loads(payload_json)
                evaluated_count += 1

                dec = payload.get("decision", "WAIT")
                if dec in ("BUY", "SELL"):
                    recent_consensus_total += 1
                    if dec == actual_dir:
                        recent_consensus_hits += 1

                for v in payload.get("votes", []):
                    rname = str(v.get("robot_name", ""))
                    if not rname or rname == self.name or not v.get("available", True):
                        continue
                    vdir = str(v.get("direction", "WAIT"))
                    if vdir not in ("BUY", "SELL"):
                        continue
                    st = robot_stats.setdefault(rname, {"hits": 0, "total": 0})
                    st["total"] += 1
                    if vdir == actual_dir:
                        st["hits"] += 1
            except Exception:
                continue

        per_robot: Dict[str, Dict[str, Any]] = {}
        raw_rec: Dict[str, float] = {}
        for rname, st in robot_stats.items():
            acc = round((st["hits"] / max(st["total"], 1)) * 100.0, 1)
            per_robot[rname] = {
                "hits": st["hits"],
                "total": st["total"],
                "accuracy_pct": acc,
            }
            base_w = float(self.config.robot_weights.get(rname, 0.10))
            # Mild Bayesian adjustment toward observed hit rate (capped +-35% from base)
            factor = float(np.clip(0.65 + (acc / 100.0) * 0.70, 0.65, 1.35))
            raw_rec[rname] = base_w * factor

        rec_sum = sum(raw_rec.values()) or 1.0
        recommended_weights = {k: round(v / rec_sum, 3) for k, v in raw_rec.items()}
        consensus_acc = (
            round((recent_consensus_hits / recent_consensus_total) * 100.0, 1)
            if recent_consensus_total > 0
            else None
        )

        return {
            "evaluated_signals": evaluated_count,
            "consensus_evaluated": recent_consensus_total,
            "consensus_accuracy_pct": consensus_acc,
            "per_robot": per_robot,
            "recommended_weights": recommended_weights,
        }

    def analyze(self, context: MarketContext) -> RobotVote:
        audit = self._evaluate_recent_signals(context.mid_price, context.timestamp_utc)
        eval_n = int(audit["evaluated_signals"])
        per_robot: Dict[str, Dict[str, Any]] = audit["per_robot"]

        if eval_n < 3 or not per_robot:
            return self.build_vote(
                score=0.0,
                strength=0.35,
                available=True,
                summary=f"Mengumpulkan riwayat audit ({eval_n} sampel >=30m); siap evaluasi otomatis.",
                details=audit,
            )

        # Rank top performing robot & check overall team hit rate
        ranked: List[tuple] = sorted(
            per_robot.items(),
            key=lambda kv: (kv[1]["accuracy_pct"], kv[1]["total"]),
            reverse=True,
        )
        top_name, top_stat = ranked[0]
        avg_acc = float(np.mean([st["accuracy_pct"] for _, st in ranked]))

        # Auditor remains directionally neutral (coaching & regime health role)
        summary = (
            f"Audit {eval_n} sinyal: rata-rata tim {avg_acc:.0f}% | "
            f"Terbaik: {top_name} ({top_stat['accuracy_pct']:.0f}%, n={top_stat['total']})"
        )
        return self.build_vote(
            score=0.0,
            strength=0.45,
            available=True,
            summary=summary,
            details=audit,
        )
