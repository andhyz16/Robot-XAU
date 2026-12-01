"""Stationary feature engineering and triple-barrier labeling for Gold Neural Network."""

from __future__ import annotations

from typing import List, Tuple

import numpy as np
import pandas as pd

from core.indicators import enrich_dataframe

FEATURE_COLUMNS: List[str] = [
    "ret_1",
    "ret_3",
    "ret_6",
    "ret_12",
    "ema9_dist",
    "ema21_dist",
    "ema50_dist",
    "ema200_dist",
    "ema_stack_slope",
    "rsi_norm",
    "macd_norm",
    "macd_hist_norm",
    "adx_norm",
    "di_diff_norm",
    "bb_pos_norm",
    "bb_width_norm",
    "atr_pct_norm",
    "body_ratio",
    "upper_wick_ratio",
    "lower_wick_ratio",
    "vol_ratio_log",
]


def build_feature_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Compute stationary, price-scale-invariant features for every bar."""
    en = enrich_dataframe(df)
    close = en["close"].replace(0.0, np.nan)
    atr_safe = en["atr_14"].replace(0.0, np.nan).bfill().fillna(1.0)

    feat = pd.DataFrame(index=en.index)
    feat["ret_1"] = en["ret_1"].clip(-0.05, 0.05) * 100.0
    feat["ret_3"] = en["ret_3"].clip(-0.08, 0.08) * 100.0
    feat["ret_6"] = en["ret_6"].clip(-0.10, 0.10) * 100.0
    feat["ret_12"] = en["ret_12"].clip(-0.15, 0.15) * 100.0

    feat["ema9_dist"] = ((close - en["ema_9"]) / atr_safe).clip(-6.0, 6.0)
    feat["ema21_dist"] = ((close - en["ema_21"]) / atr_safe).clip(-8.0, 8.0)
    feat["ema50_dist"] = ((close - en["ema_50"]) / atr_safe).clip(-10.0, 10.0)
    feat["ema200_dist"] = ((close - en["ema_200"]) / atr_safe).clip(-15.0, 15.0)
    feat["ema_stack_slope"] = ((en["ema_9"] - en["ema_50"]) / atr_safe).clip(-10.0, 10.0)

    feat["rsi_norm"] = (en["rsi_14"] - 50.0) / 25.0
    feat["macd_norm"] = (en["macd"] / atr_safe).clip(-5.0, 5.0)
    feat["macd_hist_norm"] = (en["macd_hist"] / atr_safe).clip(-3.0, 3.0)
    feat["adx_norm"] = (en["adx_14"] - 25.0) / 20.0
    feat["di_diff_norm"] = ((en["plus_di"] - en["minus_di"]) / 40.0).clip(-2.5, 2.5)
    feat["bb_pos_norm"] = (en["bb_pos"] - 0.5) * 2.0
    feat["bb_width_norm"] = (en["bb_width"] * 100.0).clip(0.0, 10.0)
    feat["atr_pct_norm"] = (en["atr_pct"] * 1000.0).clip(0.0, 20.0)

    feat["body_ratio"] = en["body_ratio"].clip(-1.0, 1.0)
    feat["upper_wick_ratio"] = en["upper_wick_ratio"].clip(0.0, 1.0)
    feat["lower_wick_ratio"] = en["lower_wick_ratio"].clip(0.0, 1.0)
    feat["vol_ratio_log"] = np.log1p(en["vol_ratio"].clip(0.0, 10.0))

    return feat[FEATURE_COLUMNS].replace([np.inf, -np.inf], 0.0).fillna(0.0)


def create_triple_barrier_labels(
    df: pd.DataFrame,
    horizon: int = 12,
    tp_atr_mult: float = 1.25,
    sl_atr_mult: float = 0.90,
) -> np.ndarray:
    """
    Create tradeable 3-class labels using Triple-Barrier logic:
      0 = SELL (price hits -tp_atr_mult*ATR before +sl_atr_mult*ATR)
      1 = NEUTRAL (sideways / neither clean breakout reached)
      2 = BUY  (price hits +tp_atr_mult*ATR before -sl_atr_mult*ATR)
    """
    en = enrich_dataframe(df)
    closes = en["close"].values
    highs = en["high"].values
    lows = en["low"].values
    atrs = en["atr_14"].values
    n = len(df)
    labels = np.ones(n, dtype=np.int64)  # Default NEUTRAL = 1

    for i in range(n - horizon):
        entry = closes[i]
        a = max(atrs[i], entry * 0.0005)
        up_tp = entry + tp_atr_mult * a
        up_sl = entry - sl_atr_mult * a
        dn_tp = entry - tp_atr_mult * a
        dn_sl = entry + sl_atr_mult * a

        buy_hit = False
        sell_hit = False
        for j in range(i + 1, i + 1 + horizon):
            # Evaluate long barrier
            if not buy_hit and lows[j] <= up_sl:
                buy_hit = False
                up_tp = float("inf")
            elif highs[j] >= up_tp:
                buy_hit = True
                break

            # Evaluate short barrier
            if not sell_hit and highs[j] >= dn_sl:
                sell_hit = False
                dn_tp = -float("inf")
            elif lows[j] <= dn_tp:
                sell_hit = True
                break

        if buy_hit and not sell_hit:
            labels[i] = 2
        elif sell_hit and not buy_hit:
            labels[i] = 0
        else:
            # Mild directional tie-breaker only on strong net drift
            net_move = (closes[i + horizon] - entry) / a
            if net_move >= tp_atr_mult * 0.95:
                labels[i] = 2
            elif net_move <= -tp_atr_mult * 0.95:
                labels[i] = 0
            else:
                labels[i] = 1

    return labels


def build_sequences(
    feature_matrix: np.ndarray,
    labels: np.ndarray | None,
    seq_len: int = 32,
    horizon: int = 12,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray | None]:
    """Slice feature matrix into rolling (N, seq_len, F) sequences and latest-bar (N, F) vectors."""
    n = len(feature_matrix)
    end_idx = n - horizon if labels is not None else n
    if end_idx <= seq_len:
        raise ValueError(f"Not enough bars ({n}) to build sequences of length {seq_len}.")

    x_seq = []
    x_tab = []
    y_out = [] if labels is not None else None

    for i in range(seq_len - 1, end_idx):
        x_seq.append(feature_matrix[i - seq_len + 1 : i + 1])
        x_tab.append(feature_matrix[i])
        if labels is not None and y_out is not None:
            y_out.append(labels[i])

    x_seq_arr = np.asarray(x_seq, dtype=np.float32)
    x_tab_arr = np.asarray(x_tab, dtype=np.float32)
    y_arr = np.asarray(y_out, dtype=np.int64) if y_out is not None else None
    return x_seq_arr, x_tab_arr, y_arr
