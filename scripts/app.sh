# Shared by update.sh and scripts/upgrade.sh. Source it with the project root as the working directory.
# It starts the app the same way this install already runs it and checks that it really answers.
# APP_CHECK may point at another copy of app_check.py (upgrade.sh stops an older install that has none).
APP_CHECK=${APP_CHECK:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/app_check.py}

if [ -t 1 ]; then G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; B=$'\e[1m'; N=$'\e[0m'; else G=; Y=; R=; B=; N=; fi
step() { printf '\n%s==> %s%s\n' "$B" "$1" "$N"; }
ok()   { printf '%s  ✓ %s%s\n' "$G" "$1" "$N"; }
warn() { printf '%s  ! %s%s\n' "$Y" "$1" "$N"; }
fail() { printf '%s  ✗ %s%s\n' "$R" "$1" "$N"; }

# The value of NAME in .env, without quotes or surrounding spaces ("" when absent).
env_value() {
    [ -f .env ] || return 0
    sed -n "s/^$1=//p" .env | tail -1 | tr -d '\r' \
        | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
}

# full = Discord bot + web app (run_all.sh); web = web app only (start.sh).
app_mode() { if [ -n "$(env_value DISCORD_TOKEN)" ]; then echo full; else echo web; fi; }

# The port the app listens on: PORT from .env, else the default of the script that starts it.
app_port() {
    local p; p=$(env_value PORT)
    case "$p" in
        ''|*[!0-9]*) if [ "$(app_mode)" = full ]; then echo 8080; else echo 8082; fi ;;
        *) echo "$p" ;;
    esac
}

app_log() { if [ "$(app_mode)" = full ]; then echo logs/all.log; else echo logs/app.log; fi; }

# Stop the app of this folder and make sure its port is free. A leftover process of this same folder
# (no run.pid) is stopped too; a program from anywhere else is never touched: we stop and explain.
app_stop() {
    local port line pid pgid cwd here
    bash stop.sh >/dev/null 2>&1 || true
    port=$(app_port)
    python3 "$APP_CHECK" wait-free "$port" 15 && return 0
    line=$(python3 "$APP_CHECK" owner "$port")
    [ -n "$line" ] || return 0   # it closed while we looked
    IFS=$'\t' read -r pid pgid cwd <<<"$line"
    here=$(pwd -P)
    if [ "${pid:--1}" -gt 0 ] && { [ "$cwd" = "$here" ] || [[ "$cwd" == "$here"/* ]]; }; then
        kill -- "-$pgid" 2>/dev/null || kill "$pid" 2>/dev/null || true
        python3 "$APP_CHECK" wait-free "$port" 15 && return 0
    fi
    fail "port $port is still in use by PID ${pid:-?} (folder: ${cwd:-unknown})"
    return 1
}

app_start() {
    if [ "$(app_mode)" = full ]; then bash run_all.sh; else bash start.sh; fi
}

# Waits until the app started by app_start answers /app and the authenticated status call.
app_ready() {
    python3 "$APP_CHECK" wait-ready "$(app_port)" "${1:-120}" run.pid "$(env_value BRIDGE_API_TOKEN)"
}

app_logs_tail() { [ -f "$(app_log)" ] && tail -25 "$(app_log)"; return 0; }
