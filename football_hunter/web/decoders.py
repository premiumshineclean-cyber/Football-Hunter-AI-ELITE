"""Decoders that recover the data a public page already ships to every browser.

Modern sports sites rarely put their numbers in plain HTML. The same data is usually
embedded in one of these layers, which this module decodes:

* schema.org JSON-LD (``<script type="application/ld+json">``), e.g. ``SportsEvent``;
* framework state: Next.js ``__NEXT_DATA__``, Nuxt ``__NUXT_DATA__``, Redux/Apollo
  ``window.__INITIAL_STATE__`` style assignments and other ``application/json`` scripts;
* JavaScript string literals passed to ``JSON.parse('...')`` with ``\\xNN``/``\\uNNNN``
  escapes (hex-encoded JSON used by several statistics sites);
* base64 payloads, including gzip/zlib-compressed JSON (``H4sI...``) and ``atob("...")``;
* HTML entities, tables and page metadata; Arabic and Western code pages.

This is decoding of *encodings*, not breaking encryption: nothing here defeats
logins, paywalls, CAPTCHAs, anti-bot challenges or TLS.
"""
from __future__ import annotations

import base64
import binascii
import gzip
import html
import json
import re
import zlib
from html.parser import HTMLParser
from typing import Any, Iterator

MAX_PAYLOAD_CHARS = 2_000_000
_SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.I | re.S)
_ATTR = re.compile(r'([\w:-]+)\s*=\s*("([^"]*)"|\'([^\']*)\'|([^\s>]+))', re.S)
_META_CHARSET = re.compile(rb'<meta[^>]+charset\s*=\s*["\']?\s*([\w-]+)', re.I)
_STATE_NAMES = ("__INITIAL_STATE__", "__PRELOADED_STATE__", "__APOLLO_STATE__", "__APP_STATE__", "__DATA__",
                "__STATE__", "__remixContext", "__INITIAL_DATA__", "__SERVER_DATA__", "__NUXT__", "dataLayer")
_STATE_RE = re.compile(r"(?:window\.|self\.|var\s+|let\s+|const\s+)?(" + "|".join(map(re.escape, _STATE_NAMES))
                       + r")\s*=\s*", re.S)
_JSON_PARSE = re.compile(r"JSON\.parse\(\s*(['\"])((?:\\.|(?!\1).)*)\1\s*\)", re.S)
_ATOB = re.compile(r"atob\(\s*(['\"])([A-Za-z0-9+/=_-]{16,})\1\s*\)")
_B64_TOKEN = re.compile(r"(?<![A-Za-z0-9+/=_-])([A-Za-z0-9+/_-]{40,}={0,2})(?![A-Za-z0-9+/=_-])")
_JS_ESCAPE = re.compile(r"\\(x[0-9a-fA-F]{2}|u\{[0-9a-fA-F]+\}|u[0-9a-fA-F]{4}|[0-7]{1,3}|.)", re.S)
_LETTER = re.compile(r"[^\W\d_]")
_SIMPLE_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}


# ---------------------------------------------------------------------------
# Character sets
# ---------------------------------------------------------------------------

def detect_charset(content: bytes, content_type: str | None = None) -> str:
    """Header charset, BOM, <meta charset>, strict UTF-8, then Arabic/Western code pages."""
    if content_type and "charset=" in content_type.lower():
        declared = content_type.lower().split("charset=", 1)[1].split(";")[0].strip().strip("\"'")
        if _decodes(content, declared):
            return declared
    if content.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    if match := _META_CHARSET.search(content[:4096]):
        declared = match.group(1).decode("ascii", "ignore").lower()
        if _decodes(content, declared):
            return declared
    if _decodes(content, "utf-8"):
        return "utf-8"
    arabic = content.decode("cp1256", errors="replace")
    letters = sum(1 for ch in arabic if "\u0600" <= ch <= "\u06ff")
    return "cp1256" if letters > len(arabic) * 0.05 else "cp1252"


def _decodes(content: bytes, encoding: str) -> bool:
    try:
        content.decode(encoding)
        return True
    except (LookupError, UnicodeDecodeError):
        return False


