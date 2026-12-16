"""Unibet edge: Unibet NL prices against Pinnacle's margin-free price.

    python -m football_hunter.unibet_edge snapshot     # fetch Unibet + Pinnacle via OddsPapi, store
    python -m football_hunter.unibet_edge scan [--all] # EV of every stored Unibet price, flags >= UNIBET_MIN_EV
    python -m football_hunter.unibet_edge report       # Unibet margin, draw pricing, lag after Pinnacle moves
    python -m football_hunter.unibet_edge bet ...      # record a bet placed at Unibet NL
    python -m football_hunter.unibet_edge settle       # CLV (and result) of past bets against Pinnacle's close
    python -m football_hunter.unibet_edge bookmakers   # OddsPapi bookmaker slugs (1 request, cached a week)

Rules (football-quant skill):
* Prices come only from the OddsPapi API, through ``data/oddspapi.py``: its disk cache, its persistent
  monthly budget (free plan 250 requests) and its reserve guard. unibet.nl itself is never fetched.
* The fair price is Pinnacle de-margined (section 2, Shin by default); EV = p_fair * unibet_odds - 1.
* CLV = odds_taken * p_fair_close - 1 = odds_taken / fair_closing_odds - 1, where the close is Pinnacle's
  (football-data.co.uk PSC*/PC* columns, else the last stored Pinnacle snapshot before kick-off, which
  is labelled as such). A Unibet price is never used as the close.
* Every mean of CLV or ROI comes with its count and a bootstrap 95% interval.

Settings (environment or .env, prefix UNIBET_): BOOKMAKER (OddsPapi slug for Unibet NL, default
"unibet": confirm it with the ``bookmakers`` command), PINNACLE, LEAGUES, MIN_EV, DEVIG, MAX_GAP_MINUTES.
"""
from __future__ import annotations

import argparse
import asyncio
import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select

from football_hunter.core.devig import devig
from football_hunter.core.stats import bootstrap_ci as _bootstrap
from football_hunter.data.oddspapi import BOOKMAKER_NAMES, WEEK, OddsPapi
from football_hunter.data.teams import canonical_key
from football_hunter.db.models import PriceSnapshot, UnibetBet

MARKETS: dict[str, tuple[str, ...]] = {"1X2": ("home", "draw", "away"), "OU2.5": ("over", "under")}
# football-data.co.uk league code -> OddsPapi "category/slug". The first five are the loader's own
# defaults; the other six are unverified until a key lets ``snapshot`` confirm them (a slug OddsPapi
# does not know is reported as missing, never guessed at).
LEAGUE_TOURNAMENTS = {
    "E0": "england/premier-league", "SP1": "spain/laliga", "D1": "germany/bundesliga",
    "I1": "italy/serie-a", "F1": "france/ligue-1",
    "E1": "england/championship", "N1": "netherlands/eredivisie", "P1": "portugal/liga-portugal",
    "SP2": "spain/laliga-2", "I2": "italy/serie-b", "F2": "france/ligue-2",
}
TOURNAMENT_LEAGUE = {v: k for k, v in LEAGUE_TOURNAMENTS.items()}
PIN_CLOSE = {"1X2": ("pin_close_h", "pin_close_d", "pin_close_a"),
             "OU2.5": ("pin_close_over", "pin_close_under")}
MATCH = ["home_key", "away_key", "kickoff"]


class UnibetSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="UNIBET_", env_file=".env", extra="ignore")

    bookmaker: str = "unibet"
    pinnacle: str = "pinnacle"
    leagues: str = ",".join(LEAGUE_TOURNAMENTS)
    min_ev: float = 0.03
    devig: str = "shin"
    max_gap_minutes: float = 120.0

    @property
    def league_list(self) -> list[str]:
        return [x.strip().upper() for x in self.leagues.split(",") if x.strip()]

    @property
    def unibet_name(self) -> str:
        return BOOKMAKER_NAMES.get(self.bookmaker, self.bookmaker)

    @property
    def pinnacle_name(self) -> str:
        return BOOKMAKER_NAMES.get(self.pinnacle, self.pinnacle)


