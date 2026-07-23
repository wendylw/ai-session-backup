#!/bin/sh
# package.sh — build ai-session-backup.zip for sharing (excludes data/, logs/, .git/).
# Re-run after any update to produce a fresh package.
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
BASE="$(basename "$DIR")"
OUT="$DIR/ai-session-backup.zip"

rm -f "$OUT"
cd "$DIR/.." && zip -rq "$OUT" "$BASE" \
    -x "$BASE/data/*" "$BASE/logs/*" "$BASE/.git/*" "$BASE/config.json" \
       "$BASE/.DS_Store" "$BASE/__pycache__/*" "$BASE/ai-session-backup.zip"

echo "built: $OUT"
unzip -l "$OUT"