def decode_bytes(content: bytes, content_type: str | None = None) -> tuple[str, str]:
    encoding = detect_charset(content, content_type)
    return content.decode(encoding, errors="replace"), encoding


# ---------------------------------------------------------------------------
# JavaScript strings and JSON helpers
# ---------------------------------------------------------------------------

def decode_js_string(value: str) -> str:
    """Decode a JavaScript string literal body (\\xNN, \\uNNNN, \\u{...}, octal, simple escapes)."""
    def repl(match: re.Match) -> str:
        token = match.group(1)
        if token.startswith("x"):
            return chr(int(token[1:], 16))
        if token.startswith("u{"):
            return chr(int(token[2:-1], 16))
        if token.startswith("u") and len(token) == 5:
            return chr(int(token[1:], 16))
        if token.isdigit() and token != "0":
            return chr(int(token, 8))
        return _SIMPLE_ESCAPES.get(token, token)

    decoded = _JS_ESCAPE.sub(repl, value)
    # Re-join UTF-16 surrogate pairs produced by consecutive \\uD83D\\uDE00 escapes.
    return decoded.encode("utf-16", "surrogatepass").decode("utf-16", errors="replace")


def loads_relaxed(text: str) -> Any:
    """json.loads with small, safe repairs (trailing commas, HTML comments, BOM)."""
    text = text.strip().lstrip("\ufeff")
    text = re.sub(r"^<!--|-->$", "", text).strip()
    try:
        return json.loads(text)
    except ValueError:
        repaired = re.sub(r",\s*([}\]])", r"\1", text)
        return json.loads(repaired)


def raw_json_at(text: str, start: int) -> tuple[Any, int] | None:
    """Parse the JSON value that begins at/after ``start`` (object or array)."""
    while start < len(text) and text[start] in " \t\r\n":
        start += 1
    if start >= len(text) or text[start] not in "{[":
        return None
    try:
        return json.JSONDecoder().raw_decode(text, start)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# HTML layers
# ---------------------------------------------------------------------------

def _attrs(raw: str) -> dict[str, str]:
    out = {}
    for match in _ATTR.finditer(raw or ""):
        value = match.group(3) if match.group(3) is not None else match.group(4) if match.group(4) is not None else match.group(5)
        out[match.group(1).lower()] = html.unescape(value or "")
    return out


def scripts(page: str) -> Iterator[tuple[dict[str, str], str]]:
    for match in _SCRIPT.finditer(page):
        yield _attrs(match.group(1)), match.group(2)


def extract_json_ld(page: str) -> list[dict]:
    out: list[dict] = []
    for attrs, body in scripts(page):
        if attrs.get("type", "").lower() != "application/ld+json":
            continue
        try:
            data = loads_relaxed(html.unescape(body) if "&quot;" in body else body)
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        for item in stack:
            if isinstance(item, dict) and isinstance(item.get("@graph"), list):
                out.extend(x for x in item["@graph"] if isinstance(x, dict))
            elif isinstance(item, dict):
                out.append(item)
    return out


def extract_framework_data(page: str) -> list[dict]:
    """Next.js / Nuxt / generic application/json script payloads."""
    out: list[dict] = []
    for attrs, body in scripts(page):
        kind = attrs.get("type", "").lower()
        ident = attrs.get("id", "")
        if kind not in ("application/json", "application/ld+json") and ident not in ("__NEXT_DATA__", "__NUXT_DATA__"):
            continue
        if kind == "application/ld+json" or not body.strip() or len(body) > MAX_PAYLOAD_CHARS:
            continue
        try:
            data = loads_relaxed(body)
        except ValueError:
            continue
        method = ("next_data" if ident == "__NEXT_DATA__" else "nuxt_data" if ident == "__NUXT_DATA__"
                  else f"json_script#{ident}" if ident else "json_script")
        out.append({"method": method, "data": data})
    return out


