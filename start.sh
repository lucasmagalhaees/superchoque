#!/bin/sh
# Sobe o Local Bot API Server (se tiver TELEGRAM_API_ID/HASH) e depois o bot.
set -e

if [ -n "$TELEGRAM_API_ID" ] && [ -n "$TELEGRAM_API_HASH" ]; then
    mkdir -p /tmp/tgapi
    telegram-bot-api --local \
        --api-id="$TELEGRAM_API_ID" --api-hash="$TELEGRAM_API_HASH" \
        --dir=/tmp/tgapi --temp-dir=/tmp/tgapi-tmp \
        --http-ip-address=127.0.0.1 --http-port=8081 &

    # espera a porta abrir (até ~30 s)
    i=0
    until python -c "import socket; socket.create_connection(('127.0.0.1', 8081), 1)" 2>/dev/null; do
        i=$((i + 1))
        [ "$i" -ge 60 ] && echo "telegram-bot-api não subiu" && exit 1
        sleep 0.5
    done
    echo "telegram-bot-api no ar"
fi

exec python -u bot.py
