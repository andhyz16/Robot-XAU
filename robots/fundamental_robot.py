"""Robot 2: Fundamental & USD Economic Calendar Robot (with High-Impact News Blackout)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.models import MarketContext, RobotVote
from robots.base import BaseRobot

logger = logging.getLogger(__name__)

# Free public ForexFactory weekly calendar JSON endpoint
CALENDAR_URLS = [
    "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
]

# Gold-critical USD macroeconomic events
HIGH_IMPACT_KEYWORDS = {
    "cpi": ("inflation", -1.0),
    "core pce": ("inflation", -1.0),
    "ppi": ("inflation", -0.8),
    "non-farm": ("jobs", -1.0),
    "nfp": ("jobs", -1.0),
    "fomc": ("fed", -1.0),
    "federal funds rate": ("fed", -1.0),
    "interest rate": ("fed", -1.0),
    "powell": ("fed", -0.85),
    "gdp": ("growth", -0.8),
    "retail sales": ("growth", -0.7),
    "ism manufacturing": ("growth", -0.65),
    "ism services": ("growth", -0.65),
    "unemployment rate": ("unemployment", +0.9),      # Higher unemployment -> weaker USD -> Bullish Gold
    "unemployment claims": ("unemployment", +0.75),
    "jobless claims": ("unemployment", +0.75),
}


def _parse_numeric(val: str) -> Optional[float]:
    if not val or not isinstance(val, str):
        return None
    cleaned = val.strip().replace(",", "")
    m = re.search(r"-?\d+(\.\d+)?", cleaned)
    if not m:
        return None
    num = float(m.group(0))
    if cleaned.endswith("K"):
        num *= 1e3
    elif cleaned.endswith("M"):
        num *= 1e6
    elif cleaned.endswith("B"):
        num *= 1e9
    return num


class FundamentalRobot(BaseRobot):
    """Monitors USD economic calendar events, macro surprises, and high-impact news blackout."""

    name = "fundamental"
    display_name = "Robot Fundamental & News"

    def __init__(self, config):
        super().__init__(config)
        self._cache_events: List[Dict[str, Any]] = []
        self._cache_time: Optional[datetime] = None

    def _fetch_calendar_events(self, allow_network: bool = True) -> Tuple[List[Dict[str, Any]], bool]:
        now = datetime.now(timezone.utc)
        if self._cache_time and (now - self._cache_time) < timedelta(minutes=30) and self._cache_events:
            return self._cache_events, True

        if not allow_network:
            return [], False

        for url in CALENDAR_URLS:
            try:
                resp = requests.get(
                    url,
                    timeout=6,
                    headers={"User-Agent": "GoldAI-TradingBot/1.0"},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list):
                        self._cache_events = data
                        self._cache_time = now
                        return data, True
            except Exception as exc:
                logger.debug("Economic calendar fetch failed (%s): %s", url, exc)

        return [], False

    def _parse_event_time(self, raw_date: str) -> Optional[datetime]:
        if not raw_date:
            return None
        try:
            dt = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            return None

    def _match_gold_direction(self, title: str) -> Tuple[Optional[str], float]:
        low = title.lower()
        for kw, (cat, gold_sign) in HIGH_IMPACT_KEYWORDS.items():
            if kw in low:
                return cat, gold_sign
        return None, -0.5  # Default: stronger USD data generally weighs on Gold

    def analyze(self, context: MarketContext) -> RobotVote:
        allow_net = context.data_source != "synthetic_demo"
        events, fetched = self._fetch_calendar_events(allow_network=allow_net)
        now = context.timestamp_utc
        blackout_min = self.config.news_blackout_minutes

        if not fetched:
            return self.build_vote(
                score=0.0,
                strength=0.25,
                available=False,
                summary="Kalender ekonomi tidak terjangkau (mode offline / rate limit); robot fundamental netral.",
                details={"source": "unavailable"},
            )

        usd_events = [e for e in events if str(e.get("country", "")).upper() == "USD"]
        imminent_high: List[Dict[str, Any]] = []
        recent_surprises: List[Dict[str, Any]] = []
        upcoming_today: List[str] = []

        macro_score_acc = 0.0
        macro_weight_acc = 0.0

        for ev in usd_events:
            title = str(ev.get("title", ""))
            impact = str(ev.get("impact", "")).lower()
            ev_time = self._parse_event_time(str(ev.get("date", "")))
            if ev_time is None:
                continue

            diff_minutes = (ev_time - now).total_seconds() / 60.0
            cat, gold_sign = self._match_gold_direction(title)
            is_high = impact == "high" or cat is not None

            if is_high and abs(diff_minutes) <= blackout_min:
                imminent_high.append(
                    {
                        "title": title,
                        "minutes_to_event": round(diff_minutes, 1),
                        "impact": impact,
                    }
                )

            if is_high and 0 < diff_minutes <= 360:
                upcoming_today.append(f"{title} ({int(diff_minutes)}m)")

            # Score macro releases from the past 24 hours
            if -1440 <= diff_minutes <= 0:
                actual = _parse_numeric(str(ev.get("actual", "")))
                forecast = _parse_numeric(str(ev.get("forecast", "")))
                if actual is not None and forecast is not None:
                    denom = max(abs(forecast), 1.0)
                    surprise = (actual - forecast) / denom
                    surprise_clipped = max(-1.0, min(1.0, surprise * 6.0))
                    # Recent releases weigh more than older releases
                    recency_w = 1.0 if diff_minutes > -180 else 0.5
                    impact_w = 1.0 if impact == "high" else 0.45
                    w = recency_w * impact_w
                    # Positive surprise * gold_sign -> bullish or bearish for Gold
                    gold_effect = surprise_clipped * gold_sign
                    macro_score_acc += gold_effect * w
                    macro_weight_acc += w
                    recent_surprises.append(
                        {
                            "title": title,
                            "actual": ev.get("actual"),
                            "forecast": ev.get("forecast"),
                            "gold_effect": round(gold_effect, 3),
                        }
                    )

        veto = len(imminent_high) > 0
        veto_reason = ""
        if veto:
            names = ", ".join(f"{x['title']} ({x['minutes_to_event']:+.0f}m)" for x in imminent_high[:2])
            veto_reason = f"High-Impact USD News Blackout: {names}"

        if macro_weight_acc > 0:
            score = max(-1.0, min(1.0, macro_score_acc / macro_weight_acc))
            strength = 0.85
            summary = f"Analisis {len(recent_surprises)} rilis data USD 24 jam terakhir"
        else:
            score = 0.0
            strength = 0.45
            summary = "Belum ada rilis data USD berdampak tinggi dalam 24 jam terakhir"

        if veto:
            summary = f"[NEWS FILTER AKTIF] {veto_reason}"
        elif upcoming_today:
            summary += f" | Jadwal dekat: {', '.join(upcoming_today[:2])}"

        return self.build_vote(
            score=score,
            strength=strength,
            available=True,
            veto_trade=veto,
            veto_reason=veto_reason,
            summary=summary,
            details={
                "imminent_high_impact": imminent_high,
                "upcoming_6h": upcoming_today,
                "recent_surprises": recent_surprises[:5],
            },
        )
