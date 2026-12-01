#!/bin/bash
# agy-collab installer (idempotent). Run once per machine:
#   bash <skill dir>/scripts/install.sh                                               # install / repair
#   bash .../install.sh --uninstall                                                    # remove links + launchd job
# Creates: ~/.claude/skills/agy-collab -> skill folder, ~/.local/bin/agy-collab -> agy_run.py,
#          ~/Library/LaunchAgents/com.<user>.agy-collab.update.plist (agy update at login + every 6 h).
# Optional: put a short background of yourself in ~/.config/agy-collab/profile.md (sent to Gemini as context).
set -eu
SKILL="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="com.$(id -un).agy-collab.update"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
STATE="$HOME/.cache/agy-collab"

if [ "${1:-}" = "--uninstall" ]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  [ -L "$HOME/.claude/skills/agy-collab" ] && rm "$HOME/.claude/skills/agy-collab"
  [ -L "$HOME/.local/bin/agy-collab" ] && rm "$HOME/.local/bin/agy-collab"
  echo "uninstalled (state kept in $STATE)"; exit 0
fi

chmod +x "$SKILL/scripts/agy_run.py" "$SKILL/scripts/agy_update.sh"
mkdir -p "$HOME/.claude/skills" "$HOME/.local/bin" "$STATE" "$HOME/Library/LaunchAgents"
ln -sfn "$SKILL" "$HOME/.claude/skills/agy-collab"
ln -sfn "$SKILL/scripts/agy_run.py" "$HOME/.local/bin/agy-collab"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$SKILL/scripts/agy_update.sh</string></array>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>21600</integer>
  <key>ProcessType</key><string>Background</string>
  <key>LowPriorityIO</key><true/>
  <key>Nice</key><integer>10</integer>
  <key>StandardOutPath</key><string>$STATE/launchd.out.log</string>
  <key>StandardErrorPath</key><string>$STATE/launchd.err.log</string>
</dict>
</plist>
EOF
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "installed: skill link, ~/.local/bin/agy-collab, launchd job $LABEL"
