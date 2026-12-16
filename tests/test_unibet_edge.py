"""Unibet edge: OddsPapi snapshots (mocked), fair price, EV flags, pricing studies, bets and CLV."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pandas as pd
import pytest

from football_hunter import unibet_edge as U
from football_hunter.core.devig import devig
from football_hunter.data.providers import OddsQuote
from football_hunter.db.models import PriceSnapshot, UnibetBet
from football_hunter.db.session import session_scope

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
KICKOFF = datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc)
UNI_1X2, PIN_1X2 = (2.05, 3.70, 3.60), (2.10, 3.50, 3.90)
UNI_OU, PIN_OU = (1.85, 1.95), (1.90, 1.98)


def cfg(**kw):
    kw.setdefault("leagues", "E0,SP1")
    return U.UnibetSettings(_env_file=None, **kw)


# ---- OddsPapi mock (documented v4 shapes, as in test_oddspapi.py) ------------------------------------
API_MARKETS = [
    {"marketId": 101, "marketName": "Full Time Result", "playerProp": False, "sportId": 10, "handicap": 0,
     "period": "fulltime", "marketType": "1x2",
     "outcomes": [{"outcomeId": 101, "outcomeName": "1"}, {"outcomeId": 102, "outcomeName": "X"},
                  {"outcomeId": 103, "outcomeName": "2"}]},
    {"marketId": 1010, "marketName": "Over Under Full Time", "playerProp": False, "sportId": 10, "handicap": 2.5,
     "period": "fulltime", "marketType": "totals",
     "outcomes": [{"outcomeId": 1010, "outcomeName": "Over"}, {"outcomeId": 1011, "outcomeName": "Under"}]},
]


def _p(price):
    return {"players": {"0": {"active": True, "price": price}}}


def _book(x12, ou):
    return {"bookmakerIsActive": True, "markets": {
        "101": {"outcomes": {"101": _p(x12[0]), "102": _p(x12[1]), "103": _p(x12[2])}},
        "1010": {"outcomes": {"1010": _p(ou[0]), "1011": _p(ou[1])}}}}


class Api:
    def __init__(self):
        self.calls = []

    def __call__(self, request):
        assert request.url.host == "api.oddspapi.io"  # the only place prices come from
        path = request.url.path.rsplit("/", 1)[-1]
        self.calls.append((path, dict(request.url.params)))
        if path == "account":
            return httpx.Response(200, json={"subscriptions": [{"is_active": True, "request_limit": 250,
                                                                "request_count": 0}]})
        if path == "markets":
            return httpx.Response(200, json=API_MARKETS)
        if path == "tournaments":
            return httpx.Response(200, json=[
                {"tournamentId": 17, "tournamentSlug": "premier-league", "categorySlug": "england"},
                {"tournamentId": 8, "tournamentSlug": "laliga", "categorySlug": "spain"}])
        if path == "participants":
            return httpx.Response(200, json={"35": "Liverpool FC", "34": "Manchester United"})
        if path == "odds-by-tournaments":
            slug = request.url.params["bookmaker"]
            book = _book(UNI_1X2, UNI_OU) if slug == "unibet" else _book(PIN_1X2, PIN_OU)
            return httpx.Response(200, json=[{
                "fixtureId": "f1", "participant1Id": 35, "participant2Id": 34, "tournamentId": 17, "statusId": 0,
                "startTime": KICKOFF.isoformat().replace("+00:00", "Z"), "bookmakerOdds": {slug: book}}])
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})


def provider(api, c):
    settings = SimpleNamespace(oddspapi_key="key-123", oddspapi_min_interval_hours=12.0, oddspapi_reserve=20,
                               oddspapi_cache_dir=None, oddspapi_usage_path=None, oddspapi_monthly_limit=250)
    p = U.build_provider(c, settings, client=httpx.AsyncClient(transport=httpx.MockTransport(api)))
    p.limiter = None
    return p


async def test_snapshot_stores_both_books_by_league_once_and_spends_one_request_per_book():
    api, c = Api(), cfg()
    p = provider(api, c)
    with session_scope() as s:
        first = await U.snapshot(p, s, c)
    assert first["added"] == 10 and first["unibet_seen"]
    assert first["leagues_found"] == ["E0", "SP1"] and first["leagues_missing"] == []
    odds_calls = [q for path, q in api.calls if path == "odds-by-tournaments"]
    assert sorted(q["bookmaker"] for q in odds_calls) == ["pinnacle", "unibet"]  # 2 leagues = 1 batch per book
    with session_scope() as s:
        again = await U.snapshot(p, s, c)  # within the refresh interval: served from the cache
        rows = s.query(PriceSnapshot).all()
    assert again["added"] == 0 and len(rows) == 10
    assert len([1 for path, _ in api.calls if path == "odds-by-tournaments"]) == 2
    assert {r.league for r in rows} == {"E0"} and {r.bookmaker for r in rows} == {"Unibet", "Pinnacle"}
    assert {r.home_key for r in rows} == {U.canonical_key("Liverpool FC")}


async def test_eleven_leagues_cost_six_requests_per_snapshot():
    p = provider(Api(), cfg(leagues=U.UnibetSettings.model_fields["leagues"].default))
    assert p.planned_calls(len(p.tournaments)) == 6


def test_unknown_league_is_refused():
    with pytest.raises(ValueError):
        U.build_provider(cfg(leagues="E0,XX"), SimpleNamespace(oddspapi_key=""))


# ---- stored-snapshot helpers ---------------------------------------------------------------------
def add(book, market, prices, at, home="Arsenal", away="Chelsea", kickoff=KICKOFF, league_id=17):
    quotes = [OddsQuote(home, away, kickoff, book, market, sel, o, at, league_id)
              for sel, o in zip(U.MARKETS[market], prices)]
    with session_scope() as s:
        return U.store_quotes(s, quotes, cfg(), {17: "E0"})


def snaps():
    with session_scope() as s:
        return U.load_snapshots(s)


def both(at, uni=UNI_1X2, pin=PIN_1X2, **kw):
    add("Unibet", "1X2", uni, at, **kw)
    add("Pinnacle", "1X2", pin, at + timedelta(seconds=40), **kw)


def test_edges_use_pinnacle_fair_price_and_flag_at_threshold():
    both(NOW - timedelta(hours=1))
    add("Unibet", "OU2.5", UNI_OU, NOW - timedelta(hours=1))
    add("Pinnacle", "OU2.5", PIN_OU, NOW - timedelta(hours=1))
    fair = devig(list(PIN_1X2), "shin")
    ev_draw = fair[1] * UNI_1X2[1] - 1
    e = U.edges(snaps(), cfg(min_ev=ev_draw - 1e-9), now=NOW)
    d = e[(e.market == "1X2") & (e.selection == "draw")].iloc[0]
    assert d.fair_prob == pytest.approx(fair[1]) and d.ev == pytest.approx(ev_draw) and d.flag
    assert d.unibet_margin == pytest.approx(sum(1 / o for o in UNI_1X2) - 1)
    assert len(e) == 5 and e.flag.sum() == (e.ev >= ev_draw - 1e-9).sum()
    assert not U.edges(snaps(), cfg(min_ev=ev_draw + 1e-6), now=NOW).query("selection == 'draw'").flag.any()
    assert U.edges(snaps(), cfg(), now=KICKOFF + timedelta(minutes=1)).empty  # kicked off: no bet


def test_edges_skip_stale_or_incomplete_pinnacle_prices():
    add("Unibet", "1X2", UNI_1X2, NOW)
    add("Pinnacle", "1X2", PIN_1X2, NOW - timedelta(hours=5))  # outside UNIBET_MAX_GAP_MINUTES
    assert U.edges(snaps(), cfg(), now=NOW - timedelta(hours=6)).empty
    with session_scope() as s:
        s.add(PriceSnapshot(source="t", kickoff=KICKOFF, home="Arsenal", away="Chelsea", home_key="arsenal",
                            away_key="chelsea", bookmaker="Pinnacle", market="1X2", selection="draw",
                            odds=3.5, captured_at=NOW))  # draw alone: cannot be de-margined
    assert U.edges(snaps().query("bookmaker == 'Unibet' or captured_at == @NOW"), cfg(),
                   now=NOW - timedelta(hours=6)).empty


def test_margin_and_draw_pricing_reports():
    both(NOW - timedelta(hours=30))
    both(NOW - timedelta(hours=6), uni=(2.0, 3.8, 3.6), pin=(2.05, 3.55, 3.95))
    m = U.margin_report(snaps(), cfg())
    uni = m[(m.bookmaker == "Unibet") & (m.market == "1X2")].iloc[0]
    expect = [sum(1 / o for o in UNI_1X2) - 1, sum(1 / o for o in (2.0, 3.8, 3.6)) - 1]
    assert uni.price_sets == 2 and uni.mean_margin == pytest.approx(sum(expect) / 2) and uni.league == "E0"
    d = U.draw_pricing(snaps(), cfg())
    all_row = d[d.league == "ALL"].iloc[0]
    evs = [devig(list(PIN_1X2), "shin")[1] * 3.70 - 1, devig([2.05, 3.55, 3.95], "shin")[1] * 3.8 - 1]
    assert all_row.pairs == 2 and all_row.mean_ev == pytest.approx(sum(evs) / 2)


def test_lag_measures_hours_until_unibet_follows_a_pinnacle_move():
    t0 = NOW - timedelta(hours=48)
    for i, (uni_d, pin_d) in enumerate([(3.7, 3.5), (3.7, 3.2), (3.4, 3.2)]):  # Pinnacle drops at t1
        both(t0 + timedelta(hours=24 * i), uni=(2.05, uni_d, 3.6), pin=(2.1, pin_d, 3.9))
    lag = U.lag_report(snaps(), cfg())
    assert lag["pinnacle_moves"] == 1 and lag["followed"] == 1
    assert lag["median_lag_hours"] == pytest.approx(24 - 40 / 3600, abs=0.01)  # Unibet a day later
    assert lag["snapshot_spacing_hours"] == pytest.approx(24)


def test_draw_hunter_bet_price_is_the_latest_unibet_snapshot_before_the_bet():
    add("Unibet", "1X2", (2.0, 3.6, 3.7), NOW - timedelta(hours=30))
    add("Unibet", "1X2", (2.0, 3.8, 3.7), NOW - timedelta(hours=2))
    with session_scope() as s:
        assert U.unibet_price(s, "Arsenal", "Chelsea", KICKOFF, cfg=cfg(), at=NOW)[0] == 3.8
        assert U.unibet_price(s, "Arsenal", "Chelsea", KICKOFF, cfg=cfg(), at=NOW - timedelta(hours=10))[0] == 3.6
        assert U.unibet_price(s, "Arsenal", "Spurs", KICKOFF, cfg=cfg(), at=NOW) is None


def _matches(**closes):
    row = {"home_key": U.canonical_key("Arsenal"), "away_key": U.canonical_key("Chelsea"),
           "date": pd.Timestamp("2026-12-13"), "finished": True, "fthg": 1.0, "ftag": 1.0}
    row.update(closes)
    return pd.DataFrame([row])


def test_bet_ev_and_clv_against_pinnacle_close_from_football_data():
    both(NOW - timedelta(hours=1))
    with session_scope() as s:
        bet = U.record_bet(s, home="Arsenal", away="Chelsea", kickoff=KICKOFF, market="1X2", selection="draw",
                           odds=3.7, stake=10, placed_at=NOW, cfg=cfg())
        assert bet.ev_at_bet == pytest.approx(devig(list(PIN_1X2), "shin")[1] * 3.7 - 1)
        with pytest.raises(ValueError):
            U.record_bet(s, home="A", away="B", kickoff=KICKOFF, market="1X2", selection="draw", odds=1.0,
                         stake=1, cfg=cfg())
    close = (2.2, 3.3, 3.8)
    with session_scope() as s:
        assert U.settle(s, _matches(pin_close_h=close[0], pin_close_d=close[1], pin_close_a=close[2]), cfg(),
                        now=NOW)["clv"] == 0  # not kicked off yet
        done = U.settle(s, _matches(pin_close_h=close[0], pin_close_d=close[1], pin_close_a=close[2]), cfg(),
                        now=KICKOFF + timedelta(hours=3))
        bet = s.query(UnibetBet).one()
    p_close = devig(list(close), "shin")[1]
    assert done == {"clv": 1, "results": 1, "no_close": 0}
    assert bet.close_source == "football-data" and bet.clv == pytest.approx(3.7 * p_close - 1)
    assert bet.clv == pytest.approx(3.7 / (1 / p_close) - 1)
    assert bet.result == "won" and bet.profit == pytest.approx(27.0)


def test_clv_falls_back_to_last_pinnacle_snapshot_never_to_unibet():
    with session_scope() as s:
        U.record_bet(s, home="Arsenal", away="Chelsea", kickoff=KICKOFF, market="1X2", selection="draw",
                     odds=3.7, stake=10, placed_at=NOW, cfg=cfg())
    add("Unibet", "1X2", UNI_1X2, KICKOFF - timedelta(hours=1))
    with session_scope() as s:
        assert U.settle(s, None, cfg(), now=KICKOFF + timedelta(hours=3))["no_close"] == 1
    add("Pinnacle", "1X2", PIN_1X2, KICKOFF - timedelta(hours=2))
    add("Pinnacle", "1X2", (9.0, 9.0, 9.0), KICKOFF + timedelta(minutes=5))  # after kick-off: ignored
    with session_scope() as s:
        U.settle(s, None, cfg(), now=KICKOFF + timedelta(hours=3))
        bet = s.query(UnibetBet).one()
        report = U.clv_report(s)
    assert bet.close_source == "pinnacle_snapshot"
    assert bet.clv == pytest.approx(3.7 * devig(list(PIN_1X2), "shin")[1] - 1)
    assert report["with_clv"] == 1 and report["by_close_source"] == {"pinnacle_snapshot": 1}


def test_bootstrap_interval_brackets_the_mean():
    lo, hi = U.bootstrap_ci([0.1, -0.05, 0.02, 0.08, -0.01, 0.04])
    assert lo < 0.03 < hi
    assert all(map(lambda v: v != v, U.bootstrap_ci([0.1])))  # one bet: no interval


def test_migration_creates_unibet_tables(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect

    url = f"sqlite:///{tmp_path / 'm.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    from football_hunter.config import get_settings
    get_settings.cache_clear()
    command.upgrade(Config("alembic.ini"), "head")
    tables = inspect(create_engine(url)).get_table_names()
    assert {"price_snapshots", "unibet_bets"} <= set(tables)
    command.downgrade(Config("alembic.ini"), "0011")
    assert "price_snapshots" not in inspect(create_engine(url)).get_table_names()
