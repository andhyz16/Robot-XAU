"""Interactive Telegram Bot Controller with native Menu commands and Inline Keyboards."""

from __future__ import annotations

import html
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import requests

from config import TradingConfig

logger = logging.getLogger(__name__)


TELEGRAM_MENU_COMMANDS = [
    {"command": "menu", "description": "Buka menu tombol cepat"},
    {"command": "diskusi", "description": "Diskusi & tanya kondisi pasar ke 9 robot"},
    {"command": "scan", "description": "Analisa pasar XAUUSD sekarang"},
    {"command": "status", "description": "Ringkasan status sistem & AI"},
    {"command": "mt5", "description": "Saldo, equity & posisi terbuka MT5"},
    {"command": "rekap", "description": "Rekap profit hari ini & 7 hari"},
    {"command": "news", "description": "Jadwal berita USD & News Filter"},
    {"command": "audit", "description": "Audit akurasi & ranking tiap robot"},
    {"command": "robots", "description": "Atur aktif/nonaktif tiap robot"},
    {"command": "copilot", "description": "Pindah Mode Co-Pilot (Minta Izin) / Full-Auto"},
    {"command": "mode", "description": "Pindah mode Scalping (M5) / Intraday (M15)"},
    {"command": "pause", "description": "Rem darurat: jeda Auto-Trade MT5"},
    {"command": "resume", "description": "Aktifkan kembali Auto-Trade MT5"},
    {"command": "train", "description": "Latih ulang AI Ensemble (PyTorch+GBDT)"},
]


