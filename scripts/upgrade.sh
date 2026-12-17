#!/usr/bin/env bash
# One-time switch of an install that came from a ZIP (no .git) onto this git checkout, so that every
# later update is one command:  ./update.sh
#
#   bash <this checkout>/scripts/upgrade.sh [INSTALL_DIR]        (default: ~/Football-Hunter-AI-ELITE)
#
# Carried over from the old folder: .env, the database, logs, backups, uploads, football/data,
# football/models — every file the project's .gitignore keeps out of git — and the Python
# environment (.venv). The old folder is kept as INSTALL_DIR.backup-<date>. If the new version does
# not answer once it is started, the folders are put back and the old version is started again.
set -Eeuo pipefail
NEW=$(cd "$(dirname "$0")/.." && pwd -P)
TARGET=$(realpath -m "${1:-$HOME/Football-Hunter-AI-ELITE}")
STAMP=$(date +%Y%m%d-%H%M%S)
BACKUP="$TARGET.backup-$STAMP"
APP_CHECK="$NEW/scripts/app_check.py"
# shellcheck source=app.sh
. "$NEW/scripts/app.sh"

[ -d "$NEW/.git" ] || { fail "$NEW is not a git checkout"; exit 1; }
[ "$NEW" != "$TARGET" ] || { fail "run this from a fresh clone, not from the install itself"; exit 1; }
[ -d "$TARGET/football_hunter" ] || { fail "no Football Hunter install in $TARGET"; exit 1; }
[ ! -d "$TARGET/.git" ] || { fail "$TARGET is already a git checkout: run $TARGET/update.sh instead"; exit 1; }
[ ! -e "$BACKUP" ] || { fail "$BACKUP already exists"; exit 1; }

step "Stopping the app that runs from $TARGET"
if ! (cd "$TARGET" && app_stop); then
    echo "    stop that program first (for example: bash <its folder>/stop.sh), then paste the command again."
    fail "nothing was changed"
    exit 1
fi
ok "stopped"

SWAPPED=0
restore() {
    trap - ERR
    fail "the new version did not start; putting the previous install back"
    (cd "$TARGET" && app_logs_tail && app_stop) || true
    if [ "$SWAPPED" = 1 ]; then
        if [ -d "$TARGET/.venv" ] && [ ! -e "$BACKUP/.venv" ]; then mv "$TARGET/.venv" "$BACKUP/.venv"; fi
        if [ -d "$TARGET/football/.venv" ] && [ ! -e "$BACKUP/football/.venv" ]; then mv "$TARGET/football/.venv" "$BACKUP/football/.venv"; fi
        mv "$TARGET" "$TARGET.failed-$STAMP"
        mv "$BACKUP" "$TARGET"
        APP_CHECK="$TARGET.failed-$STAMP/scripts/app_check.py"
        warn "the new version stays in $TARGET.failed-$STAMP for a look at what went wrong"
    fi
    cd "$TARGET"
    # The old install's own start.sh only knows port 8082, so give it the port it ran on.
    if [ "$(app_mode)" = full ]; then bash run_all.sh || true; else sed "s/8082/$(app_port)/g" start.sh | bash || true; fi
    if app_ready; then ok "the previous version is running again: http://localhost:$(app_port)/app"
    else fail "the previous version did not start either: see $TARGET/$(app_log)"; fi
    exit 1
}
trap restore ERR

step "Switching folders"
mv "$TARGET" "$BACKUP"
mv "$NEW" "$TARGET"
SWAPPED=1
APP_CHECK="$TARGET/scripts/app_check.py"
cd "$TARGET"
ok "the old install is kept as $BACKUP"

step "Carrying over your settings, data and Python environment"
if [ -d "$BACKUP/.venv" ]; then mv "$BACKUP/.venv" "$TARGET/.venv"; fi
if [ -d "$BACKUP/football/.venv" ]; then mv "$BACKUP/football/.venv" "$TARGET/football/.venv"; fi
LISTS=$(mktemp -d)
(cd "$BACKUP" && find . -type f ! -path './.git/*' ! -path './.venv/*' ! -path './football/.venv/*' \
    ! -path './.venv.broken-*' ! -path '*/__pycache__/*' ! -path './.pytest_cache/*' ! -name '*.pyc' ! -name run.pid) \
    | sed 's|^\./||' | sort > "$LISTS/all"
git -c core.quotepath=off ls-files | sort > "$LISTS/tracked"
comm -23 "$LISTS/all" "$LISTS/tracked" > "$LISTS/untracked"
{
    git -c core.quotepath=off check-ignore --stdin < "$LISTS/untracked" || [ $? -eq 1 ]
    grep -E '^(data|logs|backups|uploads|football/data|football/models)/' "$LISTS/untracked" || true
} | sort -u > "$LISTS/carry"
(cd "$BACKUP" && xargs -r -d '\n' -a "$LISTS/carry" cp -a --parents -t "$TARGET")
comm -23 "$LISTS/untracked" "$LISTS/carry" > "$LISTS/left"
ok "$(wc -l < "$LISTS/carry") files carried over (.env, database, logs, data, models)"
if [ -s "$LISTS/left" ]; then
    warn "$(wc -l < "$LISTS/left") old files are not part of the new version and stay only in the backup, e.g.:"
    head -5 "$LISTS/left" | sed 's/^/      /'
fi
rm -rf "$LISTS"

step "Installing the new version"
bash install.sh --skip-tests

step "Starting the app"
app_start
app_ready || restore

trap - ERR
printf '\n%sDone: %s now runs the new version (%s).%s\n' "$G$B" "$TARGET" "$(git log -1 --format='%h %s')" "$N"
echo "  Open:            http://localhost:$(app_port)/app"
echo "  Later updates:   cd $TARGET && ./update.sh"
echo "  Old install:     $BACKUP   (kept without .venv; delete it once everything looks right)"
