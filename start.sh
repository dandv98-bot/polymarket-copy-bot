#!/bin/bash

LOCKFILE=/tmp/polymarket_bot.lock
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Prevent duplicate instances
if [ -f "$LOCKFILE" ] && kill -0 $(cat "$LOCKFILE") 2>/dev/null; then
    echo "Polymarket bot already running, exiting."
    exit 1
fi
echo $$ > "$LOCKFILE"
trap "rm -f $LOCKFILE" EXIT

# Load environment variables
set -a; source "$SCRIPT_DIR/.env"; set +a

exec python3 -u "$SCRIPT_DIR/polymarket_bot.py"
