#!/usr/bin/env bash
# Sourced in a dedicated remote VM. All application commands enter through Sail.
SAIL=./vendor/bin/sail
IMAGE=sail-8.4/app:latest
env_file() {
    # Synthetic credentials are unique per task, never copied from a local project.
    local key pass
    key=$(openssl rand -base64 32)
    pass=$(openssl rand -hex 16)
    cat > .env <<EOF
APP_NAME=${MARINA_SAIL_APP_NAME:-Laravel}
APP_ENV=local
APP_DEBUG=true
APP_KEY=base64:$key
APP_URL=http://127.0.0.1:8181
APP_PORT=8181
VITE_PORT=5173
COMPOSE_PROJECT_NAME=${MARINA_SAIL_PROJECT:-marina}
COMPOSE_FILE=${MARINA_SAIL_COMPOSE:-compose.yaml}:../boat.yaml
WWWGROUP=$(id -g)
WWWUSER=$(id -u)
DB_CONNECTION=sqlite
DB_DATABASE=/var/www/html/database/database.sqlite
DB_USERNAME=sail
DB_PASSWORD=$pass
DB_HOST=mysql
REDIS_HOST=redis
CACHE_DRIVER=file
CACHE_STORE=file
SESSION_DRIVER=file
QUEUE_DRIVER=sync
QUEUE_CONNECTION=sync
BROADCAST_DRIVER=log
BROADCAST_CONNECTION=log
MAIL_DRIVER=log
MAIL_MAILER=log
LOG_CHANNEL=single
EOF
    if [[ -n ${MARINA_SAIL_ENV:-} ]]; then printf '%s\n' "$MARINA_SAIL_ENV" >>.env; fi
    chmod 600 .env
    mkdir -p .cache bootstrap/cache storage/{framework/{sessions,views,cache/data,testing},logs,app/public}
    if [[ -n ${MARINA_SAIL_CONFIG_DIR:-} ]]; then mkdir -p "$HOME/.config/$MARINA_SAIL_CONFIG_DIR"; fi
    touch database/database.sqlite
}
compose_files() {
    cat > "$ROOT/boat.yaml" <<'EOF'
services:
  laravel.test:
    pull_policy: never
    environment: &env
      COMPOSER_HOME: /fleet-cache/composer-home
      COMPOSER_CACHE_DIR: /fleet-cache/composer
      COREPACK_HOME: /fleet-cache/corepack
      XDG_CACHE_HOME: /fleet-cache/xdg
      XDG_DATA_HOME: /fleet-cache/data
      npm_config_cache: /fleet-cache/npm
      PNPM_HOME: /fleet-cache/pnpm-home
    volumes:
      - ../cache:/fleet-cache
  vite:
    pull_policy: never
    environment: *env
    ports: !override
      - '127.0.0.1:8181:5173'
    volumes:
      - ../cache:/fleet-cache
EOF
    cat > "$ROOT/offline.yaml" <<'EOF'
services:
  laravel.test:
    network_mode: none
    networks: !reset []
    environment:
      COMPOSER_DISABLE_NETWORK: '1'
      COREPACK_ENABLE_NETWORK: '0'
      npm_config_offline: 'true'
EOF
    cat > "$ROOT/infra.yaml" <<'EOF'
services:
  mysql:
    ports: !reset []
    pull_policy: never
  redis:
    ports: !reset []
    pull_policy: never
EOF
}
bootstrap() {
    mkdir -p "$CACHE"/{composer,composer-home,corepack,npm,pnpm-home,xdg,data}
    if [[ -f "$ROOT/composer.tar" ]]; then
        tar -xf "$ROOT/composer.tar" --no-same-owner -C "$CACHE/composer"
        rm "$ROOT/composer.tar"
    fi
    if [[ ! -x vendor/laravel/sail/bin/sail ]]; then
        python3 - "$CACHE" <<'PY'
import json,zipfile,hashlib,sys,pathlib,shutil
lock=json.load(open('composer.lock'))
p=next(p for p in lock['packages']+lock['packages-dev'] if p['name']=='laravel/sail')
f=pathlib.Path(sys.argv[1])/'composer/files/laravel/sail'/(hashlib.sha1(p['dist']['url'].encode()).hexdigest()+'.zip')
dest=pathlib.Path('vendor/laravel/sail')
with zipfile.ZipFile(f) as archive:
    if archive.comment.decode()!=p['dist']['reference']: raise SystemExit("Wrong Sail dist revision")
    for e in archive.infolist():
        if e.is_dir(): continue
        rel=pathlib.PurePosixPath(e.filename).parts[1:]
        if not rel or '..' in rel: raise SystemExit("Unsafe Sail entry")
        target=dest.joinpath(*rel)
        target.parent.mkdir(parents=True,exist_ok=True)
        with archive.open(e) as src,target.open('wb') as dst: shutil.copyfileobj(src,dst)
        if e.external_attr>>16 & 0o111: target.chmod(0o755)
PY
    fi
    mkdir -p vendor/bin
    if [[ ! -x $SAIL ]]; then ln -s ../laravel/sail/bin/sail "$SAIL"; fi
}
prepare() {
    env_file
    compose_files
    bootstrap
    for i in {1..60}; do
        if docker info >/dev/null 2>&1; then break; fi
        sleep 1
    done
    local image_inputs
    image_inputs=$( (cd vendor/laravel/sail/runtimes/8.4; sha256sum Dockerfile php.ini start-container supervisord.conf; id -g; echo 24) | sha256sum | cut -d ' ' -f 1)
    if [[ -f "$ROOT/sail.tar.zst" ]]; then
        unset MARINA_SAIL_ID
        docker load -i "$ROOT/sail.tar.zst"
        rm "$ROOT/sail.tar.zst"
        echo "$image_inputs" > "$ROOT/sail-inputs"
    fi
    if [[ -f "$ROOT/sail-inputs" ]] && [[ $(cat "$ROOT/sail-inputs") == "$image_inputs" ]]; then
        wait_image "$IMAGE"
    elif [[ -e "$ROOT/sail-inputs" ]] || ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
        unset MARINA_SAIL_ID
        docker build --build-arg WWWGROUP="$(id -g)" --build-arg NODE_VERSION=24 \
          -t "$IMAGE" vendor/laravel/sail/runtimes/8.4 >"$ROOT/build.log" 2>&1 || { tail -20 "$ROOT/build.log"; return 1; }
    fi
    echo "$image_inputs" > "$ROOT/sail-inputs"
    # Run a one-shot bootstrap container until the Laravel entry point has an autoloader.
    cat > "$ROOT/bootstrap.yaml" <<'EOF'
services:
  laravel.test:
    command: ["sleep","infinity"]
EOF
    sed -i '/^COMPOSE_FILE=/s/$/:..\/bootstrap.yaml/' .env
    "$SAIL" up -d --no-build --pull never --no-deps laravel.test
    "$SAIL" composer install --no-interaction --no-progress --prefer-dist >"$ROOT/composer.log" 2>&1 || { tail -24 "$ROOT/composer.log"; return 1; }
    "$SAIL" pnpm install --frozen-lockfile --prefer-offline --store-dir=/fleet-cache/pnpm-store --reporter=append-only >"$ROOT/pnpm.log" 2>&1 || { tail -24 "$ROOT/pnpm.log"; return 1; }
    "$SAIL" npm cache verify >/dev/null
    "$SAIL" down
    sed -i 's/:..\/bootstrap.yaml$//' .env
    if [[ -n ${MARINA_MYSQL_ID:-} && -n ${MARINA_REDIS_ID:-} ]]; then
        ensure_infra_images
    else
        for img in mysql:8.4 redis:alpine; do
            docker image inspect "$img" >/dev/null 2>&1 || docker pull "$img" >"$ROOT/pull.log"
        done
    fi
    docker image inspect --format='{{index .RepoTags 0}} {{.Id}}' "$IMAGE" mysql:8.4 redis:alpine
    warm
    "$SAIL" artisan migrate --force --no-interaction >"$ROOT/migrations.log" 2>&1 || { tail -18 "$ROOT/migrations.log"; return 1; }
    if [[ -n ${MARINA_SAIL_SEEDER:-} ]]; then "$SAIL" artisan db:seed --class="$MARINA_SAIL_SEEDER" --no-interaction; fi
    if [[ ! -e public/storage && ! -L public/storage ]]; then "$SAIL" artisan storage:link; fi
    "$SAIL" down
    # Leave no containers in the template. Boat preserves unused tagged images.
    rm -f .env
    test -s database/database.sqlite
}
warm() {
    compose_files
    select_image
    if [[ ! -f .env ]]; then env_file; fi
    # Generate a fresh optional signing key per task, never in the shared snapshot.
    local key_name=${MARINA_SAIL_GENERATE_KEY:-}
    if [[ -n $key_name ]] && ! grep -q "^$key_name=" .env; then
        printf '%s=%s\n' "$key_name" "$(openssl rand -hex 32)" >>.env
    fi
    test -s vendor/autoload.php && test -x node_modules/.bin/vite || { echo "Missing warm install" >&2; return 1; }
    wait_image "$IMAGE"
    if grep -q 'infra.yaml' .env; then
        infra_up
    else
        "$SAIL" up -d --pull never --no-build --no-deps laravel.test
    fi
    "$SAIL" artisan --version
}
wait_image() {
    local i expected="" actual
    case "$1" in
        sail-8.4/app:latest) expected=${MARINA_SAIL_ID:-} ;;
        fleet-sail-8.4:cached) expected=${MARINA_FAST_ID:-} ;;
        mysql:8.4) expected=${MARINA_MYSQL_ID:-} ;;
        redis:alpine) expected=${MARINA_REDIS_ID:-} ;;
    esac
    for i in {1..160}; do
        if actual=$(docker image inspect --format '{{.Id}}' "$1" 2>/dev/null); then
            if [[ -n $expected && $expected != "$actual" ]]; then
                echo "Unexpected image for $1. Keeping it unchanged. Check the task or start a fresh one." >&2
                return 1
            fi
            return 0
        fi
        if [[ $expected =~ ^sha256:[0-9a-f]{64}$ ]] && [[ $(docker image inspect --format '{{.Id}}' "$expected" 2>/dev/null || :) == "$expected" ]]; then
            docker image tag "$expected" "$1"
            echo "Restored $1 from its verified local image ID."
            return 0
        fi
        if [[ $1 == fleet-sail-8.4:cached && $i == 5 && -s "$CACHE/fast-sail-8.4.tar" ]]; then
            docker image load --input "$CACHE/fast-sail-8.4.tar"
        elif [[ $1 == sail-8.4/app:latest && $i == 48 && -s "$CACHE/sail-8.4.tar" ]]; then
            docker image load --input "$CACHE/sail-8.4.tar"
        fi
        sleep 1
    done
    echo "Cache miss for $1. Refusing to pull or rebuild in a task." >&2
    return 1
}
select_image() {
    if [[ -d /opt/fleet-sail-usr && -s "$CACHE/infra.tar" ]]; then
        IMAGE=fleet-sail-8.4:cached
        # Both services need the exact same immutable tree, also for offline checks.
        sed -i -e '/^    pull_policy:/i\    image: fleet-sail-8.4:cached' \
            -e '/^    volumes:$/a\      - /opt/fleet-sail-usr:/usr:ro' "$ROOT/boat.yaml"
        test "$(grep -c 'fleet-sail-usr:/usr:ro' "$ROOT/boat.yaml")" = 2
    fi
}
check_template_images() {
    if [[ -d /opt/fleet-sail-usr ]]; then
        wait_image fleet-sail-8.4:cached
        test -s "$CACHE/infra.tar"
    else
        wait_image "$IMAGE"
        ensure_infra_images
    fi
}
save_template_images() {
    # A separately saved archive can survive a snapshot that lost a tag or
    # the entire Docker image. Use only the specific images of this template.
    test -f "$ROOT/prepared" && test ! -e "$ROOT/current.patch" || return 1
    test ! -e .env || return 1
    if [[ -d /opt/fleet-sail-usr ]]; then
        docker image save -o "$CACHE/fast-sail-8.4.tar.new" fleet-sail-8.4:cached
        mv "$CACHE/fast-sail-8.4.tar.new" "$CACHE/fast-sail-8.4.tar"
        test -s "$CACHE/infra.tar"
    else
        docker image save -o "$CACHE/sail-8.4.tar.new" "$IMAGE"
        mv "$CACHE/sail-8.4.tar.new" "$CACHE/sail-8.4.tar"
        docker image save -o "$CACHE/infra.tar.new" mysql:8.4 redis:alpine
        mv "$CACHE/infra.tar.new" "$CACHE/infra.tar"
    fi
    du -h "$CACHE/"*.tar
}
ensure_infra_images() {
    if [[ -s "$CACHE/infra.tar" ]] && ! docker image inspect mysql:8.4 redis:alpine >/dev/null 2>&1; then
        local tag
        for tag in mysql:8.4 redis:alpine; do
            if docker image inspect "$tag" >/dev/null 2>&1; then wait_image "$tag" || return; fi
        done
        docker image load -i "$CACHE/infra.tar"
    fi
    wait_image mysql:8.4
    wait_image redis:alpine
}
verify() {
    compose_files
    select_image
    wait_image "$IMAGE"
    ensure_infra_images
    if [[ ! -f .env ]]; then env_file; fi
    if grep -q 'infra.yaml' .env; then echo 'Use a separate SQLite task for offline checks.' >&2; return 1; fi
    cp .env "$ROOT/before-verify.env"
    trap 'mv "$ROOT/before-verify.env" .env; "$SAIL" up -d --no-build --pull never --no-deps laravel.test' EXIT
    sed -i '/^COMPOSE_FILE=/s/$/:..\/offline.yaml/' .env
    "$SAIL" up -d --pull never --no-build --no-deps laravel.test
    local cid
    cid=$(docker compose ps -q laravel.test)
    test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$cid")" = none
    echo "Verified isolated container network. No registry access."
    "$SAIL" artisan --version
    "$SAIL" pnpm --version
    "$SAIL" pnpm exec vite --version
    "$SAIL" composer --version
    "$SAIL" npm --version
}
cache_check_sail() {
    local img cid
    env_file
    compose_files
    select_image
    ensure_infra_images
    for img in "$IMAGE" mysql:8.4 redis:alpine; do
        wait_image "$img"
        docker image inspect --format '{{index .RepoTags 0}} {{.Id}}' "$img"
    done
    bootstrap
    cat > "$ROOT/check.yaml" <<'EOF'
services:
  laravel.test:
    command: ["sleep","infinity"]
    cpus: 1
    mem_limit: 1500m
EOF
    sed -i -e '/^COMPOSE_FILE=/s/$/:..\/offline.yaml:..\/check.yaml/' \
        -e "s/^COMPOSE_PROJECT_NAME=.*/COMPOSE_PROJECT_NAME=marinacheck$(openssl rand -hex 5)/" .env
    touch "$ROOT/compose-started"
    "$SAIL" up -d --no-build --pull never --no-deps laravel.test
    cid=$(docker compose ps -q laravel.test)
    test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$cid")" = none
    echo 'Network disabled. Reinstalling into a clean directory.'
    time "$SAIL" composer install --no-interaction --prefer-dist --no-progress >"$ROOT/composer.log" 2>&1 || { tail -16 "$ROOT/composer.log"; return 1; }
    time "$SAIL" pnpm install --offline --frozen-lockfile --store-dir=/fleet-cache/pnpm-store --reporter=append-only >"$ROOT/pnpm.log" 2>&1 || { tail -16 "$ROOT/pnpm.log"; return 1; }
    tail -4 "$ROOT/pnpm.log"
    "$SAIL" pnpm exec vite --version
}
frontend() {
    local port=${1:-8181} host=127.0.0.1
    [[ $port =~ ^[1-9][0-9]{3,4}$ ]] && (( port >= 1024 && port <= 65535 )) || { echo 'Invalid port' >&2; return 1; }
    if [[ ! -f .env ]]; then env_file; fi
    if [[ $port != 8181 ]]; then host="marina-$port.localhost"; fi
    if ! grep -Fxq "APP_URL=http://$host:$port" .env; then
        sed -i "s|^APP_URL=.*|APP_URL=http://$host:$port|" .env
    fi
    warm
    "$SAIL" up -d --no-build --pull never vite
    for i in {1..60}; do
        if curl -fsS http://127.0.0.1:8181/@vite/client -o /dev/null 2>/dev/null; then echo "Vite ready on loopback 8181"; return; fi
        sleep 1
    done
    "$SAIL" logs --tail=15 vite
    return 1
}
infra_up() {
    ensure_infra_images
    # Compose --wait can return early on restored health metadata. Require
    # a real authenticated query against the app database and a Redis PONG.
    "$SAIL" up -d --no-build --pull never mysql redis laravel.test
    local deadline=$((SECONDS + ${1:-120})) mysql redis
    while :; do
        mysql=waiting
        redis=waiting
        if timeout 8 "$SAIL" exec -T mysql sh -ec '
            MYSQL_PWD="$MYSQL_PASSWORD" mysql --connect-timeout=3 -h127.0.0.1 \
                --user="$MYSQL_USER" --database="$MYSQL_DATABASE" --batch --skip-column-names -e "SELECT 1"
        ' 2>/dev/null | grep -qx 1; then mysql=ready; fi
        if timeout 8 "$SAIL" exec -T redis redis-cli --raw ping 2>/dev/null | grep -qx PONG; then redis=ready; fi
        if [[ $mysql == ready && $redis == ready ]]; then
            echo "MySQL and Redis probes passed"
            return 0
        fi
        if (( SECONDS >= deadline )); then break; fi
        sleep 2
    done
    echo "Service probes timed out (mysql=$mysql redis=$redis). Check marina inspect and retry marina up." >&2
    "$SAIL" ps -a --format '{{.Service}} {{.State}} {{.Health}}' >&2 || :
    return 1
}
infra() {
    compose_files
    select_image
    if [[ ! -f .env ]]; then env_file; fi
    sed -i -e "s|^COMPOSE_FILE=.*|COMPOSE_FILE=${MARINA_SAIL_INFRA_COMPOSE:-compose.yaml}:../boat.yaml:../infra.yaml|" \
        -e 's/^DB_CONNECTION=.*/DB_CONNECTION=mysql/' -e "s/^DB_DATABASE=.*/DB_DATABASE=${MARINA_SAIL_DATABASE:-marina}/" \
        -e 's/^QUEUE_DRIVER=.*/QUEUE_DRIVER=redis/' -e 's/^QUEUE_CONNECTION=.*/QUEUE_CONNECTION=redis/' \
        -e 's/^CACHE_DRIVER=.*/CACHE_DRIVER=redis/' -e 's/^CACHE_STORE=.*/CACHE_STORE=redis/' .env
    infra_up
    "$SAIL" artisan migrate --no-interaction
    if [[ ! -e "$ROOT/infra-ready" ]]; then
        if [[ -n ${MARINA_SAIL_SEEDER:-} ]]; then "$SAIL" artisan db:seed --class="$MARINA_SAIL_SEEDER" --no-interaction; fi
        touch "$ROOT/infra-ready"
    fi
}
