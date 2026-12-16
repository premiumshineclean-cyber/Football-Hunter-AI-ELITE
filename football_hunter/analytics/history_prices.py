"""Historical prices for the app's backtest, read from the football-data.co.uk season files.

* Bet prices: pre-closing prices only (market average, else Bet365, else Pinnacle), the prices a
  bettor could have had (football-quant skill, section 1.3).
* Closing prices: Pinnacle's closing prices only, used for closing-line value, never as a bet price.

Finished season files come from the disk cache shared with football/sources, so a rerun downloads
only the current season. Nothing is written to the database.
"""
from __future__ import annotations

from football_hunter.data.football_data_uk import DIVISIONS, parse_kickoff, row_quotes, row_teams
from football_hunter.data.providers import DataUnavailable
from football_hunter.data.teams import canonical_key

BET_BOOKS = ("Market Average", "Bet365", "Pinnacle")
MARKET_SIZE = {"1X2": 3, "OU2.5": 2}

Index = dict[tuple[str, str, object], dict[tuple[str, str], float]]


def _complete(quotes) -> dict[str, dict[str, float]]:
    by_market: dict[str, dict[str, float]] = {}
    for q in quotes:
        by_market.setdefault(q.market, {})[q.selection] = q.odds
    return {m: p for m, p in by_market.items() if len(p) == MARKET_SIZE.get(m, 0)}


async def price_indexes(provider, seasons: list[str]) -> tuple[Index, Index, list[str]]:
    """(bet_odds, closing_odds, errors) keyed like analytics.backtest: (home key, away key, UTC date)."""
    bet: Index = {}
    close: Index = {}
    errors: list[str] = []
    for division in [d for d in provider.leagues if d in DIVISIONS]:
        for season in seasons:
            try:
                rows = await provider.season_rows(division, season)
            except DataUnavailable as exc:
                errors.append(f"{division} {season}: {exc}")
                continue
            for row in rows:
                home, away = row_teams(row)
                try:
                    kickoff = parse_kickoff(row.get("Date", ""), row.get("Time"))
                except ValueError:
                    continue
                if not home or not away or kickoff is None:
                    continue
                key = (canonical_key(home), canonical_key(away), kickoff.date())
                prices: dict[tuple[str, str], float] = {}
                for market in MARKET_SIZE:
                    for book in BET_BOOKS:
                        found = _complete(row_quotes(row, home, away, kickoff, None, books={book})).get(market)
                        if found:
                            prices.update({(market, sel): odds for sel, odds in found.items()})
                            break
                if prices:
                    bet[key] = prices
                closing = _complete(row_quotes(row, home, away, kickoff, None, closing=True, books={"Pinnacle"}))
                if closing:
                    close[key] = {(m, sel): odds for m, sels in closing.items() for sel, odds in sels.items()}
    return bet, close, errors


async def for_results(results, settings=None) -> tuple[Index, Index, list[str]]:
    """Price indexes for every season and configured division the results cover."""
    from football_hunter.data.football_data_uk import FootballDataUK, season_code
    if settings is None:
        from football_hunter.config import get_settings
        settings = get_settings()
    if not getattr(settings, "football_data_uk_enabled", True):
        return {}, {}, ["football-data.co.uk is disabled"]
    provider = FootballDataUK(getattr(settings, "football_data_uk_leagues", ""))
    seasons = sorted({season_code(r.kickoff.date()) for r in results})
    return await price_indexes(provider, seasons)
