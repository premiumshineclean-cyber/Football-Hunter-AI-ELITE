"""Betting-market intelligence: what the bookmaker market as a whole believes.

All inputs are real quotes stored from configured sources. Nothing is interpolated:
a market without a complete set of outcomes from a bookmaker is ignored for that
bookmaker rather than normalised as if missing outcomes did not exist.

Main outputs per fixture and market:

* fair (no-vig) probabilities per bookmaker using Shin's method, which corrects the
  favourite-longshot bias better than proportional normalisation;
* a weighted consensus where sharp books (Pinnacle, exchanges) carry more weight;
* the sharp line on its own when a sharp book is present;
* the best purchasable price per selection and its bookmaker;
* dispersion between books (agreement of the market);
* theoretical arbitrage (sum of best inverse prices below 1);
* line movement from opening to current prices (steam / drift).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import pstdev
from typing import Any

from football_hunter.analytics.odds import remove_margin  # noqa: F401  (kept for importers)
import importlib
_devig = importlib.import_module("football_hunter.core.devig")

# Books whose prices are widely treated as the most efficient reference line.
SHARP_MARKERS = ("pinnacle", "pinnfeed", "betfair exchange", "betfair ex", "matchbook", "sbobet", "singbet",
                 "circa", "betcris", "smarkets", "bookmaker.eu")
# Aggregated columns from data feeds: informative, but nobody can bet "the average".
SYNTHETIC_BOOKS = frozenset({"Market Max", "Market Average"})
CONSENSUS_ONLY_BOOKS = frozenset({"Market Average"})
SHARP_WEIGHT = 3.0
AVERAGE_WEIGHT = 1.5
STEAM_THRESHOLD = 0.03  # 3 percentage points of no-vig probability


@dataclass(frozen=True)
class Quote:
    bookmaker: str
    market: str
    selection: str
    odds: float
    captured_at: datetime
    is_opening: bool = False


def is_sharp(bookmaker: str) -> bool:
    name = (bookmaker or "").casefold()
    return any(marker in name for marker in SHARP_MARKERS)


def required_selections(market: str) -> tuple[str, ...] | None:
    if market == "1X2":
        return ("home", "draw", "away")
    if market == "BTTS":
        return ("yes", "no")
    if market == "DNB":
        return ("home", "away")
    if market.startswith("OU"):
        return ("over", "under")
    return None


def shin_probabilities(odds: list[float]) -> tuple[list[float], float]:
    """Shin (1993) implied probabilities and the estimated insider share ``z``
    (delegates to football_hunter.core.devig)."""
    if len(odds) < 2 or any(o <= 1.0 for o in odds):
        raise ValueError("need at least two decimal odds > 1")
    return _devig.shin_with_z(list(odds))


def devig(odds: list[float], method: str = "shin") -> list[float]:
    return _devig.devig(list(odds), method)


def _logit(p: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def _expit(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def weighted_logit_mean(values: list[tuple[float, float]]) -> float | None:
    """Weighted mean in log-odds space; robust to extreme probabilities."""
    total = sum(w for _, w in values if w > 0)
    if not total:
        return None
    return _expit(sum(_logit(p) * w for p, w in values if w > 0) / total)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _age_hours(value: datetime, now: datetime) -> float:
    return max(0.0, (now - _aware(value)).total_seconds() / 3600)


def analyze_market(quotes: list[Quote], now: datetime | None = None, max_age_hours: float = 24.0,
                   method: str = "shin") -> dict:
    """Aggregate bookmaker quotes for one fixture.

    Returns ``{"markets": {market: {...}}, "books": [...], "quality": 0-100}``.
    Only quotes younger than ``max_age_hours`` count towards current prices.
    """
    now = _aware(now or datetime.now(timezone.utc))
    latest: dict[tuple[str, str, str], Quote] = {}
    opening: dict[tuple[str, str, str], Quote] = {}
    for quote in sorted(quotes, key=lambda q: _aware(q.captured_at)):
        if quote.odds is None or quote.odds <= 1.0:
            continue
        key = (quote.bookmaker, quote.market, quote.selection)
        opening.setdefault(key, quote)  # quotes are time-ordered: the first one is the opening price
        latest[key] = quote

    by_market: dict[str, dict[str, dict[str, Quote]]] = {}
    for (book, market, selection), quote in latest.items():
        by_market.setdefault(market, {}).setdefault(book, {})[selection] = quote

    markets: dict[str, dict] = {}
    books_seen: set[str] = set()
    sharp_seen = False
    freshest: float | None = None
    for market, books in by_market.items():
        required = required_selections(market)
        if required is None:
            continue
        book_rows: dict[str, dict[str, Any]] = {}
        for book, book_quotes in books.items():
            fresh = {sel: q for sel, q in book_quotes.items() if _age_hours(q.captured_at, now) <= max_age_hours}
            if any(sel not in fresh for sel in required):
                continue
            prices = [float(fresh[sel].odds) for sel in required]
            if book == "Market Max":
                book_rows[book] = {"odds": dict(zip(required, prices)), "overround": sum(1 / p for p in prices) - 1,
                                   "fair": None, "sharp": False, "synthetic": True,
                                   "age_hours": min(_age_hours(fresh[s].captured_at, now) for s in required)}
                continue
            try:
                fair = devig(prices, method)
            except ValueError:
                continue
            age = min(_age_hours(fresh[sel].captured_at, now) for sel in required)
            freshest = age if freshest is None else min(freshest, age)
            book_rows[book] = {
                "odds": dict(zip(required, prices)),
                "overround": sum(1 / p for p in prices) - 1,
                "fair": dict(zip(required, fair)),
                "sharp": is_sharp(book),
                "synthetic": book in SYNTHETIC_BOOKS,
                "age_hours": age,
            }
        real_books = {b: r for b, r in book_rows.items() if r["fair"] is not None}
        if not real_books:
            continue
        books_seen.update(b for b in real_books if b not in SYNTHETIC_BOOKS)
        selections: dict[str, dict[str, Any]] = {}
        for sel in required:
            weighted = []
            for book, row in real_books.items():
                weight = SHARP_WEIGHT if row["sharp"] else AVERAGE_WEIGHT if book in CONSENSUS_ONLY_BOOKS else 1.0
                weighted.append((row["fair"][sel], weight))
            sharp_values = [row["fair"][sel] for row in real_books.values() if row["sharp"]]
            fair_values = [row["fair"][sel] for row in real_books.values()]
            purchasable = [(row["odds"][sel], book) for book, row in book_rows.items() if not row["synthetic"]]
            best_odds, best_book = max(purchasable) if purchasable else (None, None)
            consensus = weighted_logit_mean(weighted)
            sharp = sum(sharp_values) / len(sharp_values) if sharp_values else None
            reference = sharp if sharp is not None else consensus
            selections[sel] = {
                "consensus": consensus,
                "sharp": sharp,
                "best_odds": best_odds,
                "best_book": best_book,
                "max_odds": (book_rows["Market Max"]["odds"][sel] if "Market Max" in book_rows else None),
                "fair_odds": 1 / reference if reference else None,
                "dispersion": pstdev(fair_values) if len(fair_values) >= 2 else None,
                "ev_vs_consensus": best_odds * consensus - 1 if best_odds and consensus else None,
                "ev_vs_sharp": best_odds * sharp - 1 if best_odds and sharp else None,
                "movement": _movement(opening, latest, market, sel, required, method),
            }
        if any(row["sharp"] for row in real_books.values()):
            sharp_seen = True
        best_prices = [selections[sel]["best_odds"] for sel in required]
        arbitrage = None
        if all(best_prices):
            inverse = sum(1 / price for price in best_prices)
            if inverse < 1:
                arbitrage = {
                    "profit": 1 / inverse - 1,
                    "stakes": {sel: (1 / selections[sel]["best_odds"]) / inverse for sel in required},
                    "books": {sel: selections[sel]["best_book"] for sel in required},
                }
        purchasable_rows = [r for r in book_rows.values() if not r["synthetic"]]
        markets[market] = {
            "selections": selections,
            "books": book_rows,
            "n_books": len([b for b in real_books if b not in SYNTHETIC_BOOKS]),
            "has_sharp": any(r["sharp"] for r in real_books.values()),
            "lowest_overround": min((r["overround"] for r in purchasable_rows), default=None),
            "arbitrage": arbitrage,
        }

    quality = market_quality(len(books_seen), sharp_seen, freshest, markets)
    return {"markets": markets, "books": sorted(books_seen), "quality": quality, "freshest_hours": freshest}


def _movement(opening, latest, market, selection, required, method) -> dict | None:
    """Change of no-vig probability from opening to current; sharp books weigh more (they move first)."""
    deltas: list[tuple[float, float]] = []
    price_changes: list[float] = []
    books = {book for (book, m, _sel) in latest if m == market and book not in SYNTHETIC_BOOKS}
    for book in books:
        try:
            open_prices = [float(opening[(book, market, sel)].odds) for sel in required]
            now_prices = [float(latest[(book, market, sel)].odds) for sel in required]
        except KeyError:
            continue
        weight = SHARP_WEIGHT if is_sharp(book) else 1.0
        if open_prices == now_prices:
            deltas.append((0.0, weight))
            price_changes.append(0.0)
            continue
        try:
            before = dict(zip(required, devig(open_prices, method)))[selection]
            after = dict(zip(required, devig(now_prices, method)))[selection]
        except ValueError:
            continue
        deltas.append((after - before, weight))
        idx = required.index(selection)
        price_changes.append(now_prices[idx] / open_prices[idx] - 1)
    if not deltas:
        return None
    delta = sum(d * w for d, w in deltas) / sum(w for _, w in deltas)
    moved = [c for c in price_changes if c]
    direction = "steam" if delta >= STEAM_THRESHOLD else "drift" if delta <= -STEAM_THRESHOLD else "stable"
    return {"probability_delta": delta, "price_change": sum(moved) / len(moved) if moved else 0.0,
            "books": len(deltas), "moved_books": len(moved), "direction": direction}


def market_quality(n_books: int, has_sharp: bool, freshest_hours: float | None, markets: dict) -> int:
    """0-100 depth/quality of the market information (not a prediction of the result)."""
    if not markets:
        return 0
    score = 40 * min(1.0, n_books / 6)
    score += 30 if has_sharp else 0
    if freshest_hours is not None:
        score += 20 if freshest_hours <= 3 else 12 if freshest_hours <= 12 else 6 if freshest_hours <= 24 else 0
    dispersions = [sel["dispersion"] for m in markets.values() for sel in m["selections"].values()
                   if sel["dispersion"] is not None]
    if dispersions and sum(dispersions) / len(dispersions) < 0.02:
        score += 10
    return round(min(100.0, score))


def market_probability(analysis: dict, market: str, selection: str) -> tuple[float | None, str | None]:
    """Reference market probability: sharp line if available, else weighted consensus."""
    row = (analysis.get("markets", {}).get(market) or {}).get("selections", {}).get(selection)
    if not row:
        return None, None
    if row["sharp"] is not None:
        return row["sharp"], "sharp"
    if row["consensus"] is not None:
        return row["consensus"], "consensus"
    return None, None


def sharp_value_bets(analysis: dict, min_edge: float = 0.02) -> list[dict]:
    """Soft-book prices that beat the sharp no-vig line (positive EV versus the sharp market)."""
    out = []
    for market, data in analysis.get("markets", {}).items():
        for selection, row in data["selections"].items():
            sharp = row["sharp"]
            if sharp is None:
                continue
            for book, book_row in data["books"].items():
                if book_row["synthetic"] or book_row["sharp"]:
                    continue
                price = book_row["odds"][selection]
                edge = price * sharp - 1
                if edge >= min_edge:
                    out.append({"market": market, "selection": selection, "bookmaker": book, "odds": price,
                                "sharp_probability": sharp, "fair_odds": 1 / sharp, "edge": edge,
                                "age_hours": book_row["age_hours"]})
    return sorted(out, key=lambda r: r["edge"], reverse=True)
