"""Telegram Bot formatter and sender with anti-spam cooldown."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import html
import logging
from typing import Optional

import requests

from config import TradingConfig
from core.models import Direction, TradeSignal

logger = logging.getLogger(__name__)


def _confidence_bar(pct: float, width: int = 10) -> str:
    filled = int(round(max(0.0, min(100.0, pct)) / 100.0 * width))
    return "█" * filled + "░" * (width - filled)


class TelegramNotifier:
    """Formats multi-robot Gold signals and delivers them to Telegram via Bot API."""

    def __init__(self, config: TradingConfig):
        self.config = config
        self._last_sent_time: Optional[datetime] = None
        self._last_sent_decision: Optional[Direction] = None
        self._last_sent_conf: float = 0.0

    def format_message(self, signal: TradeSignal) -> str:
        badge = {
            Direction.BUY: "🟢 <b>BUY (BELI)</b>",
            Direction.SELL: "🔴 <b>SELL (JUAL)</b>",
            Direction.WAIT: "🟡 <b>WAIT / TUNGGU</b>",
        }[signal.decision]

        bar = _confidence_bar(signal.final_confidence)
        mt5_status = (
            "✅ <b>SIAP AUTO-TRADE MT5</b>"
            if signal.auto_trade_allowed
            else f"⏸ <b>AUTO-TRADE DITAHAN</b> ({html.escape(signal.blocked_reason or 'Konfirmasi belum cukup')})"
        )

        lines = [
            f"🏆 <b>GOLD AI MULTI-ROBOT SIGNAL — {html.escape(signal.symbol)}</b>",
            f"━━━━━━━━━━━━━━━━━━━━━━",
            f"📌 Keputusan : {badge}",
            f"🎯 Keyakinan : <b>{signal.final_confidence:.1f}%</b>  <code>[{bar}]</code>",
            f"📊 Probabilitas : BUY <b>{signal.buy_confidence:.1f}%</b> | SELL <b>{signal.sell_confidence:.1f}%</b> | WAIT <b>{signal.neutral_confidence:.1f}%</b>",
            f"⏱ Timeframe : <code>{signal.timeframe}</code> | Harga: <b>{signal.current_price:.2f}</b>",
            f"🤖 Status MT5 : {mt5_status}",
        ]

        rl = signal.risk_levels
        if rl and signal.decision in (Direction.BUY, Direction.SELL):
            lines.extend(
                [
                    "",
                    "💼 <b>LEVEL ENTRY, TP &amp; SL</b>",
                    f"• Entry : <code>{rl.entry:.2f}</code>",
                    f"• Stop Loss (SL) : <code>{rl.stop_loss:.2f}</code>  (Jarak {rl.sl_distance:.2f})",
                    f"• Take Profit 1 : <code>{rl.tp1:.2f}</code>  (R:R 1:{rl.tp1_rr:.2f})",
                    f"• Take Profit 2 : <code>{rl.tp2:.2f}</code>  (R:R 1:{rl.tp2_rr:.2f})",
                    f"• Take Profit 3 : <code>{rl.tp3:.2f}</code>  (R:R 1:{rl.tp3_rr:.2f})",
                    f"• Support / Resistance : <code>{rl.support_level:.2f}</code> / <code>{rl.resistance_level:.2f}</code> | ATR: <code>{rl.atr_value:.2f}</code>",
                ]
            )
        elif rl:
            lines.extend(
                [
                    "",
                    f"📐 Area Pantau : Support <code>{rl.support_level:.2f}</code> | Resistance <code>{rl.resistance_level:.2f}</code> | ATR <code>{rl.atr_value:.2f}</code>",
                ]
            )

        lines.extend(["", f"🧠 <b>DETAIL ANALISA {len(signal.votes)} ROBOT</b>"])
        for v in signal.votes:
            if not v.available:
                lines.append(f"• {html.escape(v.display_name)}: <i>Offline/NA</i>")
                continue
            icon = "🟢" if v.direction == Direction.BUY else ("🔴" if v.direction == Direction.SELL else "⚪")
            lines.append(
                f"• {icon} <b>{html.escape(v.display_name)}</b>: {v.direction.value} "
                f"({v.confidence:.0f}%) — {html.escape(v.summary)}"
            )

        lines.extend(
            [
                "",
                f"🆔 <code>{signal.signal_id}</code> | Sumber: <i>{html.escape(signal.data_source)}</i>",
                "<i>Disclaimer: Analisa otomatis AI. Selalu gunakan manajemen risiko &amp; uji di akun Demo MT5 terlebih dahulu.</i>",
            ]
        )
        return "\n".join(lines)

    def reset_cooldown(self) -> None:
        """Reset cooldown immediately after an open trade closes so the next fresh signal delivers."""
        self._last_sent_time = None
        self._last_sent_decision = None
        self._last_sent_conf = 0.0

    def should_send(self, signal: TradeSignal, force: bool = False, has_open_position: bool = False) -> bool:
        if force:
            return True
        # Stay silent while an MT5 trade is actively open; wait for TP/SL first
        if has_open_position and self.config.telegram_silent_while_in_trade:
            return False
        # Only send actionable BUY/SELL signals meeting minimum Telegram confidence (>= 55%)
        if signal.decision == Direction.WAIT:
            return False
        if signal.final_confidence < self.config.telegram_min_confidence:
            return False

        now = datetime.now(timezone.utc)
        if self._last_sent_time is None:
            return True

        elapsed = now - self._last_sent_time
        cooldown = timedelta(minutes=self.config.telegram_cooldown_minutes)
        if elapsed >= cooldown:
            return True
        if signal.decision != self._last_sent_decision:
            return True
        if signal.final_confidence - self._last_sent_conf >= 8.0:
            return True
        return False

    def send_trade_closed_notice(self, deal: dict) -> bool:
        """Send a concise Telegram notification when an open position hits TP or SL."""
        if not self.config.telegram_enabled or not self.config.telegram_bot_token or not self.config.telegram_chat_id:
            return False

        pnl = float(deal.get("pnl", 0.0))
        icon = "🎉" if pnl >= 0 else "🛑"
        pnl_dot = "🟢" if pnl >= 0 else "🔴"
        cur = html.escape(str(deal.get("currency", "USD")))
        reason = html.escape(str(deal.get("close_reason", "CLOSED")))
        sym = html.escape(str(deal.get("symbol", self.config.symbol)))

        text = (
            f"{icon} <b>POSISI SELESAI — {reason}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• Simbol / Lot : <b>{sym}</b> ({deal.get('volume', 0.01)} lot)\n"
            f"• Harga Close : <code>{deal.get('close_price', 0.0)}</code>\n"
            f"• Hasil Trade : {pnl_dot} <b>{pnl:+,.2f} {cur}</b>\n"
            f"• Saldo Terbaru : <b>{deal.get('balance', 0.0):,.2f} {cur}</b>\n\n"
            f"<i>Robot sekarang kembali memantau pasar untuk peluang entry berikutnya (BUY/SELL ≥ {self.config.telegram_min_confidence:.0f}%)...</i>"
        )
        url = f"https://api.telegram.org/bot{self.config.telegram_bot_token}/sendMessage"
        payload = {
            "chat_id": self.config.telegram_chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": {
                "inline_keyboard": [
                    [
                        {"text": "🔍 Scan Sekarang", "callback_data": "cmd:scan"},
                        {"text": "📈 Rekap Profit", "callback_data": "cmd:rekap"},
                        {"text": "📋 Menu", "callback_data": "cmd:menu"},
                    ]
                ]
            },
        }
        try:
            resp = requests.post(url, json=payload, timeout=10)
            return resp.status_code == 200
        except Exception as exc:
            logger.error("Failed sending trade-closed Telegram notice: %s", exc)
            return False

    def format_proposal_message(self, signal: TradeSignal, reasoning: str = "") -> str:
        badge = "🟢 <b>BUY (BELI)</b>" if signal.decision == Direction.BUY else "🔴 <b>SELL (JUAL)</b>"
        bar = _confidence_bar(signal.final_confidence)
        lines = [
            f"🛡️ <b>PROPOSAL ENTRY (CO-PILOT) — {html.escape(signal.symbol)}</b>",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"📌 Usulan : {badge}  |  Keyakinan: <b>{signal.final_confidence:.1f}%</b> <code>[{bar}]</code>",
            f"⏱ TF : <code>{signal.timeframe}</code> | Harga: <b>{signal.current_price:.2f}</b>",
            "⏸ Status : <b>MENUNGGU IZIN ANDA</b> (MT5 EA belum masuk sebelum Anda setujui)",
        ]
        rl = signal.risk_levels
        if rl:
            lines.extend(
                [
                    "",
                    "💼 <b>RENCANA ENTRY, SL &amp; TP</b>",
                    f"• Entry : <code>{rl.entry:.2f}</code> | SL: <code>{rl.stop_loss:.2f}</code>",
                    f"• TP1 : <code>{rl.tp1:.2f}</code> | TP2: <code>{rl.tp2:.2f}</code> | TP3: <code>{rl.tp3:.2f}</code>",
                    f"• Support / Resistance : <code>{rl.support_level:.2f}</code> / <code>{rl.resistance_level:.2f}</code>",
                ]
            )
        if reasoning:
            lines.extend(["", reasoning])
        lines.extend(
            [
                "",
                "💬 <i>Tekan tombol di bawah untuk mengizinkan/menolak, atau langsung ketik pertanyaan Anda (misal: 'aman buy?', 'kenapa buy sekarang?').</i>",
            ]
        )
        return "\n".join(lines)

    def send_proposal(
        self,
        signal: TradeSignal,
        reasoning: str = "",
        force: bool = False,
        has_open_position: bool = False,
    ) -> bool:
        """Send an interactive entry proposal awaiting Chief Trader approval."""
        if not self.config.telegram_enabled or not self.config.telegram_bot_token or not self.config.telegram_chat_id:
            return False
        if not self.should_send(signal, force=force, has_open_position=has_open_position):
            return False

        text = self.format_proposal_message(signal, reasoning=reasoning)
        url = f"https://api.telegram.org/bot{self.config.telegram_bot_token}/sendMessage"
        action_lbl = f"✅ IZINKAN {signal.decision.value} SEKARANG"
        payload = {
            "chat_id": self.config.telegram_chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": {
                "inline_keyboard": [
                    [
                        {"text": action_lbl, "callback_data": f"approve:{signal.signal_id}"},
                        {"text": "❌ SKIP / TOLAK", "callback_data": f"reject:{signal.signal_id}"},
                    ],
                    [
                        {"text": "💬 Diskusi & Analisa", "callback_data": "cmd:discuss"},
                        {"text": "🔍 Scan Ulang", "callback_data": "cmd:scan"},
                    ],
                ]
            },
        }
        try:
            resp = requests.post(url, json=payload, timeout=10)
            if resp.status_code == 200:
                self._last_sent_time = datetime.now(timezone.utc)
                self._last_sent_decision = signal.decision
                self._last_sent_conf = signal.final_confidence
                logger.info("Sent Co-Pilot entry proposal %s to Telegram.", signal.signal_id)
                return True
            logger.error("Telegram proposal API error %s: %s", resp.status_code, resp.text)
            return False
        except Exception as exc:
            logger.error("Failed sending Telegram proposal: %s", exc)
            return False

    def send_signal(self, signal: TradeSignal, force: bool = False, has_open_position: bool = False) -> bool:
        if not self.config.telegram_enabled:
            logger.debug("Telegram disabled in configuration; skipping delivery.")
            return False
        if not self.config.telegram_bot_token or not self.config.telegram_chat_id:
            logger.warning("Telegram enabled but TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID is empty.")
            return False
        if not self.should_send(signal, force=force, has_open_position=has_open_position):
            if has_open_position and self.config.telegram_silent_while_in_trade:
                logger.debug("Telegram silent while MT5 trade is open; robots continue monitoring.")
            else:
                logger.info("Telegram alert filtered (cooldown / WAIT / below %.0f%%).", self.config.telegram_min_confidence)
            return False

        text = self.format_message(signal)
        url = f"https://api.telegram.org/bot{self.config.telegram_bot_token}/sendMessage"
        payload = {
            "chat_id": self.config.telegram_chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": {
                "inline_keyboard": [
                    [
                        {"text": "🔍 Scan Ulang", "callback_data": "cmd:scan"},
                        {"text": "💰 Saldo MT5", "callback_data": "cmd:mt5"},
                        {"text": "📋 Menu", "callback_data": "cmd:menu"},
                    ]
                ]
            },
        }
        try:
            resp = requests.post(url, json=payload, timeout=10)
            if resp.status_code == 200:
                self._last_sent_time = datetime.now(timezone.utc)
                self._last_sent_decision = signal.decision
                self._last_sent_conf = signal.final_confidence
                logger.info("Sent signal %s to Telegram.", signal.signal_id)
                return True
            logger.error("Telegram API error %s: %s", resp.status_code, resp.text)
            return False
        except Exception as exc:
            logger.error("Failed sending Telegram message: %s", exc)
            return False
