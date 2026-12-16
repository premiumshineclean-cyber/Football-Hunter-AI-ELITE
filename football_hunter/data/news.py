"""Team news intelligence from public RSS search feeds (no key).

Headlines are classified (injury, suspension, line-up, coaching, transfer) in English
and Arabic, weighted by the publisher's reputation and flagged when the wording is
speculative ("reportedly", "could", ...). They are pointers to verify, never facts:
the bot shows the source and link and does not turn a headline into a certainty.

XML is parsed only after rejecting DTD/entity declarations (entity-expansion attacks).
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus, urlparse

from football_hunter.data.providers import DATA_USER_AGENT, Provider, RateLimiter, source_error
from football_hunter.data.teams import canonical_key

GOOGLE_NEWS = "https://news.google.com/rss/search"

CATEGORIES = {
    "injury": ("injur", "hamstring", "knee", "ankle", "groin", "calf", "muscle", "ruled out", "sidelined",
               "fitness", "doubt", "setback", "surgery", "إصاب", "مصاب", "غياب", "يغيب", "سيغيب", "شكوك"),
    "suspension": ("suspend", "suspension", "banned", " ban ", "red card", "sent off", "إيقاف", "موقوف", "طرد",
                   "عقوبة"),
    "lineup": ("lineup", "line-up", "starting xi", "team news", "predicted xi", "squad", "تشكيل", "التشكيلة",
               "قائمة"),
    "coach": ("sacked", "manager", "head coach", "appointed", "interim", "إقالة", "المدرب", "مدرب"),
    "transfer": ("transfer", "signs", "signing", "loan", "deal", "انتقال", "صفقة", "يوقع", "إعارة"),
}
SPECULATIVE = ("reportedly", "could", "may ", "might", "rumour", "rumor", "linked", "set to", "expected to",
               "according to", "قد ", "تقارير", "أنباء", "مرشح", "محتمل")
TRUSTED_DOMAINS = {
    "bbc.co.uk": 0.95, "bbc.com": 0.95, "reuters.com": 0.95, "apnews.com": 0.95, "theathletic.com": 0.9,
    "nytimes.com": 0.9, "skysports.com": 0.9, "espn.com": 0.88, "espn.co.uk": 0.88, "theguardian.com": 0.88,
    "uefa.com": 0.95, "premierleague.com": 0.95, "laliga.com": 0.95, "bundesliga.com": 0.95,
    "legaseriea.it": 0.95, "ligue1.com": 0.95, "marca.com": 0.82, "as.com": 0.8, "kicker.de": 0.88,
    "lequipe.fr": 0.88, "gazzetta.it": 0.85, "beinsports.com": 0.85, "kooora.com": 0.78, "filgoal.com": 0.78,
    "yallakora.com": 0.75, "aljazeera.net": 0.82, "skynewsarabia.com": 0.82, "goal.com": 0.7,
}


@dataclass
class NewsItem:
    title: str
    link: str
    published: datetime | None
    source: str
    domain: str
    categories: list[str]
    speculative: bool
    trust: float

    @property
    def score(self) -> float:
        """Usefulness: trust, recency and category, reduced for speculative wording."""
        recency = 1.0
        if self.published:
            hours = (datetime.now(timezone.utc) - self.published).total_seconds() / 3600
            recency = 1.0 if hours <= 24 else 0.8 if hours <= 72 else 0.6
        weight = 1.0 if {"injury", "suspension", "lineup"} & set(self.categories) else 0.7
        return round(self.trust * recency * weight * (0.6 if self.speculative else 1.0), 3)


def _safe_xml(text: str) -> ET.Element:
    head = text[:4096].upper()
    if "<!DOCTYPE" in head or "<!ENTITY" in text.upper():
        raise ValueError("DTD/entity declarations are not accepted")
    return ET.fromstring(text)


def _domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def trust_for(domain: str) -> float:
    for known, value in TRUSTED_DOMAINS.items():
        if domain == known or domain.endswith("." + known):
            return value
    return 0.55


def classify(title: str) -> tuple[list[str], bool]:
    text = f" {title.casefold()} "
    categories = [name for name, words in CATEGORIES.items() if any(w in text for w in words)]
    speculative = any(w in text for w in SPECULATIVE)
    return categories, speculative


def parse_rss(text: str, max_age_days: int = 7) -> list[NewsItem]:
    root = _safe_xml(text)
    now = datetime.now(timezone.utc)
    items, seen = [], set()
    for node in root.iter("item"):
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        if not title or not link.startswith(("http://", "https://")):
            continue
        source_node = node.find("source")
        source = (source_node.text or "").strip() if source_node is not None else ""
        source_url = source_node.get("url", "") if source_node is not None else ""
        # Google News titles end with " - Publisher"; keep the clean headline for dedupe.
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3].strip()
        published = None
        raw_date = node.findtext("pubDate")
        if raw_date:
            try:
                published = parsedate_to_datetime(raw_date)
                if published.tzinfo is None:
                    published = published.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                published = None
        if published and published < now - timedelta(days=max_age_days):
            continue
        key = re.sub(r"\W+", " ", title.casefold()).strip()
        if key in seen:
            continue
        seen.add(key)
        domain = _domain(source_url or link)
        categories, speculative = classify(title)
        items.append(NewsItem(title, link, published, source or domain, domain, categories, speculative,
                              trust_for(domain)))
    return sorted(items, key=lambda item: item.score, reverse=True)


def relevant(items: list[NewsItem], team: str) -> list[NewsItem]:
    """Keep headlines that actually mention the team (canonical or raw spelling)."""
    raw = team.casefold()
    key = canonical_key(team)
    tokens = [t for t in key.split() if len(t) >= 4] or [key]
    return [i for i in items if raw in i.title.casefold() or any(t in i.title.casefold() for t in tokens)]


class NewsFeed(Provider):
    name = "News RSS"
    base_reliability = 0.6
    follow_redirects = True
    user_agent = DATA_USER_AGENT

    def __init__(self, enabled: bool = True, **kw):
        super().__init__(**kw)
        self.enabled = enabled
        self.limiter = RateLimiter(20)

    @property
    def configured(self) -> bool:
        return self.enabled

    async def fixtures(self, date_from, date_to):
        return []

    async def team_news(self, team: str, language: str = "en", max_age_days: int = 7) -> list[NewsItem]:
        if not self.configured:
            raise source_error(self.name, "not_configured")
        if language == "ar":
            query = f'"{team}" (إصابة OR غياب OR إيقاف OR تشكيلة)'
            params = {"hl": "ar", "gl": "SA", "ceid": "SA:ar"}
        else:
            query = f'"{team}" (injury OR injured OR suspended OR "team news" OR lineup OR doubt)'
            params = {"hl": "en-GB", "gl": "GB", "ceid": "GB:en"}
        url = f"{GOOGLE_NEWS}?q={quote_plus(query + f' when:{max_age_days}d')}"
        text = await self._get(url, params=params, ttl=1800, as_text=True)
        try:
            items = parse_rss(text if isinstance(text, str) else "", max_age_days)
        except (ET.ParseError, ValueError) as exc:
            raise source_error(self.name, "unavailable") from exc
        return relevant(items, team)
