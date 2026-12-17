#!/usr/bin/env bash
set -euo pipefail
ROOT="$HOME/fleet"
APP="$ROOT/app"
CACHE="$ROOT/cache"
mkdir -p "$APP" "$CACHE"
cd "$APP"
export CI=1 EXPO_NO_TELEMETRY=1
export npm_config_cache="$CACHE/npm" PNPM_HOME="$CACHE/pnpm-home" COREPACK_HOME="$CACHE/corepack"
export GRADLE_USER_HOME="$CACHE/gradle" ANDROID_HOME="$ROOT/sdk" ANDROID_SDK_ROOT="$ROOT/sdk"
export PATH="$ROOT/bin:$PNPM_HOME:$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:$ANDROID_HOME/cmdline-tools/latest/bin:$PATH"
if [[ -f "$ROOT/java-home" ]]; then
    JAVA_HOME=$(cat "$ROOT/java-home")
    export JAVA_HOME PATH="$JAVA_HOME/bin:$PATH"
fi
profile=$(cat "$ROOT/profile")
if [[ $profile == monitor ]]; then
    source "$ROOT/monitor.sh"
else
    source "$ROOT/node.sh"
fi

# A mirror is generated from a filtered commit. Never pull a token or .git directory from the host.
source_files() {
    if [[ ! -f "$ROOT/initialized" ]]; then
        tar -xzf "$ROOT/source.tar.gz" -C "$APP" --no-same-owner
        git init -q -b fleet
        git add -f -- .
        git -c user.name=Fleet -c user.email=fleet@localhost -c commit.gpgsign=false commit -qm "Prepared source"
        touch "$ROOT/initialized"
        rm "$ROOT/source.tar.gz"
    fi
}

update_workspace() {
    [[ -f "$ROOT/next.patch" ]]
    if [[ -s "$ROOT/current.patch" ]]; then
        git apply --reverse --check "$ROOT/current.patch"
        git apply --reverse "$ROOT/current.patch"
    fi
    if [[ -s "$ROOT/next.patch" ]] && ! git apply --whitespace=nowarn "$ROOT/next.patch"; then
        if [[ -s "$ROOT/current.patch" ]]; then git apply --whitespace=nowarn "$ROOT/current.patch"; fi
        echo "Changes conflict with sandbox files. The new patch was not applied." >&2
        exit 1
    fi
    mv "$ROOT/next.patch" "$ROOT/current.patch"
}

