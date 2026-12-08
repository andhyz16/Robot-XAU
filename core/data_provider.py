"""Hybrid Market Data Provider: MetaTrader 5 local -> yfinance public -> synthetic fallback."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd

from config import TradingConfig
from core.models import MarketContext

logger = logging.getLogger(__name__)


INTERMARKET_TICKERS = {
    "DXY": "DX-Y.NYB",     # US Dollar Index (strong negative correlation with Gold)
    "US10Y": "^TNX",       # US 10-Year Treasury Yield (negative correlation with Gold)
    "VIX": "^VIX",         # Volatility / Fear Index (safe-haven positive correlation)
    "SPX": "^GSPC",        # S&P 500
    "XAG": "SI=F",         # Silver Futures (strong positive correlation with Gold)
}

YFINANCE_TF_MAP = {
    "M5": ("5m", "10d"),
    "M15": ("15m", "30d"),
    "M30": ("30m", "60d"),
    "H1": ("60m", "90d"),
    "H4": ("60m", "180d"),  # Resampled to 4H
    "D1": ("1d", "2y"),
}


def _standardize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize DataFrame columns to ['open', 'high', 'low', 'close', 'volume'] with UTC DatetimeIndex."""
    if df is None or df.empty:
        return pd.DataFrame()

    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = [c[0] for c in out.columns]
    out.columns = [str(c).strip().lower() for c in out.columns]

    if "volume" not in out.columns:
        if "tick_volume" in out.columns:
            out["volume"] = out["tick_volume"]
        elif "real_volume" in out.columns:
            out["volume"] = out["real_volume"]
        else:
            out["volume"] = 100.0

    # Ensure unique column names before selecting OHLCV
    out = out.loc[:, ~out.columns.duplicated(keep="first")]

    if "time" in out.columns:
        out["time"] = pd.to_datetime(out["time"], unit="s", utc=True, errors="coerce")
        out = out.set_index("time")
    elif not isinstance(out.index, pd.DatetimeIndex):
        out.index = pd.to_datetime(out.index, utc=True, errors="coerce")
    elif out.index.tz is None:
        out.index = out.index.tz_localize("UTC")
    else:
        out.index = out.index.tz_convert("UTC")

    required = ["open", "high", "low", "close"]
    for col in required:
        if col not in out.columns:
            return pd.DataFrame()
    if "volume" not in out.columns:
        out["volume"] = 100.0

    out = out[["open", "high", "low", "close", "volume"]].astype(float)
    out = out.dropna().sort_index()
    out = out[~out.index.duplicated(keep="last")]
    return out


