#!/bin/bash
# agy-collab: keep the Antigravity CLI (agy) current.
# Run by launchd (com.<user>.agy-collab.update: at login and every 6 h) and, as a fallback,
# fired detached by agy_run.py when no check happened in 24 h. Never blocks Claude Code.
# On a version change it logs the new release notes and refreshes the frontier-model cache.
set -u
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
STATE="${AGY_COLLAB_HOME:-$HOME/.cache/agy-collab}"
LOG="$STATE/update.log"
LOCK="$STATE/update.lock.d"
VERBOSE=0; [ "${1:-}" = "--verbose" ] && VERBOSE=1
mkdir -p "$STATE"

say() { echo "$(date '+%F %T') $*" >> "$LOG"; [ $VERBOSE = 1 ] && echo "$*"; }

# single instance (stale lock > 30 min is removed)
if ! mkdir "$LOCK" 2>/dev/null; then
  if [ -n "$(find "$LOCK" -maxdepth 0 -mmin +30 2>/dev/null)" ]; then rmdir "$LOCK" 2>/dev/null; mkdir "$LOCK" 2>/dev/null || exit 0
  else [ $VERBOSE = 1 ] && echo "another update check is running"; exit 0; fi
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT

AGY="$(command -v agy || echo "$HOME/.local/bin/agy")"
[ -x "$AGY" ] || { say "agy not found"; exit 1; }

before="$("$AGY" --version 2>/dev/null)"
out="$(perl -e 'alarm 300; exec @ARGV' "$AGY" update </dev/null 2>&1)"; rc=$?
after="$("$AGY" --version 2>/dev/null)"
touch "$STATE/last_update_check"

if [ $rc -ne 0 ]; then
  say "update check failed (rc=$rc, version $before): $(echo "$out" | tail -3 | tr '\n' ' ')"
  exit 1
fi
if [ "$before" != "$after" ]; then
  say "UPDATED agy $before -> $after"
  { echo "---- release notes for $after ($(date '+%F')) ----"; "$AGY" changelog 2>/dev/null | awk '/^[0-9]+\.[0-9]+\.[0-9]+:/{n++} n<=1' | head -40; } >> "$STATE/changelog_seen.log"
  rm -f "$STATE/model_cache.json"   # next run re-detects the frontier model for the new version
  python3 "$(dirname "$0")/agy_run.py" models >> "$LOG" 2>&1
else
  say "up to date ($after)"
fi
# keep the log short
tail -n 400 "$LOG" > "$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG"
exit 0
