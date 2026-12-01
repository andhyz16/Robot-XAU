"""Out-of-sample ATR SL/TP backtester for the Gold Neural Network."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import numpy as np
import pandas as pd
import torch

from ai.features import build_feature_frame, build_sequences
from ai.trainer import load_gold_checkpoint
from core.indicators import enrich_dataframe


def backtest_neural_network(
    df: pd.DataFrame,
    model_path: Path,
    min_prob: float = 0.55,
    sl_atr_mult: float = 1.4,
    tp_atr_mult: float = 2.1,
    risk_per_trade_pct: float = 1.0,
    spread_dollars: float = 0.25,
) -> Dict[str, Any]:
    """Run an out-of-sample simulation on the last 20% of historical bars."""
    model, ckpt = load_gold_checkpoint(model_path, device="cpu")
    seq_len = int(ckpt["seq_len"])
    mean = np.asarray(ckpt["scaler_mean"], dtype=np.float32)
    std = np.asarray(ckpt["scaler_std"], dtype=np.float32)

    en = enrich_dataframe(df)
    feat_df = build_feature_frame(df)
    scaled = np.clip((feat_df.values.astype(np.float32) - mean) / std, -8.0, 8.0)

    x_seq, x_tab, _ = build_sequences(scaled, labels=None, seq_len=seq_len, horizon=0)
    # Map sequence index back to dataframe row index
    start_row = seq_len - 1
    eval_start_seq = int(len(x_seq) * 0.80)

    with torch.no_grad():
        logits = model(
            torch.from_numpy(x_seq[eval_start_seq:]),
            torch.from_numpy(x_tab[eval_start_seq:]),
        )
        probs = torch.softmax(logits, dim=-1).numpy()

    closes = en["close"].values
    highs = en["high"].values
    lows = en["low"].values
    atrs = en["atr_14"].values

    equity = 10000.0
    peak_equity = equity
    max_dd = 0.0
    wins = 0
    losses = 0
    gross_profit = 0.0
    gross_loss = 0.0

    i = 0
    n_eval = len(probs)
    while i < n_eval - 15:
        p_sell, _, p_buy = probs[i]
        bar_idx = start_row + eval_start_seq + i
        if bar_idx >= len(df) - 15:
            break

        side = None
        if p_buy >= min_prob and p_buy > p_sell:
            side = "BUY"
        elif p_sell >= min_prob and p_sell > p_buy:
            side = "SELL"

        if side is None:
            i += 1
            continue

        entry = closes[bar_idx]
        atr_val = max(atrs[bar_idx], 0.5)
        sl_dist = sl_atr_mult * atr_val
        tp_dist = tp_atr_mult * atr_val

        risk_amount = equity * (risk_per_trade_pct / 100.0)
        rr = tp_dist / max(sl_dist, 1e-6)
        cost_r = spread_dollars / max(sl_dist, 1e-6)

        outcome_r = 0.0
        exit_offset = 12
        for k in range(1, 15):
            idx_k = bar_idx + k
            if side == "BUY":
                if lows[idx_k] <= entry - sl_dist:
                    outcome_r = -1.0 - cost_r
                    exit_offset = k
                    break
                if highs[idx_k] >= entry + tp_dist:
                    outcome_r = rr - cost_r
                    exit_offset = k
                    break
            else:
                if highs[idx_k] >= entry + sl_dist:
                    outcome_r = -1.0 - cost_r
                    exit_offset = k
                    break
                if lows[idx_k] <= entry - tp_dist:
                    outcome_r = rr - cost_r
                    exit_offset = k
                    break
        else:
            # Time-based exit after 14 bars
            diff = (closes[bar_idx + 14] - entry) if side == "BUY" else (entry - closes[bar_idx + 14])
            outcome_r = (diff / max(sl_dist, 1e-6)) - cost_r

        pnl = risk_amount * outcome_r
        equity += pnl
        peak_equity = max(peak_equity, equity)
        dd = (peak_equity - equity) / max(peak_equity, 1.0) * 100.0
        max_dd = max(max_dd, dd)

        if pnl >= 0:
            wins += 1
            gross_profit += pnl
        else:
            losses += 1
            gross_loss += abs(pnl)

        i += max(1, exit_offset)

    total_trades = wins + losses
    win_rate = (wins / total_trades * 100.0) if total_trades > 0 else 0.0
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)
    net_return_pct = (equity - 10000.0) / 10000.0 * 100.0

    return {
        "eval_bars": int(n_eval),
        "total_trades": int(total_trades),
        "wins": int(wins),
        "losses": int(losses),
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": round(profit_factor, 2),
        "net_return_pct": round(net_return_pct, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "final_equity_usd": round(equity, 2),
    }
