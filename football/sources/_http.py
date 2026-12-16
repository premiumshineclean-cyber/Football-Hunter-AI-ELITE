"""HTTP download with timeouts and retries, and the disk cache shared with the app.

The app's async loader (football_hunter/data/football_data_uk.py) and the research loader
(football/sources/football_data_uk.py) both store finished-season files here, keyed by URL, so a file
is downloaded once whichever side asks first.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

USER_AGENT = "mo-football-research/1.0 (+https://www.football-data.co.uk/)"
DEFAULT_TIMEOUT = 20.0
MAX_BYTES = 50_000_000


def default_cache_root() -> Path:
    env = os.environ.get("FOOTBALL_CACHE_DIR", "").strip()
    return Path(env) if env else Path(__file__).resolve().parents[1] / "data" / "cache"


class DiskCache:
    """Bytes on disk under <root>/<namespace>/, one file per key (normally a URL).

    ``get(key, max_age)`` returns None when the entry is missing or older than ``max_age`` seconds
    (``None`` = never expires: finished seasons do not change). Writes are atomic.
    """

    def __init__(self, namespace: str, root: Path | str | None = None):
        if (
            not namespace
            or "/" in namespace
            or "\\" in namespace
            or namespace.startswith(".")
        ):
            raise ValueError(f"invalid cache namespace {namespace!r}")
        self.dir = Path(root) if root is not None else default_cache_root()
        self.dir = self.dir / namespace

    def path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        tail = "".join(
            c for c in Path(urlsplit(key).path).name if c.isalnum() or c in "._-"
        )[:40]
        return self.dir / f"{digest}_{tail or 'item'}"

    def get(self, key: str, max_age: float | None = None) -> bytes | None:
        p = self.path(key)
        try:
            if max_age is not None and time.time() - p.stat().st_mtime > max_age:
                return None
            return p.read_bytes()
        except FileNotFoundError:
            return None

    def set(self, key: str, data: bytes) -> Path:
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, p)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return p


def fetch_bytes(
    url: str, timeout: float = DEFAULT_TIMEOUT, retries: int = 3, backoff: float = 1.5
) -> bytes:
    """GET a public http(s) URL with a size cap; retries network errors and 5xx/429 with backoff."""
    if urlsplit(url).scheme not in ("http", "https"):
        raise ValueError(f"only http(s) URLs are allowed: {url!r}")
    last: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ValueError(f"response larger than {MAX_BYTES} bytes: {url}")
            return body
        except urllib.error.HTTPError as exc:
            if exc.code < 500 and exc.code != 429:
                raise
            last = exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last = exc
        if attempt + 1 < retries:
            time.sleep(backoff**attempt)
    assert last is not None
    raise last
