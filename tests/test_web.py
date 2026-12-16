import base64
import gzip
import json

import httpx
import pytest

from football_hunter.web import decoders as X
from football_hunter.web.extractor import SmartExtractor, analyze_html, build_report
from football_hunter.web.fetcher import FetchResult, SafeFetcher
from football_hunter.web.safety import UnsafeURL, check_ip, validate_url


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/x", "http://localhost/admin", "http://127.0.0.1/",
    "http://169.254.169.254/latest/meta-data", "http://10.0.0.5/", "http://[::1]/", "http://user:pw@example.com/",
    "http://example.com:22/", "http://intranet/", "http://db.railway.internal/", "gopher://example.com",
])
def test_unsafe_urls_are_rejected(url):
    with pytest.raises(UnsafeURL):
        validate_url(url)


def test_public_urls_and_domain_allowlist():
    assert validate_url("https://www.bbc.co.uk/sport")[1] == "www.bbc.co.uk"
    with pytest.raises(UnsafeURL):
        validate_url("https://evil.example/", allowed_domains={"bbc.co.uk"})
    assert validate_url("https://sport.bbc.co.uk/x", allowed_domains={"bbc.co.uk"})
    for ip in ("192.168.1.1", "100.64.0.1", "::ffff:127.0.0.1", "0.0.0.0"):
        with pytest.raises(UnsafeURL):
            check_ip(ip)


async def public_resolver(host, port=None):
    if host.endswith("private.example"):
        raise UnsafeURL("private")
    return ["93.184.216.34"]


def fetcher(handler, **kw):
    return SafeFetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), resolver=public_resolver,
                       per_host_interval=0, **kw)


async def test_robots_txt_is_respected():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
        return httpx.Response(200, text="<html>ok</html>", headers={"content-type": "text/html"})
    f = fetcher(handler)
    assert (await f.fetch("https://site.example/private/page")).blocked == "robots"
    assert (await f.fetch("https://site.example/public")).ok


async def test_redirect_to_private_network_is_blocked():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"location": "http://db.private.example/secret"})
    result = await fetcher(handler).fetch("https://site.example/go")
    assert result.blocked == "unsafe" and result.redirects == 1


async def test_anti_bot_challenges_are_reported_not_bypassed():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(403, text="<title>Just a moment...</title><div id='cf-chl-widget'></div>",
                              headers={"content-type": "text/html"})
    result = await fetcher(handler).fetch("https://site.example/odds")
    assert result.blocked == "protected" and "لا يتم تجاوز" in result.detail


async def test_size_limit_and_non_text_content():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/big":
            return httpx.Response(200, content=b"x" * 5000, headers={"content-type": "text/html"})
        return httpx.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"})
    f = fetcher(handler, max_bytes=1000)
    assert (await f.fetch("https://site.example/big")).blocked == "too_large"
    assert (await f.fetch("https://site.example/img")).blocked == "not_text"


async def test_arabic_windows_1256_page_is_decoded():
    body = "<html><head><title>الأهلي ضد الزمالك</title></head></html>".encode("cp1256")

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=body, headers={"content-type": "text/html"})
    result = await fetcher(handler).fetch("https://site.example/ar")
    assert result.encoding == "cp1256" and "الأهلي" in result.text


def page():
    hexed = "".join(f"\\x{b:02X}" for b in json.dumps(
        [{"h": {"title": "Arsenal"}, "a": {"title": "Chelsea"}, "datetime": "2026-12-01 20:00:00"}]).encode())
    packed = base64.b64encode(gzip.compress(json.dumps(
        {"event": {"homeTeam": {"name": "Inter"}, "awayTeam": {"name": "Milan"}},
         "odds": [{"name": "1", "price": "2.10"}, {"name": "X", "price": 3.2}]}).encode())).decode()
    return f"""<html lang="en"><head><title>Match centre</title>
<meta property="og:title" content="Big night"><meta property="article:modified_time" content="2099-01-01T00:00:00Z">
<script type="application/ld+json">{{"@context":"https://schema.org","@graph":[{{"@type":"SportsEvent",
"startDate":"2026-12-02T20:00:00Z","competitor":[{{"name":"Real Madrid"}},{{"name":"Barcelona"}}]}}]}}</script>
<script id="__NEXT_DATA__" type="application/json">{{"props":{{"match":{{"home":"Bayern","away":"Dortmund"}}}}}}</script>
<script>var datesData = JSON.parse('{hexed}'); window.__INITIAL_STATE__ = {{"fixture":{{"home_team":"PSG","away_team":"Lyon"}}}};
var p = atob("{packed}"); var colour = {{"h": "120", "a": "0.5"}};</script></head>
<body><table><tr><th>Team</th><th>Pts</th></tr><tr><td>A</td><td>3</td></tr></table></body></html>"""


def test_every_embedded_layer_is_decoded():
    layers = analyze_html(page())
    methods = [e["method"] for e in layers["embedded"]]
    assert methods == ["next_data", "state:__INITIAL_STATE__", "json_parse:datesData", "base64+gzip"]
    assert layers["json_ld"][0]["@type"] == "SportsEvent"
    assert layers["tables"][0]["columns"] == ["Team", "Pts"]
    events = X.find_events(layers["json_ld"] + [e["data"] for e in layers["embedded"]])
    pairs = {(e["home"], e["away"]) for e in events}
    assert pairs == {("Real Madrid", "Barcelona"), ("Bayern", "Dortmund"), ("PSG", "Lyon"), ("Arsenal", "Chelsea"),
                     ("Inter", "Milan")}  # the numeric colour object is not mistaken for a fixture
    odds = X.find_odds([e["data"] for e in layers["embedded"]])
    assert [(o["selection"], o["odds"]) for o in odds] == [("1", 2.1), ("X", 3.2)]


def test_javascript_escape_decoding():
    assert X.decode_js_string(r"الأهلي") == "الأهلي"
    assert X.decode_js_string(r"\x41\u{1F600}😀\n\'") == "A😀😀\n'"
    assert X.loads_relaxed('{"a": [1, 2,],}') == {"a": [1, 2]}
    assert X.decode_base64_payload(base64.urlsafe_b64encode(b'{"x": 1}').decode().rstrip("=")) == {"x": 1}
    assert X.decode_base64_payload(base64.b64encode(b"not json at all").decode()) is None


def test_report_has_provenance_and_reliability():
    fetched = FetchResult("https://www.uefa.com/x", "https://www.uefa.com/x", 200, "text/html", page(), 1000, "utf-8")
    report = build_report(fetched)
    assert report.ok and report.content_hash and report.layers["json-ld"] == 1
    assert report.reliability >= 80
    blocked = build_report(FetchResult("https://x.example", "https://x.example", 403, blocked="protected"))
    assert not blocked.ok and blocked.reliability == 0 and blocked.notes


async def test_smart_extractor_end_to_end():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, text=page(), headers={"content-type": "text/html; charset=utf-8"})
    report = await SmartExtractor(fetcher(handler)).extract("https://stats.example/match/1")
    assert report.ok and len(report.events) == 5 and report.odds
