#!/usr/bin/env bash
set -Eeuo pipefail

cd "$(dirname "$0")"
mkdir -p logs data

if [ ! -f .env ]; then
    echo "ERROR: .env file is missing"
    exit 1
fi

if ! grep -q '^DISCORD_TOKEN=.' .env; then
    echo "ERROR: DISCORD_TOKEN is missing from .env"
    exit 1
fi

if ! grep -q '^BRIDGE_API_TOKEN=.' .env; then
    echo "ERROR: BRIDGE_API_TOKEN is missing from .env"
    exit 1
fi

if [ -f run.pid ] && kill -0 "$(cat run.pid)" 2>/dev/null; then
    echo "Already running (PID $(cat run.pid))"
    exit 0
fi

chmod 600 .env
chmod +x run_all.sh

if [ ! -x .venv/bin/python ]; then
    echo "ERROR: Python virtual environment is missing"
    exit 1
fi

echo "Starting Football Hunter..."
nohup setsid .venv/bin/dotenv run -- .venv/bin/python -m football_hunter >> logs/all.log 2>&1 < /dev/null &
PID=$!
echo "$PID" > run.pid

sleep 5

if kill -0 "$PID" 2>/dev/null; then
    echo "Process started. PID: $PID"
    echo "Log: logs/all.log"
else
    echo "Startup failed. Last logs:"
    tail -40 logs/all.log
    rm -f run.pid
    exit 1
fi
