#!/bin/sh
# uninstall.sh — remove the launchd agent. data/ and logs/ are kept.
LABEL="local.ai-session-backup"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
echo "uninstalled (data/ and logs/ kept)"
