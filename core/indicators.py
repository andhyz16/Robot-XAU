"""Vectorized technical indicators and market-structure helpers for XAUUSD."""

from __future__ import annotations

from typing import Dict, Tuple

import numpy as np
import pandas as pd


def ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def sma(series: pd.Series, window: int) -> pd.Series:
    return series.rolling(window=window, min_periods=1).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    out = 100.0 - (100.0 / (1.0 + rs))
    out = out.mask((avg_loss == 0.0) & (avg_gain > 0.0), 100.0)
    out = out.mask((avg_gain == 0.0) & (avg_loss > 0.0), 0.0)
    return out.fillna(50.0)


def macd(
    series: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> Tuple[pd.Series, pd.Series, pd.Series]:
    macd_line = ema(series, fast) - ema(series, slow)
    signal_line = ema(macd_line, signal)
    hist = macd_line - signal_line
    return macd_line, signal_line, hist


def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr1 = df["high"] - df["low"]
    tr2 = (df["high"] - prev_close).abs()
    tr3 = (df["low"] - prev_close).abs()
    return pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    tr = true_range(df)
    return tr.ewm(alpha=1.0 / period, min_periods=1, adjust=False).mean()


def bollinger_bands(
    series: pd.Series, window: int = 20, num_std: float = 2.0
) -> Tuple[pd.Series, pd.Series, pd.Series, pd.Series]:
    mid = series.rolling(window=window, min_periods=1).mean()
    std = series.rolling(window=window, min_periods=1).std().fillna(0.0)
    upper = mid + num_std * std
    lower = mid - num_std * std
    width = ((upper - lower) / mid.replace(0.0, np.nan)).fillna(0.0)
    return upper, mid, lower, width


def adx(df: pd.DataFrame, period: int = 14) -> Tuple[pd.Series, pd.Series, pd.Series]:
    high = df["high"]
    low = df["low"]
    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = pd.Series(
        np.where((up_move > down_move) & (up_move > 0), up_move, 0.0),
        index=df.index,
    )
    minus_dm = pd.Series(
        np.where((down_move > up_move) & (down_move > 0), down_move, 0.0),
        index=df.index,
    )

    atr_val = atr(df, period).replace(0.0, np.nan)
    plus_di = 100.0 * (plus_dm.ewm(alpha=1.0 / period, min_periods=1, adjust=False).mean() / atr_val)
    minus_di = 100.0 * (minus_dm.ewm(alpha=1.0 / period, min_periods=1, adjust=False).mean() / atr_val)

    dx = (100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)).fillna(0.0)
    adx_series = dx.ewm(alpha=1.0 / period, min_periods=1, adjust=False).mean()
    return adx_series.fillna(20.0), plus_di.fillna(20.0), minus_di.fillna(20.0)


def stochastic(
    df: pd.DataFrame, k_period: int = 14, d_period: int = 3
) -> Tuple[pd.Series, pd.Series]:
    lowest_low = df["low"].rolling(window=k_period, min_periods=1).min()
    highest_high = df["high"].rolling(window=k_period, min_periods=1).max()
    denom = (highest_high - lowest_low).replace(0.0, np.nan)
    k = (100.0 * (df["close"] - lowest_low) / denom).fillna(50.0)
    d = k.rolling(window=d_period, min_periods=1).mean().fillna(50.0)
    return k, d


def detect_swing_levels(df: pd.DataFrame, lookback: int = 40) -> Tuple[float, float]:
    """Return recent structural support and resistance from swing pivots."""
    window = df.tail(max(lookback, 10))
    highs = window["high"].values
    lows = window["low"].values
    current_close = float(window["close"].iloc[-1])

    swing_highs = []
    swing_lows = []
    for i in range(2, len(window) - 2):
        if highs[i] >= highs[i - 1] and highs[i] >= highs[i - 2] and highs[i] >= highs[i + 1] and highs[i] >= highs[i + 2]:
            swing_highs.append(float(highs[i]))
        if lows[i] <= lows[i - 1] and lows[i] <= lows[i - 2] and lows[i] <= lows[i + 1] and lows[i] <= lows[i + 2]:
            swing_lows.append(float(lows[i]))

    above = [h for h in swing_highs if h >= current_close]
    below = [l for l in swing_lows if l <= current_close]

    resistance = min(above) if above else float(window["high"].max())
    support = max(below) if below else float(window["low"].min())
    return round(support, 2), round(resistance, 2)


