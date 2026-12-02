"""Training pipeline for Gold AI Ensemble: PyTorch HybridGoldNet + HistGradientBoosting."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import log_loss
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, TensorDataset

from ai.features import (
    FEATURE_COLUMNS,
    build_feature_frame,
    build_gbdt_features_from_sequences,
    build_sequences,
    create_triple_barrier_labels,
)
from ai.model import HybridGoldNet

logger = logging.getLogger(__name__)


def _set_seed(seed: int = 42) -> None:
    np.random.seed(seed)
    torch.manual_seed(seed)


def _compute_class_weights(y: np.ndarray, num_classes: int = 3) -> torch.Tensor:
    counts = np.bincount(y, minlength=num_classes).astype(np.float32)
    counts = np.maximum(counts, 1.0)
    weights = counts.sum() / (num_classes * counts)
    weights = np.sqrt(weights)
    return torch.tensor(weights, dtype=torch.float32)


def _gbdt_sidecar_path(model_path: Path) -> Path:
    return model_path.with_name(model_path.stem + "_gbdt.joblib")


def _align_proba_3class(probs: np.ndarray, classes: np.ndarray) -> np.ndarray:
    """Ensure GBDT predict_proba always has exact shape (N, 3) for [0=SELL, 1=NEUTRAL, 2=BUY]."""
    out = np.full((len(probs), 3), 1e-6, dtype=np.float32)
    for col_idx, cls in enumerate(classes):
        cls_int = int(cls)
        if 0 <= cls_int <= 2:
            out[:, cls_int] = probs[:, col_idx]
    out /= out.sum(axis=1, keepdims=True)
    return out


def _eval_directional_acc(probs: np.ndarray, y_true: np.ndarray, min_margin: float = 0.08) -> float:
    preds = np.ones(len(probs), dtype=np.int64)
    p_sell = probs[:, 0]
    p_buy = probs[:, 2]
    preds[(p_buy > p_sell + min_margin) & (p_buy >= 0.40)] = 2
    preds[(p_sell > p_buy + min_margin) & (p_sell >= 0.40)] = 0
    mask = (preds != 1) & (y_true != 1)
    if mask.sum() == 0:
        return float((probs.argmax(axis=1) == y_true).mean())
    return float((preds[mask] == y_true[mask]).mean())


def train_gold_neural_network(
    df: pd.DataFrame,
    save_path: Path,
    seq_len: int = 32,
    horizon: int = 16,
    epochs: int = 28,
    batch_size: int = 64,
    lr: float = 1.5e-3,
    device: str = "cpu",
    data_source: str = "unknown",
    seed: int = 42,
) -> Dict[str, Any]:
    """Train AI Ensemble (PyTorch HybridGoldNet + HistGradientBoosting) chronologically."""
    _set_seed(seed)
    if len(df) < seq_len + horizon + 120:
        raise ValueError(f"Insufficient historical bars ({len(df)}) for AI Ensemble training.")

    feat_df = build_feature_frame(df)
    labels = create_triple_barrier_labels(df, horizon=horizon)
    raw_matrix = feat_df.values.astype(np.float32)

    # Chronological 80% train / 20% validation split BEFORE scaling (zero leakage)
    split_bar = int((len(raw_matrix) - horizon) * 0.80)
    train_raw = raw_matrix[:split_bar]
    mean = train_raw.mean(axis=0)
    std = train_raw.std(axis=0)
    std = np.where(std < 1e-6, 1.0, std)

    scaled_all = np.clip((raw_matrix - mean) / std, -8.0, 8.0).astype(np.float32)
    x_seq, x_tab, y_all = build_sequences(scaled_all, labels, seq_len=seq_len, horizon=horizon)
    assert y_all is not None

    val_start = max(1, int(len(y_all) * 0.80))
    x_seq_tr, x_tab_tr, y_tr = x_seq[:val_start], x_tab[:val_start], y_all[:val_start]
    x_seq_va, x_tab_va, y_va = x_seq[val_start:], x_tab[val_start:], y_all[val_start:]

    # --- Model 1: PyTorch HybridGoldNet (1D-CNN + 2-Layer GRU + Attention + Residual MLP) ---
    train_ds = TensorDataset(
        torch.from_numpy(x_seq_tr),
        torch.from_numpy(x_tab_tr),
        torch.from_numpy(y_tr),
    )
    val_ds = TensorDataset(
        torch.from_numpy(x_seq_va),
        torch.from_numpy(x_tab_va),
        torch.from_numpy(y_va),
    )

    train_loader = DataLoader(train_ds, batch_size=batch_size, shuffle=True, drop_last=False)
    val_loader = DataLoader(val_ds, batch_size=batch_size, shuffle=False)

    torch_device = torch.device(device if (device == "cpu" or torch.cuda.is_available()) else "cpu")
    model = HybridGoldNet(num_features=len(FEATURE_COLUMNS)).to(torch_device)

    class_weights = _compute_class_weights(y_tr).to(torch_device)
    criterion = nn.CrossEntropyLoss(weight=class_weights, label_smoothing=0.02)
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=2e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(epochs, 1))

    best_val_loss = float("inf")
    best_state = None
    patience = 8
    stale_epochs = 0

    for epoch in range(1, epochs + 1):
        model.train()
        tr_loss = 0.0
        for bx_seq, bx_tab, by in train_loader:
            bx_seq = bx_seq.to(torch_device)
            bx_tab = bx_tab.to(torch_device)
            by = by.to(torch_device)

            optimizer.zero_grad()
            logits = model(bx_seq, bx_tab)
            loss = criterion(logits, by)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.5)
            optimizer.step()
            tr_loss += loss.item() * len(by)

        scheduler.step()
        tr_loss /= max(len(y_tr), 1)

        model.eval()
        va_loss = 0.0
        va_probs_chunks = []
        with torch.no_grad():
            for bx_seq, bx_tab, by in val_loader:
                bx_seq = bx_seq.to(torch_device)
                bx_tab = bx_tab.to(torch_device)
                by = by.to(torch_device)
                logits = model(bx_seq, bx_tab)
                loss = criterion(logits, by)
                va_loss += loss.item() * len(by)
                va_probs_chunks.append(torch.softmax(logits, dim=-1).cpu().numpy())

        va_loss /= max(len(y_va), 1)
        va_probs = np.concatenate(va_probs_chunks, axis=0)
        va_acc = float((va_probs.argmax(axis=1) == y_va).mean())
        dir_acc = _eval_directional_acc(va_probs, y_va)

        if va_loss < best_val_loss:
            best_val_loss = va_loss
            best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}
            stale_epochs = 0
        else:
            stale_epochs += 1

        if epoch % 5 == 0 or epoch == 1 or epoch == epochs:
            logger.info(
                "PyTorch Epoch %02d/%02d | train_loss=%.4f | val_loss=%.4f | val_acc=%.1f%% | dir_acc=%.1f%%",
                epoch,
                epochs,
                tr_loss,
                va_loss,
                va_acc * 100.0,
                dir_acc * 100.0,
            )
        if stale_epochs >= patience:
            logger.info("Early stopping triggered at epoch %d.", epoch)
            break

    if best_state is None:
        best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}

    model.load_state_dict(best_state)
    model.eval()
    with torch.no_grad():
        nn_va_logits = model(
            torch.from_numpy(x_seq_va).to(torch_device),
            torch.from_numpy(x_tab_va).to(torch_device),
        )
        nn_va_probs = torch.softmax(nn_va_logits, dim=-1).cpu().numpy()

    # --- Model 2: HistGradientBoostingClassifier on Rich Multi-Window Features ---
    gbdt_tr_x = build_gbdt_features_from_sequences(x_seq_tr, x_tab_tr)
    gbdt_va_x = build_gbdt_features_from_sequences(x_seq_va, x_tab_va)

    sample_w = np.ones(len(y_tr), dtype=np.float32)
    cw_np = class_weights.cpu().numpy()
    for c_idx in range(3):
        sample_w[y_tr == c_idx] = cw_np[c_idx]

    gbdt = HistGradientBoostingClassifier(
        max_iter=220,
        learning_rate=0.045,
        max_depth=5,
        min_samples_leaf=25,
        l2_regularization=1.2,
        early_stopping=True,
        validation_fraction=0.15,
        n_iter_no_change=18,
        random_state=seed,
    )
    gbdt.fit(gbdt_tr_x, y_tr, sample_weight=sample_w)
    gbdt_va_probs = _align_proba_3class(gbdt.predict_proba(gbdt_va_x), gbdt.classes_)

    # --- Optimize Ensemble Blend Weight (w_nn in [0.25 .. 0.75]) on Validation Log-Loss ---
    best_w_nn = 0.55
    best_ens_ll = float("inf")
    for candidate_w in (0.30, 0.40, 0.50, 0.55, 0.65, 0.75):
        blended = candidate_w * nn_va_probs + (1.0 - candidate_w) * gbdt_va_probs
        try:
            ll = float(log_loss(y_va, blended, labels=[0, 1, 2]))
        except Exception:
            ll = float("inf")
        if ll < best_ens_ll:
            best_ens_ll = ll
            best_w_nn = candidate_w

    ens_va_probs = best_w_nn * nn_va_probs + (1.0 - best_w_nn) * gbdt_va_probs
    ens_val_acc = float((ens_va_probs.argmax(axis=1) == y_va).mean())
    ens_dir_acc = _eval_directional_acc(ens_va_probs, y_va)
    nn_dir_acc = _eval_directional_acc(nn_va_probs, y_va)
    gbdt_dir_acc = _eval_directional_acc(gbdt_va_probs, y_va)

    logger.info(
        "AI Ensemble Ready | blend=%.0f%% PyTorch + %.0f%% GBDT | NN dir=%.1f%% | GBDT dir=%.1f%% | Ensemble dir=%.1f%%",
        best_w_nn * 100.0,
        (1.0 - best_w_nn) * 100.0,
        nn_dir_acc * 100.0,
        gbdt_dir_acc * 100.0,
        ens_dir_acc * 100.0,
    )

    class_dist = {
        "SELL": int((y_all == 0).sum()),
        "NEUTRAL": int((y_all == 1).sum()),
        "BUY": int((y_all == 2).sum()),
    }

    metrics = {
        "architecture": "AI Ensemble (PyTorch HybridGoldNet + HistGradientBoosting)",
        "train_samples": int(len(y_tr)),
        "val_samples": int(len(y_va)),
        "best_val_loss": round(float(best_val_loss), 4),
        "ensemble_log_loss": round(float(best_ens_ll), 4),
        "val_accuracy_pct": round(float(ens_val_acc * 100.0), 2),
        "directional_accuracy_pct": round(float(ens_dir_acc * 100.0), 2),
        "nn_directional_accuracy_pct": round(float(nn_dir_acc * 100.0), 2),
        "gbdt_directional_accuracy_pct": round(float(gbdt_dir_acc * 100.0), 2),
        "blend_nn_weight": best_w_nn,
        "blend_gbdt_weight": round(1.0 - best_w_nn, 2),
        "class_distribution": class_dist,
        "data_source": data_source,
        "trained_at_utc": datetime.now(timezone.utc).isoformat(),
    }

    save_path.parent.mkdir(parents=True, exist_ok=True)
    gbdt_path = _gbdt_sidecar_path(save_path)
    joblib.dump(gbdt, gbdt_path)

    checkpoint = {
        "model_state_dict": best_state,
        "num_features": len(FEATURE_COLUMNS),
        "feature_columns": FEATURE_COLUMNS,
        "seq_len": seq_len,
        "horizon": horizon,
        "scaler_mean": mean.tolist(),
        "scaler_std": std.tolist(),
        "blend_nn_weight": best_w_nn,
        "has_gbdt": True,
        "gbdt_file": gbdt_path.name,
        "metrics": metrics,
    }
    torch.save(checkpoint, save_path)
    logger.info("Saved Gold AI Ensemble checkpoint to %s (+ %s)", save_path, gbdt_path.name)
    return metrics


def load_gold_checkpoint(
    model_path: Path, device: str = "cpu"
) -> Tuple[HybridGoldNet, Optional[HistGradientBoostingClassifier], Dict[str, Any]]:
    """Load saved HybridGoldNet + optional HistGradientBoosting sidecar safely."""
    ckpt = torch.load(model_path, map_location=device, weights_only=False)
    model = HybridGoldNet(num_features=int(ckpt["num_features"]))
    model.load_state_dict(ckpt["model_state_dict"])
    model.to(device)
    model.eval()

    gbdt = None
    gbdt_path = _gbdt_sidecar_path(model_path)
    if ckpt.get("has_gbdt") and gbdt_path.exists():
        try:
            gbdt = joblib.load(gbdt_path)
        except Exception as exc:
            logger.warning("Could not load GBDT sidecar %s: %s", gbdt_path, exc)

    return model, gbdt, ckpt


def evaluate_checkpoint_on_df(
    df: pd.DataFrame,
    model_path: Path,
    horizon: int = 16,
    device: str = "cpu",
) -> Optional[Dict[str, float]]:
    """Evaluate any saved checkpoint fairly on the latest chronological 20% validation slice."""
    if not model_path.exists():
        return None
    try:
        model, gbdt, ckpt = load_gold_checkpoint(model_path, device=device)
        if int(ckpt.get("num_features", 0)) != len(FEATURE_COLUMNS):
            return None

        seq_len = int(ckpt["seq_len"])
        mean = np.asarray(ckpt["scaler_mean"], dtype=np.float32)
        std = np.asarray(ckpt["scaler_std"], dtype=np.float32)
        w_nn = float(ckpt.get("blend_nn_weight", 0.55))

        feat_df = build_feature_frame(df)
        labels = create_triple_barrier_labels(df, horizon=horizon)
        scaled = np.clip((feat_df.values.astype(np.float32) - mean) / std, -8.0, 8.0)

        x_seq, x_tab, y_all = build_sequences(scaled, labels, seq_len=seq_len, horizon=horizon)
        assert y_all is not None
        val_start = max(1, int(len(y_all) * 0.80))
        x_seq_va, x_tab_va, y_va = x_seq[val_start:], x_tab[val_start:], y_all[val_start:]

        with torch.no_grad():
            logits = model(
                torch.from_numpy(x_seq_va).to(device),
                torch.from_numpy(x_tab_va).to(device),
            )
            nn_probs = torch.softmax(logits, dim=-1).cpu().numpy()

        if gbdt is not None:
            gbdt_x = build_gbdt_features_from_sequences(x_seq_va, x_tab_va)
            gbdt_probs = _align_proba_3class(gbdt.predict_proba(gbdt_x), gbdt.classes_)
            probs = w_nn * nn_probs + (1.0 - w_nn) * gbdt_probs
        else:
            probs = nn_probs

        ll = float(log_loss(y_va, probs, labels=[0, 1, 2]))
        val_acc = float((probs.argmax(axis=1) == y_va).mean() * 100.0)
        dir_acc = float(_eval_directional_acc(probs, y_va) * 100.0)
        return {
            "log_loss": round(ll, 4),
            "val_accuracy_pct": round(val_acc, 2),
            "directional_accuracy_pct": round(dir_acc, 2),
        }
    except Exception as exc:
        logger.warning("Failed evaluating existing champion %s: %s", model_path, exc)
        return None


def train_with_champion_challenger(
    df: pd.DataFrame,
    save_path: Path,
    seq_len: int = 32,
    horizon: int = 16,
    epochs: int = 24,
    batch_size: int = 64,
    lr: float = 1.5e-3,
    device: str = "cpu",
    data_source: str = "unknown",
    force_promote: bool = False,
) -> Dict[str, Any]:
    """
    Train a Challenger AI Ensemble in an isolated staging file, compare it against
    the current Champion on the exact same latest out-of-sample validation slice,
    and promote Challenger ONLY if it outperforms Champion (or no Champion exists).
    """
    challenger_path = save_path.with_name(save_path.stem + "_challenger.pt")
    challenger_gbdt = _gbdt_sidecar_path(challenger_path)
    champion_gbdt = _gbdt_sidecar_path(save_path)

    # Evaluate existing Champion first on the latest data slice
    champ_eval = None if force_promote else evaluate_checkpoint_on_df(df, save_path, horizon=horizon, device=device)

    # Train new Challenger safely without overwriting live Champion
    metrics = train_gold_neural_network(
        df=df,
        save_path=challenger_path,
        seq_len=seq_len,
        horizon=horizon,
        epochs=epochs,
        batch_size=batch_size,
        lr=lr,
        device=device,
        data_source=data_source,
    )
    chal_eval = evaluate_checkpoint_on_df(df, challenger_path, horizon=horizon, device=device) or {
        "log_loss": float(metrics.get("ensemble_log_loss", 9.9)),
        "val_accuracy_pct": float(metrics.get("val_accuracy_pct", 0.0)),
        "directional_accuracy_pct": float(metrics.get("directional_accuracy_pct", 0.0)),
    }

    promoted = False
    if force_promote or champ_eval is None:
        promoted = True
        reason = "Model awal / schema baru — Challenger langsung diaktifkan sebagai Champion."
    else:
        ll_improved = chal_eval["log_loss"] < champ_eval["log_loss"] - 0.005
        dir_improved_cleanly = (
            chal_eval["directional_accuracy_pct"] >= champ_eval["directional_accuracy_pct"] + 1.0
            and chal_eval["log_loss"] <= champ_eval["log_loss"] + 0.02
        )
        if ll_improved or dir_improved_cleanly:
            promoted = True
            reason = (
                f"Challenger lebih unggul (LogLoss {champ_eval['log_loss']:.4f} -> {chal_eval['log_loss']:.4f}, "
                f"Dir-Acc {champ_eval['directional_accuracy_pct']:.1f}% -> {chal_eval['directional_accuracy_pct']:.1f}%)."
            )
        else:
            promoted = False
            reason = (
                f"Champion lama dipertahankan (Champion LogLoss {champ_eval['log_loss']:.4f} / Dir-Acc "
                f"{champ_eval['directional_accuracy_pct']:.1f}% lebih baik dari Challenger "
                f"{chal_eval['log_loss']:.4f} / {chal_eval['directional_accuracy_pct']:.1f}%)."
            )

    if promoted:
        save_path.parent.mkdir(parents=True, exist_ok=True)
        # Update gbdt_file metadata inside promoted checkpoint so it matches champion sidecar name
        if challenger_gbdt.exists():
            challenger_gbdt.replace(champion_gbdt)
        challenger_path.replace(save_path)
        logger.info("PROMOTED new Challenger model -> %s (%s)", save_path, reason)
    else:
        for tmp_f in (challenger_path, challenger_gbdt):
            try:
                if tmp_f.exists():
                    tmp_f.unlink()
            except OSError:
                pass
        logger.info("KEPT existing Champion model (%s)", reason)

    return {
        "promoted": promoted,
        "reason": reason,
        "champion": champ_eval,
        "challenger": chal_eval,
        "training": metrics,
    }
