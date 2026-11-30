#!/usr/bin/env bash
# One container, two roles: the licence API answers Obsession.exe and the bot answers Discord.
set -euo pipefail
cd "$(dirname "$0")"
export OPOSSUM_BIND="${OPOSSUM_BIND:-0.0.0.0}"
python api.py &
API=$!
python bot.py &
BOT=$!
trap 'kill $API $BOT 2>/dev/null || true' TERM INT
# If either side dies, stop the container so the platform restarts both.
wait -n
kill $API $BOT 2>/dev/null || true
