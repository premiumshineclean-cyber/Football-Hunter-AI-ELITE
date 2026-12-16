# Test samples

| File | Origin |
|---|---|
| `fdcouk_E0_2526.csv`, `fdcouk_SP2_1617.csv`, `fdcouk_fixtures.csv` | Real: first rows of the football-data.co.uk files, downloaded 2026-12-11 |
| `api_football_*.json`, `football_data_org_*.json`, `odds_api_odds.json` | Hand-written from each provider's documented response format (no key yet): they prove the parsers, not the live format |
| `understat_league.html` | Hand-written in Understat's former embedded `datesData = JSON.parse('...')` format (the site serves an error page to this machine) |
| `fbref_schedule.html` | Hand-written schedule table with FBref's `data-stat` cells (FBref serves a Cloudflare challenge to this machine) |
