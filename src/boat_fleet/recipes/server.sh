#!/usr/bin/env bash
# D&D Companion uses a Vite frontend and a separate Laravel API.
set -euo pipefail
root="$HOME/fleet"
test "$PWD" = "$root/app" && test -f server/composer.lock
mkdir -p "$COMPOSER_CACHE_DIR"
if [[ -e "$root/composer.tar" ]]; then
    tar -xf "$root/composer.tar" --no-same-owner -C "$COMPOSER_CACHE_DIR"
    rm "$root/composer.tar"
fi
if ! php -r 'exit((int) (!extension_loaded("pdo_sqlite") || !extension_loaded("mbstring") || !extension_loaded("dom")));'; then
    sudo -n apt-get update -qq
    sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -qq -y php8.4-sqlite3 php8.4-mbstring php8.4-xml
fi
npm run build:rules
(
    cd server
    mkdir -p database bootstrap/cache storage/{framework/{sessions,views,cache/data,testing},logs,app/private}
    composer install --no-interaction --no-progress --prefer-dist >"$root/composer.log" 2>&1 || { tail -18 "$root/composer.log"; exit 1; }
    composer setup --no-interaction
    rm -f .env
    test -s database/database.sqlite
)
touch "$root/dnd-ready"
