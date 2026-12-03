"""Robot 4: Local Gold & Geopolitical News Sentiment Robot (RSS + Domain Lexicon NLP)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import re
from typing import Dict, List, Optional, Tuple

import feedparser
import requests

from core.models import MarketContext, RobotVote
from robots.base import BaseRobot

logger = logging.getLogger(__name__)

RSS_FEEDS = [
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=GC=F&region=US&lang=en-US",
    "https://news.google.com/rss/search?q=gold+price+OR+XAUUSD+OR+Federal+Reserve&hl=en-US&gl=US&ceid=US:en",
]

# Gold-specific weighted sentiment phrases (+ = Bullish XAUUSD, - = Bearish XAUUSD)
GOLD_BULLISH_PHRASES: Dict[str, float] = {
    "rate cut": 1.4,
    "rate cuts": 1.4,
    "dovish": 1.3,
    "safe haven": 1.2,
    "safe-haven": 1.2,
    "central bank buying": 1.3,
    "central banks buy": 1.3,
    "dollar weakens": 1.2,
    "weaker dollar": 1.2,
    "dollar falls": 1.1,
    "dollar slides": 1.1,
    "yields fall": 1.1,
    "yields drop": 1.1,
    "geopolitical tension": 1.1,
    "war escalat": 1.2,
    "conflict escalat": 1.1,
    "recession fear": 1.0,
    "gold surges": 1.0,
    "gold rallies": 1.0,
    "gold jumps": 1.0,
    "gold climbs": 0.85,
    "gold rises": 0.75,
    "gold hits record": 1.1,
    "record high": 0.9,
    "bullish": 0.8,
    "demand surges": 0.9,
    "inflation cools": 0.75,
    "weak jobs": 0.9,
    "unemployment rises": 0.9,
}

GOLD_BEARISH_PHRASES: Dict[str, float] = {
    "rate hike": -1.4,
    "rate hikes": -1.4,
    "hawkish": -1.3,
    "higher for longer": -1.2,
    "stronger dollar": -1.2,
    "dollar surges": -1.2,
    "dollar strengthens": -1.1,
    "dollar rallies": -1.1,
    "yields surge": -1.2,
    "yields climb": -1.0,
    "yields rise": -0.95,
    "gold falls": -0.9,
    "gold drops": -0.95,
    "gold slides": -0.95,
    "gold tumbles": -1.1,
    "gold plunges": -1.2,
    "gold retreats": -0.75,
    "profit taking": -0.65,
    "profit-taking": -0.65,
    "bearish": -0.8,
    "strong jobs": -0.95,
    "hotter inflation": -0.9,
    "ceasefire": -0.85,
    "de-escalat": -0.8,
    "risk-on": -0.6,
}

NEGATIONS = ("not ", "no ", "unlikely ", "fades", "eases", "cooling ")


def score_headline_for_gold(text: str) -> float:
    low = re.sub(r"\s+", " ", text.lower()).strip()
    total = 0.0
    hits = 0

    for phrase, weight in GOLD_BULLISH_PHRASES.items():
        if phrase in low:
            total += weight
            hits += 1
    for phrase, weight in GOLD_BEARISH_PHRASES.items():
        if phrase in low:
            total += weight
            hits += 1

    if hits == 0:
        return 0.0

    # Dampen if headline contains negation cue
    if any(neg in low for neg in NEGATIONS):
        total *= 0.45

    return max(-1.0, min(1.0, total / max(hits, 1.2)))


class SentimentRobot(BaseRobot):
    """Scrapes free Gold RSS feeds and evaluates Gold-specific NLP sentiment locally."""

    name = "sentiment"
    display_name = "Robot Sentimen Berita"

    def __init__(self, config):
        super().__init__(config)
        self._cache_headlines: List[str] = []
        self._cache_time: Optional[datetime] = None

    def _fetch_headlines(self, allow_network: bool = True) -> Tuple[List[str], bool]:
        now = datetime.now(timezone.utc)
        if self._cache_time and (now - self._cache_time) < timedelta(minutes=15) and self._cache_headlines:
            return self._cache_headlines, True

        if not allow_network:
            return [], False

        headlines: List[str] = []
        cutoff_utc = now - timedelta(hours=18)
        for url in RSS_FEEDS:
            try:
                resp = requests.get(url, timeout=6, headers={"User-Agent": "GoldAI-TradingBot/1.0"})
                if resp.status_code != 200:
                    continue
                parsed = feedparser.parse(resp.content)
                for entry in parsed.entries[:15]:
                    # Skip stale headlines older than 18 hours so old news never sticks for days
                    pub_parsed = entry.get("published_parsed") or entry.get("updated_parsed")
                    if pub_parsed:
                        try:
                            pub_dt = datetime(*pub_parsed[:6], tzinfo=timezone.utc)
                            if pub_dt < cutoff_utc:
                                continue
                        except Exception:
                            pass
                    title = str(entry.get("title", "")).strip()
                    if title and title not in headlines:
                        headlines.append(title)
            except Exception as exc:
                logger.debug("RSS fetch error (%s): %s", url, exc)

        if headlines:
            self._cache_headlines = headlines[:25]
            self._cache_time = now
            return self._cache_headlines, True
        return [], False

    def analyze(self, context: MarketContext) -> RobotVote:
        allow_net = context.data_source != "synthetic_demo"
        headlines, ok = self._fetch_headlines(allow_network=allow_net)

        if not ok or not headlines:
            return self.build_vote(
                score=0.0,
                strength=0.25,
                available=False,
                summary="Feed berita emas tidak terjangkau (mode offline); sentimen netral.",
                details={"headline_count": 0},
            )

        scored = []
        for h in headlines:
            sc = score_headline_for_gold(h)
            if abs(sc) > 0.05:
                scored.append((h, sc))

        if not scored:
            return self.build_vote(
                score=0.0,
                strength=0.45,
                available=True,
                summary=f"Membaca {len(headlines)} berita emas; sentimen pasar saat ini seimbang/netral.",
                details={"headline_count": len(headlines), "matched": 0},
            )

        # Sample-size Bayesian shrinkage: 1-3 headlines can NEVER produce an extreme -100/+100 score!
        raw_avg = sum(s for _, s in scored) / len(scored)
        sample_confidence = min(1.0, len(scored) / 8.0)
        damped_score = max(-0.65, min(0.65, raw_avg * sample_confidence))

        bull_cnt = sum(1 for _, s in scored if s > 0)
        bear_cnt = sum(1 for _, s in scored if s < 0)
        strength = min(0.75, 0.30 + 0.06 * len(scored))

        tone = "Bullish" if damped_score > 0.14 else ("Bearish" if damped_score < -0.14 else "Netral")
        summary = f"Sentimen berita {tone} ({bull_cnt} positif vs {bear_cnt} negatif dari {len(headlines)} headline baru)"
        return self.build_vote(
            score=damped_score,
            strength=strength,
            available=True,
            summary=summary,
            details={
                "headline_count": len(headlines),
                "matched_count": len(scored),
                "bullish_hits": bull_cnt,
                "bearish_hits": bear_cnt,
                "top_headlines": [{"title": h[:110], "score": round(s, 2)} for h, s in scored[:4]],
            },
        )
