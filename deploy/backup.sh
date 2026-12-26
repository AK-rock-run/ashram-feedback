#!/usr/bin/env bash
# Nightly backup of the database and voice files. Copy the backups folder off the server too
# (another machine, USB, or cloud drive) - a backup on the same disk does not survive a disk failure.
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$APP_DIR/backups"; mkdir -p "$OUT"
STAMP="$(date +%F)"
if [ -f "$APP_DIR/data/feedback.db" ]; then
  python3 - "$APP_DIR/data/feedback.db" "$OUT/feedback-$STAMP.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1]); dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()
PY
fi
[ -d "$APP_DIR/data/audio" ] && tar -czf "$OUT/audio-$STAMP.tar.gz" -C "$APP_DIR/data" audio
find "$OUT" -type f -mtime +14 -delete
