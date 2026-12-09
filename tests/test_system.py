"""End-to-end automated tests for Gold AI Multi-Robot Trading System."""

from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException
import pytest

from ai.backtester import backtest_neural_network
from ai.trainer import train_gold_neural_network
from config import TradingConfig
from core.data_provider import MarketDataProvider, generate_synthetic_gold_ohlcv
from core.indicators import enrich_dataframe
from core.models import Direction, RobotVote
from engine.consensus import ConsensusEngine
from integrations.bridge_server import create_bridge_app
from integrations.signal_store import SignalStore
from integrations.telegram_notifier import TelegramNotifier
from main import GoldTradingOrchestrator
from robots.sentiment_robot import score_headline_for_gold


def _make_test_config(tmp_path: Path) -> TradingConfig:
    cfg = TradingConfig(
        mt5_enabled=False,
        use_public_fallback=False,
        telegram_enabled=False,
        nn_model_path=tmp_path / "gold_test_nn.pt",
        database_path=tmp_path / "signals_test.db",
        mt5_common_files_dir=tmp_path / "mt5_common",
        bridge_api_key="test-key-123",
        min_signal_confidence=55.0,
        auto_trade_min_confidence=65.0,
    )
    cfg.ensure_directories()
    return cfg


def test_indicators_and_synthetic_data() -> None:
    df = generate_synthetic_gold_ohlcv(bars=250, timeframe="M15", seed=7)
    assert len(df) == 250
    en = enrich_dataframe(df)
    for col in ["ema_9", "ema_21", "ema_50", "ema_200", "rsi_14", "macd_hist", "atr_14", "adx_14", "bb_pos", "vol_ratio"]:
        assert col in en.columns
        assert not en[col].isna().any()