def detect_market_structure(df: pd.DataFrame, lookback: int = 30) -> Dict[str, object]:
    """Identify simple HH/HL (bullish) vs LH/LL (bearish) market structure."""
    window = df.tail(max(lookback, 12))
    half = len(window) // 2
    first = window.iloc[:half]
    second = window.iloc[half:]

    hh = float(second["high"].max()) > float(first["high"].max())
    hl = float(second["low"].min()) > float(first["low"].min())
    lh = float(second["high"].max()) < float(first["high"].max())
    ll = float(second["low"].min()) < float(first["low"].min())

    if hh and hl:
        bias = "BULLISH_STRUCTURE"
        score = 0.8
    elif lh and ll:
        bias = "BEARISH_STRUCTURE"
        score = -0.8
    elif hh and not hl:
        bias = "EXPANSION_BULL_TILT"
        score = 0.25
    elif ll and not lh:
        bias = "EXPANSION_BEAR_TILT"
        score = -0.25
    else:
        bias = "RANGING_CONSOLIDATION"
        score = 0.0

    return {"structure": bias, "score": score}


def detect_candlestick_signal(df: pd.DataFrame) -> Dict[str, object]:
    """Detect basic high-signal reversal candles (Pin Bar / Engulfing)."""
    if len(df) < 3:
        return {"pattern": "NONE", "score": 0.0}

    prev = df.iloc[-2]
    curr = df.iloc[-1]

    body = abs(curr["close"] - curr["open"])
    full_range = max(curr["high"] - curr["low"], 1e-6)
    upper_wick = curr["high"] - max(curr["open"], curr["close"])
    lower_wick = min(curr["open"], curr["close"]) - curr["low"]

    prev_bull = prev["close"] > prev["open"]
    curr_bull = curr["close"] > curr["open"]

    # Bullish Engulfing
    if (not prev_bull) and curr_bull and curr["close"] > prev["open"] and curr["open"] <= prev["close"]:
        return {"pattern": "BULLISH_ENGULFING", "score": 0.75}
    # Bearish Engulfing
    if prev_bull and (not curr_bull) and curr["close"] < prev["open"] and curr["open"] >= prev["close"]:
        return {"pattern": "BEARISH_ENGULFING", "score": -0.75}
    # Bullish Pin Bar (Hammer)
    if lower_wick > body * 2.0 and upper_wick < full_range * 0.25 and body / full_range < 0.35:
        return {"pattern": "BULLISH_PIN_BAR", "score": 0.65}
    # Bearish Pin Bar (Shooting Star)
    if upper_wick > body * 2.0 and lower_wick < full_range * 0.25 and body / full_range < 0.35:
        return {"pattern": "BEARISH_PIN_BAR", "score": -0.65}

    return {"pattern": "NONE", "score": 0.0}


def enrich_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy of OHLCV DataFrame enriched with all technical indicators."""
    out = df.copy()
    close = out["close"]

    out["ema_9"] = ema(close, 9)
    out["ema_21"] = ema(close, 21)
    out["ema_50"] = ema(close, 50)
    out["ema_200"] = ema(close, 200)

    out["rsi_14"] = rsi(close, 14)
    macd_l, macd_s, macd_h = macd(close, 12, 26, 9)
    out["macd"] = macd_l
    out["macd_signal"] = macd_s
    out["macd_hist"] = macd_h

    out["atr_14"] = atr(out, 14)
    out["atr_pct"] = (out["atr_14"] / close.replace(0.0, np.nan)).fillna(0.0)

    bb_u, bb_m, bb_l, bb_w = bollinger_bands(close, 20, 2.0)
    out["bb_upper"] = bb_u
    out["bb_mid"] = bb_m
    out["bb_lower"] = bb_l
    out["bb_width"] = bb_w
    bb_span = (bb_u - bb_l).replace(0.0, np.nan)
    out["bb_pos"] = ((close - bb_l) / bb_span).fillna(0.5).clip(0.0, 1.0)

    adx_v, pdi, mdi = adx(out, 14)
    out["adx_14"] = adx_v
    out["plus_di"] = pdi
    out["minus_di"] = mdi

    stoch_k, stoch_d = stochastic(out, 14, 3)
    out["stoch_k"] = stoch_k
    out["stoch_d"] = stoch_d

    out["ret_1"] = close.pct_change(1).fillna(0.0)
    out["ret_3"] = close.pct_change(3).fillna(0.0)
    out["ret_6"] = close.pct_change(6).fillna(0.0)
    out["ret_12"] = close.pct_change(12).fillna(0.0)

    full_rng = (out["high"] - out["low"]).replace(0.0, np.nan)
    out["body_ratio"] = ((out["close"] - out["open"]) / full_rng).fillna(0.0)
    out["upper_wick_ratio"] = ((out["high"] - out[["open", "close"]].max(axis=1)) / full_rng).fillna(0.0)
    out["lower_wick_ratio"] = ((out[["open", "close"]].min(axis=1) - out["low"]) / full_rng).fillna(0.0)

    if "volume" not in out.columns:
        out["volume"] = 100.0
    vol_ma = out["volume"].rolling(20, min_periods=1).mean().replace(0.0, 1.0)
    out["vol_ratio"] = (out["volume"] / vol_ma).fillna(1.0).clip(0.0, 10.0)

    return out
