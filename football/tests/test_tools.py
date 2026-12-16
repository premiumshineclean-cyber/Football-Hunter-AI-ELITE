import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
from tools import bet_tracker as T
from tools import odds as O
from tools.dixon_coles import asian_handicap, fit, markets, score_grid
from tools.match_checklist import score, verdict
from tools.news_monitor import lineup_window, match_item, parse_feed
from tools.value_scanner import scan


# ---- odds -----------------------------------------------------------------
def test_american_conversion():
    assert O.american_to_decimal(-110) == pytest.approx(1.9091, abs=1e-4)
    assert O.american_to_decimal(250) == pytest.approx(3.5)
    assert O.decimal_to_american(3.5) == pytest.approx(250)


def test_pinnacle_example_from_videos():
    # -108 / -105 -> 103.1% book, multiplicative fair 50.3% / 49.7%
    o = [O.american_to_decimal(-108), O.american_to_decimal(-105)]
    assert 1 + O.overround(o) == pytest.approx(1.031, abs=1e-3)
    fair = O.devig(o, "multiplicative")
    assert fair[0] == pytest.approx(0.503, abs=1e-3)
    assert fair[1] == pytest.approx(0.497, abs=1e-3)


@pytest.mark.parametrize("method", ["multiplicative", "additive", "power", "shin"])
def test_devig_sums_to_one(method):
    fair = O.devig([1.6, 4.2, 5.5], method)
    assert sum(fair) == pytest.approx(1, abs=1e-9)
    assert fair[0] > fair[1] > fair[2]


def test_shin_shades_longshot_more():
    o = [1.25, 6.0, 13.0]
    m, s = O.devig(o, "multiplicative"), O.devig(o, "shin")
    assert s[2] < m[2]  # favourite-longshot bias: longshot gets less fair probability


def test_ev_example_from_videos():
    # 72% at -220 -> +4.73%
    assert O.ev(O.american_to_decimal(-220), 0.72) == pytest.approx(0.0473, abs=1e-4)


def test_kelly_coin_example():
    # 60/40 even money -> 20% (Kelly video)
    assert O.kelly_fraction(2.0, 0.6) == pytest.approx(0.2)
    assert O.kelly_fraction(2.0, 0.4) == 0.0


def test_stake_respects_cap_and_min_edge():
    assert O.stake(2.0, 0.6, 1000, fraction=1.0, cap=0.02) == 20.0
    assert O.stake(2.0, 0.505, 1000) == 0.0  # edge 1% < min 2%


def test_clv_sign():
    assert O.clv(2.20, 1 / 2.00) > 0
    assert O.clv(1.90, 1 / 2.00) < 0


# ---- Dixon-Coles / markets ------------------------------------------------
def test_poisson_example_from_videos():
    # Spurs 1.15 v Arsenal 1.55, pure Poisson: H 28.3, D 25.2, A 46.5, O2.5 50.7, BTTS 53.9
    r = markets(1.15, 1.55, rho=0.0)
    assert r["1x2"]["home"] == pytest.approx(0.283, abs=2e-3)
    assert r["1x2"]["draw"] == pytest.approx(0.252, abs=2e-3)
    assert r["1x2"]["away"] == pytest.approx(0.465, abs=2e-3)
    assert r["totals"]["over_2.5"] == pytest.approx(0.507, abs=2e-3)
    assert r["btts_yes"] == pytest.approx(0.539, abs=2e-3)


def test_negative_rho_raises_draws():
    g0, g1 = score_grid(1.15, 1.55, 0.0), score_grid(1.15, 1.55, -0.06)
    assert g1.sum() == pytest.approx(1)
    assert g1[0, 0] > g0[0, 0] and g1[1, 1] > g0[1, 1]
    assert g1[1, 0] < g0[1, 0]


def test_asian_handicap_quarter_lines():
    g = np.zeros((11, 11))
    g[1, 1] = 1.0  # certain draw
    assert asian_handicap(g, -0.25)["half_loss"] == pytest.approx(1)
    assert asian_handicap(g, 0.25)["half_win"] == pytest.approx(1)
    assert asian_handicap(g, 0.0)["push"] == pytest.approx(1)
    g = np.zeros((11, 11))
    g[2, 1] = 1.0  # win by one
    assert asian_handicap(g, -1.0)["push"] == pytest.approx(1)
    assert asian_handicap(g, -0.75)["half_win"] == pytest.approx(1)