def extract_state_assignments(page: str) -> list[dict]:
    """``window.__INITIAL_STATE__ = {...}`` style hydration state."""
    out = []
    for attrs, body in scripts(page):
        if attrs.get("src") or len(body) > MAX_PAYLOAD_CHARS:
            continue
        for match in _STATE_RE.finditer(body):
            parsed = raw_json_at(body, match.end())
            if parsed is not None:
                out.append({"method": f"state:{match.group(1)}", "data": parsed[0]})
    return out


def extract_json_parse_strings(page: str) -> list[dict]:
    """``JSON.parse('\\x5B\\x7B...')`` — hex/unicode-escaped JSON inside JavaScript."""
    out = []
    for attrs, body in scripts(page):
        if attrs.get("src") or len(body) > MAX_PAYLOAD_CHARS:
            continue
        for match in _JSON_PARSE.finditer(body):
            try:
                data = json.loads(decode_js_string(match.group(2)))
            except (ValueError, OverflowError):
                continue
            prefix = body[max(0, match.start() - 60):match.start()]
            name = re.findall(r"([A-Za-z_$][\w$]*)\s*=\s*$", prefix)
            out.append({"method": "json_parse" + (f":{name[-1]}" if name else ""), "data": data})
    return out


def decode_base64_payload(token: str) -> Any | None:
    """Decode base64/base64url; transparently gunzip/inflate; return JSON (or text JSON) if any."""
    token = token.strip()
    padded = token + "=" * (-len(token) % 4)
    raw = None
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            raw = decoder(padded)
            break
        except (binascii.Error, ValueError):
            continue
    if not raw:
        return None
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError):
            return None
    elif raw[:1] == b"\x78":
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            pass
    if len(raw) > MAX_PAYLOAD_CHARS:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text.lstrip().startswith(("{", "[")):
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def extract_base64_payloads(page: str, limit: int = 20) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    candidates = [m.group(2) for m in _ATOB.finditer(page)]
    for attrs, body in scripts(page):
        if not attrs.get("src"):
            candidates.extend(m.group(1) for m in _B64_TOKEN.finditer(body[:MAX_PAYLOAD_CHARS]))
    candidates.extend(m.group(1) for m in re.finditer(r'data-[\w-]+="([A-Za-z0-9+/=_-]{40,})"', page))
    for token in candidates:
        if token in seen or len(out) >= limit:
            continue
        seen.add(token)
        data = decode_base64_payload(token)
        if data is not None:
            out.append({"method": "base64" + ("+gzip" if token.startswith("H4sI") else ""), "data": data})
    return out


class _TableParser(HTMLParser):
    def __init__(self, max_tables: int = 20, max_rows: int = 200):
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self.max_tables, self.max_rows = max_tables, max_rows
        self._depth = 0
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if tag == "table":
            self._depth += 1
            if self._depth == 1 and len(self.tables) < self.max_tables:
                self.tables.append([])
        elif tag == "tr" and self._depth == 1 and self.tables:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(self._row) and self.tables and len(self.tables[-1]) < self.max_rows:
                self.tables[-1].append(self._row)
            self._row = None
        elif tag == "table" and self._depth:
            self._depth -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._cell is not None:
            self._cell.append(data)


def extract_tables(page: str) -> tuple[list[dict], str]:
    parser = _TableParser()
    try:
        parser.feed(page)
    except Exception:  # malformed markup: keep what was parsed
        pass
    tables = []
    for rows in parser.tables:
        if len(rows) < 2:
            continue
        header, body = rows[0], rows[1:]
        tables.append({"columns": header, "rows": body, "n_rows": len(body)})
    return tables, " ".join(parser.title.split())


