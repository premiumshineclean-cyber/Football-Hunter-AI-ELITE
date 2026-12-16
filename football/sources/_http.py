"""Shared plumbing for the data loaders: disk cache, rate limiting, request budgets.

* Paths are anchored on the ``football/`` package, not on the current directory.
* API keys are sent as headers or query parameters but never become part of a cache file name
  or an error message: cache keys are SHA-256 hashes of the URL *without* secret parameters.
* ``opener`` is injectable so tests run offline from saved sample files.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent  # .../football
CACHE_DIR = Path(os.getenv("FOOTBALL_CACHE_DIR", "") or ROOT / "data" / "cache")
USER_AGENT = "mo-football-research/1.0 (personal, low-volume)"
SECRET_PARAMS = {"apikey", "api_key", "key", "token"}

# opener(url, headers, timeout) -> (status, body bytes, response headers dict)
Opener = Callable[[str, dict, float], tuple[int, bytes, dict]]


class SourceError(RuntimeError):
    """A source could not be read. The message never contains a key."""


class MissingKey(SourceError):
    pass


class BudgetExceeded(SourceError):
    pass


def urllib_opener(url: str, headers: dict, timeout: float) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (fixed https hosts)
            return r.status, r.read(), {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b"", {k.lower(): v for k, v in (e.headers or {}).items()}


def public_url(url: str) -> str:
    """The URL with secret query parameters removed (safe to log, hash or show)."""
    parts = urllib.parse.urlsplit(url)
    q = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if k.lower() not in SECRET_PARAMS]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(q)))


class DiskCache:
    """Body files named by a hash of the public URL, each with a ``.meta.json`` sidecar holding the
    source, the public URL and the UTC fetch time."""

    def __init__(self, namespace: str, root: Path | None = None):
        self.namespace = namespace
        self.dir = (root or CACHE_DIR) / namespace

    def _path(self, key: str) -> Path:
        return self.dir / hashlib.sha256(key.encode()).hexdigest()[:32]

    def get(self, key: str, ttl: float | None) -> bytes | None:
        """ttl None = never expires (finished seasons)."""
        p = self._path(key)
        if not p.exists():
            return None
        if ttl is not None and time.time() - p.stat().st_mtime > ttl:
            return None
        return p.read_bytes()

    def set(self, key: str, body: bytes) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        p = self._path(key)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(body)
        tmp.replace(p)
        meta = {"source": self.namespace, "url": key,
                "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        p.with_suffix(".meta.json").write_text(json.dumps(meta))

    def meta(self, key: str) -> dict | None:
        """Source and UTC fetch time of a cached body (None if not cached). Files cached before
        sidecars existed report their modification time, marked ``inferred``."""
        p = self._path(key)
        if not p.exists():
            return None
        side = p.with_suffix(".meta.json")
        if side.exists():
            return json.loads(side.read_text())
        ts = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
        return {"source": self.namespace, "url": key, "fetched_at": ts, "inferred": True}


@dataclass
class RateLimiter:
    """At least ``min_interval`` seconds between requests (per process)."""

    min_interval: float
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    _last: float = field(default=-1e18, init=False)

    def wait(self) -> None:
        gap = self.clock() - self._last
        if gap < self.min_interval:
            self.sleep(self.min_interval - gap)
        self._last = self.clock()


class Budget:
    """Persistent request/credit counter per UTC day or month (survives restarts)."""

    def __init__(self, name: str, limit: int, period: str = "day", path: Path | None = None,
                 now: Callable[[], datetime] | None = None):
        assert period in ("day", "month")
        self.name, self.limit, self.period = name, limit, period
        self.path = path or CACHE_DIR / f"budget_{name}.json"
        self.now = now or (lambda: datetime.now(timezone.utc))

    def _window(self) -> str:
        n = self.now()
        return n.strftime("%Y-%m-%d") if self.period == "day" else n.strftime("%Y-%m")

    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text())
        except (OSError, ValueError):
            d = {}
        return d if d.get("window") == self._window() else {"window": self._window(), "used": 0}

    def used(self) -> int:
        return self._load()["used"]

    def remaining(self) -> int:
        return self.limit - self.used()

    def spend(self, cost: int = 1) -> None:
        """Counted before the request is sent: providers bill rejected calls too."""
        d = self._load()
        if d["used"] + cost > self.limit:
            raise BudgetExceeded(f"{self.name}: {d['used']}/{self.limit} used this {self.period}")
        d["used"] += cost
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(d))

    def adopt(self, provider_used: int) -> None:
        """Take the provider's own count when it is higher than ours."""
        d = self._load()
        if provider_used > d["used"]:
            d["used"] = provider_used
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(d))


def fetch(
    url: str,
    *,
    cache: DiskCache,
    ttl: float | None,
    limiter: RateLimiter,
    headers: dict | None = None,
    budget: Budget | None = None,
    cost: int = 1,
    opener: Opener | None = None,
    timeout: float = 30,
    retries: int = 2,
) -> tuple[bytes, dict]:
    """Cached GET. Returns (body, response headers); headers are {} on a cache hit."""
    key = public_url(url)
    hit = cache.get(key, ttl)
    if hit is not None:
        return hit, {}
    opener = opener or urllib_opener
    last = ""
    for _attempt in range(retries + 1):
        if budget is not None:
            budget.spend(cost)  # every attempt is billed by the provider, retries included
        limiter.wait()
        try:
            status, body, rh = opener(url, headers or {}, timeout)
        except OSError as e:
            last = type(e).__name__
            continue
        if status == 200:
            cache.set(key, body)
            return body, rh
        last = f"HTTP {status}"
        if status not in (429, 500, 502, 503, 504):
            break
    raise SourceError(f"{key}: {last}")


def api_key(env_var: str) -> str:
    k = os.getenv(env_var, "").strip()
    if not k:
        raise MissingKey(f"{env_var} is not set (add a free key to .env)")
    return k
