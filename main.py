"""Main Orchestrator & CLI for Gold AI Multi-Robot Trading System (XAUUSD)."""

from __future__ import annotations

import argparse
import copy
from datetime import datetime, timedelta, timezone
import html
import json
import logging
from logging.handlers import RotatingFileHandler
import sys
import threading
from typing import Any, Dict, List, Optional

import torch
import uvicorn

from ai.backtester import backtest_neural_network
from ai.trainer import train_with_champion_challenger
from config import BASE_DIR, TradingConfig, load_config
from core.data_provider import MarketDataProvider
from core.models import Direction, TradeSignal
from engine.consensus import ConsensusEngine
from integrations.bridge_server import create_bridge_app
from integrations.robot_advisor import RobotAdvisor
from integrations.signal_store import SignalStore
from integrations.telegram_bot import TelegramBotController
from integrations.telegram_notifier import TelegramNotifier
from robots.base import BaseRobot
from robots.fundamental_robot import FundamentalRobot
from robots.intermarket_robot import IntermarketRobot
from robots.neural_network_robot import NeuralNetworkRobot
from robots.performance_auditor_robot import PerformanceAuditorRobot
from robots.sentiment_robot import SentimentRobot
from robots.smc_robot import SMCLiquidityRobot
from robots.sr_price_action_robot import SRPriceActionRobot
from robots.technical_robot import TechnicalRobot
from robots.volatility_session_robot import VolatilitySessionRobot

logger = logging.getLogger("gold_ai")