def _utc(dt: datetime) -> datetime:
    """SQLite hands back naive datetimes; everything here is UTC."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _margin(odds) -> float:
    return float(sum(1.0 / o for o in odds) - 1.0)


# ---- fetching and storing ----------------------------------------------------------------------
def build_provider(cfg: UnibetSettings, settings=None, **kw) -> OddsPapi:
    """The app's OddsPapi loader, limited to Unibet NL + Pinnacle and the configured leagues.

    It shares the app's cache directory and monthly usage file, so this module and the app's own
    OddsPapi refresh draw on one budget. With 11 leagues one snapshot costs 6 requests
    (ceil(11/5) = 3 per bookmaker); league/market/team lookups are cached for a week."""
    if settings is None:
        from football_hunter.config import get_settings
        settings = get_settings()
    unknown = [lg for lg in cfg.league_list if lg not in LEAGUE_TOURNAMENTS]
    if unknown:
        raise ValueError(f"no OddsPapi tournament known for {unknown}")
    return OddsPapi(getattr(settings, "oddspapi_key", ""), bookmakers=f"{cfg.bookmaker},{cfg.pinnacle}",
                    tournaments=",".join(LEAGUE_TOURNAMENTS[lg] for lg in cfg.league_list),
                    min_interval_hours=float(getattr(settings, "oddspapi_min_interval_hours", 12.0)),
                    reserve=int(getattr(settings, "oddspapi_reserve", 20)),
                    cache_dir=getattr(settings, "oddspapi_cache_dir", None) or None,
                    usage_path=getattr(settings, "oddspapi_usage_path", None) or None,
                    monthly_limit=int(getattr(settings, "oddspapi_monthly_limit", 250)), **kw)


def store_quotes(session, quotes, cfg: UnibetSettings, league_of: dict[int, str] | None = None) -> int:
    """Add the Unibet and Pinnacle 1X2 / O-U 2.5 quotes as snapshots; returns rows added.
    Re-storing the same fetch (a cached payload keeps its fetch time) adds nothing."""
    books = {cfg.unibet_name, cfg.pinnacle_name}
    rows = []
    for q in quotes:
        if q.bookmaker not in books or q.selection not in MARKETS.get(q.market, ()):
            continue
        captured = _utc(q.captured_at or datetime.now(timezone.utc))
        rows.append(dict(source="oddspapi", league=(league_of or {}).get(q.tournament_id),
                         tournament_id=q.tournament_id, kickoff=_utc(q.kickoff), home=q.home, away=q.away,
                         home_key=canonical_key(q.home), away_key=canonical_key(q.away), bookmaker=q.bookmaker,
                         market=q.market, selection=q.selection, odds=float(q.odds), captured_at=captured))
    if not rows:
        return 0
    def ident(r):
        return (r["bookmaker"], r["market"], r["selection"], r["home_key"], r["away_key"],
                _utc(r["kickoff"]), _utc(r["captured_at"]))
    times = {r["captured_at"] for r in rows}
    seen = {ident(dict(bookmaker=s.bookmaker, market=s.market, selection=s.selection, home_key=s.home_key,
                       away_key=s.away_key, kickoff=s.kickoff, captured_at=s.captured_at))
            for s in session.scalars(select(PriceSnapshot).where(PriceSnapshot.captured_at.in_(times)))}
    added = 0
    for r in rows:
        if ident(r) not in seen:
            seen.add(ident(r))
            session.add(PriceSnapshot(**r))
            added += 1
    return added


async def snapshot(provider: OddsPapi, session, cfg: UnibetSettings) -> dict:
    quotes = await provider.odds()
    league_of = {tid: TOURNAMENT_LEAGUE.get(key) for tid, key in provider.tournament_keys.items()}
    found = {lg for lg in league_of.values() if lg}
    added = store_quotes(session, quotes, cfg, league_of)
    books = {q.bookmaker for q in quotes}
    return {"added": added, "quotes": len(quotes), "leagues_found": sorted(found),
            "leagues_missing": sorted(set(cfg.league_list) - found),
            "bookmakers_seen": sorted(books), "unibet_seen": cfg.unibet_name in books,
            "requests_remaining": provider.remaining}


def load_snapshots(session, since: datetime | None = None) -> pd.DataFrame:
    stmt = select(PriceSnapshot)
    if since is not None:
        stmt = stmt.where(PriceSnapshot.captured_at >= since)
    rows = [{c: getattr(s, c) for c in ("league", "kickoff", "home", "away", "home_key", "away_key",
                                        "bookmaker", "market", "selection", "odds", "captured_at")}
            for s in session.scalars(stmt)]
    cols = ["league", "kickoff", "home", "away", "home_key", "away_key", "bookmaker", "market",
            "selection", "odds", "captured_at"]
    df = pd.DataFrame(rows, columns=cols)
    for c in ("kickoff", "captured_at"):
        df[c] = pd.to_datetime(df[c], utc=True)
    return df


# ---- pricing -------------------------------------------------------------------------------------
def _books(df: pd.DataFrame, cfg: UnibetSettings) -> pd.DataFrame:
    """One row per (match, market, bookmaker, capture) with the full selection set, else dropped."""
    out = []
    for (hk, ak, ko, mk, bk, cap), g in df.groupby(MATCH + ["market", "bookmaker", "captured_at"]):
        sels = MARKETS.get(mk)
        prices = dict(zip(g.selection, g.odds))
        if not sels or any(s not in prices for s in sels):
            continue
        first = g.iloc[0]
        out.append({"home_key": hk, "away_key": ak, "kickoff": ko, "market": mk, "bookmaker": bk,
                    "captured_at": cap, "league": first.league, "home": first.home, "away": first.away,
                    "odds": tuple(prices[s] for s in sels)})
    return pd.DataFrame(out, columns=MATCH + ["market", "bookmaker", "captured_at", "league", "home", "away",
                                              "odds"])


def _pairs(df: pd.DataFrame, cfg: UnibetSettings) -> pd.DataFrame:
    """Each complete Unibet price set joined to the nearest complete Pinnacle set of the same match and
    market taken within UNIBET_MAX_GAP_MINUTES (normally the same snapshot run)."""
    books = _books(df, cfg)
    uni = books[books.bookmaker == cfg.unibet_name].rename(columns={"odds": "uni_odds", "captured_at": "uni_at"})
    pin = books[books.bookmaker == cfg.pinnacle_name][MATCH + ["market", "captured_at", "odds"]].rename(
        columns={"odds": "pin_odds", "captured_at": "pin_at"})
    if uni.empty or pin.empty:
        return pd.DataFrame()
    uni = uni.sort_values("uni_at").drop(columns="bookmaker")
    pin = pin.sort_values("pin_at")
    m = pd.merge_asof(uni, pin, left_on="uni_at", right_on="pin_at", by=MATCH + ["market"],
                      tolerance=pd.Timedelta(minutes=cfg.max_gap_minutes), direction="nearest")
    return m.dropna(subset=["pin_odds"]).reset_index(drop=True)


def edges(df: pd.DataFrame, cfg: UnibetSettings, now: datetime | None = None) -> pd.DataFrame:
    """EV of the latest Unibet price of every upcoming match against Pinnacle's fair price."""
    now = pd.Timestamp(now or datetime.now(timezone.utc))
    cols = ["league", "kickoff", "home", "away", "market", "selection", "unibet_odds", "fair_prob", "fair_odds",
            "ev", "flag", "unibet_margin", "pinnacle_margin", "unibet_at", "pinnacle_at"]
    if df.empty:
        return pd.DataFrame(columns=cols)
    p = _pairs(df[df.kickoff > now], cfg)
    if p.empty:
        return pd.DataFrame(columns=cols)
    p = p.sort_values("uni_at").groupby(MATCH + ["market"]).tail(1)
    out = []
    for r in p.itertuples():
        fair = devig(list(r.pin_odds), cfg.devig)
        for sel, q, pf in zip(MARKETS[r.market], r.uni_odds, fair):
            ev = pf * q - 1
            out.append({"league": r.league, "kickoff": r.kickoff, "home": r.home, "away": r.away,
                        "market": r.market, "selection": sel, "unibet_odds": q, "fair_prob": pf,
                        "fair_odds": 1 / pf, "ev": ev, "flag": ev >= cfg.min_ev,
                        "unibet_margin": _margin(r.uni_odds), "pinnacle_margin": _margin(r.pin_odds),
                        "unibet_at": r.uni_at, "pinnacle_at": r.pin_at})
    return pd.DataFrame(out, columns=cols).sort_values("ev", ascending=False).reset_index(drop=True)


