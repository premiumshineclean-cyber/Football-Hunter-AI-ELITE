# mo — current state (phase 1 audit)

Written 2026-12-09 for MO_MASTER_PLAN.md phase 1. Describes the code as extracted from
`mo-main.zip` plus the phase-1 additions, running locally on a Chromebook (Linux).

## What mo is today

A Python 3.12 football-betting analysis tool ("football_hunter") built around a **Discord bot**,
with a small web side. Not a Telegram bot: the code only has Discord (`discord_bot.py`,
`__main__.py`), although the Railway variables also list `BOT_TOKEN`.

| Part | Entry point | Local status |
|---|---|---|
| Discord bot + schedulers (fixtures, odds, Elo, news, steam alerts) | `python -m football_hunter` (Railway's start command) | **Off locally on purpose**: needs `DISCORD_TOKEN`, and running it next to the Railway copy would duplicate the bot |
| Web "bridge" (JSON API + PWA shell + performance page) | `uvicorn football_hunter.bridge:app` | **Running** on `127.0.0.1:8082` (`/app` → 200, `/health`) |
| Database | SQLAlchemy 2 + Alembic (`migrations/`, 0001–0011) | SQLite `data/football_hunter.db`; Railway uses Postgres |

Railway: the last deployment of the `mo` service **failed**. The cause was not investigated
(no Railway login was used for this move).

## What works (verified)

- **Test suite**: see the bottom of this file for the current result.
- **Web bridge** (what runs locally on 8082): `/app` (+ `manifest.webmanifest`, `sw.js`: a PWA shell already
  exists) → 200. `/bridge/v1/{status,fixtures,opportunities,strongest,record}` → 503 until `BRIDGE_API_TOKEN` is set
  (by design). `/`, `/health`, `/performance`, `/api/summary` belong to `dashboard.py`, a separate app that is not
  served locally, so they are 404 on 8082.
- **Existing analytics** (`football_hunter/analytics/`), already more than the plan assumed:
  - `odds.py`: implied probability, proportional and power devig, EV, fractional Kelly, line movement.
  - `market.py`: Shin devig, sharp-book detection (Pinnacle, PinnFeed, Betfair Exchange), weighted logit blending.
  - `models.py`: Poisson / Dixon-Coles-style goal model; `elo.py`, `fusion.py`, `calibration.py`, `backtest.py`,
    `simulation.py`, `risk.py` (stake checks incl. a chasing-losses guard), `tickets.py`.
- **Track record** (`track_record.py`, table `tracked_picks`): picks recorded before kickoff, settled after,
  with CLV against the sharp closing line (`price * p_close - 1`).
- **Data clients** (`football_hunter/data/`): football-data.org, API-Football, The Odds API, OddsPapi, PinnFeed,
  ClubElo, football-data.co.uk, news feeds. All need keys in `.env`; **the local `.env` has none of
  the odds/fixture/AI keys**, so locally nothing is fetched and the database is empty.
- **OCR** (ticket images): tesseract + Arabic are installed; reachable through the bot only.

## What does not work / is missing (locally)

| Item | Why | Next step |
|---|---|---|
| Discord bot | Kept off until the owner stops the Railway copy | Owner's decision |
| Live data, picks, odds | No API keys in the local `.env` | Add `ODDSPAPI_KEY`, `API_FOOTBALL_KEY`, … |
| Gemini explanations | No `GEMINI_API_KEY` | Phase 4 |
| Mo Picks screens (Today, details, filters, performance) | Not built yet | Phase 2–3 |
| `/api/picks`, `/api/bets`, `/api/settings` (plan 5.3) | Not built yet | Phase 2 (incl. the API half of test 6.5) |
| Railway deploy | Last deploy failed, cause unknown | Check Railway logs when the owner wants |
| Postgres locally | mo uses SQLite locally (works; Postgres is installed and could be used) | Optional |

## Phase 1 additions

1. **`football_hunter/core/`**: pure maths, no I/O, one test file per area:
   - `devig.py`: multiplicative, additive (falls back to multiplicative if a long shot would go ≤ 0),
     power (default for 1X2), Shin (+ insider share `z`). Checked against the existing implementations.
   - `value.py`: EV, edge, full Kelly, `suggested_stake` = ¼ Kelly capped at 2 % per pick and at what is left of
     the 10 % daily budget, rounded down; negative Kelly → 0 (`no_edge`).
   - `strength.py`: strength score 0–100 with the plan's weights, tiers (gold ≥ 75, silver ≥ 60, bronze ≥ 45),
     mandatory display gates (EV > 2 %, odds 1.40–6.00, data age, price ≤ 10 min, no Pinnacle → shown as low confidence).
     **Assumption:** the plan does not define `norm(EV)`; it is `clamp(EV / 0.10)` (10 % EV = full marks),
     a named constant to tune in the phase-3 backtest. Unknown league reliability / CLV history = neutral 0.5.
   - `clv.py`: `odds_taken * p_close - 1` (same as the existing track record) and the price-ratio form.
2. **Database** (migration `0011`, additive only; existing rows untouched, tested):
   - new tables `picks`, `pick_results`, `user_bets`, `settings`;
   - `odds_history.is_closing` (the plan's `odds_snapshots` = the existing `odds_history` table);
   - `predictions.p_pinnacle / p_model / p_elo` (the existing `probability` column is `p_final`);
   - `picks` is **immutable**: the ORM refuses update/delete and database triggers (SQLite and Postgres) refuse raw SQL too.
   - The existing `tracked_picks` (the bot's own record) is kept as is; `picks` is the new engine's record.
3. **OddsPapi** (`data/request_budget.py`): a disk cache (`data/cache/oddspapi/`, survives restarts, keys hashed so
   the API key is never written) and a persistent monthly counter (`data/oddspapi_usage.json`, 250/month by default,
   resets each calendar month UTC, counts calls before sending since rejected calls are billed, adopts the provider's
   own count from the free `/v4/account` when higher). Settings: `ODDSPAPI_MONTHLY_LIMIT`, `ODDSPAPI_CACHE_DIR`,
   `ODDSPAPI_USAGE_PATH`.
4. **Tests no longer read the developer's `.env`** (`tests/conftest.py`), which had made 2 existing tests fail locally.

## Test result

Full suite on 2026-12-09, after all phase-1 changes: **503 passed, 0 failed** (`.venv/bin/python -m pytest -q`).
Before phase 1 it was 334 passed, 2 failed (the `.env` leak above).

## Checkpoint after R0.1-R0.3 (2026-12-11, branch feature/draw-hunter, ec023b3)
Tests: mo full suite **569 passed** (255 s; was 534 before R0.1); football suite **67 passed**.

App backtest (`analytics/backtest.py`, season walk-forward, run read-only on data/football_hunter.db):
18,877 finished matches (2425: 3,373 train; 2526: 10,820 and 2627: 4,684 test), 125 s.

| market | n | Brier model | Brier base rate |
|---|---|---|---|
| home_win | 13,613 | 0.2377 | 0.2476 |
| away_win | 13,613 | 0.2040 | 0.2105 |
| draw | 13,613 | **0.1948** | **0.1927** |
| btts | 13,613 | 0.2475 | 0.2460 |
| over25 | 13,613 | 0.2465 | 0.2461 |
| overall | 176,969 | 0.1950 | 0.1954 |

Reading: the opportunity scorer beats the league base rate only for home/away win; for draws it is
worse than the base rate, and for BTTS and over/under it is slightly worse. No market comparison or ROI
is possible here yet: the app stores no pre-closing prices (R0.8). Draw work therefore goes through
Draw Hunter (R3), judged against the market's draw probability (pooled log-loss 0.5705, R2 EDA).

## Checkpoint after R0.4-R0.6 (2026-12-11, e97fec7)
Tests: mo full suite **574 passed** (272 s); football suite **72 passed**.
App backtest (season walk-forward, same data): **identical** to the previous checkpoint (overall Brier 0.1950
vs base 0.1954; draw 0.1948 vs 0.1927), so moving the score grid into `core/goals.py` changed no prediction.
Note: run while the backtest was loading the database, the suite took 418 s and 4 timing-sensitive tests failed
(`test_data.py::test_pinnfeed_odds_sync_matches_football_data_fixtures`, three in `test_steam.py`); they pass
alone and in a quiet full run. Run the suite on its own.
