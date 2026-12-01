"""Robot 6: AI Ensemble Predictor (PyTorch HybridGoldNet + HistGradientBoosting)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np
import torch

from ai.features import (
    FEATURE_COLUMNS,
    build_feature_frame,
    build_gbdt_features_from_sequences,
)
from ai.trainer import _align_proba_3class, load_gold_checkpoint
from core.models import Direction, MarketContext, RobotVote
from robots.base import BaseRobot

logger = logging.getLogger(__name__)


class NeuralNetworkRobot(BaseRobot):
    """Combines PyTorch HybridGoldNet (MC Dropout) with HistGradientBoosting Ensemble."""

    name = "neural_network"
    display_name = "Robot AI Ensemble (NN+GBDT)"

    def __init__(self, config):
        super().__init__(config)
        self._model = None
        self._gbdt = None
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
            self._model, self._gbdt, self._ckpt = load_gold_checkpoint(path, device=self.config.nn_device)
            self._loaded_mtime = mtime
            return True
        except Exception as exc:
            logger.error("Failed to load AI Ensemble model %s: %s", path, exc)
            return False

    def analyze(self, context: MarketContext) -> RobotVote:
        if not self._ensure_loaded() or self._model is None or self._ckpt is None:
            return self.build_vote(
                score=0.0,
                strength=0.2,
                available=False,
                summary="Model AI Ensemble belum dilatih. Jalankan: python main.py train",
                details={"model_loaded": False},
            )

        # Guard against schema mismatch if user upgraded code before retraining
        ckpt_features = int(self._ckpt.get("num_features", 0))
        if ckpt_features != len(FEATURE_COLUMNS):
            return self.build_vote(
                score=0.0,
                strength=0.2,
                available=False,
                summary=(
                    f"Model AI versi lama ({ckpt_features} fitur vs {len(FEATURE_COLUMNS)} fitur baru). "
                    "Jalankan 'python main.py train' atau klik Train AI di dashboard."
                ),
                details={"needs_retrain": True},
            )

        df = context.candles.get(context.primary_tf)
        seq_len = int(self._ckpt["seq_len"])
        if df is None or len(df) < seq_len + 30:
            return self.build_vote(
                score=0.0,
                strength=0.2,
                available=False,
                summary=f"Candle {context.primary_tf} kurang dari {seq_len + 30} bar untuk inferensi AI.",
            )

        feat_df = build_feature_frame(df)
        mean = np.asarray(self._ckpt["scaler_mean"], dtype=np.float32)
        std = np.asarray(self._ckpt["scaler_std"], dtype=np.float32)
        scaled = np.clip((feat_df.values.astype(np.float32) - mean) / std, -8.0, 8.0)

        x_seq_np = scaled[-seq_len:][None, :, :]
        x_tab_np = scaled[-1:]

        x_seq_t = torch.from_numpy(x_seq_np).to(self.config.nn_device)
        x_tab_t = torch.from_numpy(x_tab_np).to(self.config.nn_device)

        nn_probs, mc_uncertainty = self._model.predict_with_uncertainty(x_seq_t, x_tab_t, mc_passes=12)

        w_nn = float(self._ckpt.get("blend_nn_weight", 0.55))
        gbdt_probs_dict = None
        model_disagreement = 0.0

        if self._gbdt is not None:
            gbdt_x = build_gbdt_features_from_sequences(x_seq_np, x_tab_np)
            gbdt_probs = _align_proba_3class(self._gbdt.predict_proba(gbdt_x), self._gbdt.classes_)[0]
            ens_probs = w_nn * nn_probs + (1.0 - w_nn) * gbdt_probs
            # Measure agreement between PyTorch NN and GBDT
            model_disagreement = float(np.abs(nn_probs - gbdt_probs).mean())
            gbdt_probs_dict = {
                "sell": round(float(gbdt_probs[0]), 4),
                "neutral": round(float(gbdt_probs[1]), 4),
                "buy": round(float(gbdt_probs[2]), 4),
            }
            engine_label = "AI Ensemble (PyTorch+GBDT)"
        else:
            ens_probs = nn_probs
            engine_label = "PyTorch HybridNN"

        p_sell, p_neutral, p_buy = float(ens_probs[0]), float(ens_probs[1]), float(ens_probs[2])

        # Gentle uncertainty + inter-model disagreement calibration
        combined_unc = min(1.0, 0.55 * mc_uncertainty + 0.45 * min(1.0, model_disagreement * 2.0))
        certainty = max(0.45, 1.0 - 0.40 * combined_unc)

        p_buy_cal = p_buy * certainty
        p_sell_cal = p_sell * certainty
        p_neutral_cal = max(0.05, 1.0 - p_buy_cal - p_sell_cal)
        total = p_buy_cal + p_sell_cal + p_neutral_cal
        p_buy_cal /= total
        p_sell_cal /= total
        p_neutral_cal /= total

        margin = p_buy_cal - p_sell_cal
        score = float(np.clip(margin * 1.45, -1.0, 1.0))

        # Calibrated 3-class margin decision rule
        if p_buy_cal >= 0.40 and margin >= 0.08:
            direction = Direction.BUY
            # Scale directional confidence smoothly relative to binary dominance
            confidence = max(p_buy_cal * 100.0, (p_buy_cal / max(p_buy_cal + p_sell_cal, 1e-6)) * 85.0)
        elif p_sell_cal >= 0.40 and (-margin) >= 0.08:
            direction = Direction.SELL
            confidence = max(p_sell_cal * 100.0, (p_sell_cal / max(p_buy_cal + p_sell_cal, 1e-6)) * 85.0)
        else:
            direction = Direction.WAIT
            confidence = p_neutral_cal * 100.0

        val_dir_acc = self._ckpt.get("metrics", {}).get("directional_accuracy_pct", "N/A")
        summary = (
            f"{engine_label} -> BUY {p_buy_cal*100:.1f}% | SELL {p_sell_cal*100:.1f}% | "
            f"WAIT {p_neutral_cal*100:.1f}% (unc {combined_unc*100:.0f}%, dir-acc {val_dir_acc}%)"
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
                "pytorch_probs": {
                    "sell": round(float(nn_probs[0]), 4),
                    "neutral": round(float(nn_probs[1]), 4),
                    "buy": round(float(nn_probs[2]), 4),
                },
                "gbdt_probs": gbdt_probs_dict,
                "blend_nn_weight": w_nn,
                "mc_uncertainty": round(mc_uncertainty, 4),
                "model_disagreement": round(model_disagreement, 4),
                "model_metrics": self._ckpt.get("metrics", {}),
            },
        ).normalized()
