#!/usr/bin/env bash
# One container, two roles: the licence API answers Obsession.exe and the bot answers Discord.
# Both run in supervised loops, so a crash costs seconds instead of waiting for a redeploy.
set -uo pipefail
cd "$(dirname "$0")"
export OPOSSUM_BIND="${OPOSSUM_BIND:-0.0.0.0}"
export PYTHONUNBUFFERED=1

stamp() { date -u "+%Y-%m-%dT%H:%M:%SZ"; }

api_loop() {
    local backoff=2
    while true; do
        python -u api.py
        local code=$?
        echo "$(stamp) [start.sh] api.py exited with $code; restarting in ${backoff}s" >&2
        sleep "$backoff"
        backoff=$(( backoff < 30 ? backoff * 2 : 30 ))
        # A long healthy run resets the backoff instead of leaving it at 30s.
        [ "$code" -eq 0 ] && backoff=2
    done
}

bot_loop() {
    local backoff=3
    while true; do
        python -u bot.py
        local code=$?
        echo "$(stamp) [start.sh] bot.py exited with $code; restarting in ${backoff}s" >&2
        sleep "$backoff"
        backoff=$(( backoff < 30 ? backoff * 2 : 30 ))
        [ "$code" -eq 0 ] && backoff=3
    done
}

api_loop &
API=$!
bot_loop &
BOT=$!
trap 'echo "$(stamp) [start.sh] stopping"; kill "$API" "$BOT" 2>/dev/null; pkill -f "python -u (api|bot).py" 2>/dev/null; exit 0' TERM INT
# If either supervisor dies the whole container exits and the platform restarts both cleanly.
wait -n
echo "$(stamp) [start.sh] a supervisor stopped; exiting for a clean restart" >&2
kill "$API" "$BOT" 2>/dev/null
exit 1