def _synthetic_league(seed=1, rounds=4):
    rng = np.random.default_rng(seed)
    strength = {"Strong": 0.5, "Mid": 0.0, "Weak": -0.5, "Other": 0.1}
    rows, d = [], datetime(2025, 8, 1, tzinfo=timezone.utc)
    for _ in range(rounds * 10):
        for h, sh in strength.items():
            for a, sa in strength.items():
                if h == a:
                    continue
                lh = math.exp(0.2 + sh - sa * 0.8)
                la = math.exp(sa - sh * 0.8)
                rows.append(
                    {
                        "Date": d.strftime("%d/%m/%Y"),
                        "HomeTeam": h,
                        "AwayTeam": a,
                        "hg": rng.poisson(lh),
                        "ag": rng.poisson(la),
                    }
                )
                d += timedelta(days=1)
    df = pd.DataFrame(rows)
    df["Date"] = pd.to_datetime(df["Date"], dayfirst=True)
    return df


def test_fit_recovers_team_order():
    m = fit(_synthetic_league(), xi=0.0)
    assert m.attack["Strong"] > m.attack["Mid"] > m.attack["Weak"]
    assert m.home_adv > 0
    p = m.predict("Strong", "Weak")["1x2"]
    assert p["home"] > 0.6 and sum(p.values()) == pytest.approx(1)


# ---- value scanner --------------------------------------------------------
def test_scanner_finds_value_and_flags_disagreement():
    fx = pd.DataFrame(
        [
            {
                "Div": "X",
                "Date": "01/01/2026",
                "HomeTeam": "A",
                "AwayTeam": "B",
                "PSH": 2.00,
                "PSD": 3.60,
                "PSA": 4.00,
                "MaxH": 2.25,
                "MaxD": 3.70,
                "MaxA": 4.10,
                "P>2.5": 1.95,
                "P<2.5": 1.95,
                "Max>2.5": 2.00,
                "Max<2.5": 2.00,
            }
        ]
    )
    res = scan(fx, model=None)
    home = res[(res.market == "1X2") & (res.selection == "home")].iloc[0]
    assert home.edge_pct > 2 and home.stake > 0
    draw = res[(res.market == "1X2") & (res.selection == "draw")].iloc[0]
    assert draw.stake == 0


# ---- value scanner: Pinnacle vs market-average fallback -------------------
def _fx(**prices):
    row = {"Div": "X", "Date": "01/01/2026", "HomeTeam": "A", "AwayTeam": "B"}
    row.update(prices)
    return pd.DataFrame([row])


BEST = {"MaxH": 2.25, "MaxD": 3.70, "MaxA": 4.10, "Max>2.5": 2.00, "Max<2.5": 2.00}
PIN = {"PSH": 2.00, "PSD": 3.60, "PSA": 4.00, "P>2.5": 1.95, "P<2.5": 1.95}
AVG = {"AvgH": 2.10, "AvgD": 3.50, "AvgA": 3.80, "Avg>2.5": 1.90, "Avg<2.5": 1.90}


def _row(res, market, sel):
    return res[(res.market == market) & (res.selection == sel)].iloc[0]


def test_scanner_prefers_pinnacle_when_present():
    res = scan(_fx(**PIN, **AVG, **BEST), model=None)
    assert set(res.price_source) == {"pinnacle"}
    home = _row(res, "1X2", "home")
    p = O.devig([2.00, 3.60, 4.00], "shin")[0]
    assert home.p_market == pytest.approx(p, abs=1e-4)
    assert home.stake == O.stake(2.25, p, 1000, 0.25, 0.02, 0.02)  # full stake


def test_scanner_falls_back_to_average_with_half_stake():
    res = scan(_fx(**AVG, **BEST), model=None)
    assert len(res) == 5 and set(res.price_source) == {"avg"}
    home = _row(res, "1X2", "home")
    p = O.devig([2.10, 3.50, 3.80], "shin")[0]
    assert home.p_market == pytest.approx(p, abs=1e-4)
    assert home.edge_pct >= 3
    full = O.stake(2.25, p, 1000, 0.25, 0.02, 0.03)
    assert full > 0 and home.stake == round(0.5 * full, 2)