def unibet_price(session, home: str, away: str, kickoff: datetime, market: str = "1X2",
                 selection: str = "draw", at: datetime | None = None,
                 cfg: UnibetSettings | None = None) -> tuple[float, datetime] | None:
    """The Unibet NL price Draw Hunter bets at: the latest stored Unibet snapshot taken at or before
    ``at`` (default now) for this match. None when Unibet has not been seen for it."""
    cfg = cfg or UnibetSettings()
    at = _utc(at or datetime.now(timezone.utc))
    row = session.scalars(
        select(PriceSnapshot).where(PriceSnapshot.bookmaker == cfg.unibet_name,
                                    PriceSnapshot.home_key == canonical_key(home),
                                    PriceSnapshot.away_key == canonical_key(away),
                                    PriceSnapshot.kickoff == _utc(kickoff), PriceSnapshot.market == market,
                                    PriceSnapshot.selection == selection, PriceSnapshot.captured_at <= at)
        .order_by(PriceSnapshot.captured_at.desc()).limit(1)).first()
    return (row.odds, _utc(row.captured_at)) if row else None


# ---- studying Unibet's pricing -------------------------------------------------------------------
def margin_report(df: pd.DataFrame, cfg: UnibetSettings) -> pd.DataFrame:
    """Bookmaker margin (overround) per league, market and bookmaker over every complete price set."""
    b = _books(df, cfg)
    if b.empty:
        return pd.DataFrame(columns=["league", "market", "bookmaker", "price_sets", "mean_margin",
                                     "median_margin"])
    b["margin"] = b.odds.map(_margin)
    b["league"] = b.league.fillna("?")
    g = b.groupby(["league", "market", "bookmaker"]).margin
    return pd.DataFrame({"price_sets": g.size(), "mean_margin": g.mean(),
                         "median_margin": g.median()}).reset_index()


