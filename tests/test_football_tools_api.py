import json
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from football.tools import bet_tracker as T
from football.tools import news_monitor as N
from football_hunter.bridge import app

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}

FIXTURES = (
    "Div,Date,Time,HomeTeam,AwayTeam,PSH,PSD,PSA,MaxH,MaxD,MaxA,P>2.5,P<2.5,Max>2.5,Max<2.5\n"
    "E0,01/01/2099,15:00,Arsenal,Chelsea,2.00,3.60,4.00,2.30,3.70,4.10,1.90,2.00,1.95,2.05\n"
    "E1,01/01/2099,15:00,Leeds,Hull,1.80,3.80,4.50,1.85,3.90,4.60,1.85,2.05,1.90,2.10\n"
)

RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Arsenal injury update: Saka ruled out</title><link>https://example.org/a</link>
<description>Team news ahead of Chelsea</description></item>
<item><title>Transfer gossip</title><link>https://example.org/b</link><description>nothing</description></item>
</channel></rss>"""


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("BRIDGE_API_TOKEN", TOKEN)
    monkeypatch.setenv("FOOTBALL_DIR", str(tmp_path))
    for d in ("data", "models", "config"):
        (tmp_path / d).mkdir()
    return TestClient(app)


@pytest.mark.parametrize("path", ["/football/v1/value-scan", "/football/v1/bet-report", "/football/v1/news-alerts", "/bridge/v1/correct-score/1"])
def test_football_routes_require_token(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_football_routes_unconfigured_token_is_503(monkeypatch):
    monkeypatch.delenv("BRIDGE_API_TOKEN", raising=False)
    assert TestClient(app).get("/football/v1/bet-report").status_code == 503


def test_value_scan_without_fixtures_returns_note(client):
    r = client.get("/football/v1/value-scan", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["rows"] == [] and "fixtures.csv" in r.json()["note"]


def test_value_scan_market_only(client, tmp_path):
    (tmp_path / "data" / "fixtures.csv").write_text(FIXTURES)
    body = client.get("/football/v1/value-scan?div=E0", headers=AUTH).json()
    assert body["model"] is None
    assert {r["match"] for r in body["rows"]} == {"Arsenal v Chelsea"}  # E1 row filtered out
    assert body["count"] == 5  # 3 x 1X2 + 2 x O/U 2.5
    home = next(r for r in body["rows"] if r["selection"] == "home")
    assert home["p_model"] is None and home["edge_pct"] > 2 and home["stake"] > 0
    assert {r["price_source"] for r in body["rows"]} == {"pinnacle"}
    only = client.get("/football/v1/value-scan?div=E0&only_bets=true", headers=AUTH).json()
    assert only["rows"] and all(r["stake"] > 0 for r in only["rows"])


def test_value_scan_rejects_unknown_division(client, tmp_path):
    (tmp_path / "data" / "fixtures.csv").write_text(FIXTURES)
    body = client.get("/football/v1/value-scan?div=../../etc", headers=AUTH).json()
    assert body["rows"] == [] and "Unknown division" in body["note"]


def test_bet_report_empty_and_with_bets(client, tmp_path):
    empty = client.get("/football/v1/bet-report", headers=AUTH).json()
    assert empty["bets"] == 0 and "bets.csv" in empty["note"]

    log = tmp_path / "data" / "bets.csv"
    T.add(log, match="Arsenal v Chelsea", market="1X2", selection="home", odds=2.25,
          stake=20, p_final=0.47, strategy="value")
    T.close(log, 1, [2.10, 3.50, 3.60], 0)
    T.settle(log, 1, "win")
    before = log.read_text()
    rep = client.get("/football/v1/bet-report", headers=AUTH).json()
    assert rep["bets"] == 1 and rep["settled"] == 1 and rep["profit"] == 25.0
    assert rep["clv_n"] == 1 and rep["by_strategy"]["value"]["n"] == 1
    assert log.read_text() == before  # read-only


def test_news_alerts_match_without_side_effects(client, tmp_path, monkeypatch):
    (tmp_path / "config" / "sources.json").write_text(json.dumps({
        "watchlist": ["Arsenal", "Chelsea"],
        "feeds": [{"name": "Good", "url": "https://example.org/rss"},
                  {"name": "Broken", "url": "https://example.org/broken"}],
    }))

    def fake_fetch(url, timeout=15):
        if "broken" in url:
            raise ET.ParseError("bad xml")
        return N.parse_feed(RSS)

    def no_telegram(*a, **k):
        raise AssertionError("must not notify")

    monkeypatch.setattr(N, "fetch_feed", fake_fetch)
    monkeypatch.setattr(N, "notify_telegram", no_telegram)
    body = client.get("/football/v1/news-alerts", headers=AUTH).json()
    assert body["count"] == 1
    a = body["alerts"][0]
    assert a["feed"] == "Good" and "Arsenal" in a["teams"] and "injury" in a["keywords"]
    assert body["errors"] == [{"feed": "Broken", "error": "ParseError"}]
    assert not (tmp_path / "data" / "news_seen.json").exists()


def test_news_alerts_without_config(client):
    body = client.get("/football/v1/news-alerts", headers=AUTH).json()
    assert body["alerts"] == [] and "sources.json" in body["note"]


@pytest.mark.parametrize("path", ["/football/v1/odds?odds=2,3.5,4", "/football/v1/checklist?edge=4&agree=true"])
def test_calculator_routes_require_token(client, path):
    assert client.get(path).status_code == 401


def test_odds_calculator_uses_core_devig(client):
    from football_hunter.core.devig import power

    body = client.get("/football/v1/odds?odds=2.10,3.40,3.60&p=0.5", headers=AUTH).json()
    assert [o["fair_probability"] for o in body["outcomes"]] == pytest.approx(power([2.10, 3.40, 3.60]), abs=1e-6)
    assert body["margin"] > 0 and body["first_outcome"]["ev"] == pytest.approx(0.05)
    assert 0 < body["first_outcome"]["stake"] <= 20  # 2 % cap of the default 1000 bankroll
    assert "error" in client.get("/football/v1/odds?odds=1.0,2", headers=AUTH).json()
    assert client.get("/football/v1/odds?odds=2,2&method=bogus", headers=AUTH).status_code == 422


def test_checklist_endpoint(client):
    from football.tools import match_checklist as MC

    q = "edge=6&agree=yes&news=confirmed&market=sharp&sample=good&clv_timing=early&bankroll_ok=yes"
    body = client.get("/football/v1/checklist?" + q, headers=AUTH).json()
    assert body["score"] == 100 and body["verdict"] == MC.verdict(100) == "BET" and body["warnings"] == []
    weak = client.get("/football/v1/checklist?edge=20&agree=no&news=against", headers=AUTH).json()
    assert weak["verdict"] == "NO BET" and weak["warnings"]            # a 20 % "edge" is flagged
    assert client.get("/football/v1/checklist?edge=3&agree=maybe", headers=AUTH).status_code == 422
