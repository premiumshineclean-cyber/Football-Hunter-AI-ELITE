# mo — architecture (what exists)

Written 2026-12-11 (Draw Hunter phase 0). For run status and history see `docs/STATE.md`.

Python 3.12, one virtualenv (`.venv`, managed with uv; no pip inside). Two packages live side by side:

| Package | What it is | Tests |
|---|---|---|
| `football_hunter/` | The main app: Discord bot, schedulers, SQLAlchemy DB, web bridge, analytics | `tests/` (`.venv/bin/python -m pytest -q` from the repo root) |
| `football/` | Standalone CLI toolkit (odds maths, Dixon-Coles, value scanner, bet tracker, news monitor, knowledge base) | `football/tests/` (`../.venv/bin/python -m pytest -q` from `football/`) |

They do not import each other, except that `football_hunter/football_tools_api.py` exposes three read-only
`football/` tools on the bridge.

## Entry points

| Command | What runs |
|---|---|
| `python -m football_hunter` | Discord bot + schedulers (fixtures, odds, Elo, news, steam alerts). Off locally. |
| `./start.sh` / `./stop.sh` | `uvicorn football_hunter.bridge:app` on `127.0.0.1:8082`: `/bridge/v1/*`, `/football/v1/*` (bearer `BRIDGE_API_TOKEN`), `/app` PWA, `/performance` |
| `football_hunter/dashboard.py` | Separate small FastAPI app (`/`, `/health`, `/api/summary`); not served locally |
| `python -m tools.<name>` in `football/` | `dixon_coles fit/predict`, `value_scanner`, `bet_tracker add/close/settle/report`, `news_monitor`, `match_checklist` |
| `football/scripts/download_data.py` | Downloads football-data.co.uk season CSVs and `fixtures.csv` into `football/data/` |

## Data flow

```
football_hunter/data/*  (async providers, retries, in-memory TTL cache, rate limiters)
  football-data.org, API-Football, The Odds API, OddsPapi (disk cache + monthly budget),
  PinnFeed, ClubElo, football-data.co.uk, public news RSS
        │  service.py / sync.py normalise team names (data/teams.py) and store
        ▼
SQLite data/football_hunter.db (Postgres on Railway), Alembic migrations 0001–0011
  fixtures, odds_history, predictions, tracked_picks, picks (immutable), user_bets, settings …
        │
        ▼
analytics/ (opportunity, fusion, models, elo, market, calibration, backtest …) → core/ (pure maths)
        │
        ▼
Discord commands (discord_bot.py, intel_commands.py) · bridge JSON · /performance page

football/ (separate, file-based):
football-data.co.uk CSVs → football/data/*.csv → dixon_coles fit → football/models/<div>.json
                                         └→ value_scanner (Pinnacle, else market average) → bets.csv (bet_tracker)
```

## Models and strategies that exist

| Where | What |
|---|---|
| `analytics/models.py` | Opponent-adjusted Poisson ratings (time decay, shots-on-target blend, shrinkage), DC tau, score matrix |
| `football/tools/dixon_coles.py` | Separate Dixon-Coles fit (time decay) and market pricing from a score grid |
| `analytics/elo.py`, ClubElo | Elo ratings |
| `analytics/opportunity.py` | Rule-based market scorer from historical frequencies (base rates, Wilson intervals) |
| `analytics/fusion.py`, `market.py` | Blend model + market (weighted logit), sharp-book detection, Shin devig |
| `analytics/calibration.py`, `metrics.py` | Brier, log-loss, calibration buckets |
| `analytics/backtest.py` | Walk-forward evaluation of the opportunity scorer vs base rate; flat bets only if closing odds are supplied |
| `core/` | Pure maths: devig, EV/Kelly/stake caps, strength score, CLV |
| `football/tools/value_scanner.py` | Value bets: 30 % model + 70 % de-margined Pinnacle (or market average with stricter rules) |
| `steam.py`, `patterns.py`, `track_record.py`, `learning.py` | Line-movement alerts, pattern stats, pick record with CLV |

No draw-specific model exists yet.

## Known weak spots (phase 0 audit)

1. **Four de-margining implementations**: `core/devig.py`, `analytics/odds.py`, `analytics/market.py`, `football/tools/odds.py`.
2. **Two Poisson / Dixon-Coles models**: `analytics/models.py` and `football/tools/dixon_coles.py`.
3. **Two football-data.co.uk loaders**: `data/football_data_uk.py` (in-memory cache only) and
   `football/scripts/download_data.py` (no cache, no retry, no test, writes to a cwd-relative `data/`).
4. **cwd-relative paths in `football/`**: `bet_tracker` (`data/bets.csv`), `news_monitor` (`data/news_seen.json`).
5. **No out-of-sample evaluation of `football/`**: the Dixon-Coles model and value scanner have never been backtested.
6. **`analytics/backtest.py`**: chronological 70/30 split rather than season walk-forward; its value bets are priced at
   closing odds (fine as a CLV benchmark, optimistic as a bet price).
7. **`.env.example` is missing settings the code reads**: `API_FOOTBALL_KEY`, `BRIDGE_API_TOKEN`, `SPORTMONKS_API_KEY`,
   `REDIS_URL`, `ODDS_API_MARKETS`, the OddsPapi cache/budget settings and the AI `*_MODEL` names.
8. **Untested modules**: `analytics/personal.py`, `football/scripts/download_data.py`, `football/scripts/build_kb.py`.
9. **Very large modules**: `intel_commands.py` (1,702 lines), `service.py` (1,263), `discord_bot.py` (931).
10. **Hard-coded tuning constants** without a backtest behind them: value scanner weight 0.3 / disagreement 0.10 /
    2 % and 3 % edges; `analytics/backtest.VALUE_THRESHOLD = 0.05`; `core/strength` EV normalisation (10 %).
11. **Missing sources the draw work needs**: no Understat (xG) or FBref loader.