def draw_pricing(df: pd.DataFrame, cfg: UnibetSettings) -> pd.DataFrame:
    """Unibet's draw price against Pinnacle's fair draw probability, per league, over every paired
    snapshot: mean fair probability, Unibet's implied probability, the mean EV of backing the draw at
    Unibet, and how often that EV was positive. A diagnostic of pricing, not a backtest."""
    p = _pairs(df[df.market == "1X2"], cfg) if not df.empty else pd.DataFrame()
    cols = ["league", "pairs", "fair_draw_prob", "unibet_implied", "unibet_draw_odds", "fair_draw_odds",
            "mean_ev", "share_ev_positive"]
    if p.empty:
        return pd.DataFrame(columns=cols)
    p["fair"] = [devig(list(o), cfg.devig)[1] for o in p.pin_odds]
    p["q"] = [o[1] for o in p.uni_odds]
    p["ev"] = p.fair * p.q - 1
    p["league"] = p.league.fillna("?")
    rows = []
    for lg, g in list(p.groupby("league")) + [("ALL", p)]:
        rows.append({"league": lg, "pairs": len(g), "fair_draw_prob": g.fair.mean(),
                     "unibet_implied": (1 / g.q).mean(), "unibet_draw_odds": g.q.mean(),
                     "fair_draw_odds": (1 / g.fair).mean(), "mean_ev": g.ev.mean(),
                     "share_ev_positive": (g.ev > 0).mean()})
    return pd.DataFrame(rows, columns=cols)


