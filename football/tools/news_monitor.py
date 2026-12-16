"""Public team-news monitor: RSS feeds -> injury / line-up / suspension alerts for a watchlist.

Reads only the public RSS/Atom feeds listed in config/sources.json. The CLI remembers what it has
already shown in data/news_seen.json and can post new alerts to Telegram (TELEGRAM_BOT_TOKEN and
TELEGRAM_CHAT_ID in the environment); the app's read-only API does neither.

CLI:
    python -m tools.news_monitor --config config/sources.json --fixtures data/fixtures.csv
"""

from __future__ import annotations

import argparse
import json
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_KEYWORDS = [
    "injury",
    "injured",
    "ruled out",
    "doubt",
    "doubtful",
    "fitness",
    "hamstring",
    "knee",
    "ankle",
    "suspended",
    "suspension",
    "red card",
    "team news",
    "line-up",
    "lineup",
    "starting xi",
    "starting eleven",
    "returns",
    "back in training",
    "sacked",
    "caretaker",
    "illness",
    "rotation",
    "rested",
]
USER_AGENT = "mo-football-news/1.0"
MAX_FEED_BYTES = 5_000_000
_ATOM = "{http://www.w3.org/2005/Atom}"


def _text(el, *names: str) -> str:
    for n in names:
        found = el.find(n)
        if found is not None:
            if found.text and found.text.strip():
                return found.text.strip()
            href = found.get("href")
            if href:
                return href.strip()
    return ""


def _strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


def parse_feed(body: bytes) -> list[dict]:
    """Items of an RSS 2.0 or Atom feed as {title, link, summary, published}. Raises ET.ParseError."""
    root = ET.fromstring(body)
    items = root.findall(".//item") or root.findall(f".//{_ATOM}entry")
    out = []
    for it in items:
        out.append(
            {
                "title": _strip_html(_text(it, "title", f"{_ATOM}title")),
                "link": _text(it, "link", f"{_ATOM}link"),
                "summary": _strip_html(
                    _text(it, "description", f"{_ATOM}summary", f"{_ATOM}content")
                )[:500],
                "published": _text(
                    it, "pubDate", f"{_ATOM}updated", f"{_ATOM}published"
                ),
            }
        )
    return out


def fetch_feed(url: str, timeout: float = 15) -> list[dict]:
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise ValueError(f"only http(s) feeds are allowed: {url!r}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read(MAX_FEED_BYTES + 1)
    if len(body) > MAX_FEED_BYTES:
        raise ValueError(f"feed larger than {MAX_FEED_BYTES} bytes")
    return parse_feed(body)


def _contains(text: str, phrase: str) -> bool:
    return (
        re.search(r"(?<![\w])" + re.escape(phrase.lower()) + r"(?![\w])", text)
        is not None
    )


def match_item(
    item: dict, teams: list[str], keywords: list[str] | None = None
) -> tuple[list[str], list[str]]:
    """(teams mentioned, keywords found), each in watchlist / keyword-list order."""
    text = f"{item.get('title', '')} {item.get('summary', '')}".lower()
    kws = keywords if keywords is not None else DEFAULT_KEYWORDS
    return [t for t in teams if _contains(text, t)], [
        k for k in kws if _contains(text, k)
    ]


def lineup_window(
    fixtures_csv: str, minutes: int = 75, now: datetime | None = None
) -> list[dict]:
    """Fixtures kicking off within the next ``minutes``: the moment confirmed line-ups appear."""
    import pandas as pd
    from football_hunter.data.football_data_uk import parse_kickoff

    now = now or datetime.now(timezone.utc)
    df = pd.read_csv(fixtures_csv, encoding_errors="replace")
    out = []
    for _, r in df.iterrows():
        t = r.get("Time")
        try:
            k = parse_kickoff(
                str(r.get("Date", "")),
                t if isinstance(t, str) else None,
                default_time=None,
            )
        except ValueError:
            continue
        if k is not None and now <= k <= now + timedelta(minutes=minutes):
            out.append(
                {
                    "div": r.get("Div"),
                    "match": f"{r.get('HomeTeam')} v {r.get('AwayTeam')}",
                    "kickoff_utc": k.isoformat(),
                    "minutes_to_kickoff": round((k - now).total_seconds() / 60),
                }
            )
    return out


def notify_telegram(
    text: str, token: str | None = None, chat_id: str | None = None, timeout: float = 10
) -> bool:
    token = token or os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = chat_id or os.getenv("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        return False
    data = urllib.parse.urlencode(
        {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": "true"}
    )
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=data.encode()
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return 200 <= resp.status < 300


def run(
    config: dict,
    seen_path: Path | None = None,
    fixtures: str | None = None,
    telegram: bool = False,
) -> dict:
    teams = config.get("watchlist", [])
    kws = config.get("keywords", DEFAULT_KEYWORDS)
    seen = (
        set(json.loads(seen_path.read_text()))
        if seen_path and seen_path.exists()
        else set()
    )
    alerts, errors = [], []
    for feed in config.get("feeds", []):
        url = feed["url"] if isinstance(feed, dict) else feed
        name = feed.get("name", url) if isinstance(feed, dict) else url
        try:
            items = fetch_feed(url)
        except (OSError, ET.ParseError, ValueError) as exc:
            errors.append({"feed": name, "error": type(exc).__name__})
            continue
        for it in items:
            t, k = match_item(it, teams, kws)
            key = it["link"] or it["title"]
            if t and k and key not in seen:
                seen.add(key)
                alerts.append({"feed": name, "teams": t, "keywords": k[:3], **it})
    if seen_path:
        seen_path.parent.mkdir(parents=True, exist_ok=True)
        seen_path.write_text(json.dumps(sorted(seen)[-5000:]))
    if telegram and alerts:
        notify_telegram(
            "\n".join(
                f"⚽ {', '.join(a['teams'])}: {a['title']} {a['link']}"
                for a in alerts[:20]
            )
        )
    window = (
        lineup_window(fixtures, config.get("lineup_window_min", 75))
        if fixtures and Path(fixtures).exists()
        else []
    )
    return {"alerts": alerts, "errors": errors, "lineup_window": window}


def main(argv: list[str] | None = None) -> None:
    from football._paths import football_dir

    ap = argparse.ArgumentParser(description="Team-news alerts from public RSS feeds")
    ap.add_argument("--config", default=str(football_dir() / "config" / "sources.json"))
    ap.add_argument(
        "--fixtures", help="data/fixtures.csv to list matches in the line-up window"
    )
    ap.add_argument(
        "--telegram", action="store_true", help="send new alerts to Telegram"
    )
    a = ap.parse_args(argv)
    res = run(
        json.loads(Path(a.config).read_text()),
        football_dir() / "data" / "news_seen.json",
        a.fixtures,
        a.telegram,
    )
    for al in res["alerts"]:
        print(
            f"[{al['feed']}] {', '.join(al['teams'])} ({', '.join(al['keywords'])}): {al['title']}\n  {al['link']}"
        )
    for w in res["lineup_window"]:
        print(f"line-ups due: {w['match']} in {w['minutes_to_kickoff']} min")
    for e in res["errors"]:
        print(f"feed error: {e['feed']}: {e['error']}")


if __name__ == "__main__":
    main()
