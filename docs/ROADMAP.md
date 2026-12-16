# Roadmap (from ~/projects/MASTER_PROMPT.md)

Status: `[x]` done (commit, evidence) · `[ ]` open · `[~]` partly done · `[!]` blocked on a STOP gate or a question.
Branch: `feature/draw-hunter`. Next step is always the first open item that is not blocked.

**Next step (written at the end of session 1):** R6 remainder: add a `misprice` command to
`football_hunter/unibet_edge.py` that ranks league x market x selection by mean EV of the Unibet price vs
Pinnacle fair, with n and a bootstrap 95% interval, tests first. Then R12 (tracker + kill switch on rolling
CLV, alert only), then R13 (daily report). Gate A and the git question are still waiting for the user.

## R0 Weak spots from Checkpoint 1
- [x] R0.1 Season walk-forward backtest that bets at pre-closing odds; closing odds only for CLV
  (`analytics/backtest.py`, Discord `/backtest` text). Commit: f9200b4. Evidence: tests/test_backtest_walkforward.py 6 passed.
  Note: the app stores only closing prices, so `/backtest` shows no ROI until pre-closing prices are stored
  (R0.8).
- [x] R0.2 One de-margining module: `core/devig.py` (multiplicative/proportional, additive, power, Shin,
  odds-ratio); `analytics/odds.py`, `analytics/market.py`, `football/tools/odds.py` delegate. Commit: 42f3914.
  Evidence: test_devig_single_module 13 passed; related suites 168 passed; football 67 passed.
- [x] R0.3 `.env.example` names all 70 settings (17 added; secrets empty). Commit: ec023b3. Evidence: tests/test_env_example.py failed before, 2 passed after.
- [x] R0.4 Default paths in `bet_tracker`/`news_monitor` anchored on `football/`. Commit: 9eb1b4a. Evidence: football/tests/test_paths.py failed before, 2 passed after; football suite 69 passed.
- [x] R0.5 `download_data.py` testable (main(), no import side effects, failed seasons reported). Commit: 3bad1af. Evidence: test_download_data failed before, 3 passed after; football suite 72 passed.
- [x] R0.6 One goal-model package `core/goals.py` (DC correction, score grid, markets, Asian handicap); both models use it. The two estimators stay separate until a walk-forward backtest picks one (R3/R14). Commit: e97fec7. Evidence: test_core_goals 5 passed; related 55 passed; football 72 passed.
- [!] R0.7 One football-data.co.uk loader (merge `football_hunter/data/football_data_uk.py` into `football/sources`).
- [!] R0.8 Store pre-closing prices from football-data.co.uk in the app so `/backtest` can price bets.
  Blocked (R0.7-R0.8): `football_hunter/data/` is hidden from git by the `data/` rule in `.git/info/exclude`,
  and `service.py` has someone else's uncommitted changes. Waiting for the user.

## R1-R5 DRAW_HUNTER_PROMPT.md
- [x] R1 Free cached loaders: cd184a8; hygiene (UTC, cache metadata, team registry) 5eed269. football suite 67 passed.
- [!] R2 Data profile + draw-rate EDA: afe6ebc (`football/reports/draw_eda.md`). **STOP: Gate A waiting for approval**
  (revised definition: 2526 holdout, test seasons 1718-2425, thresholds chosen inside each training window).
- [!] R3 Draw Hunter module + CLI + walk-forward backtest (after Gate A).
- [ ] R4 Upgrades (after R3).
- [ ] R5 `.claude/skills/draw-hunter/SKILL.md` (after R3).

## R6 Unibet edge
- [~] 6e6200f: OddsPapi Unibet + Pinnacle snapshots, EV flags vs Shin-devigged Pinnacle, margin, draw pricing,
  lag, bets with CLV. 12 tests; full suite 534 passed. Open: a ranked "where Unibet misprices most" report;
  the Unibet NL OddsPapi slug and 6 league slugs need an OddsPapi key to confirm.

## R7-R14
- [ ] R7 League specialisation (needs R3 results and Unibet snapshots).
- [ ] R8 Boost scanner (needs a legal data source; document the gap if none).
- [ ] R9 Lineups ~60 min before kick-off (API-Football, needs a key).
- [ ] R10 Lag detector: measure gaps on the free tier first; real-time polling is a STOP gate (cost).
- [ ] R11 Account guard (advice only).
- [ ] R12 Tracker + kill switch per strategy (rolling CLV).
- [ ] R13 Daily Discord report.
- [ ] R14 Continuous improvement.

## STOP gates waiting
1. Gate A (R2) before training any model.
2. Whether to un-hide `football_hunter/data/` from git (blocks R0.7-R0.8 commits).