def lag_report(df: pd.DataFrame, cfg: UnibetSettings, move: float = 0.03) -> dict:
    """How Unibet follows Pinnacle. A Pinnacle move is a change of at least ``move`` (relative odds)
    between two consecutive Pinnacle snapshots of one selection; Unibet follows when its price for that
    selection moves the same way by at least half as much. Lag = first such Unibet capture minus the
    capture that showed the Pinnacle move (0 when both moved by the same snapshot). The answer is only
    as fine as the snapshot spacing, which is reported with it."""
    out = {"pinnacle_moves": 0, "followed": 0, "share_followed": float("nan"), "median_lag_hours": float("nan"),
           "lags_hours": [], "snapshot_spacing_hours": float("nan")}
    if df.empty:
        return out
    pin = df[df.bookmaker == cfg.pinnacle_name].sort_values("captured_at")
    uni = df[df.bookmaker == cfg.unibet_name].sort_values("captured_at")
    gaps = pin.groupby(MATCH + ["market", "selection"]).captured_at.diff().dropna()
    if not gaps.empty:
        out["snapshot_spacing_hours"] = gaps.dt.total_seconds().median() / 3600
    tol = pd.Timedelta(minutes=cfg.max_gap_minutes)
    ukeys = {k: g for k, g in uni.groupby(MATCH + ["market", "selection"])}
    lags = []
    for key, g in pin.groupby(MATCH + ["market", "selection"]):
        u = ukeys.get(key)
        if u is None or len(g) < 2:
            continue
        o, t = g.odds.to_numpy(), g.captured_at.to_numpy()
        for i in range(1, len(g)):
            change = o[i] / o[i - 1] - 1
            if abs(change) < move:
                continue
            out["pinnacle_moves"] += 1
            before = u[u.captured_at <= pd.Timestamp(t[i - 1]) + tol]
            if before.empty:
                continue
            base = before.odds.iloc[-1]
            after = u[u.captured_at >= pd.Timestamp(t[i]) - tol]
            hit = after[np.sign(after.odds / base - 1) == np.sign(change)]
            hit = hit[(hit.odds / base - 1).abs() >= abs(change) / 2]
            if not hit.empty:
                lags.append(max(0.0, (hit.captured_at.iloc[0] - pd.Timestamp(t[i])).total_seconds() / 3600))
    out["followed"] = len(lags)
    out["lags_hours"] = lags
    if out["pinnacle_moves"]:
        out["share_followed"] = len(lags) / out["pinnacle_moves"]
    if lags:
        out["median_lag_hours"] = float(np.median(lags))
    return out


# ---- bets and closing-line value -----------------------------------------------------------------
def _fair_from_snapshots(session, cfg, home_key, away_key, kickoff, market, before) -> tuple[list, datetime] | None:
    """Fair probabilities from the latest complete Pinnacle price set captured at or before ``before``."""
    snaps = session.scalars(
        select(PriceSnapshot).where(PriceSnapshot.bookmaker == cfg.pinnacle_name,
                                    PriceSnapshot.home_key == home_key, PriceSnapshot.away_key == away_key,
                                    PriceSnapshot.kickoff == _utc(kickoff), PriceSnapshot.market == market,
                                    PriceSnapshot.captured_at <= _utc(before))
        .order_by(PriceSnapshot.captured_at.desc())).all()
    by_time: dict[datetime, dict[str, float]] = {}
    for s in snaps:
        by_time.setdefault(_utc(s.captured_at), {})[s.selection] = s.odds
    for t in sorted(by_time, reverse=True):
        prices = by_time[t]
        if all(sel in prices for sel in MARKETS[market]):
            return devig([prices[sel] for sel in MARKETS[market]], cfg.devig), t
    return None


