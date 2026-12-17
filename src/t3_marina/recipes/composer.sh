#!/usr/bin/env bash
# Cache locked PHP packages in the VM. No database, workers or services start.
set -euo pipefail
root="$HOME/fleet"
test "$PWD" = "$root/app" && test -n "$MARINA_COMPOSER_DIR"
cd "$MARINA_COMPOSER_DIR"
[[ "$PWD" == "$root/app" || "$PWD" == "$root/app/"* ]]
test -f composer.json
if [[ ! -f composer.lock ]]; then
    grep -Eq '^/?composer\.lock$' .gitignore || exit 1
fi
mkdir -p "$COMPOSER_CACHE_DIR"
if [[ -e "$root/composer.tar" ]]; then
    tar -xf "$root/composer.tar" --no-same-owner -C "$COMPOSER_CACHE_DIR"
    rm "$root/composer.tar"
fi
if ! php -r 'exit((int) (PHP_VERSION_ID < 80400 || array_diff(["curl","dom","mbstring","pdo_sqlite","sockets","zip"],get_loaded_extensions())));'; then
    sudo -n apt-get update -qq
    sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -qq -y php8.4-cli php8.4-curl php8.4-xml php8.4-mbstring php8.4-sqlite3 php8.4-zip unzip
fi
if [[ -f artisan ]]; then
    mkdir -p bootstrap/cache storage/{framework/{sessions,views,cache/data,testing},logs,app/private}
fi
composer install --no-interaction --no-progress --no-scripts --prefer-dist >"$root/composer.log" 2>&1 || { tail -16 "$root/composer.log"; exit 1; }
test -s vendor/autoload.php && test -s composer.lock
printf '%s\n' "$MARINA_COMPOSER_DIR" >"$root/composer-dir"
