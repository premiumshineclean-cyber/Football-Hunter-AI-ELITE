#!/usr/bin/env bash
# Update this install to the newest code of its git branch, then restart it the way it already runs.
#
#   ./update.sh
#
# Steps: fetch the branch -> stop the app -> fast-forward the code -> ./install.sh --skip-tests
#        (dependencies, database backup, migrations) -> start -> check that the app really answers.
# If the new version does not answer, the code and the database go back to how they were and the
# previous version is started again. The app is left running either way.
set -Eeuo pipefail
cd "$(dirname "$0")"
. scripts/app.sh

[ -d .git ] || { fail "this folder is not a git checkout: run the one-time upgrade (scripts/upgrade.sh) first"; exit 1; }
if ! git diff --quiet || ! git diff --cached --quiet; then
    fail "files that git tracks were changed in this folder:"
    git status --short --untracked-files=no | head -20
    echo "    keep a copy of what you need, undo them with:  git checkout -- .   then run ./update.sh again"
    exit 1
fi
BRANCH=$(git rev-parse --abbrev-ref HEAD)
OLD=$(git rev-parse HEAD)

step "Looking for a new version of $BRANCH"
git fetch --quiet origin "$BRANCH" || { fail "could not reach GitHub (if you are signed out: gh auth login)"; exit 1; }
NEW=$(git rev-parse FETCH_HEAD)
if [ "$OLD" = "$NEW" ]; then
    ok "already up to date: $(git log -1 --format='%h %s')"
    if [ -f run.pid ] && kill -0 "$(cat run.pid)" 2>/dev/null; then
        ok "the app is running: http://localhost:$(app_port)/app"
        exit 0
    fi
    step "Starting the app"
    app_start
    if app_ready; then exit 0; fi
    app_logs_tail
    exit 1
fi
if ! git merge-base --is-ancestor "$OLD" "$NEW"; then
    fail "the branch on GitHub was rewritten, so it cannot be fast-forwarded; nothing was changed"
    exit 1
fi
git log --format='  • %s' "$OLD..$NEW" | head -15

step "Stopping the app"
app_stop || { fail "nothing was changed"; exit 1; }
ok "stopped"

BACKUPS_BEFORE=$(ls -1 backups 2>/dev/null | sort || true)
rollback() {
    trap - ERR
    fail "the new version did not start; going back to the previous one"
    app_logs_tail
    app_stop || true
    git reset --quiet --hard "$OLD"
    local made db
    made=$(comm -13 <(printf '%s\n' "$BACKUPS_BEFORE") <(ls -1 backups 2>/dev/null | sort) | head -1)
    db=$(.venv/bin/python -c 'from football_hunter.config import get_settings as g; u = g().sync_database_url; print(u[10:] if u.startswith("sqlite:///") else "")' 2>/dev/null || true)
    if [ -n "$made" ] && [ -n "$db" ]; then
        .venv/bin/python - "backups/$made" "$db" <<'PY'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as src, sqlite3.connect(sys.argv[2]) as dst:
    src.backup(dst)  # the database as it was right before this update
PY
        ok "database restored from backups/$made"
    fi
    .venv/bin/python -m pip install --quiet -r requirements-dev.txt || true
    if app_start && app_ready; then ok "the previous version is running again"; else fail "the previous version did not start either: see $(app_log)"; fi
    exit 1
}
trap rollback ERR

step "Installing $(git log -1 --format='%h' "$NEW")"
git merge --quiet --ff-only "$NEW"
bash install.sh --skip-tests

step "Starting the app"
app_start
app_ready || rollback
ok "updated to $(git log -1 --format='%h %s')"
echo "  Open: http://localhost:$(app_port)/app"