def _configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    log_dir = BASE_DIR / "artifacts"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "gold_ai.log"

    handlers: List[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    try:
        handlers.append(
            RotatingFileHandler(
                log_file,
                maxBytes=3 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
        )
    except OSError:
        pass

    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
        force=True,
    )
    # Keep CPU & RAM gentle on Windows VPS running MT5 + multiple AI agents
    try:
        torch.set_num_threads(2)
    except Exception:
        pass


class GoldTradingOrchestrator:
    """Coordinates data fetching, dynamic analysis robots, consensus, Telegram, UI, and MT5 bridge."""

    def __init__(self, config: TradingConfig):
        self.config = config
        self.data_provider = MarketDataProvider(config)
        self.robots: List[BaseRobot] = [
            TechnicalRobot(config),
            SRPriceActionRobot(config),
            NeuralNetworkRobot(config),
            SMCLiquidityRobot(config),
            FundamentalRobot(config),
            IntermarketRobot(config),
            SentimentRobot(config),
            VolatilitySessionRobot(config),
            PerformanceAuditorRobot(config),
        ]
        self.enabled_robots: Dict[str, bool] = {r.name: True for r in self.robots}
        self.consensus = ConsensusEngine(config)
        self.store = SignalStore(config)
        self.telegram = TelegramNotifier(config)

        self._scan_lock = threading.Lock()
        self.auto_trade_paused: bool = False
        self.require_user_approval: bool = bool(config.require_user_approval)
        self.last_signal: Optional[TradeSignal] = None
        self.pending_proposal: Optional[TradeSignal] = None
        self._approved_signal: Optional[TradeSignal] = None
        self._approved_until_utc: Optional[datetime] = None
        self._rejected_direction: Optional[Direction] = None
        self._rejected_until_utc: Optional[datetime] = None
        self.last_candles: List[Dict[str, Any]] = []
        self._train_state: Dict[str, Any] = {"running": False, "error": None, "last_result": None}
        self._last_retrain_attempt_utc: Optional[datetime] = None
        self._had_open_position: bool = False
        self._last_reported_close_ticket: int = 0
        self.advisor = RobotAdvisor(self)

    def run_single_scan(
        self,
        offline_demo: bool = False,
        notify: bool = True,
        force_telegram: bool = False,
    ) -> TradeSignal:
        with self._scan_lock:
            context = self.data_provider.get_market_context(bars=400, offline_demo=offline_demo)

            # Cache latest primary candles for Trading Office wall & desk sparklines
            p_df = context.candles.get(context.primary_tf)
            if p_df is not None and not p_df.empty:
                tail = p_df.tail(60)
                self.last_candles = [
                    {
                        "time": idx.isoformat(),
                        "open": round(float(row["open"]), 2),
                        "high": round(float(row["high"]), 2),
                        "low": round(float(row["low"]), 2),
                        "close": round(float(row["close"]), 2),
                    }
                    for idx, row in tail.iterrows()
                ]

            votes = []
            for robot in self.robots:
                if not self.enabled_robots.get(robot.name, True):
                    continue
                try:
                    vote = robot.analyze(context)
                except Exception as exc:
                    logger.exception("Robot %s failed: %s", robot.name, exc)
                    vote = robot.build_vote(score=0.0, strength=0.2, available=False, summary=f"Error: {exc}")
                votes.append(vote)

            signal = self.consensus.aggregate(context, votes)
            now_utc = datetime.now(timezone.utc)

            has_open = False
            just_closed = False
            if not offline_demo:
                mt5_info = self.get_mt5_summary()
                if mt5_info.get("connected"):
                    open_cnt = int(mt5_info.get("open_count", 0))
                    has_open = open_cnt > 0
                    if has_open:
                        self._had_open_position = True
                        self._approved_signal = None
                        self._approved_until_utc = None
                    elif self._had_open_position:
                        self._had_open_position = False
                        just_closed = True
                        self._rejected_direction = None
                        self._rejected_until_utc = None

            if self.auto_trade_paused:
                signal.auto_trade_allowed = False
                pause_note = "Auto-Trade di-PAUSE manual via Telegram"
                signal.blocked_reason = (
                    f"{pause_note} | {signal.blocked_reason}" if signal.blocked_reason else pause_note
                )
            elif self.require_user_approval:
                # Co-Pilot Mode: Hold robot-ready entries until Chief Trader approves!
                if (
                    self._approved_signal is not None
                    and self._approved_until_utc is not None
                    and now_utc < self._approved_until_utc
                    and not has_open
                    and signal.decision == self._approved_signal.decision
                ):
                    signal.auto_trade_allowed = True
                    signal.blocked_reason = ""
                elif signal.auto_trade_allowed:
                    if (
                        self._rejected_direction == signal.decision
                        and self._rejected_until_utc is not None
                        and now_utc < self._rejected_until_utc
                    ):
                        signal.auto_trade_allowed = False
                        signal.blocked_reason = "Ditolak/Skip oleh Anda (tunggu peluang baru)"
                    else:
                        self.pending_proposal = copy.deepcopy(signal)
                        signal.auto_trade_allowed = False
                        signal.blocked_reason = "Co-Pilot: Menunggu izin entry Anda di Telegram"

            self.last_signal = signal
            self.store.save_signal(signal)

            if notify:
                if just_closed:
                    closed_deal = self.data_provider.get_last_closed_deal()
                    if closed_deal and int(closed_deal.get("ticket", 0)) != self._last_reported_close_ticket:
                        self._last_reported_close_ticket = int(closed_deal.get("ticket", 0))
                        self.telegram.send_trade_closed_notice(closed_deal)
                    self.telegram.reset_cooldown()

                if (
                    self.require_user_approval
                    and not self.auto_trade_paused
                    and "Menunggu izin entry Anda" in signal.blocked_reason
                ):
                    self.telegram.send_proposal(
                        signal,
                        reasoning=self.advisor.format_proposal_reasoning(signal),
                        force=force_telegram,
                        has_open_position=has_open,
                    )
                else:
                    self.telegram.send_signal(
                        signal,
                        force=force_telegram,
                        has_open_position=has_open,
                    )
                if just_closed and signal.decision == Direction.WAIT:
                    logger.info("Trade closed; fresh market scan completed (%s %.1f%%).", signal.decision.value, signal.final_confidence)

            return signal

    def update_robots(self, items: List[Dict[str, Any]], offline_demo: bool = False) -> Dict[str, Any]:
        for item in items:
            name = str(item.get("name", ""))
            if name in self.enabled_robots:
                self.enabled_robots[name] = bool(item.get("enabled", True))
                w = float(item.get("weight", 0.1))
                self.config.robot_weights[name] = max(0.01, min(1.0, w))
        self.run_single_scan(offline_demo=offline_demo, notify=False)
        return self.get_dashboard_state()

    def _read_nn_metrics(self) -> Dict[str, Any]:
        if not self.config.nn_model_path.exists():
            return {}
        try:
            ckpt = torch.load(self.config.nn_model_path, map_location="cpu", weights_only=False)
            return ckpt.get("metrics", {})
        except Exception:
            return {}

    def set_trading_mode(self, mode: str, offline_demo: bool = False) -> Dict[str, Any]:
        applied = self.config.apply_trading_mode(mode)
        logger.info(
            "Switched trading mode to %s (%s/%s/%s, scan=%ss, auto>=%.0f%%)",
            applied.upper(),
            self.config.primary_tf,
            self.config.trend_tf,
            self.config.confirm_tf,
            self.config.scan_interval_seconds,
            self.config.auto_trade_min_confidence,
        )
        self.run_single_scan(offline_demo=offline_demo, notify=False)
        return self.get_dashboard_state()

    def get_dashboard_state(self) -> Dict[str, Any]:
        sig_dict = self.last_signal.to_dict() if self.last_signal else self.store.get_latest_signal_dict()
        return {
            "trading_mode": self.config.trading_mode,
            "timeframes": f"{self.config.primary_tf}/{self.config.trend_tf}/{self.config.confirm_tf}",
            "scan_interval_seconds": self.config.scan_interval_seconds,
            "auto_trade_min_confidence": self.config.auto_trade_min_confidence,
            "auto_trade_paused": self.auto_trade_paused,
            "signal": sig_dict,
            "candles": self.last_candles,
            "history": self.store.get_history(limit=12),
            "nn_ready": self.config.nn_model_path.exists(),
            "nn_metrics": self._read_nn_metrics(),
            "robot_configs": [
                {
                    "name": r.name,
                    "display_name": r.display_name,
                    "enabled": self.enabled_robots.get(r.name, True),
                    "weight": self.config.robot_weights.get(r.name, 0.1),
                }
                for r in self.robots
            ],
            "bridge_info": {
                "http_url": f"http://{self.config.bridge_host}:{self.config.bridge_port}/api/v1/signal/latest",
                "common_file": str(self.store.mt5_signal_file),
            },
        }

    def approve_entry(self, signal_id: Optional[str] = None, force_override: bool = False) -> Dict[str, Any]:
        """Chief Trader approves an entry proposal (or explicitly overrides in discussion) for MT5 execution."""
        with self._scan_lock:
            candidate = self.pending_proposal or self.last_signal
            if candidate is None:
                return {"ok": False, "message": "Belum ada sinyal analisa terbaru. Ketik /scan dulu."}
            if signal_id and self.pending_proposal is not None and self.pending_proposal.signal_id != signal_id:
                if self.last_signal is not None and self.last_signal.signal_id == signal_id:
                    candidate = self.last_signal

            if candidate.decision not in (Direction.BUY, Direction.SELL):
                return {"ok": False, "message": "Sinyal saat ini masih WAIT (belum ada arah BUY/SELL)."}

            # If blocked by technical/risk guard and user hasn't explicitly forced override
            hard_blocks = [
                b for b in (candidate.blocked_reason or "").split(" | ")
                if b and "Menunggu izin entry Anda" not in b and "Ditolak/Skip" not in b
            ]
            if hard_blocks and not force_override:
                return {
                    "ok": False,
                    "needs_override": True,
                    "signal": candidate,
                    "message": " | ".join(hard_blocks),
                }

            approved = copy.deepcopy(candidate)
            now_utc = datetime.now(timezone.utc)
            approved.signal_id = TradeSignal.new_id()
            approved.timestamp_utc = now_utc.isoformat()
            approved.epoch_utc = int(now_utc.timestamp())
            approved.auto_trade_allowed = True
            approved.blocked_reason = ""
            approved.summary_text = f"[IZIN CHIEF TRADER] Eksekusi {approved.decision.value} ({approved.final_confidence:.1f}%)"

            self.auto_trade_paused = False
            self._rejected_direction = None
            self._rejected_until_utc = None
            self._approved_signal = approved
            self._approved_until_utc = now_utc + timedelta(minutes=2)
            self.pending_proposal = None
            self.last_signal = approved
            self.store.save_signal(approved)
            logger.info("Chief Trader APPROVED %s (%s) -> sent to MT5 EA.", approved.decision.value, approved.signal_id)
            return {"ok": True, "signal": approved}

    def reject_entry(self, signal_id: Optional[str] = None, cooldown_minutes: int = 15) -> Dict[str, Any]:
        """Chief Trader skips/rejects the current entry proposal."""
        with self._scan_lock:
            target = self.pending_proposal or self.last_signal
            self.pending_proposal = None
            self._approved_signal = None
            self._approved_until_utc = None
            if target is not None and target.decision in (Direction.BUY, Direction.SELL):
                self._rejected_direction = target.decision
                self._rejected_until_utc = datetime.now(timezone.utc) + timedelta(minutes=cooldown_minutes)
                if self.last_signal is not None:
                    self.last_signal.auto_trade_allowed = False
                    self.last_signal.blocked_reason = f"Ditolak/Skip oleh Anda ({cooldown_minutes}m)"
                    self.store.save_signal(self.last_signal)
                return {"ok": True, "direction": target.decision.value, "cooldown_minutes": cooldown_minutes}
            return {"ok": True, "direction": "WAIT", "cooldown_minutes": cooldown_minutes}

    def set_require_user_approval(self, required: bool) -> Dict[str, Any]:
        self.require_user_approval = bool(required)
        if not self.require_user_approval:
            self.pending_proposal = None
        return {"require_user_approval": self.require_user_approval}

    def set_auto_trade_paused(self, paused: bool) -> Dict[str, Any]:
        self.auto_trade_paused = bool(paused)
        if self.last_signal is not None:
            if self.auto_trade_paused:
                self.last_signal.auto_trade_allowed = False
                pause_note = "Auto-Trade di-PAUSE manual via Telegram"
                if pause_note not in self.last_signal.blocked_reason:
                    self.last_signal.blocked_reason = (
                        f"{pause_note} | {self.last_signal.blocked_reason}"
                        if self.last_signal.blocked_reason
                        else pause_note
                    )
            else:
                self.last_signal.blocked_reason = self.last_signal.blocked_reason.replace(
                    "Auto-Trade di-PAUSE manual via Telegram | ", ""
                ).replace("Auto-Trade di-PAUSE manual via Telegram", "")
            self.store.save_signal(self.last_signal)
        return {"auto_trade_paused": self.auto_trade_paused}

    def toggle_robot(self, robot_name: str) -> Dict[str, Any]:
        if robot_name in self.enabled_robots:
            # Keep at least 1 robot enabled
            currently_on = [k for k, v in self.enabled_robots.items() if v]
            if self.enabled_robots[robot_name] and len(currently_on) <= 1:
                return {"toggled": False, "enabled": True}
            self.enabled_robots[robot_name] = not self.enabled_robots[robot_name]
            return {"toggled": True, "enabled": self.enabled_robots[robot_name]}
        return {"toggled": False}

    def get_mt5_summary(self) -> Dict[str, Any]:
        return self.data_provider.get_mt5_account_summary()

    def get_mt5_recap(self) -> Dict[str, Any]:
        return self.data_provider.get_mt5_trade_recap()

    def get_news_summary(self) -> Dict[str, Any]:
        if self.last_signal is not None:
            for v in self.last_signal.votes:
                if v.robot_name == "fundamental":
                    return dict(v.details or {})
        return {"imminent_high_impact": [], "upcoming_6h": [], "recent_surprises": []}

    def get_audit_summary(self) -> Dict[str, Any]:
        if self.last_signal is not None:
            for v in self.last_signal.votes:
                if v.robot_name == "performance_auditor":
                    return dict(v.details or {})
        return {"evaluated_signals": 0, "per_robot": {}, "recommended_weights": {}}

    def start_async_training(
        self,
        offline_demo: bool = False,
        on_complete: Any = None,
        bars: Optional[int] = None,
        epochs: Optional[int] = None,
    ) -> Dict[str, Any]:
        if self._train_state["running"]:
            return {"started": False, "message": "Training AI Ensemble sedang berjalan..."}

        use_bars = bars or self.config.auto_retrain_bars
        use_epochs = epochs or self.config.auto_retrain_epochs

        def _worker() -> None:
            self._train_state = {"running": True, "error": None, "last_result": None}
            try:
                res = self.train_model(
                    bars=use_bars,
                    epochs=use_epochs,
                    offline_demo=offline_demo,
                    force_promote=False,
                )
                self._train_state = {"running": False, "error": None, "last_result": res}
                self.run_single_scan(offline_demo=offline_demo, notify=False)
                if callable(on_complete):
                    on_complete(res, None)
            except Exception as exc:
                logger.exception("Async training failed: %s", exc)
                self._train_state = {"running": False, "error": str(exc), "last_result": None}
                if callable(on_complete):
                    on_complete(None, str(exc))

        threading.Thread(target=_worker, daemon=True).start()
        return {
            "started": True,
            "message": "Training AI Ensemble (Champion vs Challenger) dimulai di background.",
        }

    def maybe_run_scheduled_retrain(
        self,
        offline_demo: bool = False,
        on_complete: Any = None,
    ) -> Dict[str, Any]:
        """
        Safely trigger periodic auto-retrain ONLY when:
          1. AUTO_RETRAIN_ENABLED=true
          2. No training is currently running
          3. Model age >= AUTO_RETRAIN_INTERVAL_HOURS (default 24h)
          4. Zero open positions in MT5 (protects VPS CPU during live Trailing Stop / TP Runner)
        """
        if not self.config.auto_retrain_enabled:
            return {"triggered": False, "reason": "disabled"}
        if self._train_state.get("running"):
            return {"triggered": False, "reason": "already_running"}

        now_utc = datetime.now(timezone.utc)
        interval = timedelta(hours=max(1.0, float(self.config.auto_retrain_interval_hours)))

        # Avoid retrying too rapidly if a previous attempt happened recently
        if self._last_retrain_attempt_utc and (now_utc - self._last_retrain_attempt_utc) < interval:
            return {"triggered": False, "reason": "cooldown"}

        metrics = self._read_nn_metrics()
        trained_str = str(metrics.get("trained_at_utc", "")).strip()
        if trained_str:
            try:
                trained_dt = datetime.fromisoformat(trained_str.replace("Z", "+00:00"))
                if trained_dt.tzinfo is None:
                    trained_dt = trained_dt.replace(tzinfo=timezone.utc)
                if (now_utc - trained_dt) < interval:
                    return {"triggered": False, "reason": "model_still_fresh"}
            except ValueError:
                pass

        # CRITICAL SAFETY GUARD: Never steal CPU from MT5 while a live trade is open!
        mt5_info = self.get_mt5_summary()
        if mt5_info.get("connected") and int(mt5_info.get("open_count", 0)) > 0:
            logger.info(
                "Smart Auto-Retrain ditunda: masih ada %d posisi MT5 terbuka (menjaga CPU untuk Trailing/TP Runner).",
                int(mt5_info["open_count"]),
            )
            return {"triggered": False, "reason": "open_positions"}

        self._last_retrain_attempt_utc = now_utc
        logger.info("Smart Auto-Retrain dimulai (interval %.1fh tercapai & 0 posisi MT5 aktif).", self.config.auto_retrain_interval_hours)
        res = self.start_async_training(
            offline_demo=offline_demo,
            on_complete=on_complete,
        )
        return {"triggered": bool(res.get("started")), "reason": "started"}

    def send_latest_telegram(self) -> Dict[str, Any]:
        if self.last_signal is None:
            return {"sent": False, "message": "Belum ada sinyal untuk dikirim."}
        if not self.config.telegram_enabled or not self.config.telegram_bot_token or not self.config.telegram_chat_id:
            return {
                "sent": False,
                "message": "Isi TELEGRAM_ENABLED=true, TELEGRAM_BOT_TOKEN, dan TELEGRAM_CHAT_ID di file .env terlebih dahulu.",
            }
        ok = self.telegram.send_signal(self.last_signal, force=True)
        return {"sent": ok, "message": "Terkirim ke Telegram" if ok else "Gagal menghubungi Telegram API"}

    def train_model(
        self,
        bars: int = 2500,
        epochs: int = 28,
        offline_demo: bool = False,
        force_promote: bool = False,
    ) -> dict:
        df, source = self.data_provider.fetch_training_history(
            timeframe=self.config.primary_tf,
            bars=bars,
            offline_demo=offline_demo,
        )
        logger.info(
            "Training AI Ensemble (Champion vs Challenger) on %d bars (%s) from %s",
            len(df),
            self.config.primary_tf,
            source,
        )
        cc_res = train_with_champion_challenger(
            df=df,
            save_path=self.config.nn_model_path,
            seq_len=self.config.nn_sequence_length,
            epochs=epochs,
            device=self.config.nn_device,
            data_source=source,
            force_promote=force_promote,
        )
        bt = backtest_neural_network(df=df, model_path=self.config.nn_model_path)
        cc_res["backtest"] = bt
        return cc_res

    def run_backtest(self, bars: int = 2500, offline_demo: bool = False) -> dict:
        if not self.config.nn_model_path.exists():
            raise FileNotFoundError(
                f"Model belum ditemukan di {self.config.nn_model_path}. Jalankan 'python main.py train' terlebih dahulu."
            )
        df, source = self.data_provider.fetch_training_history(
            timeframe=self.config.primary_tf,
            bars=bars,
            offline_demo=offline_demo,
        )
        res = backtest_neural_network(df=df, model_path=self.config.nn_model_path)
        res["data_source"] = source
        return res

    def close(self) -> None:
        self.data_provider.shutdown()


def print_signal_report(signal: TradeSignal) -> None:
    sep = "=" * 72
    print(f"\n{sep}")
    print(f" GOLD AI MULTI-ROBOT REPORT | {signal.symbol} ({signal.timeframe}) | {signal.timestamp_utc}")
    print(sep)
    print(f" Keputusan     : {signal.decision.value}  (Keyakinan: {signal.final_confidence:.2f}%)")
    print(
        f" Probabilitas  : BUY {signal.buy_confidence:.1f}% | "
        f"SELL {signal.sell_confidence:.1f}% | WAIT {signal.neutral_confidence:.1f}%"
    )
    print(f" Harga Saat Ini: {signal.current_price:.2f} | Spread: {signal.spread_points:.0f} pts | Sumber: {signal.data_source}")
    print(f" Auto-Trade MT5: {'YA (AKTIF)' if signal.auto_trade_allowed else 'TIDAK -> ' + signal.blocked_reason}")

    rl = signal.risk_levels
    if rl and signal.decision in (Direction.BUY, Direction.SELL):
        print("-" * 72)
        print(f" Entry         : {rl.entry:.2f}")
        print(f" Stop Loss     : {rl.stop_loss:.2f}  (Jarak {rl.sl_distance:.2f} | ATR {rl.atr_value:.2f})")
        print(f" Take Profit 1 : {rl.tp1:.2f}  (R:R 1:{rl.tp1_rr:.2f})")
        print(f" Take Profit 2 : {rl.tp2:.2f}  (R:R 1:{rl.tp2_rr:.2f})")
        print(f" Take Profit 3 : {rl.tp3:.2f}  (R:R 1:{rl.tp3_rr:.2f})")
        print(f" S/R & Catatan : Support {rl.support_level:.2f} | Resistance {rl.resistance_level:.2f} | {rl.notes}")
    elif rl:
        print(f" Area Pantau   : Support {rl.support_level:.2f} | Resistance {rl.resistance_level:.2f} | ATR {rl.atr_value:.2f}")

    print("-" * 72)
    print(f" RINCIAN {len(signal.votes)} ROBOT ANALISA:")
    for v in signal.votes:
        status = f"{v.direction.value:4s} ({v.confidence:5.1f}%)" if v.available else "OFFLINE     "
        print(f"  - {v.display_name:28s}: {status} | {v.summary}")
    print(sep)
    print(f" MT5 JSON Sync : {signal.signal_id}\n")


def run_live_daemon(orchestrator: GoldTradingOrchestrator, offline_demo: bool = False) -> None:
    stop_event = threading.Event()

    tg_bot = TelegramBotController(
        config=orchestrator.config,
        orchestrator=orchestrator,
        offline_demo=offline_demo,
    )

    def _notify_retrain_result(result: Optional[Dict[str, Any]], err: Optional[str]) -> None:
        if not tg_bot.enabled:
            return
        chat_id = orchestrator.config.telegram_chat_id
        if err:
            tg_bot.send_text(chat_id, f"❌ <b>Smart Auto-Retrain Gagal:</b>\n<code>{html.escape(err)}</code>")
            return
        promoted = bool((result or {}).get("promoted", False))
        reason = html.escape(str((result or {}).get("reason", "")))
        bt = (result or {}).get("backtest", {})
        hdr = (
            "✅ <b>AUTO-RETRAIN: MODEL BARU DIAKTIFKAN!</b>"
            if promoted
            else "🛡️ <b>AUTO-RETRAIN: MODEL LAMA DIPERTAHANKAN</b>"
        )
        msg = (
            f"{hdr}\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• Hasil Evaluasi : {reason}\n"
            f"• Backtest Out-of-Sample : <b>{bt.get('total_trades', 0)} trade</b> | "
            f"Win Rate <b>{bt.get('win_rate_pct', 0)}%</b> | PF <b>{bt.get('profit_factor', 0)}</b>"
        )
        tg_bot.send_text(chat_id, msg, reply_markup=tg_bot.build_main_keyboard())

    def _scanner_loop() -> None:
        elapsed = 0
        while not stop_event.is_set():
            stop_event.wait(5)
            if stop_event.is_set():
                break
            elapsed += 5
            if elapsed < orchestrator.config.scan_interval_seconds:
                continue
            elapsed = 0
            try:
                sig = orchestrator.run_single_scan(offline_demo=offline_demo, notify=True)
                print_signal_report(sig)
                orchestrator.maybe_run_scheduled_retrain(
                    offline_demo=offline_demo,
                    on_complete=_notify_retrain_result,
                )
            except Exception as exc:
                logger.exception("Error during periodic Gold scan: %s", exc)

    # Initial scan before starting API so Dashboard & MT5 EA immediately show fresh data
    try:
        first_sig = orchestrator.run_single_scan(offline_demo=offline_demo, notify=True)
        print_signal_report(first_sig)
    except Exception as exc:
        logger.exception("Initial scan failed: %s", exc)

    worker = threading.Thread(target=_scanner_loop, daemon=True)
    worker.start()

    if tg_bot.start_background():
        logger.info("Telegram Interactive Menu Bot AKTIF (kirim /menu di Telegram HP Anda)")

    app = create_bridge_app(
        config=orchestrator.config,
        store=orchestrator.store,
        scan_callback=lambda: orchestrator.run_single_scan(offline_demo=offline_demo, notify=True),
        dashboard_callback=orchestrator.get_dashboard_state,
        train_callback=lambda: orchestrator.start_async_training(offline_demo=offline_demo),
        train_status_callback=lambda: orchestrator._train_state,
        telegram_callback=orchestrator.send_latest_telegram,
        robot_update_callback=lambda items: orchestrator.update_robots(items, offline_demo=offline_demo),
        mode_update_callback=lambda mode: orchestrator.set_trading_mode(mode, offline_demo=offline_demo),
    )
    url = f"http://{orchestrator.config.bridge_host}:{orchestrator.config.bridge_port}"
    logger.info("==============================================================")
    logger.info(" Trading Agent Office Dashboard : %s/", url)
    logger.info(" MT5 HTTP Bridge Endpoint       : %s/api/v1/signal/latest", url)
    logger.info(" MT5 Common File Sync           : %s", orchestrator.store.mt5_signal_file)
    logger.info("==============================================================")
    try:
        uvicorn.run(
            app,
            host=orchestrator.config.bridge_host,
            port=orchestrator.config.bridge_port,
            log_level="warning",
        )
    except Exception as exc:
        logger.exception("Bridge server exited unexpectedly: %s", exc)
        raise
    finally:
        stop_event.set()
        tg_bot.stop()
        orchestrator.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gold AI Multi-Robot Trading System (XAUUSD)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Jalankan 1 kali analisa penuh robot aktif")
    p_scan.add_argument("--offline", action="store_true", help="Gunakan data simulasi offline (tanpa MT5/internet)")
    p_scan.add_argument("--force-telegram", action="store_true", help="Kirim ke Telegram tanpa menunggu cooldown")
    p_scan.add_argument("--json", action="store_true", help="Tampilkan output dalam format JSON")

    p_train = sub.add_parser("train", help="Latih Neural Network PyTorch (HybridGoldNet) dengan data historis XAUUSD")
    p_train.add_argument("--bars", type=int, default=2500, help="Jumlah bar historis untuk training")
    p_train.add_argument("--epochs", type=int, default=28, help="Jumlah epoch training")
    p_train.add_argument("--offline", action="store_true", help="Latih dengan data sintetis offline")

    p_bt = sub.add_parser("backtest", help="Uji performa model Neural Network pada data out-of-sample")
    p_bt.add_argument("--bars", type=int, default=2500, help="Jumlah bar historis")
    p_bt.add_argument("--offline", action="store_true", help="Gunakan data sintetis offline")

    p_run = sub.add_parser("run", help="Jalankan Trading Agent Office (localhost) + Scanner + Telegram + MT5 Bridge")
    p_run.add_argument("--offline", action="store_true", help="Mode simulasi offline")

    args = parser.parse_args(argv)
    config = load_config()
    _configure_logging(config.log_level)
    orchestrator = GoldTradingOrchestrator(config)

    try:
        if args.command == "scan":
            sig = orchestrator.run_single_scan(
                offline_demo=args.offline,
                notify=True,
                force_telegram=args.force_telegram,
            )
            if args.json:
                print(json.dumps(sig.to_dict(), indent=2, ensure_ascii=False))
            else:
                print_signal_report(sig)
            return 0

        if args.command == "train":
            result = orchestrator.train_model(
                bars=args.bars,
                epochs=args.epochs,
                offline_demo=args.offline,
            )
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0

        if args.command == "backtest":
            result = orchestrator.run_backtest(bars=args.bars, offline_demo=args.offline)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0

        if args.command == "run":
            run_live_daemon(orchestrator, offline_demo=args.offline)
            return 0
    finally:
        orchestrator.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
