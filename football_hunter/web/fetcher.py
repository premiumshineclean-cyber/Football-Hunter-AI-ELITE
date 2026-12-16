"""Polite, safe HTTP fetching for public pages.

* SSRF guard on the first URL and on every redirect hop;
* robots.txt honoured (RFC 9309: 4xx = allowed, 5xx/unreachable = disallowed);
* identifies itself honestly and rate-limits each host;
* hard size cap while streaming;
* anti-bot challenges (Cloudflare, CAPTCHA, DataDome, PerimeterX) are *reported* as
  protected — they are never bypassed, solved or spoofed.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from football_hunter.web.decoders import decode_bytes
from football_hunter.web.safety import UnsafeURL, resolve_public, validate_url

USER_AGENT = "FootballHunterBot/2.0 (football research; respects robots.txt)"
PROTECTION_MARKERS = ("cf-chl", "challenge-platform", "just a moment...", "attention required! | cloudflare",
                      "captcha", "px-captcha", "datadome", "access denied", "are you a robot",
                      "enable javascript and cookies")
TEXT_TYPES = ("text/", "application/json", "application/ld+json", "application/xml", "application/xhtml",
              "application/rss", "application/atom", "application/javascript")


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int | None
    content_type: str = ""
    text: str = ""
    size: int = 0
    encoding: str | None = None
    fetched_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    blocked: str | None = None  # unsafe | robots | protected | too_large | http_error | network | not_text
    detail: str = ""
    redirects: int = 0
    last_modified: str | None = None

    @property
    def ok(self) -> bool:
        return self.blocked is None and self.status is not None and 200 <= self.status < 300


class SafeFetcher:
    def __init__(self, client: httpx.AsyncClient | None = None, max_bytes: int = 3_000_000,
                 allowed_domains: set[str] | None = None, per_host_interval: float = 2.0,
                 resolver=resolve_public, respect_robots: bool = True, max_redirects: int = 4):
        self.client = client or httpx.AsyncClient(timeout=15, follow_redirects=False,
                                                  headers={"User-Agent": USER_AGENT,
                                                           "Accept-Language": "ar,en;q=0.8"})
        self.max_bytes = max_bytes
        self.allowed_domains = allowed_domains or None
        self.per_host_interval = per_host_interval
        self.resolver = resolver
        self.respect_robots = respect_robots
        self.max_redirects = max_redirects
        self._robots: dict[str, tuple[float, RobotFileParser | None, bool]] = {}
        self._last_hit: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def _guard(self, url: str) -> str:
        _scheme, host, port = validate_url(url, self.allowed_domains)
        await self.resolver(host, port)
        return host

    async def _pace(self, host: str) -> None:
        async with self._lock:
            wait = self._last_hit.get(host, 0) + self.per_host_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_hit[host] = time.monotonic()

    async def robots_allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        cached = self._robots.get(origin)
        if cached and cached[0] > time.monotonic():
            parser, allow_all = cached[1], cached[2]
        else:
            parser, allow_all = None, False
            try:
                await self._guard(origin + "/robots.txt")
                response = await self.client.get(origin + "/robots.txt", headers={"User-Agent": USER_AGENT})
                if 400 <= response.status_code < 500:
                    allow_all = True
                elif response.status_code < 300:
                    parser = RobotFileParser()
                    parser.parse(response.text[:500_000].splitlines())
                # 5xx and redirects: treated as disallowed (complete disallow per RFC 9309)
            except (httpx.HTTPError, UnsafeURL):
                parser, allow_all = None, False
            self._robots[origin] = (time.monotonic() + 6 * 3600, parser, allow_all)
        if allow_all:
            return True
        if parser is None:
            return False
        return parser.can_fetch(USER_AGENT, url)

    async def fetch(self, url: str) -> FetchResult:
        current = url.strip()
        try:
            host = await self._guard(current)
        except UnsafeURL as exc:
            return FetchResult(url, current, None, blocked="unsafe", detail=str(exc))
        if not await self.robots_allowed(current):
            return FetchResult(url, current, None, blocked="robots",
                               detail="ملف robots.txt للموقع لا يسمح بالجلب الآلي لهذه الصفحة")
        for hop in range(self.max_redirects + 1):
            await self._pace(host)
            try:
                async with self.client.stream("GET", current, headers={"User-Agent": USER_AGENT}) as response:
                    if response.status_code in (301, 302, 303, 307, 308) and response.headers.get("location"):
                        target = urljoin(current, response.headers["location"])
                        try:
                            host = await self._guard(target)
                        except UnsafeURL as exc:
                            return FetchResult(url, target, response.status_code, blocked="unsafe",
                                               detail=f"تحويل إلى عنوان غير آمن: {exc}", redirects=hop + 1)
                        if not await self.robots_allowed(target):
                            return FetchResult(url, target, response.status_code, blocked="robots",
                                               detail="التحويل يقود إلى صفحة يمنعها robots.txt", redirects=hop + 1)
                        current = target
                        continue
                    content_type = response.headers.get("content-type", "")
                    declared = int(response.headers.get("content-length") or 0)
                    if declared > self.max_bytes:
                        return FetchResult(url, current, response.status_code, content_type, blocked="too_large",
                                           detail=f"حجم الصفحة {declared} بايت يتجاوز الحد", redirects=hop)
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > self.max_bytes:
                            return FetchResult(url, current, response.status_code, content_type, size=size,
                                               blocked="too_large", detail="تجاوز الحد الأقصى للحجم", redirects=hop)
                        chunks.append(chunk)
                    raw = b"".join(chunks)
                    result = FetchResult(url, current, response.status_code, content_type, size=size, redirects=hop,
                                         last_modified=response.headers.get("last-modified"))
                    if content_type and not content_type.lower().startswith(TEXT_TYPES):
                        result.blocked, result.detail = "not_text", f"نوع المحتوى {content_type} ليس نصياً"
                        return result
                    result.text, result.encoding = decode_bytes(raw, content_type)
                    lowered = result.text[:20_000].casefold()
                    if response.status_code in (401, 403, 429, 503) and any(m in lowered for m in PROTECTION_MARKERS):
                        result.blocked = "protected"
                        result.detail = "الموقع محمي بنظام مكافحة الروبوتات أو يتطلب تسجيل دخول؛ لا يتم تجاوز الحماية"
                    elif response.status_code >= 400:
                        result.blocked, result.detail = "http_error", f"HTTP {response.status_code}"
                    return result
            except httpx.HTTPError as exc:
                return FetchResult(url, current, None, blocked="network", detail=type(exc).__name__, redirects=hop)
        return FetchResult(url, current, None, blocked="http_error", detail="عدد تحويلات كبير", redirects=self.max_redirects)
