"""Toolkit tests: run from the project root (`pytest`) or from football/ (`python -m pytest -q`)."""

import json
import math
import time
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
from football.sources import _http as H
from football.sources import football_data_uk as UK
from football.tools import bet_tracker as T
from football.tools import dixon_coles as DC
from football.tools import match_checklist as MC
from football.tools import news_monitor as N
from football.tools import odds as O
from football.tools import value_scanner as V


# ----------------------------------------------------------------------------- odds
def test_odds_conversions_round_trip():
    assert O.american_to_decimal(150) == pytest.approx(2.5)
    assert O.american_to_decimal(-200) == pytest.approx(1.5)
    assert O.decimal_to_american(2.5) == pytest.approx(150)
    assert O.decimal_to_american(1.5) == pytest.approx(-200)
    assert O.fractional_to_decimal("5/2") == pytest.approx(3.5)
    assert O.decimal_to_fractional(3.5) == "5/2"
    with pytest.raises(ValueError):
        O.american_to_decimal(50)


def test_devig_removes_the_margin_and_fair_odds_invert():
    odds = [2.10, 3.40, 3.60]
    p = O.devig(odds, "shin")
    assert sum(p) == pytest.approx(1.0) and O.margin(odds) > 0
    assert O.fair_odds(odds, "shin") == pytest.approx([1 / x for x in p])


# --------------------------------------------------------------------- dixon-coles
def _model():
    return DC.DixonColes(
        teams=["Arsenal", "Chelsea"],
        attack={"Arsenal": 0.2, "Chelsea": -0.2},
        defence={"Arsenal": -0.1, "Chelsea": 0.1},
        mu=0.1,
        home=0.25,
        rho=-0.05,
    )


def test_model_rates_markets_and_storage(tmp_path):
    m = _model()
    lh, la = m.rates("Arsenal", "Chelsea")
    assert lh == pytest.approx(
        math.exp(0.1 + 0.25 + 0.2 + 0.1)
    ) and la == pytest.approx(math.exp(0.1 - 0.2 - 0.1))
    mk = m.probabilities("Arsenal", "Chelsea")
    assert (
        sum(mk["1x2"].values()) == pytest.approx(1.0)
        and mk["1x2"]["home"] > mk["1x2"]["away"]
    )
    assert m.knows("arsenal") and not m.knows("Leeds")
    loaded = DC.DixonColes.load(m.save(tmp_path / "m.json"))
    assert loaded.probabilities("Arsenal", "Chelsea") == mk
    assert np.isclose(m.grid("Arsenal", "Chelsea").sum(), 1.0)


# --------------------------------------------------------------------- value scanner
FIXTURES = pd.DataFrame(
    [
        {
            "Div": "E0",
            "Date": "01/01/2099",
            "Time": "15:00",
            "HomeTeam": "Arsenal",
            "AwayTeam": "Chelsea",
            "PSH": 2.00,
            "PSD": 3.60,
            "PSA": 4.00,
            "MaxH": 2.30,
            "MaxD": 3.70,
            "MaxA": 4.10,
        }
    ]
)


def test_scanner_market_only_and_with_model():
    out = V.scan(FIXTURES, bankroll=1000)
    assert len(out) == 3 and out.p_model.isna().all()
    home = out[out.selection == "home"].iloc[0]
    assert (
        home.ev == pytest.approx(home.p_fair * 2.30 - 1, abs=1e-3)
        and 0 < home.stake <= 20
    )  # 2 % cap
    with_model = V.scan(FIXTURES, model=_model(), bankroll=1000)
    assert with_model.p_model.notna().all()


def test_scanner_falls_back_to_the_average_price():
    fx = pd.DataFrame(
        [{"HomeTeam": "A", "AwayTeam": "B", "AvgH": 2.0, "AvgD": 3.4, "AvgA": 3.9}]
    )
    out = V.scan(fx)
    assert (
        set(out.price_source) == {"average"} and (out.stake == 0).all()
    )  # no better price: no bet


# ---------------------------------------------------------------------- bet tracker
def test_bet_tracker_life_cycle(tmp_path):
    log = tmp_path / "bets.csv"
    assert T.read(log) == [] and T.report([])["bets"] == 0
    a = T.add(
        log,
        match="A v B",
        market="1X2",
        selection="home",
        odds=2.0,
        stake=10,
        strategy="value",
    )
    b = T.add(
        log,
        match="C v D",
        market="OU2.5",
        selection="over",
        odds=1.9,
        stake=10,
        strategy="value",
    )
    assert (a, b) == (1, 2)
    assert T.close(log, a, [1.80, 3.80, 4.80], 0) > 0  # price shortened: positive CLV
    T.settle(log, a, "win")
    T.settle(log, b, "half_loss")
    rep = T.report(T.read(log))
    assert (
        rep["profit"] == pytest.approx(10 - 5)
        and rep["settled"] == 2
        and rep["clv_n"] == 1
    )
    with pytest.raises(ValueError):
        T.settle(log, a, "maybe")
    with pytest.raises(KeyError):
        T.settle(log, 99, "win")