class TelegramBotController:
    """Long-polling Telegram controller restricted strictly to the authorized TELEGRAM_CHAT_ID."""

    def __init__(
        self,
        config: TradingConfig,
        orchestrator: Any,
        offline_demo: bool = False,
        http_post: Optional[Callable[..., Any]] = None,
        http_get: Optional[Callable[..., Any]] = None,
    ):
        self.config = config
        self.orchestrator = orchestrator
        self.offline_demo = offline_demo
        self._post = http_post or requests.post
        self._get = http_get or requests.get
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._offset: int = 0
        self._base_url = f"https://api.telegram.org/bot{config.telegram_bot_token}"

    @property
    def enabled(self) -> bool:
        return bool(
            self.config.telegram_enabled
            and self.config.telegram_bot_token
            and self.config.telegram_chat_id
        )

    def _is_authorized(self, chat_id: Any) -> bool:
        return str(chat_id).strip() == str(self.config.telegram_chat_id).strip()

    def _api_call(self, method: str, payload: Dict[str, Any], timeout: int = 12) -> Optional[Dict[str, Any]]:
        try:
            resp = self._post(f"{self._base_url}/{method}", json=payload, timeout=timeout)
            if getattr(resp, "status_code", 0) == 200:
                return resp.json()
            logger.warning("Telegram %s returned %s: %s", method, getattr(resp, "status_code", "?"), getattr(resp, "text", ""))
        except Exception as exc:
            logger.debug("Telegram API %s error: %s", method, exc)
        return None

    def register_menu_commands(self) -> bool:
        """Register native Telegram Menu button commands via setMyCommands."""
        res = self._api_call("setMyCommands", {"commands": TELEGRAM_MENU_COMMANDS})
        if res and res.get("ok"):
            logger.info("Registered %d commands into Telegram native Menu button.", len(TELEGRAM_MENU_COMMANDS))
            return True
        return False

    def build_main_keyboard(self) -> Dict[str, Any]:
        paused = getattr(self.orchestrator, "auto_trade_paused", False)
        copilot = getattr(self.orchestrator, "require_user_approval", True)
        is_scalp = self.config.trading_mode == "scalping"
        mode_btn = (
            {"text": "📊 Pindah ke Intraday (M15)", "callback_data": "mode:intraday"}
            if is_scalp
            else {"text": "⚡ Pindah ke Scalping (M5)", "callback_data": "mode:scalping"}
        )
        copilot_btn = (
            {"text": "🛡️ Co-Pilot: ON (Minta Izin)", "callback_data": "copilot:off"}
            if copilot
            else {"text": "🤖 Full-Auto: ON", "callback_data": "copilot:on"}
        )
        pause_btn = (
            {"text": "▶️ Aktifkan Auto-Trade", "callback_data": "cmd:resume"}
            if paused
            else {"text": "⏸ Pause Auto-Trade", "callback_data": "cmd:pause"}
        )
        return {
            "inline_keyboard": [
                [
                    {"text": "💬 Diskusi Tim Robot", "callback_data": "cmd:discuss"},
                    {"text": "🔍 Scan Pasar", "callback_data": "cmd:scan"},
                ],
                [
                    {"text": "📊 Status Sistem", "callback_data": "cmd:status"},
                    {"text": "💰 Saldo & Posisi MT5", "callback_data": "cmd:mt5"},
                ],
                [
                    {"text": "📈 Rekap Profit", "callback_data": "cmd:rekap"},
                    {"text": "📰 Jadwal News USD", "callback_data": "cmd:news"},
                ],
                [
                    {"text": "🏅 Audit Robot", "callback_data": "cmd:audit"},
                    {"text": "🤖 Atur Robot", "callback_data": "cmd:robots"},
                ],
                [
                    copilot_btn,
                    {"text": "🧠 Train AI", "callback_data": "cmd:train"},
                ],
                [
                    mode_btn,
                    pause_btn,
                ],
            ]
        }

    def build_robots_keyboard(self) -> Dict[str, Any]:
        rows: List[List[Dict[str, str]]] = []
        for robot in self.orchestrator.robots:
            is_on = self.orchestrator.enabled_robots.get(robot.name, True)
            icon = "✅" if is_on else "❌"
            w_pct = int(round(self.config.robot_weights.get(robot.name, 0.1) * 100))
            rows.append(
                [
                    {
                        "text": f"{icon} {robot.display_name} (Bobot {w_pct}%)",
                        "callback_data": f"toggle_robot:{robot.name}",
                    }
                ]
            )
        rows.append(
            [
                {"text": "🔍 Scan Ulang Sekarang", "callback_data": "cmd:scan"},
                {"text": "⬅️ Menu Utama", "callback_data": "cmd:menu"},
            ]
        )
        return {"inline_keyboard": rows}

    def send_text(
        self,
        chat_id: Any,
        text: str,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> bool:
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        res = self._api_call("sendMessage", payload)
        return bool(res and res.get("ok"))

    def _answer_callback(self, callback_id: str, text: str = "") -> None:
        self._api_call(
            "answerCallbackQuery",
            {"callback_query_id": callback_id, "text": text[:180], "show_alert": False},
        )

    # --- Command Handlers ---
    def _cmd_menu(self, chat_id: Any) -> None:
        paused = getattr(self.orchestrator, "auto_trade_paused", False)
        copilot = getattr(self.orchestrator, "require_user_approval", True)
        gate_txt = "⏸ <b>DIJEDA (PAUSE)</b>" if paused else "✅ <b>AKTIF</b>"
        ctrl_txt = "🛡️ <b>CO-PILOT (Minta Izin Anda)</b>" if copilot else "🤖 <b>FULL-AUTO</b>"
        text = (
            "🏆 <b>MENU KONTROL — GOLD AI TRADING AGENT</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎛 Kontrol Entry : {ctrl_txt}\n"
            f"🤖 Auto-Trade MT5 : {gate_txt}\n"
            f"📌 Simbol / TF : <code>{html.escape(self.config.symbol)}</code> ({self.config.primary_tf})\n\n"
            "💬 <i>Anda juga bisa langsung mengetik pertanyaan di chat ini (misal: 'kenapa belum entry?', 'aman buy sekarang?', 'kapan waktunya masuk?').</i>"
        )
        self.send_text(chat_id, text, reply_markup=self.build_main_keyboard())

    def _cmd_discuss(self, chat_id: Any, user_text: str = "diskusi") -> None:
        res = self.orchestrator.advisor.answer_question(user_text)
        action = res.get("action")
        if action == "approve":
            self._cmd_approve(chat_id, signal_id=None, force_override=False)
            return
        if action == "reject":
            self._cmd_reject(chat_id, signal_id=None)
            return
        if action == "copilot_on":
            self._cmd_copilot(chat_id, required=True)
            return
        if action == "copilot_off":
            self._cmd_copilot(chat_id, required=False)
            return
        if action == "show_mt5":
            self._cmd_mt5(chat_id)
            return
        if action == "show_news":
            self._cmd_news(chat_id)
            return

        sig = res.get("signal")
        kb = self.build_main_keyboard()
        if sig is not None and sig.decision.value in ("BUY", "SELL"):
            kb = {
                "inline_keyboard": [
                    [
                        {"text": f"✅ IZINKAN {sig.decision.value}", "callback_data": f"approve:{sig.signal_id}"},
                        {"text": "❌ SKIP / TOLAK", "callback_data": f"reject:{sig.signal_id}"},
                    ],
                    [
                        {"text": "🔍 Scan Ulang", "callback_data": "cmd:scan"},
                        {"text": "📋 Menu Utama", "callback_data": "cmd:menu"},
                    ],
                ]
            }
        self.send_text(chat_id, res.get("text", ""), reply_markup=kb)

    def _cmd_approve(self, chat_id: Any, signal_id: Optional[str] = None, force_override: bool = False) -> None:
        res = self.orchestrator.approve_entry(signal_id=signal_id, force_override=force_override)
        if res.get("ok"):
            sig = res["signal"]
            text = (
                f"✅ <b>IZIN ENTRY DITERIMA — {sig.decision.value} ({sig.final_confidence:.1f}%)</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                f"• Sinyal ID : <code>{sig.signal_id}</code>\n"
                f"• Harga Acuan : <code>{sig.current_price:.2f}</code>\n"
                "🚀 <b>Perintah sudah dikirim ke MT5 EA.</b> EA akan mengeksekusi dalam ≤ 5 detik!"
            )
            self.send_text(chat_id, text, reply_markup=self.build_main_keyboard())
            return

        if res.get("needs_override") and res.get("signal") is not None:
            sig = res["signal"]
            warn = html.escape(str(res.get("message", "Ada filter risiko aktif.")))
            text = (
                f"⚠️ <b>PERINGATAN TIM ROBOT SEBELUM {sig.decision.value}</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                f"• Sinyal saat ini : <b>{sig.decision.value} ({sig.final_confidence:.1f}%)</b>\n"
                f"• Filter yang menahan : <i>{warn}</i>\n\n"
                "Apakah Anda tetap ingin memaksa eksekusi, atau ikut saran robot untuk menunggu?"
            )
            kb = {
                "inline_keyboard": [
                    [
                        {"text": f"⚡ Paksa Eksekusi {sig.decision.value}", "callback_data": f"force_approve:{sig.signal_id}"},
                        {"text": "🛑 Ikut Robot (Tunggu)", "callback_data": f"reject:{sig.signal_id}"},
                    ]
                ]
            }
            self.send_text(chat_id, text, reply_markup=kb)
            return

        self.send_text(chat_id, f"ℹ️ {html.escape(str(res.get('message', 'Belum ada sinyal aktif.')))}", reply_markup=self.build_main_keyboard())

    def _cmd_reject(self, chat_id: Any, signal_id: Optional[str] = None) -> None:
        res = self.orchestrator.reject_entry(signal_id=signal_id, cooldown_minutes=15)
        text = (
            f"🛑 <b>ENTRY DITOLAK / DI-SKIP ({html.escape(str(res.get('direction', 'WAIT')))})</b>\n"
            f"Baik Chief! Robot menahan entry selama <b>{res.get('cooldown_minutes', 15)} menit</b> sambil terus memantau peluang baru."
        )
        self.send_text(chat_id, text, reply_markup=self.build_main_keyboard())

    def _cmd_copilot(self, chat_id: Any, required: Optional[bool] = None) -> None:
        current = getattr(self.orchestrator, "require_user_approval", True)
        target = (not current) if required is None else bool(required)
        self.orchestrator.set_require_user_approval(target)
        if target:
            text = (
                "🛡️ <b>MODE CO-PILOT AKTIF (KONTROL ENTRY DI ANDA)</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "Setiap ada peluang kuat, 9 robot akan memberi penjelasan lengkap + tombol <b>Izinkan / Tolak</b> di Telegram.\n"
                "<i>MT5 EA tidak akan entry sebelum Anda menyetujuinya.</i>"
            )
        else:
            text = (
                "🤖 <b>MODE FULL-AUTO AKTIF</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "MT5 EA akan mengeksekusi otomatis saat seluruh syarat Sniper ≥ 70% terpenuhi."
            )
        self.send_text(chat_id, text, reply_markup=self.build_main_keyboard())

    def _cmd_scan(self, chat_id: Any) -> None:
        self.send_text(chat_id, "🔍 <i>Para robot sedang menganalisa pasar XAUUSD...</i>")
        signal = self.orchestrator.run_single_scan(offline_demo=self.offline_demo, notify=False)
        msg = self.orchestrator.telegram.format_message(signal)
        self.send_text(chat_id, msg, reply_markup=self.build_main_keyboard())

    def _cmd_status(self, chat_id: Any) -> None:
        dash = self.orchestrator.get_dashboard_state()
        sig = dash.get("signal") or {}
        nn = dash.get("nn_metrics") or {}
        paused = getattr(self.orchestrator, "auto_trade_paused", False)
        active_cnt = sum(1 for r in dash.get("robot_configs", []) if r.get("enabled"))
        total_cnt = len(dash.get("robot_configs", []))

        text = (
            "📊 <b>STATUS SISTEM GOLD AI VPS</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• Harga Live : <b>{sig.get('current_price', '--')}</b> ({html.escape(str(sig.get('data_source', '--')))})\n"
            f"• Sinyal Terakhir : <b>{sig.get('decision', 'WAIT')}</b> ({sig.get('final_confidence', 0)}%)\n"
            f"• Auto-Trade MT5 : {'⏸ PAUSE MANUAL' if paused else ('✅ SIAP' if sig.get('auto_trade_allowed') else '⏳ MENUNGGU KONFIRMASI')}\n"
            f"• Robot Aktif : <b>{active_cnt}/{total_cnt}</b> robot\n"
            f"• AI Ensemble : {'✅ Aktif' if dash.get('nn_ready') else '⚠️ Belum Dilatih'} "
            f"(Dir-Acc: <b>{nn.get('directional_accuracy_pct', '--')}%</b>)\n"
            f"• Update Terakhir : <code>{html.escape(str(sig.get('timestamp_utc', '--'))[:19])} UTC</code>"
        )
        self.send_text(chat_id, text, reply_markup=self.build_main_keyboard())

    def _cmd_mt5(self, chat_id: Any) -> None:
        info = self.orchestrator.get_mt5_summary()
        if not info.get("connected"):
            self.send_text(
                chat_id,
                f"⚠️ <b>Info Akun MT5 Tidak Tersedia</b>\n{html.escape(str(info.get('reason', 'MT5 offline')))}",
                reply_markup=self.build_main_keyboard(),
            )
            return

        cur = html.escape(str(info.get("currency", "USD")))
        pnl = float(info.get("floating_pnl", 0.0))
        pnl_icon = "🟢" if pnl >= 0 else "🔴"
        lines = [
            "💰 <b>SALDO &amp; POSISI LIVE MT5</b>",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"• Server : <code>{html.escape(str(info.get('server', '-')))}</code>",
            f"• Balance : <b>{info['balance']:,.2f} {cur}</b>",
            f"• Equity : <b>{info['equity']:,.2f} {cur}</b>",
            f"• Free Margin : <code>{info['margin_free']:,.2f} {cur}</code>",
            f"• Floating P&amp;L : {pnl_icon} <b>{pnl:+,.2f} {cur}</b>",
            f"• Posisi Terbuka : <b>{info['open_count']}</b>",
        ]

        positions = info.get("positions", [])
        if positions:
            lines.append("")
            lines.append("📌 <b>DAFTAR POSISI AKTIF</b>")
            for p in positions[:8]:
                p_ico = "🟢" if p["profit"] >= 0 else "🔴"
                lines.append(
                    f"• {p_ico} <b>{p['type']} {p['symbol']}</b> {p['volume']} lot @ <code>{p['open_price']}</code>\n"
                    f"   SL: <code>{p['sl']}</code> | TP: <code>{p['tp']}</code> | P&amp;L: <b>{p['profit']:+.2f}</b> (#{p['ticket']})"
                )
        else:
            lines.append("\n<i>Saat ini tidak ada posisi terbuka di MT5.</i>")

        self.send_text(chat_id, "\n".join(lines), reply_markup=self.build_main_keyboard())

    def _cmd_rekap(self, chat_id: Any) -> None:
        recap = self.orchestrator.get_mt5_recap()
        if not recap.get("connected"):
            self.send_text(
                chat_id,
                f"⚠️ <b>Rekap MT5 Tidak Tersedia</b>\n{html.escape(str(recap.get('reason', 'MT5 offline')))}",
                reply_markup=self.build_main_keyboard(),
            )
            return

        cur = html.escape(str(recap.get("currency", "USD")))
        t = recap["today"]
        w = recap["last_7d"]
        t_ico = "🟢" if t["net_pnl"] >= 0 else "🔴"
        w_ico = "🟢" if w["net_pnl"] >= 0 else "🔴"

        text = (
            "📈 <b>REKAP PERFORMA TRADING MT5</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "📅 <b>Hari Ini:</b>\n"
            f"• Total Trade : <b>{t['trades']}</b> (Win {t['wins']} / Loss {t['losses']})\n"
            f"• Win Rate : <b>{t['win_rate_pct']}%</b> | Profit Factor : <b>{t.get('profit_factor', 0)}</b>\n"
            f"• Net P&amp;L : {t_ico} <b>{t['net_pnl']:+,.2f} {cur}</b>\n\n"
            "🗓 <b>7 Hari Terakhir:</b>\n"
            f"• Total Trade : <b>{w['trades']}</b> (Win {w['wins']} / Loss {w['losses']})\n"
            f"• Win Rate : <b>{w['win_rate_pct']}%</b> | Profit Factor : <b>{w.get('profit_factor', 0)}</b>\n"
            f"• Net P&amp;L : {w_ico} <b>{w['net_pnl']:+,.2f} {cur}</b>"
        )
        self.send_text(chat_id, text, reply_markup=self.build_main_keyboard())

    def _cmd_news(self, chat_id: Any) -> None:
        news = self.orchestrator.get_news_summary()
        imminent = news.get("imminent_high_impact", [])
        upcoming = news.get("upcoming_6h", [])
        surprises = news.get("recent_surprises", [])

        lines = [
            "📰 <b>KALENDER EKONOMI USD &amp; NEWS FILTER</b>",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"• Status Blackout : {'🚨 <b>AKTIF (Auto-Trade Ditahan)</b>' if imminent else '✅ <b>AMAN (Tidak Ada News Dekat)</b>'}",
        ]
        if imminent:
            lines.append("• Event Kritis Saat Ini:")
            for ev in imminent[:4]:
                lines.append(f"   - {html.escape(str(ev.get('title')))} ({ev.get('minutes_to_event')}m)")
        if upcoming:
            lines.append("\n⏰ <b>Jadwal USD Berdampak Tinggi (6 Jam Ke Depan):</b>")
            for u in upcoming[:6]:
                lines.append(f"• {html.escape(str(u))}")
        else:
            lines.append("\n<i>Tidak ada jadwal berita USD berdampak tinggi dalam 6 jam ke depan.</i>")

        if surprises:
            lines.append("\n📌 <b>Rilis Data USD 24 Jam Terakhir:</b>")
            for s in surprises[:4]:
                lines.append(
                    f"• {html.escape(str(s.get('title')))}: Actual <code>{s.get('actual')}</code> vs Forecast <code>{s.get('forecast')}</code>"
                )

        self.send_text(chat_id, "\n".join(lines), reply_markup=self.build_main_keyboard())

    def _cmd_audit(self, chat_id: Any) -> None:
        audit = self.orchestrator.get_audit_summary()
        eval_n = int(audit.get("evaluated_signals", 0))
        per_robot = audit.get("per_robot", {})
        rec_w = audit.get("recommended_weights", {})

        lines = [
            "🏅 <b>AUDIT PERFORMA &amp; RANKING ROBOT</b>",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"• Sinyal Dievaluasi (≥30m) : <b>{eval_n}</b>",
        ]
        c_acc = audit.get("consensus_accuracy_pct")
        if c_acc is not None:
            lines.append(f"• Akurasi Konsensus BUY/SELL : <b>{c_acc}%</b>")

        if per_robot:
            lines.append("\n📊 <b>Ranking Akurasi Tiap Robot:</b>")
            ranked = sorted(per_robot.items(), key=lambda kv: kv[1]["accuracy_pct"], reverse=True)
            for idx, (rname, st) in enumerate(ranked, 1):
                rw = rec_w.get(rname)
                rw_str = f" | Saran bobot: {int(round(rw*100))}%" if rw is not None else ""
                lines.append(
                    f"{idx}. <b>{html.escape(rname)}</b>: <b>{st['accuracy_pct']}%</b> "
                    f"({st['hits']}/{st['total']}){rw_str}"
                )
        else:
            lines.append(
                "\n<i>Belum cukup sampel historis (≥30 menit) untuk menghitung ranking akurasi. "
                "Biarkan sistem berjalan beberapa jam lalu cek /audit lagi!</i>"
            )

        self.send_text(chat_id, "\n".join(lines), reply_markup=self.build_main_keyboard())

    def _cmd_robots(self, chat_id: Any) -> None:
        text = (
            "🤖 <b>KELOLA ROBOT ANALISA</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Klik nama robot di bawah ini untuk <b>Mengaktifkan (✅)</b> atau <b>Menonaktifkan (❌)</b>:"
        )
        self.send_text(chat_id, text, reply_markup=self.build_robots_keyboard())

    def _cmd_mode(self, chat_id: Any, target_mode: Optional[str] = None) -> None:
        if target_mode is None:
            target_mode = "intraday" if self.config.trading_mode == "scalping" else "scalping"
        self.orchestrator.set_trading_mode(target_mode, offline_demo=self.offline_demo)
        cfg = self.config
        icon = "⚡" if cfg.trading_mode == "scalping" else "📊"
        text = (
            f"{icon} <b>MODE TRADING: {cfg.trading_mode.upper()}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• Timeframe : <code>{cfg.primary_tf} / {cfg.trend_tf} / {cfg.confirm_tf}</code>\n"
            f"• Interval Scan : <b>{cfg.scan_interval_seconds} detik</b>\n"
            f"• Ambang Auto-Trade : <b>≥ {cfg.auto_trade_min_confidence:.0f}%</b>\n"
            f"• Target R:R : TP1 <code>1:{cfg.tp1_rr}</code> | TP2 <code>1:{cfg.tp2_rr}</code> | TP3 <code>1:{cfg.tp3_rr}</code>"
        )
        self.send_text(chat_id, text, reply_markup=self.build_main_keyboard())

    def _cmd_pause(self, chat_id: Any, paused: bool) -> None:
        self.orchestrator.set_auto_trade_paused(paused)
        if paused:
            text = (
                "⏸ <b>AUTO-TRADE MT5 DIJEDA (PAUSED)</b>\n"
                "EA MT5 tidak akan membuka posisi baru sampai Anda menekan <b>Aktifkan Auto-Trade</b> (`/resume`).\n"
                "<i>Analisa pasar dan notifikasi Telegram tetap berjalan normal.</i>"
            )
        else:
            text = (
                "▶️ <b>AUTO-TRADE MT5 DIAKTIFKAN KEMBALI</b>\n"
                "EA MT5 kembali diizinkan membuka posisi otomatis saat syarat keyakinan dan filter risiko terpenuhi."
            )
        self.send_text(chat_id, text, reply_markup=self.build_main_keyboard())

    def _cmd_train(self, chat_id: Any) -> None:
        def _on_complete(result: Optional[Dict[str, Any]], err: Optional[str]) -> None:
            if err:
                self.send_text(chat_id, f"❌ <b>Training AI Gagal:</b>\n<code>{html.escape(err)}</code>")
                return
            tr = (result or {}).get("training", {})
            bt = (result or {}).get("backtest", {})
            promoted = bool((result or {}).get("promoted", True))
            reason = html.escape(str((result or {}).get("reason", "")))
            hdr = (
                "✅ <b>TRAINING SELESAI — MODEL BARU DIAKTIFKAN!</b>"
                if promoted
                else "🛡️ <b>TRAINING SELESAI — MODEL LAMA DIPERTAHANKAN</b>"
            )
            msg = (
                f"{hdr}\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                f"• Sumber Data : <code>{html.escape(str(tr.get('data_source', '-')))}</code>\n"
                f"• Evaluasi : {reason}\n"
                f"• Blend Bobot : PyTorch {int(tr.get('blend_nn_weight', 0.5)*100)}% + GBDT {int(tr.get('blend_gbdt_weight', 0.5)*100)}%\n"
                f"• Backtest Out-of-Sample : <b>{bt.get('total_trades', 0)} trade</b> | Win Rate <b>{bt.get('win_rate_pct', 0)}%</b> | "
                f"PF <b>{bt.get('profit_factor', 0)}</b> | Return <b>{bt.get('net_return_pct', 0):+.2f}%</b>"
            )
            self.send_text(chat_id, msg, reply_markup=self.build_main_keyboard())

        res = self.orchestrator.start_async_training(
            offline_demo=self.offline_demo,
            on_complete=_on_complete,
        )
        if res.get("started"):
            self.send_text(
                chat_id,
                "🧠 <b>Training AI Ensemble (PyTorch + GBDT) dimulai di VPS!</b>\n"
                "<i>Biasanya memakan waktu 1–2 menit. Laporan hasil akan otomatis dikirim ke sini setelah selesai.</i>",
            )
        else:
            self.send_text(chat_id, f"⏳ {html.escape(str(res.get('message', 'Sedang berjalan...')))}")

    def handle_command(self, chat_id: Any, command: str) -> None:
        cmd = command.strip().lower().split("@")[0]
        if cmd in ("/start", "/menu", "/help", "cmd:menu"):
            self._cmd_menu(chat_id)
        elif cmd in ("/diskusi", "/tanya", "cmd:discuss"):
            self._cmd_discuss(chat_id, "diskusi")
        elif cmd in ("/copilot", "copilot:toggle"):
            self._cmd_copilot(chat_id, required=None)
        elif cmd == "copilot:on":
            self._cmd_copilot(chat_id, required=True)
        elif cmd == "copilot:off":
            self._cmd_copilot(chat_id, required=False)
        elif cmd.startswith("approve:"):
            self._cmd_approve(chat_id, signal_id=cmd.split(":", 1)[1], force_override=False)
        elif cmd.startswith("force_approve:"):
            self._cmd_approve(chat_id, signal_id=cmd.split(":", 1)[1], force_override=True)
        elif cmd.startswith("reject:"):
            self._cmd_reject(chat_id, signal_id=cmd.split(":", 1)[1])
        elif cmd in ("/scan", "cmd:scan"):
            self._cmd_scan(chat_id)
        elif cmd in ("/status", "cmd:status"):
            self._cmd_status(chat_id)
        elif cmd in ("/mt5", "/saldo", "/positions", "cmd:mt5"):
            self._cmd_mt5(chat_id)
        elif cmd in ("/rekap", "/profit", "cmd:rekap"):
            self._cmd_rekap(chat_id)
        elif cmd in ("/news", "cmd:news"):
            self._cmd_news(chat_id)
        elif cmd in ("/audit", "cmd:audit"):
            self._cmd_audit(chat_id)
        elif cmd in ("/robots", "cmd:robots"):
            self._cmd_robots(chat_id)
        elif cmd == "/mode":
            self._cmd_mode(chat_id, target_mode=None)
        elif cmd.startswith("mode:"):
            self._cmd_mode(chat_id, target_mode=cmd.split(":", 1)[1])
        elif cmd in ("/pause", "cmd:pause"):
            self._cmd_pause(chat_id, paused=True)
        elif cmd in ("/resume", "cmd:resume"):
            self._cmd_pause(chat_id, paused=False)
        elif cmd in ("/train", "cmd:train"):
            self._cmd_train(chat_id)
        elif cmd.startswith("toggle_robot:"):
            robot_name = cmd.split(":", 1)[1]
            self.orchestrator.toggle_robot(robot_name)
            self._cmd_robots(chat_id)
        else:
            self._cmd_menu(chat_id)

    def handle_update(self, update: Dict[str, Any]) -> bool:
        """Process a single Telegram update dict safely with strict chat-id authorization."""
        if "callback_query" in update:
            cb = update["callback_query"]
            chat_id = cb.get("message", {}).get("chat", {}).get("id")
            cb_id = cb.get("id", "")
            data = str(cb.get("data", ""))
            if not self._is_authorized(chat_id):
                logger.warning("Ignored unauthorized Telegram callback from chat_id=%s", chat_id)
                return False
            if cb_id:
                self._answer_callback(cb_id, "Diproses...")
            self.handle_command(chat_id, data)
            return True

        if "message" in update:
            msg = update["message"]
            chat_id = msg.get("chat", {}).get("id")
            text = str(msg.get("text", "")).strip()
            if not text:
                return False
            if not self._is_authorized(chat_id):
                logger.warning("Ignored unauthorized Telegram message from chat_id=%s", chat_id)
                return False
            first_token = text.split()[0]
            if first_token.startswith("/"):
                self.handle_command(chat_id, first_token)
                return True
            # Natural-language two-way discussion with the 9 robots
            self._cmd_discuss(chat_id, text)
            return True

        return False

    def _poll_loop(self) -> None:
        self.register_menu_commands()
        logger.info("Telegram Interactive Bot Controller listening for commands (/menu, /scan, /mt5, /pause, ...)")
        while not self._stop_event.is_set():
            try:
                resp = self._get(
                    f"{self._base_url}/getUpdates",
                    params={
                        "offset": self._offset,
                        "timeout": 20,
                        "allowed_updates": '["message","callback_query"]',
                    },
                    timeout=28,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    for upd in data.get("result", []):
                        uid = int(upd.get("update_id", 0))
                        if uid >= self._offset:
                            self._offset = uid + 1
                        try:
                            self.handle_update(upd)
                        except Exception as exc:
                            logger.exception("Error handling Telegram update %s: %s", uid, exc)
                else:
                    time.sleep(3)
            except Exception as exc:
                logger.debug("Telegram poll error: %s", exc)
                time.sleep(4)

    def start_background(self) -> bool:
        if not self.enabled:
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._poll_loop, name="telegram-bot", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