def extract_meta(page: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    for match in re.finditer(r"<meta\b([^>]*)>", page[:200_000], re.I):
        attrs = _attrs(match.group(1))
        key = attrs.get("property") or attrs.get("name") or attrs.get("itemprop")
        if key and attrs.get("content"):
            meta.setdefault(key.lower(), attrs["content"][:500])
    canonical = re.search(r'<link\b[^>]*rel=["\']canonical["\'][^>]*>', page[:200_000], re.I)
    if canonical:
        href = _attrs(canonical.group(0)).get("href")
        if href:
            meta["canonical"] = href
    lang = re.search(r"<html\b[^>]*\blang=[\"']?([\w-]+)", page[:5000], re.I)
    if lang:
        meta["lang"] = lang.group(1)
    return meta


# ---------------------------------------------------------------------------
# Football-aware readers over decoded JSON
# ---------------------------------------------------------------------------

def walk(data: Any, depth: int = 0, limit: int = 40) -> Iterator[dict]:
    if depth > limit:
        return
    if isinstance(data, dict):
        yield data
        for value in data.values():
            yield from walk(value, depth + 1, limit)
    elif isinstance(data, list):
        for value in data[:5000]:
            yield from walk(value, depth + 1, limit)


def _name(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        for key in ("name", "shortName", "title", "teamName", "displayName"):
            if isinstance(value.get(key), str) and value[key].strip():
                return value[key].strip()
    return None


_HOME_KEYS = ("homeTeam", "home_team", "home", "homeName", "team_h", "h")
_AWAY_KEYS = ("awayTeam", "away_team", "away", "awayName", "team_a", "a")
_START_KEYS = ("startDate", "startTime", "start_time", "kickoff", "kickOff", "date", "datetime", "utcDate",
               "startTimestamp", "commence_time")


def find_events(payloads: list[Any], limit: int = 100) -> list[dict]:
    """Fixture-like objects: schema.org SportsEvent or any dict with home & away team names."""
    out: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for payload in payloads:
        for node in walk(payload):
            types = node.get("@type")
            types = types if isinstance(types, list) else [types]
            home = away = None
            for key in _HOME_KEYS:
                if key in node and (home := _name(node[key])):
                    break
            for key in _AWAY_KEYS:
                if key in node and (away := _name(node[key])):
                    break
            if not (home and away) and "SportsEvent" in types and isinstance(node.get("competitor"), list):
                names = [_name(c) for c in node["competitor"][:2]]
                if all(names):
                    home, away = names
            if (not (home and away) or home == away or len(home) > 80 or len(away) > 80
                    or not _LETTER.search(home) or not _LETTER.search(away)):
                continue
            start = next((node[k] for k in _START_KEYS if node.get(k) not in (None, "")), None)
            identity = (home.casefold(), away.casefold(), str(start))
            if identity in seen:
                continue
            seen.add(identity)
            score = None
            for hk, ak in (("homeScore", "awayScore"), ("home_score", "away_score"), ("goalsHome", "goalsAway")):
                if hk in node and ak in node:
                    score = (node[hk], node[ak])
                    break
            out.append({"home": home, "away": away, "start": start, "status": node.get("eventStatus")
                        or node.get("status"), "competition": _name(node.get("superEvent") or node.get("league")
                                                                       or node.get("tournament") or node.get("competition")),
                        "location": _name(node.get("location") or node.get("venue")), "score": score,
                        "type": "SportsEvent" if "SportsEvent" in types else "embedded"})
            if len(out) >= limit:
                return out
    return out


_ODDS_KEYS = ("odds", "price", "decimal", "decimalOdds", "odd", "coefficient", "rate")
_SELECTION_KEYS = ("name", "selection", "label", "outcome", "type", "runnerName")


def find_odds(payloads: list[Any], limit: int = 60) -> list[dict]:
    """Price-like objects (decimal odds 1.01-1000 next to an outcome label)."""
    out = []
    for payload in payloads:
        for node in walk(payload):
            price = None
            for key in _ODDS_KEYS:
                value = node.get(key)
                try:
                    number = float(value) if isinstance(value, (int, float, str)) else None
                except ValueError:
                    number = None
                if number is not None and 1.01 <= number <= 1000:
                    price = number
                    break
            if price is None:
                continue
            label = next((_name(node[k]) for k in _SELECTION_KEYS if k in node and _name(node[k])), None)
            if not label:
                continue
            out.append({"selection": label[:60], "odds": price,
                        "market": _name(node.get("market") or node.get("marketName") or node.get("group"))})
            if len(out) >= limit:
                return out
    return out
