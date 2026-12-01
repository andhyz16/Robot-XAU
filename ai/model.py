"""PyTorch Hybrid Temporal + Residual Neural Network for Gold (XAUUSD) prediction."""

from __future__ import annotations

from typing import Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F


class TemporalAttention(nn.Module):
    """Lightweight additive attention pooling over GRU hidden states."""

    def __init__(self, hidden_dim: int):
        super().__init__()
        self.proj = nn.Sequential(
            nn.Linear(hidden_dim, hidden_dim // 2),
            nn.Tanh(),
            nn.Linear(hidden_dim // 2, 1),
        )

    def forward(self, seq_out: torch.Tensor) -> torch.Tensor:
        # seq_out: (B, T, H)
        weights = F.softmax(self.proj(seq_out), dim=1)  # (B, T, 1)
        return torch.sum(seq_out * weights, dim=1)       # (B, H)


class ResidualBlock(nn.Module):
    """Residual tabular block with LayerNorm, GELU, and Dropout."""

    def __init__(self, dim: int, dropout: float = 0.2):
        super().__init__()
        self.block = nn.Sequential(
            nn.LayerNorm(dim),
            nn.Linear(dim, dim),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(dim, dim),
            nn.Dropout(dropout),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return x + self.block(x)


class HybridGoldNet(nn.Module):
    """
    Dual-Branch Deep Learning Architecture for XAUUSD:
      - Branch 1: 1D-CNN + 2-Layer GRU + Temporal Attention over recent N candles
      - Branch 2: Residual MLP over latest multi-indicator state snapshot
      - Fusion Head: Outputs logits for [SELL (0), NEUTRAL (1), BUY (2)]
    """

    def __init__(
        self,
        num_features: int,
        conv_channels: int = 32,
        gru_hidden: int = 48,
        mlp_dim: int = 48,
        dropout: float = 0.25,
    ):
        super().__init__()
        self.num_features = num_features
        self.conv_channels = conv_channels
        self.gru_hidden = gru_hidden
        self.mlp_dim = mlp_dim
        self.dropout_rate = dropout

        # Branch 1: Local candle motif convolution + temporal recurrence + attention
        self.conv1 = nn.Conv1d(num_features, conv_channels, kernel_size=3, padding=1)
        self.bn1 = nn.BatchNorm1d(conv_channels)
        self.conv_drop = nn.Dropout(dropout * 0.7)
        self.gru = nn.GRU(
            input_size=conv_channels,
            hidden_size=gru_hidden,
            num_layers=2,
            batch_first=True,
            dropout=dropout,
        )
        self.attn = TemporalAttention(gru_hidden)

        # Branch 2: Latest-bar Residual MLP
        self.tab_in = nn.Sequential(
            nn.Linear(num_features, mlp_dim),
            nn.GELU(),
        )
        self.tab_res = ResidualBlock(mlp_dim, dropout=dropout)

        # Fusion Classifier
        fusion_dim = gru_hidden + mlp_dim
        self.head = nn.Sequential(
            nn.LayerNorm(fusion_dim),
            nn.Linear(fusion_dim, 48),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(48, 3),  # [SELL, NEUTRAL, BUY]
        )

    def forward(self, x_seq: torch.Tensor, x_tab: torch.Tensor) -> torch.Tensor:
        # x_seq: (B, T, F) -> Conv1d expects (B, F, T)
        c = x_seq.transpose(1, 2)
        c = F.gelu(self.bn1(self.conv1(c)))
        c = self.conv_drop(c)
        c = c.transpose(1, 2)  # (B, T, C)

        gru_out, _ = self.gru(c)
        temporal_vec = self.attn(gru_out)

        tab_vec = self.tab_res(self.tab_in(x_tab))
        fused = torch.cat([temporal_vec, tab_vec], dim=-1)
        return self.head(fused)

    @torch.no_grad()
    def predict_with_uncertainty(
        self,
        x_seq: torch.Tensor,
        x_tab: torch.Tensor,
        mc_passes: int = 12,
    ) -> Tuple[np.ndarray, float]:
        """
        Monte Carlo Dropout inference to estimate calibrated probabilities
        and epistemic uncertainty (0 = very certain, 1 = high uncertainty).
        """
        self.eval()
        # Activate Dropout layers only (keep BatchNorm in eval mode!)
        for m in self.modules():
            if isinstance(m, nn.Dropout):
                m.train()

        probs_runs = []
        for _ in range(max(1, mc_passes)):
            logits = self.forward(x_seq, x_tab)
            probs = F.softmax(logits, dim=-1).cpu().numpy()[0]
            probs_runs.append(probs)

        self.eval()
        stacked = np.stack(probs_runs, axis=0)  # (mc_passes, 3)
        mean_probs = stacked.mean(axis=0)
        # Predictive uncertainty measured by average std across classes
        std_score = float(np.clip(stacked.std(axis=0).mean() * 4.5, 0.0, 1.0))
        return mean_probs, std_score
