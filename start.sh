#!/usr/bin/env bash
# Start the web app only (no Discord bot) in the background -> http://localhost:<port>/app
# The port is PORT from .env; when PORT is empty it is 8082.   Stop: ./stop.sh
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p data logs
if [ -f run.pid ] && kill -0 "$(cat run.pid)" 2>/dev/null; then echo "Already running (PID $(cat run.pid))"; exit 0; fi
[ -f .env ] && { set -a; . ./.env; set +a; }
PORT=$(printf '%s' "${PORT:-}" | tr -d '[:space:]')
export PORT="${PORT:-8082}"
# Safety: no automatic trading/hunting, no bots
export HUNTER_AUTO=false AUTOMATION_LOOP=false LIVE_TRADING_ENABLED=false DISCORD_BOT_TOKEN= DISCORD_TOKEN= TELEGRAM_BOT_TOKEN= BOT_TOKEN=
nohup setsid .venv/bin/uvicorn football_hunter.bridge:app --host 127.0.0.1 --port "$PORT" >> logs/app.log 2>&1 < /dev/null &
echo $! > run.pid
echo "Started (PID $!) -> http://localhost:$PORT/app   logs: logs/app.log"