# ---------------------------------------------------------------------- news monitor
ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Chelsea boss confirms team news: Palmer a doubt</title><link href="https://x.org/1"/>
<summary>Ahead of Arsenal</summary><updated>2026-12-01T10:00:00Z</updated></entry></feed>"""


def test_atom_feed_and_whole_word_matching():
    items = N.parse_feed(ATOM)
    assert items[0]["link"] == "https://x.org/1"
    teams, kws = N.match_item(items[0], ["Chelsea", "Arsenal", "Arse"])
    assert teams == ["Chelsea", "Arsenal"] and "team news" in kws and "doubt" in kws


def test_lineup_window(tmp_path):
    now = datetime(
        2026, 12, 12, 14, 0, tzinfo=timezone.utc
    )  # 14:00 UTC = 14:00 London in December
    csv = tmp_path / "fx.csv"
    csv.write_text(
        "Div,Date,Time,HomeTeam,AwayTeam\nE0,12/12/2026,15:00,A,B\nE0,12/12/2026,20:00,C,D\n"
    )
    out = N.lineup_window(str(csv), 75, now=now)
    assert [w["match"] for w in out] == ["A v B"] and out[0]["minutes_to_kickoff"] == 60


def test_feed_fetch_refuses_non_http():
    with pytest.raises(ValueError):
        N.fetch_feed("file:///etc/passwd")


# ------------------------------------------------------------------------ checklist
def test_checklist_score_and_verdicts():
    good = MC.score(6, True, "confirmed", "sharp", 1.5)
    assert good["score"] == 100 and good["verdict"] == "go"
    weak = MC.score(1, False, "against", "thin", 3)
    assert weak["verdict"] == "skip" and len(weak["warnings"]) == 3


# ------------------------------------------------------------------------- sources
def test_disk_cache_expiry_and_namespace_safety(tmp_path):
    c = H.DiskCache("ns", tmp_path)
    c.set("https://a/b.csv", b"x,y")
    assert c.get("https://a/b.csv") == b"x,y" and c.get("https://a/missing.csv") is None
    p = c.path("https://a/b.csv")
    old = time.time() - 3600
    import os

    os.utime(p, (old, old))
    assert c.get("https://a/b.csv", max_age=60) is None
    with pytest.raises(ValueError):
        H.DiskCache("../escape", tmp_path)


def test_current_season_is_always_downloaded(tmp_path):
    cache = H.DiskCache("football_data_uk", tmp_path)
    today = date(2026, 12, 11)
    calls = []
    body = UK.season_bytes(
        "E0",
        "2627",
        opener=lambda url: calls.append(url) or b"Div,Date\n",
        today=today,
        cache=cache,
    )
    assert body.startswith(b"Div") and calls and not list(tmp_path.rglob("*.csv"))


def test_standardise_adds_research_columns():
    df = UK.standardise(
        pd.DataFrame(
            {
                "Div": ["E0"],
                "Date": ["16/08/2024"],
                "Time": ["20:00"],
                "HomeTeam": ["Man United"],
                "AwayTeam": ["Fulham"],
                "FTHG": [1],
                "FTAG": [0],
                "PSCH": [1.55],
                "PSCD": [4.4],
                "PSCA": [6.1],
            }
        )
    )
    r = df.iloc[0]
    assert (
        r.finished
        and r.fthg == 1
        and r.pin_close_d == 4.4
        and r.date == pd.Timestamp("2024-08-16")
    )
    assert r.home_key and r.home_key != r.away_key and math.isnan(r.pin_h)


def test_load_matches_reports_failures_without_losing_the_rest(tmp_path):
    def opener(url):
        if "SP1" in url:
            raise OSError("404")
        return (
            b"Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG\nE0,16/08/2024,20:00,A,B,1,0\n"
        )

    df, errors = UK.load_matches(
        ["E0", "SP1"], ["2425"], opener=opener, cache=H.DiskCache("x", tmp_path)
    )
    assert len(df) == 1 and len(errors) == 1 and "SP1" in errors[0]


def test_sources_config_is_valid_json():
    from football._paths import FOOTBALL_DIR

    cfg = json.loads((FOOTBALL_DIR / "config" / "sources.json").read_text())
    assert cfg["feeds"] and all(f["url"].startswith("https://") for f in cfg["feeds"])
    assert timedelta(minutes=cfg["lineup_window_min"])
