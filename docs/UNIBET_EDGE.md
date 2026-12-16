# Unibet edge

`football_hunter/unibet_edge.py` compares Unibet NL prices with Pinnacle's margin-free price and keeps
timestamped snapshots of both, so Unibet's pricing can be studied and every Unibet bet gets a closing-line
value. Prices come only from the OddsPapi API (never from unibet.nl).

## Commands
| Command | What it does | OddsPapi requests |
|---|---|---|
| `python -m football_hunter.unibet_edge bookmakers` | lists OddsPapi's Unibet/Pinnacle slugs, to confirm `UNIBET_BOOKMAKER` | 1, cached a week |
| `... snapshot` | fetches 1X2 and O/U 2.5 from Unibet + Pinnacle for the configured leagues and stores them | 6 for 11 leagues (3 per bookmaker); 0 when the cache is still fresh |
| `... scan [--all]` | EV = p_fair x Unibet odds - 1 for upcoming matches; flags EV >= `UNIBET_MIN_EV` | 0 |
| `... report` | Unibet margin per league/market, Unibet draw price vs Pinnacle fair, lag after Pinnacle moves | 0 |
| `... bet --home --away --kickoff --market --selection --odds --stake` | records a bet placed at Unibet NL, with EV vs Pinnacle at that moment | 0 |
| `... settle [--seasons 2627]` | fills CLV and results of past bets; prints mean CLV and ROI with bootstrap 95% intervals | 0 (football-data.co.uk) |

## Settings (`UNIBET_` prefix, in `.env`)
`BOOKMAKER` (default `unibet`, unconfirmed for the Dutch site), `PINNACLE`, `LEAGUES`
(default the 11 Draw Hunter leagues), `MIN_EV` (0.03), `DEVIG` (`shin`), `MAX_GAP_MINUTES` (120).
The OddsPapi key, cache, monthly limit (250) and reserve (20) are the app's existing `ODDSPAPI_*` settings.

## Budget
The module uses the app's OddsPapi loader, its disk cache and its monthly usage file, so it and the app's
own OddsPapi refresh share one 250-request budget. With 11 leagues one snapshot is 6 requests plus about
12 a month for league/market/team lookups: about 39 snapshots a month, roughly one a day. Snapshots refused
by the reserve guard cost nothing. If the app's own refresh (`ODDSPAPI_BOOKMAKERS`, default
bet365/1xbet/sbobet, every 12 h) is also on, it spends from the same 250.

## Definitions
- Fair price: Pinnacle de-margined (Shin by default), Unibet and Pinnacle sets paired within
  `MAX_GAP_MINUTES`.
- CLV = odds_taken x p_fair_close - 1, with Pinnacle's close from football-data.co.uk (`PSC*`, `PC>2.5`,
  `PC<2.5`); otherwise the last stored Pinnacle snapshot before kick-off, labelled `pinnacle_snapshot`
  (with daily snapshots that can be hours before the real close). A Unibet price is never the close.
- Lag: a Pinnacle move of >= 3% between two snapshots; Unibet "follows" when it moves the same way by at
  least half as much. Its resolution is the snapshot spacing, which the report prints.
- Draw Hunter's bet price: `unibet_price()`, the latest Unibet snapshot before the bet.

## Not known yet
- OddsPapi's slug for Unibet NL (`bookmakers` will show it once a key exists).
- Six league slugs (E1, N1, P1, SP2, I2, F2) are unverified; `snapshot` reports any it cannot find.
- There are no historical Unibet prices: backtests use the pre-closing market average until enough
  snapshots exist to measure how Unibet's draw price differs from it.
