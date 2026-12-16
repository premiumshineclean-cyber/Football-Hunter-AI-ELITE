"""Public early-information monitor (legal sources only).

What it does
  * reads public RSS feeds you list in config/sources.json (official club sites, league sites,
    reputable outlets, reliable journalists' feeds)
  * keeps only items that mention a team on your watchlist AND a news keyword
    (injury, ruled out, suspended, starting XI, line-up, team news, doubt, returns ...)
  * prints the "line-up window": matches whose kick-off is within the next N minutes, because
    official line-ups are published about 60 minutes before kick-off
  * optional Telegram alert (set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in the environment)

What it never does
  * no insider information, no private channels, no paywall bypass, no scraping against a site's
    terms: only feeds the publisher offers publicly. Information that is not public is out of scope.

    python -m tools.news_monitor --config config/sources.json --fixtures data/fixtures.csv
    python -m tools.news_monitor --config config/sources.json --loop 300   # every 5 minutes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_KEYWORDS = [
    "injury",
    "injured",
    "ruled out",
    "out for",
    "doubt",
    "doubtful",
    "fitness test",
    "suspended",
    "suspension",
    "red card",
    "starting xi",
    "starting line-up",
    "line-up",
    "lineup",
    "team news",
    "returns",
    "back in training",
    "illness",
    "rotation",
    "rested",
    "press conference",
    "manager sacked",
]
UA = "mo-football-news-monitor/1.0 (personal, public RSS only)"
ROOT = Path(__file__).resolve().parent.parent  # the football/ folder
SEEN = ROOT / "data" / "news_seen.json"
DEFAULT_CONFIG = ROOT / "config" / "sources.json"


def fetch_feed(url: str, timeout: int = 15) -> list[dict]:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    return parse_feed(data)


def parse_feed(data: bytes) -> list[dict]:
    root = ET.fromstring(data)
    items = []
    for it in root.iter():
        tag = it.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        get = {c.tag.rsplit("}", 1)[-1]: c for c in it}
        title = (get["title"].text or "") if "title" in get else ""
        desc = ""
        for k in ("description", "summary", "content"):
            if k in get and get[k].text:
                desc = re.sub(r"<[^>]+>", " ", get[k].text)
                break
        link = ""
        if "link" in get:
            link = get["link"].text or get["link"].attrib.get("href", "")
        pub = ""
        for k in ("pubDate", "published", "updated"):
            if k in get and get[k].text:
                pub = get[k].text
                break
        items.append(
            {
                "title": title.strip(),
                "summary": desc.strip()[:400],
                "link": link.strip(),
                "published": pub,
            }
        )
    return items


def match_item(
    item: dict, teams: list[str], keywords: list[str]
) -> tuple[list[str], list[str]]:
    text = f"{item['title']} {item['summary']}".lower()
    hit_teams = [t for t in teams if re.search(rf"\b{re.escape(t.lower())}\b", text)]
    hit_kw = [k for k in keywords if k in text]
    return hit_teams, hit_kw


def lineup_window(
    fixtures_csv: str, minutes: int = 75, now: datetime | None = None
) -> list[str]:
    """Matches kicking off within `minutes` (football-data fixtures: Date dd/mm/yyyy, Time HH:MM UK)."""
    import pandas as pd

    now = now or datetime.now(timezone.utc)
    fx = pd.read_csv(fixtures_csv, encoding_errors="replace")
    if not {"Date", "Time", "HomeTeam", "AwayTeam"} <= set(fx.columns):
        return []
    ko = pd.to_datetime(fx["Date"] + " " + fx["Time"], dayfirst=True, errors="coerce")
    ko = ko.dt.tz_localize(
        "Europe/London", ambiguous="NaT", nonexistent="NaT"
    ).dt.tz_convert("UTC")
    out = []
    for k, (_, r) in zip(ko, fx.iterrows()):
        if pd.isna(k):
            continue
        delta = (k.to_pydatetime() - now) / timedelta(minutes=1)
        if 0 <= delta <= minutes:
            out.append(
                f"{r['HomeTeam']} v {r['AwayTeam']} in {int(delta)} min: official line-ups due ~60 min before KO"
            )
    return out


def notify_telegram(text: str) -> None:
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        return
    body = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000]}).encode()
    urllib.request.urlopen(
        f"https://api.telegram.org/bot{tok}/sendMessage", body, timeout=15
    )


def run_once(cfg: dict, fixtures: str | None, seen: set[str]) -> list[str]:
    teams = cfg.get("watchlist", [])
    kws = cfg.get("keywords", DEFAULT_KEYWORDS)
    alerts = []
    for feed in cfg.get("feeds", []):
        url = feed["url"] if isinstance(feed, dict) else feed
        try:
            items = fetch_feed(url)
        except (OSError, ET.ParseError, ValueError) as e:  # a broken feed is reported, the others still run
            alerts.append(f"[feed error] {url}: {e}")
            continue
        for it in items:
            t, k = match_item(it, teams, kws)
            if not (t and k):
                continue
            h = hashlib.sha1((it["link"] or it["title"]).encode()).hexdigest()
            if h in seen:
                continue
            seen.add(h)
            alerts.append(
                f"[{', '.join(t)} | {', '.join(k[:3])}] {it['title']} -> {it['link']}"
            )
    if fixtures:
        alerts += [
            f"[line-up window] {x}"
            for x in lineup_window(fixtures, cfg.get("lineup_window_min", 75))
        ]
    return alerts


def _cli() -> None:
    ap = argparse.ArgumentParser(
        prog="news_monitor",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--fixtures")
    ap.add_argument(
        "--loop", type=int, default=0, help="seconds between runs; 0 = run once"
    )
    a = ap.parse_args()
    cfg = json.loads(Path(a.config).read_text())
    seen = set(json.loads(SEEN.read_text())) if SEEN.exists() else set()
    while True:
        alerts = run_once(cfg, a.fixtures, seen)
        for x in alerts:
            print(x)
        if alerts:
            notify_telegram("\n".join(alerts))
        SEEN.parent.mkdir(parents=True, exist_ok=True)
        SEEN.write_text(json.dumps(sorted(seen)))
        if not a.loop:
            break
        time.sleep(a.loop)


if __name__ == "__main__":
    sys.exit(_cli())
