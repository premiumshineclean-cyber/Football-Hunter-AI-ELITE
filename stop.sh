#!/usr/bin/env bash
cd "$(dirname "$0")"
if [ -f run.pid ] && kill -0 "$(cat run.pid)" 2>/dev/null; then kill -- -"$(cat run.pid)" 2>/dev/null || kill "$(cat run.pid)"; echo "Stopped"; else echo "Not running"; fi
rm -f run.pid