# Prove a fork can reinstall using only the saved caches. Work in a disposable
# copy of the filtered template so an existing task's files and services survive.
check_cache() (
    [[ $profile != shell || -s "$ROOT/composer-dir" || -f "$ROOT/uv-ready" ]] || { echo 'No dependency cache configured for shell'; exit 1; }
    local scratch
    scratch=$(mktemp -d "$ROOT/check.XXXXXXXX")
    trap 'cd "$HOME"; if [[ -e "$scratch/compose-started" ]]; then (cd "$scratch/app" && ./vendor/bin/sail down) || exit 1; fi; python3 -c "import shutil,sys;shutil.rmtree(sys.argv[1])" "$scratch"' EXIT
    mkdir "$scratch/app"
    git archive HEAD | tar xf - -C "$scratch/app"
    cd "$scratch/app"
    if [[ $profile == monitor ]]; then
        ln -s "$CACHE" "$scratch/cache"
        ROOT="$scratch"
        APP="$scratch/app"
        cache_check_monitor
    elif [[ $profile != shell ]]; then
        export npm_config_offline=true COREPACK_ENABLE_NETWORK=0
        if [[ -f pnpm-lock.yaml ]]; then
            pnpm install --offline --frozen-lockfile --store-dir="$CACHE/pnpm-store" --reporter=append-only
        else
            npm ci --offline --no-fund --no-audit
        fi
        test -d node_modules
        echo "Offline package install passed in a clean directory."
        if [[ -f "$ROOT/dnd-ready" ]]; then
            (cd server && COMPOSER_CACHE_DIR="$CACHE/composer" COMPOSER_DISABLE_NETWORK=1 composer install --no-interaction --no-progress --prefer-dist >"$scratch/composer.log" 2>&1) || { tail -18 "$scratch/composer.log"; exit 1; }
            test -s server/vendor/autoload.php
            echo "Offline Composer install passed in a clean directory."
        fi
    fi
    if [[ -s "$ROOT/composer-dir" ]]; then
        local php_dir
        php_dir=$(cat "$ROOT/composer-dir")
        [[ $php_dir =~ ^[a-zA-Z0-9_./-]+$ && $php_dir != /* && "/$php_dir/" != *"/../"* ]] || exit 1
        if [[ ! -f "$php_dir/composer.lock" ]]; then
            cp "$APP/$php_dir/composer.lock" "$php_dir/composer.lock"
        fi
        (cd "$php_dir" && COMPOSER_CACHE_DIR="$CACHE/composer" COMPOSER_DISABLE_NETWORK=1 composer install --no-interaction --no-progress --prefer-dist --no-scripts >"$scratch/composer.log" 2>&1) || { tail -16 "$scratch/composer.log"; exit 1; }
        test -s "$php_dir/vendor/autoload.php"
        echo "Offline Composer install passed in a clean directory."
    fi
    if [[ -f "$ROOT/uv-ready" ]]; then
        uv sync --locked --offline --all-groups
        test -x .venv/bin/python
        echo "Offline uv install passed in a clean directory."
    fi
)

# pnpm 11 verifies lockfile policy using a second registry metadata cache.
# Boat skips ~/.cache. Keep that metadata with the persistent package store.
if [[ $profile == node || $profile == android ]]; then
    export XDG_CACHE_HOME="$CACHE/xdg"
fi

action=$1
shift
case "$action" in
    prepare)
        source_files
        prepare
        touch "$ROOT/prepared"
        ;;
    reset-template)
        # The caller just forked a stopped, prepared base. Only the new copy is reset.
        test -f "$ROOT/prepared" && test -f "$ROOT/initialized" || { echo "Unrecognized template. Use --cold." >&2; exit 1; }
        test ! -e "$ROOT/current.patch" && test ! -e "$ROOT/t3-data" || exit 1
        test "$(realpath "$APP")" = "$HOME/fleet/app"
        test -d "$APP/.git" && test ! -L "$APP" || exit 1
        git diff --quiet HEAD -- || { echo "Unexpected tracked edits in template. Use --cold." >&2; exit 1; }
        cd "$ROOT"
        python3 -c 'import shutil;shutil.rmtree("app")'
        rm -f initialized prepared dev.apk dnd-ready composer-dir uv-ready
        ;;
    warm)
        if [[ -s "$ROOT/composer-dir" ]]; then
            test -s "$(cat "$ROOT/composer-dir")/vendor/autoload.php" || { echo "Composer install missing." >&2; exit 1; }
        fi
        if [[ -f "$ROOT/uv-ready" ]]; then
            test -x .venv/bin/python && test -x "$ROOT/bin/uv" || { echo "Python install missing." >&2; exit 1; }
        fi
        warm "$@"
        ;;
    wait-images) wait_image "$IMAGE"; ensure_infra_images ;;
    check-images) check_template_images ;;
    save-images) save_template_images ;;
    verify) verify ;;
    cache-test) check_cache ;;
    frontend)
        if [[ $profile == node && -f "$ROOT/dnd-ready" ]]; then dnd_frontend "$@"; else frontend "$@"; fi
        ;;
    infra) infra ;;
    android) android "$@" ;;
    install) install_android ;;
    prime-metro) prime_metro ;;
    sync) update_workspace ;;
    exec) exec "$@" ;;
    usage)
        df -h "$ROOT"
        du -sh "$CACHE" "$APP" "$ROOT/sdk" "$ROOT/avd" "$ROOT"/t3-* 2>/dev/null || :
        if command -v docker >/dev/null; then docker system df; fi
        ;;
    *) echo "Unknown action" >&2; exit 2 ;;
esac
