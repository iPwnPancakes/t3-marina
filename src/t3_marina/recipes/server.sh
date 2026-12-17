#!/usr/bin/env bash
# Prepare a Vite frontend and a Laravel API in server/.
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
if [[ -n ${MARINA_SERVER_NPM_SCRIPT:-} ]]; then npm run "$MARINA_SERVER_NPM_SCRIPT"; fi
(
    cd server
    mkdir -p database bootstrap/cache storage/{framework/{sessions,views,cache/data,testing},logs,app/private}
    composer install --no-interaction --no-progress --prefer-dist >"$root/composer.log" 2>&1 || { tail -18 "$root/composer.log"; exit 1; }
    if [[ -n ${MARINA_SERVER_COMPOSER_SCRIPT:-} ]]; then
        composer run-script --no-interaction "$MARINA_SERVER_COMPOSER_SCRIPT"
    else
        touch database/database.sqlite
        APP_ENV=local DB_CONNECTION=sqlite DB_DATABASE="$PWD/database/database.sqlite" php artisan migrate --no-interaction
    fi
    rm -f .env
    test -s database/database.sqlite
)
