"""Robot 6: Deep Learning Neural Network Predictor Robot (PyTorch HybridGoldNet)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np
import torch

from ai.features import build_feature_frame
from ai.trainer import load_gold_checkpoint
from core.models import Direction, MarketContext, RobotVote
from robots.base import BaseRobot

logger = logging.getLogger(__name__)


class NeuralNetworkRobot(BaseRobot):
    """Uses trained HybridGoldNet (Conv1D + GRU + Attention + Residual MLP) with MC Dropout."""

    name = "neural_network"
    display_name = "Robot Neural Network (AI)"

    def __init__(self, config):
        super().__init__(config)
        self._model = None
        self._ckpt: Optional[Dict[str, Any]] = None
        self._loaded_mtime: float = 0.0

    def _ensure_loaded(self) -> bool:
        path: Path = self.config.nn_model_path
        if not path.exists():
            return False

        mtime = path.stat().st_mtime
        if self._model is not None and mtime == self._loaded_mtime:
            return True

        try:
            self._model, self._ckpt = load_gold_checkpoint(path, device=self.config.nn_device)
            self._loaded_mtime = mtime
            return True
        except Exception as exc:
            logger.error("Failed to load Neural Network model %s: %s", path, exc)
            return False

    def analyze(self, context: MarketContext) -> RobotVote:
        if not self._ensure_loaded() or self._model is None or self._ckpt is None:
            return self.build_vote(
                score=0.0,
                strength=0.2,
                available=False,
                summary="Model Neural Network belum dilatih. Jalankan: python main.py train",
                details={"model_loaded": False},
            )

        df = context.candles.get(context.primary_tf)
        seq_len = int(self._ckpt["seq_len"])
        if df is None or len(df) < seq_len + 25:
            return self.build_vote(
                score=0.0,
                strength=0.2,
                available=False,
                summary=f"Candle {context.primary_tf} kurang dari {seq_len + 25} bar untuk inferensi NN.",
            )

        feat_df = build_feature_frame(df)
        mean = np.asarray(self._ckpt["scaler_mean"], dtype=np.float32)
        std = np.asarray(self._ckpt["scaler_std"], dtype=np.float32)
        scaled = np.clip((feat_df.values.astype(np.float32) - mean) / std, -8.0, 8.0)

        x_seq = torch.from_numpy(scaled[-seq_len:][None, :, :]).to(self.config.nn_device)
        x_tab = torch.from_numpy(scaled[-1:]).to(self.config.nn_device)

        mean_probs, uncertainty = self._model.predict_with_uncertainty(x_seq, x_tab, mc_passes=12)
        p_sell, p_neutral, p_buy = float(mean_probs[0]), float(mean_probs[1]), float(mean_probs[2])

        # Apply epistemic uncertainty damping toward neutral when MC-Dropout disagrees
        certainty = max(0.35, 1.0 - 0.55 * uncertainty)
        p_buy_cal = p_buy * certainty
        p_sell_cal = p_sell * certainty
        p_neutral_cal = max(0.05, 1.0 - p_buy_cal - p_sell_cal)
        total = p_buy_cal + p_sell_cal + p_neutral_cal
        p_buy_cal /= total
        p_sell_cal /= total
        p_neutral_cal /= total

        score = float(np.clip(p_buy_cal - p_sell_cal, -1.0, 1.0))

        if max(p_buy_cal, p_sell_cal) < 0.42 or abs(p_buy_cal - p_sell_cal) < 0.08:
            direction = Direction.WAIT
            confidence = p_neutral_cal * 100.0
        elif p_buy_cal > p_sell_cal:
            direction = Direction.BUY
            confidence = p_buy_cal * 100.0
        else:
            direction = Direction.SELL
            confidence = p_sell_cal * 100.0

        val_dir_acc = self._ckpt.get("metrics", {}).get("directional_accuracy_pct", "N/A")
        summary = (
            f"PyTorch HybridNN -> BUY {p_buy_cal*100:.1f}% | SELL {p_sell_cal*100:.1f}% | "
            f"WAIT {p_neutral_cal*100:.1f}% (ketidakpastian {uncertainty*100:.0f}%, val-acc {val_dir_acc}%)"
        )

        return RobotVote(
            robot_name=self.name,
            display_name=self.display_name,
            direction=direction,
            buy_prob=p_buy_cal,
            sell_prob=p_sell_cal,
            neutral_prob=p_neutral_cal,
            confidence=confidence,
            score=score,
            available=True,
            summary=summary,
            details={
                "raw_probs": {"sell": round(p_sell, 4), "neutral": round(p_neutral, 4), "buy": round(p_buy, 4)},
                "mc_uncertainty": round(uncertainty, 4),
                "model_metrics": self._ckpt.get("metrics", {}),
            },
        ).normalized()