def test_mt5_rates_with_both_tick_and_real_volume() -> None:
    """Regression test: MT5 copy_rates returns both tick_volume and real_volume."""
    import pandas as pd
    from core.data_provider import _standardize_ohlcv

    base = generate_synthetic_gold_ohlcv(bars=80, timeframe="M15", seed=11)
    mt5_like = pd.DataFrame(
        {
            "time": (base.index.astype("int64") // 10**9),
            "open": base["open"].values,
            "high": base["high"].values,
            "low": base["low"].values,
            "close": base["close"].values,
            "tick_volume": base["volume"].values,
            "spread": 28,
            "real_volume": 0.0,
        }
    )
    std = _standardize_ohlcv(mt5_like)
    assert list(std.columns) == ["open", "high", "low", "close", "volume"]
    en = enrich_dataframe(std)
    assert "vol_ratio" in en.columns
    assert not en["vol_ratio"].isna().any()


def test_gold_sentiment_lexicon_polarity() -> None:
    bull = score_headline_for_gold("Gold surges to record high as dovish Fed signals rate cut and dollar weakens")
    bear = score_headline_for_gold("Gold plunges as hawkish Fed warns of rate hike and yields surge")
    assert bull > 0.4
    assert bear < -0.4


def test_pytorch_nn_training_inference_and_backtest(tmp_path: Path) -> None:
    cfg = _make_test_config(tmp_path)
    df = generate_synthetic_gold_ohlcv(bars=500, timeframe="M15", seed=99)

    metrics = train_gold_neural_network(
        df=df,
        save_path=cfg.nn_model_path,
        seq_len=24,
        horizon=10,
        epochs=6,
        batch_size=32,
        device="cpu",
        data_source="unit_test",
    )
    assert cfg.nn_model_path.exists()
    assert metrics["train_samples"] > 100
    assert metrics["val_samples"] > 20
    assert "gbdt_directional_accuracy_pct" in metrics
    assert "blend_nn_weight" in metrics

    bt = backtest_neural_network(df=df, model_path=cfg.nn_model_path, min_prob=0.38, min_margin=0.05)
    assert bt["mode"] == "AI_ENSEMBLE"
    assert "win_rate_pct" in bt
    assert "max_drawdown_pct" in bt


def test_consensus_veto_and_risk_levels(tmp_path: Path) -> None:
    cfg = _make_test_config(tmp_path)
    provider = MarketDataProvider(cfg)
    ctx = provider.get_market_context(bars=220, offline_demo=True)

    strong_buy_votes = [
        RobotVote("technical", "Tech", Direction.BUY, 0.82, 0.08, 0.10, 82.0, 0.74, True, False, "", "Bullish"),
        RobotVote("neural_network", "NN", Direction.BUY, 0.78, 0.10, 0.12, 78.0, 0.68, True, False, "", "NN Buy"),
        RobotVote("intermarket", "Macro", Direction.BUY, 0.74, 0.12, 0.14, 74.0, 0.62, True, False, "", "DXY down"),
        RobotVote("fundamental", "Fund", Direction.WAIT, 0.25, 0.25, 0.50, 50.0, 0.0, True, True, "CPI Blackout", "News"),
    ]

    engine = ConsensusEngine(cfg)
    sig = engine.aggregate(ctx, strong_buy_votes)
    assert sig.decision == Direction.BUY
    assert sig.buy_confidence > sig.sell_confidence
    assert sig.risk_levels is not None
    assert sig.risk_levels.stop_loss < sig.risk_levels.entry < sig.risk_levels.tp1 < sig.risk_levels.tp2 < sig.risk_levels.tp3
    # News veto must block auto-trade even when directional confidence is high
    assert sig.auto_trade_allowed is False
    assert "CPI Blackout" in sig.blocked_reason


def test_full_orchestrator_telegram_and_bridge_api(tmp_path: Path) -> None:
    cfg = _make_test_config(tmp_path)
    # Train quick NN model so all 6 robots (including NN) run
    df = generate_synthetic_gold_ohlcv(bars=450, timeframe="M15", seed=123)
    train_gold_neural_network(
        df=df,
        save_path=cfg.nn_model_path,
        seq_len=24,
        horizon=10,
        epochs=4,
        batch_size=32,
        device="cpu",
        data_source="unit_test",
    )

    orch = GoldTradingOrchestrator(cfg)
    signal = orch.run_single_scan(offline_demo=True, notify=False)
    assert len(signal.votes) == 9
    assert abs((signal.buy_confidence + signal.sell_confidence + signal.neutral_confidence) - 100.0) <= 0.2

    # Check MT5 Common File sync
    mt5_file = cfg.mt5_common_files_dir / "gold_ai_signal.json"
    assert mt5_file.exists()

    # Check Telegram formatting
    notifier = TelegramNotifier(cfg)
    msg = notifier.format_message(signal)
    assert "GOLD AI MULTI-ROBOT SIGNAL" in msg
    assert signal.signal_id in msg

    # Check FastAPI MT5 Bridge & Dashboard route handlers directly (sandbox-safe)
    app = create_bridge_app(
        cfg,
        orch.store,
        scan_callback=lambda: orch.run_single_scan(offline_demo=True, notify=False),
        dashboard_callback=orch.get_dashboard_state,
        robot_update_callback=lambda items: orch.update_robots(items, offline_demo=True),
    )
    routes = {r.path: r.endpoint for r in app.routes if hasattr(r, "endpoint")}

    health_res = routes["/health"]()
    assert health_res["status"] == "ok"
    assert health_res["has_signal"] is True

    # Unauthorized without API key
    with pytest.raises(HTTPException) as exc_info:
        routes["/api/v1/signal/latest"](x_api_key=None, api_key=None)
    assert exc_info.value.status_code == 401

    # Authorized with query param (how MQL5 WebRequest connects)
    body = routes["/api/v1/signal/latest"](x_api_key=None, api_key="test-key-123")
    assert body["signal_id"] == signal.signal_id
    assert "buy_confidence" in body
    assert "tp2" in body
    assert "sl" in body

    # Dashboard state includes signal, live candles, and dynamic robot configs
    dash = routes["/api/v1/dashboard"]()
    assert dash["signal"]["signal_id"] == signal.signal_id
    assert len(dash["candles"]) > 10
    assert len(dash["robot_configs"]) == 9

    # Dynamic robot toggle (user can enable/disable robots as needed)
    from integrations.bridge_server import ExecutionReport, RobotConfigItem, RobotConfigUpdate

    updated = routes["/api/v1/dashboard/robots"](
        RobotConfigUpdate(
            robots=[
                RobotConfigItem(name="technical", enabled=True, weight=0.5),
                RobotConfigItem(name="neural_network", enabled=True, weight=0.5),
                RobotConfigItem(name="sentiment", enabled=False, weight=0.1),
            ]
        )
    )
    assert len(updated["signal"]["votes"]) == 8

    # Report MT5 execution feedback
    exec_res = routes["/api/v1/execution"](
        report=ExecutionReport(
            signal_id=signal.signal_id,
            status="EXECUTED",
            ticket=987654,
            action="BUY",
            volume=0.05,
            fill_price=2650.50,
            sl=2642.00,
            tp=2667.50,
            message="OK",
        ),
        x_api_key=None,
        api_key="test-key-123",
    )
    assert exec_res["status"] == "recorded"


def test_telegram_interactive_bot_menu_and_security(tmp_path: Path) -> None:
    from integrations.telegram_bot import TELEGRAM_MENU_COMMANDS, TelegramBotController

    cfg = _make_test_config(tmp_path)
    cfg.telegram_enabled = True
    cfg.telegram_bot_token = "123456:TESTTOKEN"
    cfg.telegram_chat_id = "999888777"

    orch = GoldTradingOrchestrator(cfg)
    orch.run_single_scan(offline_demo=True, notify=False)

    sent_calls = []

    class _DummyResp:
        status_code = 200

        def json(self):
            return {"ok": True, "result": True}

    def _fake_post(url, json=None, timeout=10):
        sent_calls.append((url, json))
        return _DummyResp()

    bot = TelegramBotController(cfg, orch, offline_demo=True, http_post=_fake_post)

    # 1. Native Telegram Menu registration (setMyCommands)
    assert bot.register_menu_commands() is True
    assert sent_calls[-1][0].endswith("/setMyCommands")
    assert len(sent_calls[-1][1]["commands"]) == len(TELEGRAM_MENU_COMMANDS)

    # 2. Reject unauthorized chat_id
    unauth = bot.handle_update({"message": {"chat": {"id": 111222333}, "text": "/pause"}})
    assert unauth is False
    assert orch.auto_trade_paused is False

    # 3. Authorized /menu sends inline keyboard
    ok_menu = bot.handle_update({"message": {"chat": {"id": 999888777}, "text": "/menu"}})
    assert ok_menu is True
    assert "inline_keyboard" in sent_calls[-1][1]["reply_markup"]

    # 4. Authorized /pause disables MT5 auto_trade_allowed immediately in Common JSON
    ok_pause = bot.handle_update({"message": {"chat": {"id": 999888777}, "text": "/pause"}})
    assert ok_pause is True
    assert orch.auto_trade_paused is True
    mt5_payload = orch.store.get_latest_mt5_payload()
    assert mt5_payload is not None and mt5_payload["auto_trade_allowed"] == 0

    # 5. Inline callback toggle_robot works and /resume re-enables
    ok_cb = bot.handle_update(
        {
            "callback_query": {
                "id": "cb1",
                "data": "toggle_robot:sentiment",
                "message": {"chat": {"id": 999888777}},
            }
        }
    )
    assert ok_cb is True
    assert orch.enabled_robots["sentiment"] is False

    ok_resume = bot.handle_update({"message": {"chat": {"id": 999888777}, "text": "/resume"}})
    assert ok_resume is True
    assert orch.auto_trade_paused is False

    # 6. /audit command works cleanly
    ok_audit = bot.handle_update({"message": {"chat": {"id": 999888777}, "text": "/audit"}})
    assert ok_audit is True
    assert "AUDIT PERFORMA" in sent_calls[-1][1]["text"]


def test_smc_liquidity_sweep_detection(tmp_path: Path) -> None:
    from robots.smc_robot import SMCLiquidityRobot

    cfg = _make_test_config(tmp_path)
    provider = MarketDataProvider(cfg)
    ctx = provider.get_market_context(bars=120, offline_demo=True)

    # Craft an unmistakable Bullish Liquidity Sweep on the final candle
    df = ctx.candles[cfg.primary_tf].copy()
    prior_low = float(df.iloc[-30:-5]["low"].min())
    last_idx = df.index[-1]
    df.loc[last_idx, "open"] = prior_low + 0.5
    df.loc[last_idx, "low"] = prior_low - 4.5
    df.loc[last_idx, "close"] = prior_low + 3.5
    df.loc[last_idx, "high"] = prior_low + 4.0
    ctx.candles[cfg.primary_tf] = df

    smc = SMCLiquidityRobot(cfg)
    vote = smc.analyze(ctx)
    assert vote.available is True
    assert vote.score > 0.25
    assert "BULLISH_SWEEP" in str(vote.details.get("liquidity_sweep", ""))


def test_smart_abstention_consensus_and_scalping_mode(tmp_path: Path) -> None:
    import numpy as np

    cfg = _make_test_config(tmp_path)
    cfg.apply_trading_mode("scalping")
    assert cfg.primary_tf == "M5"
    assert cfg.scan_interval_seconds == 60
    assert cfg.auto_trade_min_confidence == 70.0

    provider = MarketDataProvider(cfg)
    ctx = provider.get_market_context(bars=220, offline_demo=True)
    # Give M15 a clear bullish trend so sideways-chop guard recognizes a trending market
    for tf in (cfg.primary_tf, cfg.trend_tf):
        df = ctx.candles[tf].copy()
        ramp = np.linspace(3700.0, 3780.0, len(df))
        df["open"] = ramp - 0.5
        df["close"] = ramp
        df["high"] = ramp + 1.5
        df["low"] = ramp - 1.5
        ctx.candles[tf] = df
    ctx.bid = 3780.0
    ctx.ask = 3780.25

    # Technical + AI Ensemble strongly agree BUY while 4 event-driven robots abstain (WAIT 84%)
    votes = [
        RobotVote("technical", "Tech", Direction.BUY, 0.78, 0.08, 0.14, 78.0, 0.72, True, False, "", "M5/M15/H1 Bull"),
        RobotVote("neural_network", "AI", Direction.BUY, 0.68, 0.14, 0.18, 68.0, 0.58, True, False, "", "Ensemble Buy"),
        RobotVote("smc_liquidity", "SMC", Direction.WAIT, 0.08, 0.08, 0.84, 84.0, 0.02, True, False, "", "No sweep"),
        RobotVote("fundamental", "Fund", Direction.WAIT, 0.08, 0.08, 0.84, 84.0, 0.0, True, False, "", "No news"),
        RobotVote("intermarket", "Macro", Direction.WAIT, 0.10, 0.10, 0.80, 80.0, 0.05, True, False, "", "Flat"),
        RobotVote("volatility_session", "Vol", Direction.WAIT, 0.09, 0.09, 0.82, 82.0, 0.04, True, False, "", "Normal"),
        RobotVote("performance_auditor", "Audit", Direction.WAIT, 0.08, 0.08, 0.84, 84.0, 0.0, True, False, "", "Coach"),
    ]
    engine = ConsensusEngine(cfg)
    sig = engine.aggregate(ctx, votes)
    assert sig.decision == Direction.BUY
    assert sig.final_confidence >= 70.0
    assert sig.auto_trade_allowed is True
    assert sig.risk_levels is not None and sig.risk_levels.tp2 > sig.risk_levels.entry > sig.risk_levels.stop_loss


def test_champion_challenger_and_open_position_guard(tmp_path: Path) -> None:
    from ai.trainer import train_with_champion_challenger

    cfg = _make_test_config(tmp_path)
    df = generate_synthetic_gold_ohlcv(bars=450, timeframe="M5", seed=77)

    # 1. Initial run creates & promotes first Champion
    first = train_with_champion_challenger(
        df=df,
        save_path=cfg.nn_model_path,
        seq_len=24,
        horizon=10,
        epochs=4,
        batch_size=32,
        device="cpu",
        data_source="unit_test",
    )
    assert first["promoted"] is True
    assert cfg.nn_model_path.exists()

    # 2. Second run compares Challenger vs Champion on identical latest validation slice
    second = train_with_champion_challenger(
        df=df,
        save_path=cfg.nn_model_path,
        seq_len=24,
        horizon=10,
        epochs=4,
        batch_size=32,
        device="cpu",
        data_source="unit_test",
    )
    assert second["champion"] is not None
    assert second["challenger"] is not None
    assert isinstance(second["promoted"], bool)
    assert cfg.nn_model_path.exists()
    # Temporary challenger file must be cleaned up either way
    assert not cfg.nn_model_path.with_name(cfg.nn_model_path.stem + "_challenger.pt").exists()

    # 3. Scheduled auto-retrain MUST defer when MT5 has an open position
    orch = GoldTradingOrchestrator(cfg)
    cfg.auto_retrain_enabled = True
    cfg.auto_retrain_interval_hours = 1.0
    orch.get_mt5_summary = lambda: {"connected": True, "open_count": 1}  # type: ignore
    orch._read_nn_metrics = lambda: {"trained_at_utc": "2020-01-01T00:00:00+00:00"}  # type: ignore

    check = orch.maybe_run_scheduled_retrain(offline_demo=True)
    assert check["triggered"] is False
    assert check["reason"] == "open_positions"


def test_anti_counter_trend_gate_and_sentiment_non_blocking(tmp_path: Path) -> None:
    import numpy as np
    import pandas as pd

    cfg = _make_test_config(tmp_path)
    cfg.apply_trading_mode("scalping")
    provider = MarketDataProvider(cfg)
    ctx = provider.get_market_context(bars=220, offline_demo=True)

    # Craft an unmistakable strong H1 & M15 bull rally (like Gold 3586 -> 3736)
    for tf in (cfg.primary_tf, cfg.trend_tf, cfg.confirm_tf):
        df = ctx.candles[tf].copy()
        n = len(df)
        ramp = np.linspace(3580.0, 3736.0, n)
        df["open"] = ramp - 0.8
        df["close"] = ramp
        df["high"] = ramp + 2.0
        df["low"] = ramp - 1.8
        ctx.candles[tf] = df
    ctx.bid = 3736.0
    ctx.ask = 3736.3

    engine = ConsensusEngine(cfg)

    # Case A: Counter-trend SELL during strong H1 bull rally MUST be blocked!
    sell_votes = [
        RobotVote("technical", "Tech", Direction.SELL, 0.10, 0.78, 0.12, 78.0, -0.70, True, False, "", "Pullback"),
        RobotVote("neural_network", "AI", Direction.SELL, 0.15, 0.70, 0.15, 70.0, -0.55, True, False, "", "AI Sell"),
        RobotVote("sentiment", "Sent", Direction.SELL, 0.10, 0.65, 0.25, 65.0, -0.50, True, False, "", "Bearish news"),
    ]
    sig_sell = engine.aggregate(ctx, sell_votes)
    assert sig_sell.auto_trade_allowed is False
    assert "Anti-Lawan Tren" in sig_sell.blocked_reason

    # Case B: With-trend Technical BUY +75% MUST NOT be paralyzed by tiny 4% Sentiment SELL!
    buy_votes = [
        RobotVote("technical", "Tech", Direction.BUY, 0.80, 0.08, 0.12, 80.0, 0.75, True, False, "", "Strong Bull"),
        RobotVote("neural_network", "AI", Direction.WAIT, 0.36, 0.34, 0.30, 36.0, 0.02, True, False, "", "Neutral"),
        RobotVote("smc_liquidity", "SMC", Direction.WAIT, 0.08, 0.08, 0.84, 84.0, 0.0, True, False, "", "No sweep"),
        RobotVote("fundamental", "Fund", Direction.WAIT, 0.08, 0.08, 0.84, 84.0, 0.0, True, False, "", "No news"),
        RobotVote("intermarket", "Macro", Direction.WAIT, 0.10, 0.10, 0.80, 80.0, 0.0, True, False, "", "Flat"),
        RobotVote("sentiment", "Sent", Direction.SELL, 0.15, 0.60, 0.25, 60.0, -0.45, True, False, "", "Minor bear news"),
        RobotVote("volatility_session", "Vol", Direction.BUY, 0.58, 0.14, 0.28, 58.0, 0.35, True, False, "", "Bull impulse"),
    ]
    sig_buy = engine.aggregate(ctx, buy_votes)
    assert sig_buy.decision == Direction.BUY
    assert sig_buy.final_confidence >= 60.0
    assert sig_buy.auto_trade_allowed is True


def test_sr_price_action_rejection_and_breakout_all_4_setups(tmp_path: Path) -> None:
    from robots.sr_price_action_robot import SRPriceActionRobot

    cfg = _make_test_config(tmp_path)
    provider = MarketDataProvider(cfg)
    sr_bot = SRPriceActionRobot(cfg)

    def _base_range_ctx():
        ctx = provider.get_market_context(bars=120, offline_demo=True)
        df = ctx.candles[cfg.primary_tf].copy()
        # Establish clean flat range: Support = 3600.0, Resistance = 3650.0
        df["open"] = 3625.0
        df["close"] = 3625.0
        df["high"] = 3630.0
        df["low"] = 3620.0
        # Plant clear swing high at 3650 and swing low at 3600 in prior window
        df.iloc[-25, df.columns.get_loc("high")] = 3650.0
        df.iloc[-25, df.columns.get_loc("close")] = 3646.0
        df.iloc[-18, df.columns.get_loc("low")] = 3600.0
        df.iloc[-18, df.columns.get_loc("close")] = 3604.0
        ctx.candles[cfg.primary_tf] = df
        return ctx

    # 1. Resistance Rejection -> SELL
    ctx1 = _base_range_ctx()
    df1 = ctx1.candles[cfg.primary_tf]
    df1.iloc[-3, df1.columns.get_loc("open")] = 3642.0
    df1.iloc[-3, df1.columns.get_loc("high")] = 3650.5
    df1.iloc[-3, df1.columns.get_loc("low")] = 3641.0
    df1.iloc[-3, df1.columns.get_loc("close")] = 3648.5
    df1.iloc[-2, df1.columns.get_loc("open")] = 3648.5
    df1.iloc[-2, df1.columns.get_loc("high")] = 3651.5
    df1.iloc[-2, df1.columns.get_loc("low")] = 3639.0
    df1.iloc[-2, df1.columns.get_loc("close")] = 3640.0
    df1.iloc[-1, df1.columns.get_loc("close")] = 3639.5
    v1 = sr_bot.analyze(ctx1)
    assert v1.direction == Direction.SELL
    assert v1.details["setup"] == "RESISTANCE_REJECTION_SELL"

    # 2. Resistance Breakout -> BUY
    ctx2 = _base_range_ctx()
    df2 = ctx2.candles[cfg.primary_tf]
    df2.iloc[-3, df2.columns.get_loc("close")] = 3648.0
    df2.iloc[-2, df2.columns.get_loc("open")] = 3648.0
    df2.iloc[-2, df2.columns.get_loc("low")] = 3647.5
    df2.iloc[-2, df2.columns.get_loc("high")] = 3660.0
    df2.iloc[-2, df2.columns.get_loc("close")] = 3658.5
    df2.iloc[-1, df2.columns.get_loc("close")] = 3659.0
    v2 = sr_bot.analyze(ctx2)
    assert v2.direction == Direction.BUY
    assert v2.details["setup"] == "RESISTANCE_BREAKOUT_BUY"

    # 3. Support Rejection -> BUY
    ctx3 = _base_range_ctx()
    df3 = ctx3.candles[cfg.primary_tf]
    df3.iloc[-3, df3.columns.get_loc("open")] = 3608.0
    df3.iloc[-3, df3.columns.get_loc("low")] = 3599.5
    df3.iloc[-3, df3.columns.get_loc("high")] = 3609.0
    df3.iloc[-3, df3.columns.get_loc("close")] = 3601.5
    df3.iloc[-2, df3.columns.get_loc("open")] = 3601.5
    df3.iloc[-2, df3.columns.get_loc("low")] = 3598.5
    df3.iloc[-2, df3.columns.get_loc("high")] = 3611.0
    df3.iloc[-2, df3.columns.get_loc("close")] = 3610.0
    df3.iloc[-1, df3.columns.get_loc("close")] = 3610.5
    v3 = sr_bot.analyze(ctx3)
    assert v3.direction == Direction.BUY
    assert v3.details["setup"] == "SUPPORT_REJECTION_BUY"

    # 4. Support Breakdown -> SELL
    ctx4 = _base_range_ctx()
    df4 = ctx4.candles[cfg.primary_tf]
    df4.iloc[-3, df4.columns.get_loc("close")] = 3602.0
    df4.iloc[-2, df4.columns.get_loc("open")] = 3602.0
    df4.iloc[-2, df4.columns.get_loc("high")] = 3602.5
    df4.iloc[-2, df4.columns.get_loc("low")] = 3590.0
    df4.iloc[-2, df4.columns.get_loc("close")] = 3591.5
    df4.iloc[-1, df4.columns.get_loc("close")] = 3591.0
    v4 = sr_bot.analyze(ctx4)
    assert v4.direction == Direction.SELL
    assert v4.details["setup"] == "SUPPORT_BREAKDOWN_SELL"


def test_telegram_quiet_while_in_trade_and_tp_sl_close_notice(tmp_path: Path) -> None:
    from core.models import TradeSignal
    from integrations.telegram_notifier import TelegramNotifier

    cfg = _make_test_config(tmp_path)
    cfg.telegram_enabled = True
    cfg.telegram_bot_token = "DUMMY_TOKEN"
    cfg.telegram_chat_id = "999888777"
    cfg.telegram_min_confidence = 55.0
    cfg.telegram_silent_while_in_trade = True
    cfg.require_user_approval = False

    notifier = TelegramNotifier(cfg)

    def _sig(direction: Direction, conf: float, sid: str = "SIG-1") -> TradeSignal:
        return TradeSignal(
            signal_id=sid,
            timestamp_utc="2026-12-07T00:00:00+00:00",
            epoch_utc=1796601600,
            symbol="XAUUSD",
            timeframe="M5",
            decision=direction,
            buy_confidence=conf if direction == Direction.BUY else 10.0,
            sell_confidence=conf if direction == Direction.SELL else 10.0,
            neutral_confidence=100.0 - conf,
            final_confidence=conf,
            composite_score=0.6 if direction == Direction.BUY else -0.6,
            auto_trade_allowed=direction != Direction.WAIT and conf >= 55.0,
            blocked_reason="",
            data_source="unit_test",
            current_price=3650.0,
            spread_points=25.0,
            risk_levels=None,
            votes=[],
            summary_text="unit test signal",
        )

    # 1. WAIT is always blocked for automatic Telegram delivery
    assert notifier.should_send(_sig(Direction.WAIT, 80.0), has_open_position=False) is False

    # 2. BUY/SELL below 55% is blocked
    assert notifier.should_send(_sig(Direction.BUY, 54.9), has_open_position=False) is False
    assert notifier.should_send(_sig(Direction.SELL, 52.0), has_open_position=False) is False

    # 3. BUY/SELL >= 55% is allowed when flat (no open position)
    assert notifier.should_send(_sig(Direction.BUY, 55.0), has_open_position=False) is True
    assert notifier.should_send(_sig(Direction.SELL, 72.5), has_open_position=False) is True

    # 4. While a trade is open, even high-confidence BUY/SELL is silenced
    assert notifier.should_send(_sig(Direction.BUY, 82.0), has_open_position=True) is False
    assert notifier.should_send(_sig(Direction.SELL, 79.0), has_open_position=True) is False

    # 5. Orchestrator transition: Open -> Closed triggers TP/SL notice + resets cooldown + sends fresh signal
    orch = GoldTradingOrchestrator(cfg)
    provider = MarketDataProvider(cfg)
    mock_ctx = provider.get_market_context(bars=120, offline_demo=True)
    orch.data_provider.get_market_context = lambda **kwargs: mock_ctx  # type: ignore

    actionable_sig = _sig(Direction.BUY, 68.0, sid="SIG-BUY-68")
    orch.consensus.aggregate = lambda ctx, votes: actionable_sig  # type: ignore

    mt5_state = {"connected": True, "open_count": 1}
    orch.get_mt5_summary = lambda: dict(mt5_state)  # type: ignore
    orch.data_provider.get_last_closed_deal = lambda: {  # type: ignore
        "ticket": 555001,
        "symbol": "XAUUSD.vxc",
        "volume": 0.01,
        "close_price": 3670.0,
        "pnl": 20.0,
        "close_reason": "TAKE PROFIT (TP)",
        "balance": 1020.0,
        "currency": "USC",
    }

    closed_notices: list = []
    sent_signals: list = []
    reset_calls: list = []

    def _fake_close_notice(deal: dict) -> bool:
        closed_notices.append(deal)
        return True

    def _fake_reset_cooldown() -> None:
        reset_calls.append(True)
        TelegramNotifier.reset_cooldown(orch.telegram)

    def _fake_send_signal(sig: TradeSignal, force: bool = False, has_open_position: bool = False) -> bool:
        if not orch.telegram.should_send(sig, force=force, has_open_position=has_open_position):
            return False
        sent_signals.append((sig.signal_id, has_open_position))
        return True

    orch.telegram.send_trade_closed_notice = _fake_close_notice  # type: ignore
    orch.telegram.reset_cooldown = _fake_reset_cooldown  # type: ignore
    orch.telegram.send_signal = _fake_send_signal  # type: ignore

    # Scan A: Trade is OPEN -> Telegram MUST stay silent, robots still scan and record state
    orch.run_single_scan(offline_demo=False, notify=True)
    assert orch._had_open_position is True
    assert len(closed_notices) == 0
    assert len(sent_signals) == 0

    # Scan B: Trade hits TP (open_count drops 1 -> 0) -> sends TP notice, resets cooldown, sends fresh BUY >= 55%
    mt5_state["open_count"] = 0
    orch.run_single_scan(offline_demo=False, notify=True)
    assert orch._had_open_position is False
    assert len(closed_notices) == 1
    assert closed_notices[0]["close_reason"] == "TAKE PROFIT (TP)"
    assert len(reset_calls) == 1
    assert sent_signals == [("SIG-BUY-68", False)]

    # Scan C: Still flat on next scan -> does NOT duplicate close notice
    orch.run_single_scan(offline_demo=False, notify=True)
    assert len(closed_notices) == 1


def test_anti_falling_knife_and_anti_fomo_entry_guards(tmp_path: Path) -> None:
    import numpy as np

    cfg = _make_test_config(tmp_path)
    cfg.apply_trading_mode("scalping")
    provider = MarketDataProvider(cfg)
    engine = ConsensusEngine(cfg)

    buy_votes = [
        RobotVote("technical", "Tech", Direction.BUY, 0.78, 0.08, 0.14, 78.0, 0.72, True, False, "", "Lagging Bull"),
        RobotVote("neural_network", "AI", Direction.BUY, 0.70, 0.12, 0.18, 70.0, 0.60, True, False, "", "AI Buy"),
    ]

    # Case 1: Active M5 falling knife (sharp drop below EMA9 < EMA21 with consecutive red candles) -> MUST block BUY
    ctx_knife = provider.get_market_context(bars=120, offline_demo=True)
    df_k = ctx_knife.candles[cfg.primary_tf].copy()
    # Flat prior regime then sudden steep selloff on last 10 candles
    base = np.full(len(df_k), 3800.0)
    for i in range(1, 11):
        base[-11 + i] = 3800.0 - i * 4.5
    df_k["open"] = base + 2.0
    df_k["close"] = base
    df_k["high"] = df_k["open"] + 0.8
    df_k["low"] = df_k["close"] - 0.8
    ctx_knife.candles[cfg.primary_tf] = df_k
    ctx_knife.bid = float(df_k["close"].iloc[-1])
    ctx_knife.ask = ctx_knife.bid + 0.25

    sig_knife = engine.aggregate(ctx_knife, buy_votes)
    assert sig_knife.auto_trade_allowed is False
    assert "Anti-Pisau Jatuh" in sig_knife.blocked_reason

    # Case 2: Parabolic FOMO exhaustion top (> 2.2 * ATR above EMA21 + RSI > 73) -> MUST block BUY
    ctx_fomo = provider.get_market_context(bars=120, offline_demo=True)
    df_f = ctx_fomo.candles[cfg.primary_tf].copy()
    prices = np.full(len(df_f), 3760.0)
    # Tight flat candles (small ATR ~1.5) then explosive vertical spike on final 6 bars
    df_f["open"] = prices - 0.4
    df_f["close"] = prices
    df_f["high"] = prices + 0.7
    df_f["low"] = prices - 0.7
    spike_vals = [3765.0, 3772.0, 3781.0, 3792.0, 3804.0, 3816.0]
    for idx, val in enumerate(spike_vals, start=-6):
        df_f.iloc[idx, df_f.columns.get_loc("open")] = val - 6.0
        df_f.iloc[idx, df_f.columns.get_loc("close")] = val
        df_f.iloc[idx, df_f.columns.get_loc("high")] = val + 0.5
        df_f.iloc[idx, df_f.columns.get_loc("low")] = val - 6.2
    ctx_fomo.candles[cfg.primary_tf] = df_f
    ctx_fomo.bid = 3816.0
    ctx_fomo.ask = 3816.25

    sig_fomo = engine.aggregate(ctx_fomo, buy_votes)
    assert sig_fomo.auto_trade_allowed is False
    assert "Anti-Pucuk" in sig_fomo.blocked_reason


def test_sniper_70_quorum_and_sideways_chop_guard(tmp_path: Path) -> None:
    import numpy as np

    cfg = _make_test_config(tmp_path)
    cfg.apply_trading_mode("scalping")
    assert cfg.auto_trade_min_confidence == 70.0
    assert cfg.telegram_min_confidence == 70.0

    provider = MarketDataProvider(cfg)
    engine = ConsensusEngine(cfg)

    # Helper: trending context (clean healthy uptrend with realistic pullbacks on M5/M15/H1)
    def _trending_ctx():
        ctx = provider.get_market_context(bars=120, offline_demo=True)
        t = np.arange(120)
        wave = 1.2 * np.sin(t * 0.8)
        for tf in (cfg.primary_tf, cfg.trend_tf, cfg.confirm_tf):
            df = ctx.candles[tf].copy()
            ramp = np.linspace(3700.0, 3760.0, len(df)) + wave
            df["open"] = ramp - 0.5
            df["close"] = ramp
            df["high"] = ramp + 2.2
            df["low"] = ramp - 2.2
            ctx.candles[tf] = df
        ctx.bid = float(ctx.candles[cfg.primary_tf]["close"].iloc[-1])
        ctx.ask = ctx.bid + 0.25
        return ctx

    # 1. Lone single robot voting BUY (even high score) MUST be blocked by Sniper Quorum
    lone_votes = [
        RobotVote("technical", "Tech", Direction.BUY, 0.82, 0.06, 0.12, 82.0, 0.78, True, False, "", "Lone Tech"),
        RobotVote("neural_network", "AI", Direction.WAIT, 0.35, 0.35, 0.30, 35.0, 0.0, True, False, "", "Neutral"),
        RobotVote("sr_price_action", "SR", Direction.WAIT, 0.08, 0.08, 0.84, 84.0, 0.0, True, False, "", "No setup"),
    ]
    sig_lone = engine.aggregate(_trending_ctx(), lone_votes)
    assert sig_lone.auto_trade_allowed is False
    assert "Kuorum Sniper" in sig_lone.blocked_reason

    # 2. Dead sideways choppy M15 box (like Dec 8 3766-3790) MUST block BUY without S/R confirmation
    ctx_chop = provider.get_market_context(bars=120, offline_demo=True)
    df_c = ctx_chop.candles[cfg.trend_tf].copy()
    # Oscillate flat inside 3766..3790 -> low ADX and upper-box close near 3784
    t = np.arange(len(df_c))
    osc = 3778.0 + 7.0 * np.sin(t * 0.9)
    df_c["open"] = osc - 1.5
    df_c["close"] = osc
    df_c["high"] = osc + 3.5
    df_c["low"] = osc - 3.5
    df_c.iloc[-1, df_c.columns.get_loc("close")] = 3785.0
    ctx_chop.candles[cfg.trend_tf] = df_c
    ctx_chop.bid = 3785.0
    ctx_chop.ask = 3785.25

    strong_pair = [
        RobotVote("technical", "Tech", Direction.BUY, 0.80, 0.08, 0.12, 80.0, 0.75, True, False, "", "Bull"),
        RobotVote("neural_network", "AI", Direction.BUY, 0.75, 0.10, 0.15, 75.0, 0.65, True, False, "", "AI Bull"),
    ]
    sig_chop = engine.aggregate(ctx_chop, strong_pair)
    assert sig_chop.auto_trade_allowed is False
    assert ("Sideways" in sig_chop.blocked_reason) or ("Area Mahal" in sig_chop.blocked_reason)

    # 3. Clean trending market + 2 heavyweight robots agreeing >= 70% -> PASSES Sniper Gate!
    sig_sniper = engine.aggregate(_trending_ctx(), strong_pair)
    assert sig_sniper.decision == Direction.BUY
    assert sig_sniper.final_confidence >= 70.0
    assert sig_sniper.auto_trade_allowed is True


def test_copilot_approval_and_two_way_robot_discussion(tmp_path: Path) -> None:
    from core.models import RiskLevels, TradeSignal
    from integrations.telegram_bot import TelegramBotController

    cfg = _make_test_config(tmp_path)
    cfg.telegram_enabled = True
    cfg.telegram_bot_token = "DUMMY_TOKEN"
    cfg.telegram_chat_id = "999888777"
    cfg.require_user_approval = True

    orch = GoldTradingOrchestrator(cfg)
    provider = MarketDataProvider(cfg)
    mock_ctx = provider.get_market_context(bars=120, offline_demo=True)
    orch.data_provider.get_market_context = lambda **kwargs: mock_ctx  # type: ignore

    def _ready_signal() -> TradeSignal:
        return TradeSignal(
            signal_id="SIG-PROP-1",
            timestamp_utc="2026-12-09T11:30:00+00:00",
            epoch_utc=1796815800,
            symbol="XAUUSD",
            timeframe="M5",
            decision=Direction.BUY,
            buy_confidence=76.0,
            sell_confidence=12.0,
            neutral_confidence=12.0,
            final_confidence=76.0,
            composite_score=0.62,
            auto_trade_allowed=True,
            blocked_reason="",
            data_source="unit_test",
            current_price=3780.0,
            spread_points=25.0,
            risk_levels=RiskLevels(
                entry=3780.2,
                stop_loss=3769.2,
                tp1=3791.2,
                tp2=3796.2,
                tp3=3804.2,
                sl_distance=11.0,
                tp1_rr=1.0,
                tp2_rr=1.45,
                tp3_rr=2.18,
                atr_value=4.5,
                support_level=3765.0,
                resistance_level=3788.0,
                notes="Sniper setup",
            ),
            votes=[
                RobotVote("technical", "Robot Teknikal (MTF)", Direction.BUY, 0.78, 0.08, 0.14, 78.0, 0.72, True, False, "", "M5/M15/H1 Selaras"),
                RobotVote("sr_price_action", "Robot S/R Price Action", Direction.BUY, 0.74, 0.10, 0.16, 74.0, 0.65, True, False, "", "Breakout Resistance"),
            ],
            summary_text="Sniper BUY 76%",
        )

    orch.consensus.aggregate = lambda ctx, votes: _ready_signal()  # type: ignore

    proposals_sent: list = []
    orch.telegram.send_proposal = lambda sig, reasoning="", force=False, has_open_position=False: (  # type: ignore
        proposals_sent.append((sig.signal_id, reasoning)) or True
    )

    # 1. In Co-Pilot mode, scan holds auto_trade_allowed=False and sends Proposal to Telegram
    sig1 = orch.run_single_scan(offline_demo=True, notify=True)
    assert sig1.auto_trade_allowed is False
    assert "Menunggu izin entry Anda" in sig1.blocked_reason
    assert orch.pending_proposal is not None
    assert len(proposals_sent) == 1
    assert "ALASAN TIM ROBOT" in proposals_sent[0][1]

    # 2. Setup TelegramBotController with mocked API calls
    sent_msgs: list = []

    class _FakeResp:
        status_code = 200
        text = "{}"
        def json(self):
            return {"ok": True}

    def _fake_post(url: str, json: dict, timeout: int = 12):
        sent_msgs.append((url, json))
        return _FakeResp()

    bot = TelegramBotController(cfg, orch, offline_demo=True, http_post=_fake_post)

    # 3. Natural Indonesian Q&A: "kenapa belum entry?" & "kapan waktunya masuk?"
    assert bot.handle_update({"message": {"chat": {"id": 999888777}, "text": "kenapa belum entry?"}}) is True
    assert "PENJELASAN TIM ROBOT" in sent_msgs[-1][1]["text"]
    assert "Skenario BUY Breakout" in sent_msgs[-1][1]["text"]

    assert bot.handle_update({"message": {"chat": {"id": 999888777}, "text": "aman buy sekarang?"}}) is True
    assert "EVALUASI RENCANA BUY" in sent_msgs[-1][1]["text"]

    # 4. Chief Trader rejects via text ("jangan dulu") -> locks direction skip for 15m
    assert bot.handle_update({"message": {"chat": {"id": 999888777}, "text": "jangan dulu"}}) is True
    assert "ENTRY DITOLAK" in sent_msgs[-1][1]["text"]
    sig_skipped = orch.run_single_scan(offline_demo=True, notify=True)
    assert sig_skipped.auto_trade_allowed is False
    assert "Ditolak/Skip" in sig_skipped.blocked_reason
    assert len(proposals_sent) == 1  # No duplicate proposal spam during skip cooldown

    # 5. Chief Trader approves via natural text ("izinkan entry") -> unlocks MT5 JSON immediately!
    assert bot.handle_update({"message": {"chat": {"id": 999888777}, "text": "izinkan entry"}}) is True
    assert "IZIN ENTRY DITERIMA" in sent_msgs[-1][1]["text"]
    mt5_payload = orch.store.get_latest_mt5_payload()
    assert mt5_payload is not None
    assert mt5_payload["auto_trade_allowed"] == 1
    assert mt5_payload["decision"] == "BUY"










