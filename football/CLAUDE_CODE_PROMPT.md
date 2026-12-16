# Prompt for Claude Code on your machine

Open a terminal in `~/projects/mo`, run `claude`, and paste the text below.

---

I copied a folder `football/` into this project (~/projects/mo). It contains football betting
analysis tools (tools/), a knowledge base (kb/), configs (config/), scripts and tests.

Please integrate it into this project:

1. Look at the existing structure of ~/projects/mo (what runs on ports 8081-8084, the language, how
   modules and dependencies are organised) and tell me in 5 lines how you plan to fit `football/` in.
2. Keep `football/` as its own Python package. Only move files if this project already has a clear
   place for them (e.g. a shared `tools/` or `data/` folder). Do not rewrite the tools' logic.
3. Create a venv (or use the project's), install `football/requirements.txt`, and run
   `python -m pytest -q` inside `football/`. It must show 20 passed. Show me the output.
4. If the project has a web app or API, add read-only endpoints or a page for:
   value_scanner results, bet_tracker report, news_monitor alerts. Add tests for anything you add.
5. Add `football/data/`, `football/models/` and any `.env` to `.gitignore`.
6. Never print, copy or upload the contents of `.env` or any API keys/tokens.
7. Do not commit to main. Work on a new branch `feature/football-tools` and show me the diff
   before committing.

Notes:
- `scripts/download_data.py` downloads free public CSVs from football-data.co.uk.
- `tools/news_monitor.py` reads only public RSS feeds listed in `config/sources.json`.
