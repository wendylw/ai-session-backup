#!/bin/sh
# install.sh — register ai-session-backup as a launchd agent (macOS),
# running every 15 minutes. Safe to re-run (idempotent).
#
# Usage: ./install.sh [--tools claude,codex,gemini,kimi]
#   --tools   back up only these tools; saved to config.json (delete that file
#             or reinstall with the full list to go back to all tools)
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="local.ai-session-backup"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

TOOLS=""
while [ $# -gt 0 ]; do
    case "$1" in
        --tools) TOOLS="$2"; shift 2 ;;
        *) echo "unknown option: $1 (usage: ./install.sh [--tools claude,kimi,...])" >&2; exit 1 ;;
    esac
done

if [ -n "$TOOLS" ]; then
    TOOLS="$(printf '%s' "$TOOLS" | tr -d ' ')"
    VALID="$(/usr/bin/python3 "$DIR/session_backup.py" --list-tools)"
    OLD_IFS=$IFS; IFS=','
    for t in $TOOLS; do
        case ",$VALID," in
            *",$t,"*) ;;
            *) IFS=$OLD_IFS; echo "unknown tool: $t (choose from $VALID)" >&2; exit 1 ;;
        esac
    done
    IFS=$OLD_IFS
    TOOLS_JSON="$(printf '%s' "$TOOLS" | awk -F, '{for(i=1;i<=NF;i++) printf "%s\"%s\"", (i>1?", ":""), $i}')"
    printf '{\n  "tools": [%s]\n}\n' "$TOOLS_JSON" > "$DIR/config.json"
    echo "wrote $DIR/config.json (tools: $TOOLS)"
fi

mkdir -p "$DIR/logs" "$HOME/Library/LaunchAgents"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$DIR/ai-session-backup</string>
    </array>
    <key>StartInterval</key>
    <integer>900</integer>
    <key>RunAtLoad</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$DIR/logs/backup.log</string>
    <key>StandardErrorPath</key>
    <string>$DIR/logs/backup.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl kickstart "gui/$(id -u)/$LABEL"

echo "installed: $LABEL runs every 15 min"
echo "log: $DIR/logs/backup.log"
