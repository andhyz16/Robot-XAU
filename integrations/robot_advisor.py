"""Conversational Chief Robot Advisor for two-way Indonesian Q&A and entry coaching."""

from __future__ import annotations

from datetime import datetime, timezone
import html
from typing import Any, Dict, List, Optional

from core.models import Direction, RobotVote, TradeSignal


class RobotAdvisor:
    """
    Translates the 9-robot consensus, market structure, and MT5 state into clear,
    conversational Indonesian explanations so the Chief Trader can discuss and decide
    whether to approve or hold an entry.
    """

    def __init__(self, orchestrator: Any):
        self.orchestrator = orchestrator

    def _get_live_signal(self) -> Optional[TradeSignal]:
        sig = getattr(self.orchestrator, "last_signal", None)
        if sig is None:
            sig = self.orchestrator.run_single_scan(offline_demo=False, notify=False)
        return sig

    def _vote_by_name(self, signal: TradeSignal, name: str) -> Optional[RobotVote]:
        for v in signal.votes:
            if v.robot_name == name:
                return v
        return None

    def build_entry_triggers(self, signal: TradeSignal) -> List[str]:
        """Generate concrete price-level triggers for when it will be safe to entry."""
        rl = signal.risk_levels
        sup = rl.support_level if rl else 0.0
        res = rl.resistance_level if rl else 0.0
        price = signal.current_price
        triggers: List[str] = []

        if res > 0 and sup > 0:
            if price < res:
                triggers.append(
                    f"<b>Skenario BUY Breakout:</b> Tunggu candle M5/M15 close kuat di atas Resistance <code>{res:.2f}</code> "
                    "(tanda buyer berhasil jebol atap)."
                )
            triggers.append(
                f"<b>Skenario BUY Pantulan:</b> Jika harga turun menyentuh Support <code>{sup:.2f}</code> lalu muncul "
                "candle penolakan hijau (wick bawah panjang), itu area beli yang lebih aman."
            )
            triggers.append(
                f"<b>Skenario SELL:</b> Tunggu penolakan jelas di Resistance <code>{res:.2f}</code> atau candle jebol "
                f"di bawah Support <code>{sup:.2f}</code> (dan selaras dengan tren H1)."
            )
        else:
            triggers.append(
                "Tunggu minimal 2 robot besar sepakat dengan keyakinan ≥ 70% dan ADX M15 > 18."
            )
        return triggers

    def format_proposal_reasoning(self, signal: TradeSignal) -> str:
        """Build a concise explanation of why the robots recommend this entry & any risks."""
        supporting = [v for v in signal.votes if v.available and v.direction == signal.decision]
        opposing = [
            v for v in signal.votes
            if v.available and v.direction not in (signal.decision, Direction.WAIT)
        ]

        lines: List[str] = ["🧠 <b>ALASAN TIM ROBOT MENGAJUKAN ENTRY INI:</b>"]
        if supporting:
            for v in supporting[:4]:
                lines.append(f"• ✅ <b>{html.escape(v.display_name)}</b> ({v.confidence:.0f}%): {html.escape(v.summary)}")
        else:
            lines.append("• Konsensus probabilitas arah unggul kuat.")

        if opposing:
            lines.append("")
            lines.append("⚠️ <b>CATATAN / PERBEDAAN PENDAPAT:</b>")
            for v in opposing[:2]:
                lines.append(f"• 🔸 {html.escape(v.display_name)} masih {v.direction.value} ({v.confidence:.0f}%): {html.escape(v.summary)}")

        return "\n".join(lines)

    def answer_question(self, user_text: str) -> Dict[str, Any]:
        """
        Analyze user's natural Indonesian message and return:
          {"text": str, "action": Optional[str], "signal": Optional[TradeSignal]}
        where action can be: 'approve', 'reject', 'copilot_on', 'copilot_off', 'force_buy', 'force_sell', or None.
        """
        raw = (user_text or "").strip()
        q = raw.lower()

        # 1. Explicit Co-Pilot / Auto mode switching
        if any(k in q for k in ("mode copilot", "minta izin dulu", "konfirmasi saya", "kontrol manual", "mode kontrol")):
            return {"text": "", "action": "copilot_on", "signal": self.orchestrator.last_signal}
        if any(k in q for k in ("mode full auto", "full auto", "otomatis saja", "auto tanpa izin", "lepas otomatis")):
            return {"text": "", "action": "copilot_off", "signal": self.orchestrator.last_signal}

        # 2. Explicit Approve / Reject phrases
        reject_words = ("tolak", "skip", "jangan dulu", "tahan dulu", "batal", "tidak usah", "ga usah", "no entry", "cancel")
        if any(w in q for w in reject_words):
            return {"text": "", "action": "reject", "signal": self.orchestrator.last_signal}

        approve_words = ("izinkan entry", "setuju entry", "gas entry", "eksekusi sekarang", "ok entry", "acc entry", "lanjut entry", "boleh masuk")
        if any(w in q for w in approve_words) or q in ("gas", "gass", "setuju", "acc", "ok", "oke", "eksekusi", "lanjut", "masuk"):
            return {"text": "", "action": "approve", "signal": self.orchestrator.last_signal}

        # 3. Always refresh / read latest live context for discussion
        sig = self.orchestrator.run_single_scan(offline_demo=False, notify=False)
        rl = sig.risk_levels
        copilot_on = getattr(self.orchestrator, "require_user_approval", True)
        mode_lbl = "🛡️ Co-Pilot (Menunggu Izin Anda)" if copilot_on else "🤖 Full-Auto"

        # 4. Question: "Kenapa belum entry / kenapa wait / kenapa ditahan?"
        if any(k in q for k in ("kenapa", "mengapa", "kok ", "alasan", "belum entry", "tidak entry", "ga entry", "ditahan", "wait")):
            reason = sig.blocked_reason or "Belum ada konfirmasi arah yang cukup kuat."
            triggers = "\n".join(f"• {t}" for t in self.build_entry_triggers(sig))
            supporting = [v for v in sig.votes if v.available and v.direction != Direction.WAIT]
            robot_notes = "\n".join(
                f"• <b>{html.escape(v.display_name)}</b>: {v.direction.value} ({v.confidence:.0f}%) — {html.escape(v.summary)}"
                for v in (supporting[:4] if supporting else sig.votes[:4])
            )
            text = (
                f"💬 <b>PENJELASAN TIM ROBOT — {html.escape(sig.symbol)} ({sig.current_price:.2f})</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📌 Status Saat Ini : <b>{sig.decision.value}</b> ({sig.final_confidence:.1f}%)\n"
                f"🎛 Mode Kontrol : {mode_lbl}\n\n"
                f"🛑 <b>Kenapa Belum Entry?</b>\n"
                f"• {html.escape(reason)}\n\n"
                f"🤖 <b>Suara Robot Utama:</b>\n{robot_notes}\n\n"
                f"🎯 <b>Kapan Waktunya Entry?</b>\n{triggers}"
            )
            return {"text": text, "action": None, "signal": sig}

        # 5. Question: "Kapan waktu bagus entry / tunggu apa / gimana peluang?"
        if any(k in q for k in ("kapan", "waktu", "peluang", "setup", "tunggu apa", "skenario", "target")):
            triggers = "\n".join(f"• {t}" for t in self.build_entry_triggers(sig))
            sup_txt = f"{rl.support_level:.2f}" if rl else "-"
            res_txt = f"{rl.resistance_level:.2f}" if rl else "-"
            atr_txt = f"{rl.atr_value:.2f}" if rl else "-"
            text = (
                f"🎯 <b>RENCANA WAKTU ENTRY TIM ROBOT ({sig.current_price:.2f})</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                f"• Support Penting : <code>{sup_txt}</code>\n"
                f"• Resistance Penting : <code>{res_txt}</code>\n"
                f"• Volatilitas (ATR) : <code>{atr_txt}</code> | Spread: <code>{sig.spread_points:.0f} pts</code>\n\n"
                f"{triggers}\n\n"
                "<i>Jika salah satu syarat di atas terpenuhi &amp; keyakinan ≥ 70%, saya akan langsung kirim Proposal Entry + tombol Izinkan/Tolak ke sini.</i>"
            )
            return {"text": text, "action": None, "signal": sig}

        # 6. Question: Specific direction check ("aman buy?", "gimana sell?", "bisa buy sekarang?")
        if "buy" in q or "beli" in q or "sell" in q or "jual" in q:
            asked_dir = Direction.BUY if ("buy" in q or "beli" in q) else Direction.SELL
            agree = [v for v in sig.votes if v.available and v.direction == asked_dir]
            oppose = [v for v in sig.votes if v.available and v.direction not in (asked_dir, Direction.WAIT)]

            verdict = "✅ <b>LAYAK DIPERTIMBANGKAN</b>"
            if sig.decision != asked_dir or sig.blocked_reason:
                verdict = "⚠️ <b>BELUM DISARANKAN (MASIH BERISIKO)</b>"

            warn = sig.blocked_reason if sig.blocked_reason else "Tidak ada blokir risiko utama."
            agree_txt = ", ".join(f"{v.display_name} ({v.confidence:.0f}%)" for v in agree) or "Belum ada"
            oppose_txt = ", ".join(f"{v.display_name} ({v.confidence:.0f}%)" for v in oppose) or "Tidak ada"
            text = (
                f"🔍 <b>EVALUASI RENCANA {asked_dir.value} — {html.escape(sig.symbol)} ({sig.current_price:.2f})</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                f"• Pendapat Tim : {verdict}\n"
                f"• Skor {asked_dir.value} Saat Ini : <b>{sig.buy_confidence if asked_dir == Direction.BUY else sig.sell_confidence:.1f}%</b>\n"
                f"• Robot Pendukung : {html.escape(agree_txt)}\n"
                f"• Robot Berlawanan : {html.escape(oppose_txt)}\n"
                f"• Catatan Risiko : {html.escape(warn)}\n\n"
                "<i>Jika Anda tetap ingin masuk atau menolak, gunakan tombol keputusan atau ketik 'izinkan entry' / 'skip'.</i>"
            )
            return {"text": text, "action": None, "signal": sig}

        # 7. Question: MT5 / Position / News / General discussion
        if any(k in q for k in ("posisi", "saldo", "floating", "profit", "mt5")):
            return {"text": "", "action": "show_mt5", "signal": sig}
        if any(k in q for k in ("news", "berita", "kalender", "fundamental")):
            return {"text": "", "action": "show_news", "signal": sig}

        # 8. Default: Full 9-Robot Briefing & Recommendation for Discussion
        reasoning = self.format_proposal_reasoning(sig) if sig.decision != Direction.WAIT else (
            f"🛑 <b>Kondisi Saat Ini:</b> {html.escape(sig.blocked_reason or 'Pasar belum memberi sinyal kuat.')}"
        )
        triggers = "\n".join(f"• {t}" for t in self.build_entry_triggers(sig))
        text = (
            f"🤝 <b>DISKUSI TIM 9 ROBOT — {html.escape(sig.symbol)} ({sig.current_price:.2f})</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📌 Sinyal : <b>{sig.decision.value}</b> ({sig.final_confidence:.1f}%)\n"
            f"📊 BUY <b>{sig.buy_confidence:.1f}%</b> | SELL <b>{sig.sell_confidence:.1f}%</b> | WAIT <b>{sig.neutral_confidence:.1f}%</b>\n"
            f"🎛 Mode : {mode_lbl}\n\n"
            f"{reasoning}\n\n"
            f"🎯 <b>Pemicu Entry Berikutnya:</b>\n{triggers}\n\n"
            "💬 <i>Anda bisa tanya apa saja, misal: 'kenapa belum entry?', 'aman buy sekarang?', 'kapan waktunya masuk?', atau ketik 'izinkan entry' / 'skip'.</i>"
        )
        return {"text": text, "action": None, "signal": sig}
