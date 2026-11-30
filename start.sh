#!/usr/bin/env bash
# One container, two roles: the licence API answers Obsession.exe and the bot answers Discord.
# Both are restarted in place, so a single crash never leaves the service dead until a redeploy.
set -uo pipefail
cd "$(dirname "$0")"
export OPOSSUM_BIND="${OPOSSUM_BIND:-0.0.0.0}"

api_loop() {
    while true; do
        python api.py
        echo "api exited with $?, restarting in 3s" >&2
        sleep 3
    done
}

bot_loop() {
    while true; do
        python bot.py
        echo "bot exited with $?, restarting in 5s" >&2
        sleep 5
    done
}

api_loop &
API=$!
bot_loop &
BOT=$!
trap 'kill $API $BOT 2>/dev/null; pkill -f "python (api|bot).py" 2>/dev/null; exit 0' TERM INT
wait -n