def test_scanner_average_needs_three_percent_edge():
    p = O.devig([2.00, 3.60, 4.00], "shin")[0]
    best = round(1.025 / p, 3)  # ~2.5% edge: enough for Pinnacle, not for the average
    prices = {**BEST, "MaxH": best}
    pin = _row(scan(_fx(**PIN, **prices), model=None), "1X2", "home")
    avg = _row(
        scan(_fx(AvgH=2.00, AvgD=3.60, AvgA=4.00, **prices), model=None), "1X2", "home"
    )
    assert 2 <= pin.edge_pct < 3 and pin.stake > 0
    assert avg.edge_pct == pin.edge_pct and avg.stake == 0


def test_scanner_uses_average_per_market_and_skips_when_neither():
    # Pinnacle 1X2 present but empty (NaN) and no O/U prices at all -> 1X2 from avg, no O/U rows
    fx = _fx(
        PSH=float("nan"), PSD=float("nan"), PSA=float("nan"),
        AvgH=2.10, AvgD=3.50, AvgA=3.80, MaxH=2.25, MaxD=3.70, MaxA=4.10,
    )
    res = scan(fx, model=None)
    assert list(res.market.unique()) == ["1X2"] and set(res.price_source) == {"avg"}
    assert scan(_fx(MaxH=2.25, MaxD=3.70, MaxA=4.10), model=None).empty


# ---- bet tracker ----------------------------------------------------------
def test_tracker_end_to_end(tmp_path):
    log = tmp_path / "bets.csv"
    T.add(
        log,
        match="A v B",
        market="1X2",
        selection="home",
        odds=2.20,
        stake=10,
        p_final=0.5,
        strategy="value",
    )
    T.close(log, 1, [2.00, 3.60, 4.00], pick=0, method="multiplicative")
    T.settle(log, 1, "win")
    T.add(
        log,
        match="C v D",
        market="AH",
        selection="home -0.25",
        odds=1.95,
        stake=10,
        strategy="value",
    )
    T.settle(log, 2, "half_loss")
    rep = T.report(T.read(log))
    assert rep["settled"] == 2
    assert rep["profit"] == pytest.approx(12.0 - 5.0)
    assert rep["clv_avg_pct"] > 0
    assert "note" in rep


# ---- news monitor ---------------------------------------------------------
RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Arsenal striker ruled out for three weeks</title><link>https://x/1</link>
<description>Injury update after training</description></item>
<item><title>Chelsea unveil new kit</title><link>https://x/2</link><description>Shop</description></item>
</channel></rss>"""


def test_parse_and_filter_feed():
    items = parse_feed(RSS)
    assert len(items) == 2
    t, k = match_item(items[0], ["Arsenal", "Chelsea"], ["ruled out", "injury"])
    assert t == ["Arsenal"] and "ruled out" in k
    t, k = match_item(items[1], ["Arsenal", "Chelsea"], ["ruled out", "injury"])
    assert t == ["Chelsea"] and k == []


def test_lineup_window(tmp_path):
    now = datetime(
        2026, 1, 10, 14, 0, tzinfo=timezone.utc
    )  # 14:00 UTC = 14:00 London in January
    f = tmp_path / "fx.csv"
    pd.DataFrame(
        [
            {"Date": "10/01/2026", "Time": "15:00", "HomeTeam": "A", "AwayTeam": "B"},
            {"Date": "10/01/2026", "Time": "20:00", "HomeTeam": "C", "AwayTeam": "D"},
        ]
    ).to_csv(f, index=False)
    out = lineup_window(str(f), 75, now)
    assert len(out) == 1 and out[0].startswith("A v B")


# ---- checklist ------------------------------------------------------------
def test_checklist_thresholds():
    t, _ = score(5.5, "yes", "confirmed", "sharp", "good", "early", "yes")
    assert t == 100 and verdict(t) == "BET"
    t, _ = score(1.0, "no", "unknown", "thin", "poor", "late", "yes")
    assert verdict(t) == "NO BET"
    _, parts = score(20, "yes", "confirmed", "sharp", "good", "early", "yes")
    assert "warning" in parts
