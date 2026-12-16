"""Smart extractor: one call returns every data layer a public page exposes, with provenance.

Each report states which decoding layers produced data, a content hash, timestamps
and a reliability score for the source, so information from the web is never mixed
with verified data without saying where it came from.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from football_hunter.data.news import TRUSTED_DOMAINS
from football_hunter.web import decoders as X
from football_hunter.web.fetcher import FetchResult, SafeFetcher

OFFICIAL_DOMAINS = {"uefa.com", "fifa.com", "premierleague.com", "laliga.com", "bundesliga.com", "legaseriea.it",
                    "ligue1.com", "eredivisie.nl", "ligaportugal.pt", "spfl.co.uk", "the-afc.com", "cafonline.com",
                    "football-data.org", "football-data.co.uk", "clubelo.com", "fbref.com", "understat.com"}

BLOCK_MESSAGES = {
    "unsafe": "🚫 الرابط غير آمن أو يشير إلى شبكة داخلية",
    "robots": "🤖 الموقع لا يسمح بالجلب الآلي (robots.txt) — احترمنا ذلك",
    "protected": "🛡️ الموقع محمي (مكافحة روبوتات/تسجيل دخول) — لا نتجاوز الحماية",
    "too_large": "📦 الصفحة أكبر من الحد المسموح",
    "http_error": "⚠️ خطأ HTTP من الموقع",
    "network": "📡 تعذر الاتصال بالموقع",
    "not_text": "📄 المحتوى ليس صفحة نصية",
}


@dataclass
class ExtractionReport:
    url: str
    final_url: str
    status: int | None
    fetched_at: datetime
    blocked: str | None = None
    detail: str = ""
    encoding: str | None = None
    title: str = ""
    meta: dict[str, str] = field(default_factory=dict)
    layers: dict[str, int] = field(default_factory=dict)
    json_ld: list[dict] = field(default_factory=list)
    embedded: list[dict] = field(default_factory=list)
    tables: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    odds: list[dict] = field(default_factory=list)
    content_hash: str = ""
    size: int = 0
    reliability: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.blocked is None


def domain_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _known(domain: str, table) -> bool:
    return any(domain == d or domain.endswith("." + d) for d in table)


def source_reliability(url: str, report: ExtractionReport) -> int:
    """0-100: transport, reputation, structure and freshness of the source (not truth of claims)."""
    if not report.ok:
        return 0
    domain = domain_of(report.final_url or url)
    score = 20
    score += 10 if report.final_url.startswith("https://") else 0
    if _known(domain, OFFICIAL_DOMAINS):
        score += 30
    elif _known(domain, TRUSTED_DOMAINS):
        score += 22
    if report.json_ld:
        score += 12
    if report.embedded:
        score += 10
    if report.events:
        score += 8
    modified = report.meta.get("article:modified_time") or report.meta.get("og:updated_time")
    if modified:
        try:
            stamp = datetime.fromisoformat(modified.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            if (report.fetched_at - stamp).total_seconds() <= 48 * 3600:
                score += 10
        except ValueError:
            pass
    return min(100, score)


def analyze_html(page: str) -> dict[str, Any]:
    """Pure decoding of an HTML/JSON document into all recognised layers."""
    stripped = page.lstrip()
    if stripped.startswith(("{", "[")):
        try:
            data = X.loads_relaxed(stripped)
            return {"json_ld": [], "embedded": [{"method": "json_document", "data": data}], "tables": [],
                    "meta": {}, "title": ""}
        except ValueError:
            pass
    json_ld = X.extract_json_ld(page)
    embedded = (X.extract_framework_data(page) + X.extract_state_assignments(page)
                + X.extract_json_parse_strings(page) + X.extract_base64_payloads(page))
    tables, title = X.extract_tables(page)
    meta = X.extract_meta(page)
    return {"json_ld": json_ld, "embedded": embedded, "tables": tables, "meta": meta,
            "title": meta.get("og:title") or title}


def build_report(fetched: FetchResult) -> ExtractionReport:
    report = ExtractionReport(fetched.url, fetched.final_url, fetched.status, fetched.fetched_at,
                              blocked=fetched.blocked, detail=fetched.detail, encoding=fetched.encoding,
                              size=fetched.size)
    if fetched.blocked:
        report.notes.append(BLOCK_MESSAGES.get(fetched.blocked, fetched.blocked))
        return report
    layers = analyze_html(fetched.text)
    report.json_ld, report.embedded = layers["json_ld"], layers["embedded"]
    report.tables, report.meta, report.title = layers["tables"], layers["meta"], layers["title"]
    payloads = report.json_ld + [e["data"] for e in report.embedded]
    report.events = X.find_events(payloads)
    report.odds = X.find_odds([e["data"] for e in report.embedded])
    counts: dict[str, int] = {}
    if report.json_ld:
        counts["json-ld"] = len(report.json_ld)
    for item in report.embedded:
        method = item["method"].split(":")[0].split("#")[0]
        counts[method] = counts.get(method, 0) + 1
    if report.tables:
        counts["tables"] = len(report.tables)
    report.layers = counts
    report.content_hash = hashlib.sha256(fetched.text.encode("utf-8", "replace")).hexdigest()[:16]
    if not counts:
        report.notes.append("لم أجد بيانات منظمة؛ قد تُحمَّل البيانات لاحقاً عبر JavaScript من واجهة منفصلة.")
    report.reliability = source_reliability(fetched.url, report)
    return report


class SmartExtractor:
    def __init__(self, fetcher: SafeFetcher | None = None):
        self.fetcher = fetcher or SafeFetcher()

    async def extract(self, url: str) -> ExtractionReport:
        return build_report(await self.fetcher.fetch(url))