def record_bet(session, *, home: str, away: str, kickoff: datetime, market: str, selection: str,
               odds: float, stake: float, league: str | None = None, placed_at: datetime | None = None,
               cfg: UnibetSettings | None = None) -> UnibetBet:
    cfg = cfg or UnibetSettings()
    if selection not in MARKETS.get(market, ()):
        raise ValueError(f"unknown market/selection {market}/{selection}")
    if not odds > 1 or not stake > 0:
        raise ValueError("odds must be > 1 and stake > 0")
    placed_at = _utc(placed_at or datetime.now(timezone.utc))
    bet = UnibetBet(placed_at=placed_at, league=league, kickoff=_utc(kickoff), home=home, away=away,
                    home_key=canonical_key(home), away_key=canonical_key(away), market=market,
                    selection=selection, odds_taken=float(odds), stake=float(stake))
    fair = _fair_from_snapshots(session, cfg, bet.home_key, bet.away_key, bet.kickoff, market, placed_at)
    if fair:
        p = fair[0][MARKETS[market].index(selection)]
        bet.fair_prob_at_bet, bet.ev_at_bet = p, p * bet.odds_taken - 1
    session.add(bet)
    session.flush()
    return bet


def _won(market: str, selection: str, hg: float, ag: float) -> bool:
    if market == "1X2":
        return {"home": hg > ag, "draw": hg == ag, "away": hg < ag}[selection]
    return (hg + ag > 2.5) if selection == "over" else (hg + ag < 2.5)


def _match_row(matches: pd.DataFrame | None, bet: UnibetBet):
    if matches is None or matches.empty:
        return None
    day = pd.Timestamp(_utc(bet.kickoff)).tz_convert("Europe/London").normalize().tz_localize(None)
    m = matches[(matches.home_key == bet.home_key) & (matches.away_key == bet.away_key)]
    m = m[(m.date - day).abs() <= pd.Timedelta(days=1)]
    return m.iloc[0] if len(m) else None


def settle(session, matches: pd.DataFrame | None, cfg: UnibetSettings | None = None,
           now: datetime | None = None) -> dict:
    """Fill closing-line value, and result/profit when the score is known, for bets past kick-off.
    The close is Pinnacle's from football-data.co.uk; failing that, the last stored Pinnacle snapshot
    before kick-off (close_source "pinnacle_snapshot", which may be hours before the real close)."""
    cfg = cfg or UnibetSettings()
    now = _utc(now or datetime.now(timezone.utc))
    done = {"clv": 0, "results": 0, "no_close": 0}
    for bet in session.scalars(select(UnibetBet)):
        if _utc(bet.kickoff) > now:
            continue
        row = _match_row(matches, bet)
        idx = MARKETS[bet.market].index(bet.selection)
        if bet.clv is None:
            fair, source = None, None
            if row is not None:
                closes = [row.get(c) for c in PIN_CLOSE[bet.market]]
                if all(isinstance(c, (int, float)) and not math.isnan(c) and c > 1 for c in closes):
                    fair, source = devig([float(c) for c in closes], cfg.devig), "football-data"
            if fair is None:
                snap = _fair_from_snapshots(session, cfg, bet.home_key, bet.away_key, bet.kickoff, bet.market,
                                            bet.kickoff)
                if snap:
                    fair, source = snap[0], "pinnacle_snapshot"
            if fair is None:
                done["no_close"] += 1
            else:
                bet.fair_close_prob = fair[idx]
                bet.close_source = source
                bet.clv = bet.odds_taken * bet.fair_close_prob - 1
                done["clv"] += 1
        if bet.result is None and row is not None and bool(row.get("finished")):
            won = _won(bet.market, bet.selection, float(row.fthg), float(row.ftag))
            bet.result = "won" if won else "lost"
            bet.profit = bet.stake * (bet.odds_taken - 1) if won else -bet.stake
            done["results"] += 1
    return done


def bootstrap_ci(values, n: int = 10_000, seed: int = 0) -> tuple[float, float]:
    ci = _bootstrap(values, n=n, seed=seed)
    return ci if ci is not None else (float("nan"), float("nan"))


