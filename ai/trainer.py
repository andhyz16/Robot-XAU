"""Training pipeline for PyTorch HybridGoldNet with chronological walk-forward split."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any, Dict, Tuple

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, TensorDataset

from ai.features import (
    FEATURE_COLUMNS,
    build_feature_frame,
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
    # Soften extreme weights so training remains stable
    weights = np.sqrt(weights)
    return torch.tensor(weights, dtype=torch.float32)


def train_gold_neural_network(
    df: pd.DataFrame,
    save_path: Path,
    seq_len: int = 32,
    horizon: int = 12,
    epochs: int = 28,
    batch_size: int = 64,
    lr: float = 1.5e-3,
    device: str = "cpu",
    data_source: str = "unknown",
    seed: int = 42,
) -> Dict[str, Any]:
    """Train HybridGoldNet chronologically (zero look-ahead leakage) and save checkpoint."""
    _set_seed(seed)
    if len(df) < seq_len + horizon + 120:
        raise ValueError(f"Insufficient historical bars ({len(df)}) for NN training.")

    feat_df = build_feature_frame(df)
    labels = create_triple_barrier_labels(df, horizon=horizon)
    raw_matrix = feat_df.values.astype(np.float32)

    # Chronological 80% train / 20% validation split BEFORE scaling
    split_bar = int((len(raw_matrix) - horizon) * 0.80)
    train_raw = raw_matrix[:split_bar]
    mean = train_raw.mean(axis=0)
    std = train_raw.std(axis=0)
    std = np.where(std < 1e-6, 1.0, std)

    scaled_all = np.clip((raw_matrix - mean) / std, -8.0, 8.0).astype(np.float32)

    x_seq, x_tab, y_all = build_sequences(scaled_all, labels, seq_len=seq_len, horizon=horizon)
    assert y_all is not None

    # Split sequence dataset chronologically
    val_start = max(1, int(len(y_all) * 0.80))
    x_seq_tr, x_tab_tr, y_tr = x_seq[:val_start], x_tab[:val_start], y_all[:val_start]
    x_seq_va, x_tab_va, y_va = x_seq[val_start:], x_tab[val_start:], y_all[val_start:]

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
    criterion = nn.CrossEntropyLoss(weight=class_weights, label_smoothing=0.05)
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=2e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(epochs, 1))

    best_val_loss = float("inf")
    best_val_acc = 0.0
    best_state = None
    patience = 7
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

        # Validation pass
        model.eval()
        va_loss = 0.0
        correct = 0
        dir_correct = 0
        dir_total = 0
        with torch.no_grad():
            for bx_seq, bx_tab, by in val_loader:
                bx_seq = bx_seq.to(torch_device)
                bx_tab = bx_tab.to(torch_device)
                by = by.to(torch_device)

                logits = model(bx_seq, bx_tab)
                loss = criterion(logits, by)
                va_loss += loss.item() * len(by)
                preds = logits.argmax(dim=-1)
                correct += int((preds == by).sum().item())
                # Directional accuracy (excluding neutral predictions)
                mask = (preds != 1) & (by != 1)
                dir_total += int(mask.sum().item())
                dir_correct += int((preds[mask] == by[mask]).sum().item())

        va_loss /= max(len(y_va), 1)
        va_acc = correct / max(len(y_va), 1)
        dir_acc = (dir_correct / dir_total) if dir_total > 0 else va_acc

        if va_loss < best_val_loss:
            best_val_loss = va_loss
            best_val_acc = va_acc
            best_dir_acc = dir_acc
            best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}
            stale_epochs = 0
        else:
            stale_epochs += 1

        if epoch % 5 == 0 or epoch == 1 or epoch == epochs:
            logger.info(
                "Epoch %02d/%02d | train_loss=%.4f | val_loss=%.4f | val_acc=%.1f%% | dir_acc=%.1f%%",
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
        best_dir_acc = best_val_acc

    class_dist = {
        "SELL": int((y_all == 0).sum()),
        "NEUTRAL": int((y_all == 1).sum()),
        "BUY": int((y_all == 2).sum()),
    }

    metrics = {
        "train_samples": int(len(y_tr)),
        "val_samples": int(len(y_va)),
        "best_val_loss": round(float(best_val_loss), 4),
        "val_accuracy_pct": round(float(best_val_acc * 100.0), 2),
        "directional_accuracy_pct": round(float(best_dir_acc * 100.0), 2),
        "class_distribution": class_dist,
        "data_source": data_source,
        "trained_at_utc": datetime.now(timezone.utc).isoformat(),
    }

    save_path.parent.mkdir(parents=True, exist_ok=True)
    checkpoint = {
        "model_state_dict": best_state,
        "num_features": len(FEATURE_COLUMNS),
        "feature_columns": FEATURE_COLUMNS,
        "seq_len": seq_len,
        "horizon": horizon,
        "scaler_mean": mean.tolist(),
        "scaler_std": std.tolist(),
        "metrics": metrics,
    }
    torch.save(checkpoint, save_path)
    logger.info("Saved Gold Neural Network checkpoint to %s", save_path)
    return metrics


def load_gold_checkpoint(model_path: Path, device: str = "cpu") -> Tuple[HybridGoldNet, Dict[str, Any]]:
    """Load saved HybridGoldNet checkpoint safely."""
    ckpt = torch.load(model_path, map_location=device, weights_only=False)
    model = HybridGoldNet(num_features=int(ckpt["num_features"]))
    model.load_state_dict(ckpt["model_state_dict"])
    model.to(device)
    model.eval()
    return model, ckpt
