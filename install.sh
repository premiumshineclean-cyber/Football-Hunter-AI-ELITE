#!/usr/bin/env bash
# Football Hunter AI ELITE — one-command setup for Linux (Debian, Ubuntu, ChromeOS Linux).
#
#   ./install.sh                 # install / update in place (safe to run again)
#   ./install.sh --system        # also install system packages with apt (python3-venv, tesseract OCR)
#   ./install.sh --skip-tests    # do not run the test suite at the end
#
# What it does, in order:
#   1. checks Python >= 3.11
#   2. creates .venv (if missing) and installs every Python dependency
#   3. creates .env from .env.example if there is none (an existing .env is never changed)
#   4. backs up a SQLite database, then brings its schema up to date (alembic upgrade head)
#   5. runs the full test suite
set -Eeuo pipefail
cd "$(dirname "$0")"

SYSTEM=0
TESTS=1
for arg in "$@"; do
    case "$arg" in
        --system) SYSTEM=1 ;;
        --skip-tests) TESTS=0 ;;
        -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
        *) echo "unknown option: $arg (see ./install.sh --help)"; exit 2 ;;
    esac
done

if [ -t 1 ]; then G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; B=$'\e[1m'; N=$'\e[0m'; else G=; Y=; R=; B=; N=; fi
step() { printf '\n%s==> %s%s\n' "$B" "$1" "$N"; }
ok()   { printf '%s  ✓ %s%s\n' "$G" "$1" "$N"; }
warn() { printf '%s  ! %s%s\n' "$Y" "$1" "$N"; }
die()  { printf '%s  ✗ %s%s\n' "$R" "$1" "$N"; exit 1; }
trap 'die "stopped at line $LINENO — nothing after this step was done"' ERR

# ----------------------------------------------------------------------------- 0. system packages
if [ "$SYSTEM" = 1 ]; then
    step "System packages (apt)"
    command -v apt-get >/dev/null || die "apt-get not found: install python3-venv and tesseract-ocr with your package manager"
    sudo apt-get update -qq
    sudo apt-get install -y -qq python3 python3-venv python3-pip tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng libglib2.0-0
    ok "system packages installed"
fi

# ----------------------------------------------------------------------------- 1. python
step "Python"
PY=${PYTHON:-python3}
command -v "$PY" >/dev/null || die "python3 not found. Run: sudo apt install -y python3 python3-venv"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
    || die "Python 3.11 or newer is required (found $("$PY" -V 2>&1))"
ok "$("$PY" -V 2>&1)"

# ----------------------------------------------------------------------------- 2. virtualenv + deps
step "Virtual environment and dependencies"
if [ ! -x .venv/bin/python ]; then
    "$PY" -m venv .venv 2>/dev/null || die "could not create .venv. Run: sudo apt install -y python3-venv   (or ./install.sh --system)"
    ok "created .venv"
else
    ok ".venv already exists (kept)"
fi
# A .venv made before python3-venv was installed has no pip: repair it, or rebuild it and keep the old one.
if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
    warn ".venv has no pip; repairing it"
    if ! .venv/bin/python -m ensurepip --upgrade >/dev/null 2>&1; then
        OLD=".venv.broken-$(date +%Y%m%d-%H%M%S)"
        mv .venv "$OLD"
        "$PY" -m venv .venv 2>/dev/null || die "could not create .venv. Run: ./install.sh --system"
        ok "rebuilt .venv (the old one is kept as $OLD)"
    fi
    .venv/bin/python -m pip --version >/dev/null 2>&1 \
        || die "pip is still missing. Run: sudo apt install -y python3-venv python3-pip   then ./install.sh again"
    ok "pip is available in .venv"
fi
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements-dev.txt
ok "Python dependencies installed"
if command -v tesseract >/dev/null; then ok "tesseract OCR found (/upload ticket reading)"; else warn "tesseract OCR not installed: /upload will say OCR is unavailable. Fix: ./install.sh --system"; fi

# ----------------------------------------------------------------------------- 3. configuration
step "Configuration (.env)"
mkdir -p data logs backups football/data football/models
if [ -f .env ]; then
    ok ".env exists (not modified)"
else
    cp .env.example .env
    TOKEN=$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(48))')
    sed -i "s|^BRIDGE_API_TOKEN=.*|BRIDGE_API_TOKEN=${TOKEN}|" .env
    ok "created .env from .env.example with a new random BRIDGE_API_TOKEN"
    warn "add your DISCORD_TOKEN (and the API keys you use) to .env before starting the bot"
fi
chmod 600 .env
for name in DISCORD_TOKEN BRIDGE_API_TOKEN; do
    if grep -q "^${name}=." .env; then ok "$name is set"; else warn "$name is empty in .env"; fi
done

# ----------------------------------------------------------------------------- 4. database
step "Database"
DB_URL=$(.venv/bin/python -c 'from football_hunter.config import get_settings; print(get_settings().sync_database_url)')
case "$DB_URL" in
    sqlite:///*)
        DB_FILE=${DB_URL#sqlite:///}
        if [ -f "$DB_FILE" ]; then
            STAMP=$(date +%Y%m%d-%H%M%S)
            .venv/bin/python - "$DB_FILE" "backups/$(basename "$DB_FILE").$STAMP" <<'PY'
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
with sqlite3.connect(src) as a, sqlite3.connect(dst) as b:
    a.backup(b)  # consistent copy, includes data still in the -wal file
PY
            ok "backup: backups/$(basename "$DB_FILE").$STAMP"
        else
            ok "new SQLite database will be created: $DB_FILE"
        fi ;;
    *) ok "external database (${DB_URL%%:*}); back it up with your provider's tools" ;;
esac
.venv/bin/alembic upgrade head >/dev/null
ok "schema up to date ($(.venv/bin/alembic current 2>/dev/null | tail -1))"

# ----------------------------------------------------------------------------- 5. verification
TESTS_FAILED=0
if [ "$TESTS" = 1 ]; then
    step "Test suite"
    if .venv/bin/python -m pytest -q -p no:cacheprovider > logs/install-tests.log 2>&1; then
        ok "all tests passed ($(tail -1 logs/install-tests.log))"
    else
        TESTS_FAILED=1
        grep -E "^(FAILED|ERROR) " logs/install-tests.log | head -20 || true
        tail -1 logs/install-tests.log
        warn "some tests failed. Everything above is installed; the full report is logs/install-tests.log"
    fi
fi

chmod +x run_all.sh start.sh stop.sh install.sh update.sh scripts/upgrade.sh 2>/dev/null || true
trap - ERR
printf '\n%sFootball Hunter AI ELITE is ready.%s\n' "$G$B" "$N"
[ "$TESTS_FAILED" = 1 ] && warn "tests failed: send logs/install-tests.log so the failure can be fixed"
# PORT in .env sets the port; empty means 8080 for the full system and 8082 for the web app alone.
APP_PORT=$(sed -n 's/^PORT=[[:space:]]*\([0-9][0-9]*\)[[:space:]]*$/\1/p' .env | tail -1)
cat <<TXT
  Full system (Discord bot + web app):  ./run_all.sh      then open http://localhost:${APP_PORT:-8080}/app   logs: tail -f logs/all.log
  Web app only (no bot), local:         ./start.sh        then open http://localhost:${APP_PORT:-8082}/app
  Stop:                                 ./stop.sh
  Update to the newest version:         ./update.sh
  Research tools:                       cd football && ../.venv/bin/python -m tools.odds devig 2.10 3.40 3.60
TXT
exit "$TESTS_FAILED"