def clv_report(session) -> dict:
    bets = list(session.scalars(select(UnibetBet)))
    clv = [b.clv for b in bets if b.clv is not None]
    settled = [b for b in bets if b.profit is not None]
    roi = [b.profit / b.stake for b in settled]
    return {"bets": len(bets), "with_clv": len(clv),
            "mean_clv": float(np.mean(clv)) if clv else float("nan"), "clv_ci95": bootstrap_ci(clv),
            "share_clv_positive": float(np.mean([c > 0 for c in clv])) if clv else float("nan"),
            "by_close_source": pd.Series([b.close_source for b in bets if b.clv is not None]).value_counts().to_dict(),
            "settled": len(settled), "roi": float(np.mean(roi)) if roi else float("nan"),
            "roi_ci95": bootstrap_ci(roi)}


# ---- command line --------------------------------------------------------------------------------
def _print(df: pd.DataFrame) -> None:
    with pd.option_context("display.max_rows", 200, "display.width", 200, "display.float_format", "{:.3f}".format):
        print(df.to_string(index=False) if not df.empty else "(nothing yet)")


async def _bookmakers(cfg: UnibetSettings) -> None:
    p = build_provider(cfg)
    if not p.api_key:
        raise SystemExit("ODDSPAPI_KEY is not set")
    rows = await p._call("bookmakers", {"language": "en"}, ttl=WEEK)
    for r in rows if isinstance(rows, list) else []:
        slug = str(r.get("slug") or r.get("bookmakerSlug") or "")
        if "unibet" in slug.lower() or "pinnacle" in slug.lower():
            print(slug, "-", r.get("name") or r.get("bookmakerName") or "")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m football_hunter.unibet_edge")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("snapshot")
    s = sub.add_parser("scan")
    s.add_argument("--all", action="store_true", help="show every price, not only flagged ones")
    sub.add_parser("report")
    b = sub.add_parser("bet")
    for a in ("home", "away", "market", "selection"):
        b.add_argument(f"--{a}", required=True)
    b.add_argument("--kickoff", required=True, help="UTC, e.g. 2026-12-13T15:00")
    b.add_argument("--odds", type=float, required=True)
    b.add_argument("--stake", type=float, required=True)
    b.add_argument("--league")
    st = sub.add_parser("settle")
    st.add_argument("--seasons", default="2627", help="football-data.co.uk seasons to read closes from")
    sub.add_parser("bookmakers")
    a = ap.parse_args(argv)
    cfg = UnibetSettings()
    from football_hunter.db.session import session_scope

    if a.cmd == "bookmakers":
        asyncio.run(_bookmakers(cfg))
        return
    if a.cmd == "snapshot":
        provider = build_provider(cfg)
        if not provider.configured:
            raise SystemExit("ODDSPAPI_KEY is not set: nothing fetched")
        with session_scope() as session:
            print(asyncio.run(snapshot(provider, session, cfg)))
        return
    with session_scope() as session:
        if a.cmd == "scan":
            e = edges(load_snapshots(session), cfg)
            _print(e if a.all else e[e.flag])
        elif a.cmd == "report":
            df = load_snapshots(session)
            print("Unibet vs Pinnacle margin:")
            _print(margin_report(df, cfg))
            print("\nDraw pricing (Unibet draw vs Pinnacle fair):")
            _print(draw_pricing(df, cfg))
            lag = lag_report(df, cfg)
            lag.pop("lags_hours")
            print("\nLag after Pinnacle moves:", lag)
        elif a.cmd == "bet":
            kickoff = datetime.fromisoformat(a.kickoff)
            bet = record_bet(session, home=a.home, away=a.away, kickoff=kickoff, market=a.market,
                             selection=a.selection, odds=a.odds, stake=a.stake, league=a.league, cfg=cfg)
            print(f"bet {bet.id} recorded; EV at bet vs Pinnacle fair: "
                  f"{'unknown (no Pinnacle snapshot yet)' if bet.ev_at_bet is None else f'{bet.ev_at_bet:+.2%}'}")
        elif a.cmd == "settle":
            from football.sources import football_data_uk as UK
            matches, errors = UK.load_matches(cfg.league_list, [x.strip() for x in a.seasons.split(",")])
            print(settle(session, matches, cfg), "errors:", errors)
            print(clv_report(session))


if __name__ == "__main__":
    main()