def generate_synthetic_gold_ohlcv(
    bars: int = 500,
    timeframe: str = "M15",
    seed: int = 42,
    base_price: float = 2650.0,
) -> pd.DataFrame:
    """Generate realistic synthetic XAUUSD candles for offline testing and demos."""
    rng = np.random.default_rng(seed)
    minutes_map = {"M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}
    step_min = minutes_map.get(timeframe.upper(), 15)

    end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    idx = [end - timedelta(minutes=step_min * (bars - 1 - i)) for i in range(bars)]

    t = np.linspace(0, 8 * np.pi, bars)
    regime_drift = 0.00018 * np.sin(t * 0.35) + 0.00008 * np.cos(t * 0.15)
    vol_scale = 0.0011 * np.sqrt(step_min / 15.0)
    shocks = rng.normal(loc=0.0, scale=vol_scale, size=bars)
    log_rets = regime_drift + shocks

    closes = base_price * np.exp(np.cumsum(log_rets))
    opens = np.roll(closes, 1)
    opens[0] = base_price

    intrabar = np.abs(rng.normal(0.0, vol_scale * 0.85, size=bars)) * closes
    highs = np.maximum(opens, closes) + intrabar
    lows = np.minimum(opens, closes) - np.abs(rng.normal(0.0, vol_scale * 0.85, size=bars)) * closes
    volumes = rng.integers(80, 1200, size=bars).astype(float)

    return pd.DataFrame(
        {
            "open": np.round(opens, 2),
            "high": np.round(highs, 2),
            "low": np.round(lows, 2),
            "close": np.round(closes, 2),
            "volume": volumes,
        },
        index=pd.DatetimeIndex(idx, tz="UTC"),
    )


class MarketDataProvider:
    """Unified market data fetcher supporting MT5, yfinance, and offline synthetic fallback."""

    def __init__(self, config: TradingConfig):
        self.config = config
        self._mt5_module = None
        self._mt5_connected = False

    def _try_connect_mt5(self) -> bool:
        if not self.config.mt5_enabled:
            return False
        try:
            import MetaTrader5 as mt5  # type: ignore
        except ImportError:
            logger.debug("MetaTrader5 Python package not installed; falling back to public data.")
            return False

        self._mt5_module = mt5
        init_kwargs = {}
        if self.config.mt5_terminal_path:
            init_kwargs["path"] = self.config.mt5_terminal_path
        if self.config.mt5_login and self.config.mt5_password and self.config.mt5_server:
            try:
                init_kwargs["login"] = int(self.config.mt5_login)
                init_kwargs["password"] = self.config.mt5_password
                init_kwargs["server"] = self.config.mt5_server
            except ValueError:
                logger.warning("MT5_LOGIN is not an integer; attempting default terminal session.")

        if not mt5.initialize(**init_kwargs):
            logger.warning("MT5 initialize failed: %s", mt5.last_error())
            self._mt5_connected = False
            return False

        self._mt5_connected = True
        return True

    def _resolve_mt5_symbol(self, mt5) -> Optional[str]:
        candidates = [self.config.symbol] + [
            s for s in self.config.mt5_symbol_aliases if s != self.config.symbol
        ]
        for sym in candidates:
            info = mt5.symbol_info(sym)
            if info is not None:
                if not info.visible:
                    mt5.symbol_select(sym, True)
                return sym

        # Auto-discover broker-specific Gold symbols (e.g., XAUUSD.vx, XAUUSD.r, XAUUSD_i, GOLD.pro)
        for pattern in ("*XAUUSD*", "*XAU*USD*", "*GOLD*"):
            try:
                matched = mt5.symbols_get(pattern)
            except Exception:
                matched = None
            if not matched:
                continue
            # Prefer visible Market Watch symbols, then shortest/cleanest name
            ordered = sorted(
                matched,
                key=lambda item: (0 if getattr(item, "visible", False) else 1, len(item.name), item.name),
            )
            chosen = ordered[0].name
            mt5.symbol_select(chosen, True)
            logger.info("Auto-discovered MT5 Gold symbol: %s", chosen)
            return chosen
        return None

    def _mt5_timeframe(self, mt5, tf: str):
        mapping = {
            "M5": mt5.TIMEFRAME_M5,
            "M15": mt5.TIMEFRAME_M15,
            "M30": mt5.TIMEFRAME_M30,
            "H1": mt5.TIMEFRAME_H1,
            "H4": mt5.TIMEFRAME_H4,
            "D1": mt5.TIMEFRAME_D1,
        }
        return mapping.get(tf.upper(), mt5.TIMEFRAME_M15)

    def _fetch_mt5_gold(self, timeframes: Tuple[str, ...], bars: int = 500) -> Optional[Tuple[str, Dict[str, pd.DataFrame], float, float, float]]:
        if not self._try_connect_mt5():
            return None
        mt5 = self._mt5_module
        resolved = self._resolve_mt5_symbol(mt5)
        if not resolved:
            logger.warning("No matching Gold symbol found in MT5 Market Watch.")
            return None

        candles: Dict[str, pd.DataFrame] = {}
        for tf in timeframes:
            rates = mt5.copy_rates_from_pos(resolved, self._mt5_timeframe(mt5, tf), 0, bars)
            if rates is None or len(rates) < 50:
                logger.warning("MT5 returned insufficient bars for %s %s", resolved, tf)
                return None
            df = _standardize_ohlcv(pd.DataFrame(rates))
            candles[tf] = df

        tick = mt5.symbol_info_tick(resolved)
        info = mt5.symbol_info(resolved)
        if tick is not None and info is not None and info.point > 0:
            bid = float(tick.bid)
            ask = float(tick.ask)
            spread_points = round((ask - bid) / info.point, 1)
        else:
            last_close = float(candles[timeframes[0]]["close"].iloc[-1])
            bid, ask, spread_points = last_close, round(last_close + 0.25, 2), 25.0

        return resolved, candles, bid, ask, spread_points

    def _fetch_yfinance_series(self, ticker: str, interval: str, period: str) -> pd.DataFrame:
        try:
            import yfinance as yf  # type: ignore

            raw = yf.download(
                tickers=ticker,
                interval=interval,
                period=period,
                progress=False,
                auto_adjust=False,
                threads=False,
            )
            return _standardize_ohlcv(raw)
        except Exception as exc:
            logger.debug("yfinance fetch failed for %s (%s/%s): %s", ticker, interval, period, exc)
            return pd.DataFrame()

    def _fetch_public_gold(self, timeframes: Tuple[str, ...], bars: int = 500) -> Optional[Tuple[str, Dict[str, pd.DataFrame], float, float, float]]:
        if not self.config.use_public_fallback:
            return None

        candles: Dict[str, pd.DataFrame] = {}
        ticker_used = "GC=F"
        for tf in timeframes:
            interval, period = YFINANCE_TF_MAP.get(tf.upper(), ("15m", "30d"))
            df = self._fetch_yfinance_series("GC=F", interval, period)
            if df.empty:
                df = self._fetch_yfinance_series("XAUUSD=X", interval, period)
                ticker_used = "XAUUSD=X"
            if df.empty:
                return None

            if tf.upper() == "H4":
                df = (
                    df.resample("4h")
                    .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
                    .dropna()
                )
            candles[tf] = df.tail(bars)

        last_close = float(candles[timeframes[0]]["close"].iloc[-1])
        bid = round(last_close, 2)
        ask = round(last_close + 0.25, 2)
        return ticker_used, candles, bid, ask, 25.0

    def fetch_intermarket(self, allow_network: bool = True) -> Dict[str, pd.DataFrame]:
        """Fetch correlated macro assets (DXY, US10Y, VIX, SPX, Silver)."""
        if not allow_network:
            return {}
        results: Dict[str, pd.DataFrame] = {}
        for name, ticker in INTERMARKET_TICKERS.items():
            df = self._fetch_yfinance_series(ticker, interval="60m", period="15d")
            if not df.empty and len(df) >= 25:
                results[name] = df.tail(200)
        return results

    def fetch_training_history(self, timeframe: str = "M15", bars: int = 2500, offline_demo: bool = False) -> Tuple[pd.DataFrame, str]:
        """Fetch extended historical OHLCV data for Neural Network training & backtesting."""
        if not offline_demo:
            mt5_res = self._fetch_mt5_gold((timeframe,), bars=bars)
            if mt5_res is not None:
                return mt5_res[1][timeframe], f"MT5:{mt5_res[0]}"

            interval, period = YFINANCE_TF_MAP.get(timeframe.upper(), ("15m", "60d"))
            if timeframe.upper() == "M15":
                period = "60d"
            elif timeframe.upper() == "H1":
                period = "730d"
            df = self._fetch_yfinance_series("GC=F", interval, period)
            if not df.empty and len(df) >= 300:
                if timeframe.upper() == "H4":
                    df = (
                        df.resample("4h")
                        .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
                        .dropna()
                    )
                return df.tail(bars), "yfinance:GC=F"

        logger.info("Using synthetic historical XAUUSD data (%s bars) for offline training/testing.", bars)
        return generate_synthetic_gold_ohlcv(bars=bars, timeframe=timeframe, seed=2026), "synthetic_demo"

    def get_market_context(self, bars: int = 400, offline_demo: bool = False) -> MarketContext:
        """Build complete multi-timeframe MarketContext for all robots."""
        tfs = (self.config.primary_tf, self.config.trend_tf, self.config.confirm_tf)
        now_utc = datetime.now(timezone.utc)

        if not offline_demo:
            mt5_res = self._fetch_mt5_gold(tfs, bars=bars)
            if mt5_res is not None:
                resolved, candles, bid, ask, spread = mt5_res
                intermarket = self.fetch_intermarket(allow_network=True)
                return MarketContext(
                    symbol=self.config.symbol,
                    resolved_symbol=resolved,
                    timestamp_utc=now_utc,
                    data_source=f"MT5 ({resolved})",
                    primary_tf=self.config.primary_tf,
                    trend_tf=self.config.trend_tf,
                    confirm_tf=self.config.confirm_tf,
                    candles=candles,
                    bid=bid,
                    ask=ask,
                    spread_points=spread,
                    intermarket=intermarket,
                )

            pub_res = self._fetch_public_gold(tfs, bars=bars)
            if pub_res is not None:
                resolved, candles, bid, ask, spread = pub_res
                intermarket = self.fetch_intermarket(allow_network=True)
                return MarketContext(
                    symbol=self.config.symbol,
                    resolved_symbol=resolved,
                    timestamp_utc=now_utc,
                    data_source=f"Public/yfinance ({resolved})",
                    primary_tf=self.config.primary_tf,
                    trend_tf=self.config.trend_tf,
                    confirm_tf=self.config.confirm_tf,
                    candles=candles,
                    bid=bid,
                    ask=ask,
                    spread_points=spread,
                    intermarket=intermarket,
                )

        # Offline synthetic fallback so local testing works smoothly without internet/MT5
        candles = {
            self.config.primary_tf: generate_synthetic_gold_ohlcv(bars=bars, timeframe=self.config.primary_tf, seed=101),
            self.config.trend_tf: generate_synthetic_gold_ohlcv(bars=bars, timeframe=self.config.trend_tf, seed=102),
            self.config.confirm_tf: generate_synthetic_gold_ohlcv(bars=bars, timeframe=self.config.confirm_tf, seed=103),
        }
        last_close = float(candles[self.config.primary_tf]["close"].iloc[-1])
        # Correlated synthetic intermarket for demo consistency
        intermarket = {
            "DXY": generate_synthetic_gold_ohlcv(bars=120, timeframe="H1", seed=201, base_price=104.0),
            "US10Y": generate_synthetic_gold_ohlcv(bars=120, timeframe="H1", seed=202, base_price=4.25),
            "VIX": generate_synthetic_gold_ohlcv(bars=120, timeframe="H1", seed=203, base_price=16.5),
            "XAG": generate_synthetic_gold_ohlcv(bars=120, timeframe="H1", seed=204, base_price=31.2),
        }
        return MarketContext(
            symbol=self.config.symbol,
            resolved_symbol=self.config.symbol,
            timestamp_utc=now_utc,
            data_source="synthetic_demo",
            primary_tf=self.config.primary_tf,
            trend_tf=self.config.trend_tf,
            confirm_tf=self.config.confirm_tf,
            candles=candles,
            bid=round(last_close, 2),
            ask=round(last_close + 0.25, 2),
            spread_points=25.0,
            intermarket=intermarket,
        )

    def get_mt5_account_summary(self) -> Dict[str, object]:
        """Fetch live MT5 account balance, equity, margin, and open positions."""
        if not self._try_connect_mt5():
            return {"connected": False, "reason": "MT5 lokal tidak terhubung."}

        mt5 = self._mt5_module
        acct = mt5.account_info()
        if acct is None:
            return {"connected": False, "reason": "Gagal membaca info akun MT5."}

        positions_raw = mt5.positions_get() or []
        positions = []
        floating_total = 0.0
        for p in positions_raw:
            pnl = float(getattr(p, "profit", 0.0)) + float(getattr(p, "swap", 0.0))
            floating_total += pnl
            ptype = "BUY" if int(getattr(p, "type", 0)) == 0 else "SELL"
            positions.append(
                {
                    "ticket": int(p.ticket),
                    "symbol": str(p.symbol),
                    "type": ptype,
                    "volume": float(p.volume),
                    "open_price": round(float(p.price_open), 2),
                    "current_price": round(float(p.price_current), 2),
                    "sl": round(float(p.sl), 2),
                    "tp": round(float(p.tp), 2),
                    "profit": round(pnl, 2),
                    "magic": int(getattr(p, "magic", 0)),
                }
            )

        return {
            "connected": True,
            "server": str(getattr(acct, "server", "")),
            "currency": str(getattr(acct, "currency", "USD")),
            "balance": round(float(acct.balance), 2),
            "equity": round(float(acct.equity), 2),
            "margin_free": round(float(acct.margin_free), 2),
            "floating_pnl": round(floating_total, 2),
            "open_count": len(positions),
            "positions": positions,
        }

    def get_mt5_trade_recap(self) -> Dict[str, object]:
        """Compute today's and last 7 days' closed trade stats from MT5 deal history."""
        if not self._try_connect_mt5():
            return {"connected": False, "reason": "MT5 lokal tidak terhubung."}

        mt5 = self._mt5_module
        now_utc = datetime.now(timezone.utc)
        # Add +24h upper buffer because MT5 history_deals_get filters by broker server time (e.g. UTC+2/UTC+3)
        query_end = now_utc + timedelta(hours=24)
        today_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(hours=4)
        week_start = now_utc - timedelta(days=7)

        def _summarize(dt_from: datetime) -> Dict[str, object]:
            deals = mt5.history_deals_get(dt_from, query_end) or []
            wins = 0
            losses = 0
            gross_profit = 0.0
            gross_loss = 0.0
            net_pnl = 0.0
            for d in deals:
                # Only count actual BUY/SELL closed deals (type 0/1; entry OUT=1, INOUT=2, OUT_BY=3)
                deal_type = int(getattr(d, "type", -1))
                entry_type = int(getattr(d, "entry", -1))
                if deal_type not in (0, 1) or entry_type not in (1, 2, 3):
                    continue
                pnl = (
                    float(getattr(d, "profit", 0.0))
                    + float(getattr(d, "swap", 0.0))
                    + float(getattr(d, "commission", 0.0))
                )
                net_pnl += pnl
                if pnl >= 0:
                    wins += 1
                    gross_profit += pnl
                else:
                    losses += 1
                    gross_loss += abs(pnl)
            total = wins + losses
            win_rate = round((wins / total) * 100.0, 1) if total > 0 else 0.0
            pf = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)
            return {
                "trades": total,
                "wins": wins,
                "losses": losses,
                "win_rate_pct": win_rate,
                "profit_factor": pf,
                "net_pnl": round(net_pnl, 2),
            }

        acct = mt5.account_info()
        currency = str(getattr(acct, "currency", "USD")) if acct is not None else "USD"
        return {
            "connected": True,
            "currency": currency,
            "today": _summarize(today_start),
            "last_7d": _summarize(week_start),
        }

    def get_last_closed_deal(self) -> Optional[Dict[str, object]]:
        """Fetch the most recent closed BUY/SELL deal from MT5 (for TP/SL close notifications)."""
        if not self._try_connect_mt5():
            return None
        mt5 = self._mt5_module
        now_utc = datetime.now(timezone.utc)
        deals = mt5.history_deals_get(now_utc - timedelta(hours=24), now_utc + timedelta(hours=24)) or []
        closed = [
            d for d in deals
            if int(getattr(d, "type", -1)) in (0, 1) and int(getattr(d, "entry", -1)) in (1, 2, 3)
        ]
        if not closed:
            return None
        last = closed[-1]
        pnl = (
            float(getattr(last, "profit", 0.0))
            + float(getattr(last, "swap", 0.0))
            + float(getattr(last, "commission", 0.0))
        )
        reason_code = int(getattr(last, "reason", -1))
        # MT5 DEAL_REASON_EXPERT=3, DEAL_REASON_SL=4, DEAL_REASON_TP=5
        if reason_code == 5:
            close_reason = "TAKE PROFIT (TP)"
        elif reason_code == 4:
            close_reason = "STOP LOSS / TRAILING (SL)"
        elif reason_code == 3:
            close_reason = "TAKE PROFIT / TRAIL (STEALTH)" if pnl >= 0.0 else "STOP LOSS (STEALTH)"
        else:
            close_reason = "PROFIT CLOSED" if pnl >= 0.0 else "CLOSED"

        acct = mt5.account_info()
        currency = str(getattr(acct, "currency", "USD")) if acct is not None else "USD"
        balance = round(float(acct.balance), 2) if acct is not None else 0.0
        return {
            "ticket": int(getattr(last, "ticket", 0)),
            "position_id": int(getattr(last, "position_id", 0)),
            "symbol": str(getattr(last, "symbol", "")),
            "volume": float(getattr(last, "volume", 0.0)),
            "close_price": round(float(getattr(last, "price", 0.0)), 2),
            "pnl": round(pnl, 2),
            "close_reason": close_reason,
            "balance": balance,
            "currency": currency,
        }

    def shutdown(self) -> None:
        if self._mt5_connected and self._mt5_module is not None:
            try:
                self._mt5_module.shutdown()
            except Exception:
                pass
            self._mt5_connected = False
