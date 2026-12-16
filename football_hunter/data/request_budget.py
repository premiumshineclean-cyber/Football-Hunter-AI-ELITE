"""Persistent response cache and monthly request budget for quota-limited APIs (MO_MASTER_PLAN.md 3.9).

OddsPapi's free plan allows 250 requests a month, and every call except /v4/account spends
one, rejected calls included. The in-memory TTLCache forgets everything on restart, so a
restart (or a crash loop) could silently burn the month's budget. These two helpers survive
restarts:

DiskTTLCache   TTLCache that also writes each entry to disk (wall-clock expiry). Keys are
               hashed, so query strings that carry an API key are never written to disk.
MonthlyBudget  counts requests per calendar month (UTC) in a small JSON file and refuses
               a request once the month's limit is reached. When the provider reports its
               own count (OddsPapi /v4/account), the higher of the two numbers wins.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from football_hunter.data.providers import DataUnavailable, TTLCache

log = logging.getLogger("football_hunter.data.request_budget")


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class DiskTTLCache(TTLCache):
    def __init__(self, directory: str | Path, clock=time.time):
        super().__init__()
        self.directory = Path(directory)
        self.clock = clock

    def _path(self, key) -> Path:
        return self.directory / (hashlib.sha256(repr(key).encode()).hexdigest() + ".json")

    def get(self, key):
        hit = super().get(key)
        if hit is not None:
            return hit
        path = self._path(key)
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            remaining = float(entry["expires"]) - self.clock()
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if remaining <= 0:
            path.unlink(missing_ok=True)
            return None
        super().set(key, entry["value"], remaining)
        return entry["value"]

    def set(self, key, value, ttl: float):
        super().set(key, value, ttl)
        if ttl <= 0:
            return
        try:
            _atomic_write(self._path(key), {"expires": self.clock() + ttl, "value": value})
        except (OSError, TypeError, ValueError) as exc:  # unserialisable or disk full: memory cache still works
            log.warning("disk cache write failed: %s", exc)


def _month(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m")


class MonthlyBudget:
    def __init__(self, path: str | Path, limit: int, provider: str = "provider", now=None):
        if limit <= 0:
            raise ValueError("limit must be positive")
        self.path = Path(path)
        self.limit = int(limit)
        self.provider = provider
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.month = _month(self._now())
        self.used = 0
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict) and data.get("month") == self.month:
            try:
                self.used = max(0, int(data.get("used", 0)))
            except (TypeError, ValueError):
                self.used = 0

    def _roll(self) -> None:
        month = _month(self._now())
        if month != self.month:
            self.month, self.used = month, 0

    def _save(self) -> None:
        _atomic_write(self.path, {"provider": self.provider, "month": self.month, "used": self.used,
                                  "limit": self.limit, "updated_at": self._now().isoformat()})

    @property
    def remaining(self) -> int:
        self._roll()
        return max(0, self.limit - self.used)

    def check(self, n: int = 1) -> None:
        """Raise a quota DataUnavailable if ``n`` more requests would exceed this month's limit."""
        if self.remaining < n:
            raise DataUnavailable(f"{self.provider}: تم الوصول إلى حد الطلبات الشهري "
                                  f"({self.used}/{self.limit} في {self.month})", "quota")

    def spend(self, n: int = 1) -> None:
        """Check, then record ``n`` requests. Recorded before the call: a rejected call is still spent."""
        self.check(n)
        self.used += n
        self._save()

    def sync(self, provider_count: int | None, provider_limit: int | None = None) -> None:
        """Adopt the provider's own count when it is higher (other clients share the key)."""
        self._roll()
        changed = False
        if provider_count is not None and provider_count > self.used:
            self.used, changed = int(provider_count), True
        if provider_limit is not None and 0 < provider_limit < self.limit:
            self.limit, changed = int(provider_limit), True
        if changed:
            self._save()

    @property
    def status(self) -> dict:
        return {"month": self.month, "used": self.used, "limit": self.limit, "remaining": self.remaining}
