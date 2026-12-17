#!/usr/bin/env bash
# Sourced in an isolated Boat VM. The host agent and account credentials stay local.
export PATH="$ROOT/node/bin:$PATH"
export EXPO_NO_DOTENV=1
export SENTRY_DISABLE_AUTO_UPLOAD=true
export ANDROID_AVD_HOME="$ROOT/avd"
avd_name=Marina
# Reuse the original AVD on existing Android snapshots.
if [[ ! -f "$ANDROID_AVD_HOME/Marina.ini" && -f "$ANDROID_AVD_HOME/Fleet.ini" ]]; then avd_name=Fleet; fi

node_install() {
    mkdir -p "$ROOT"/{bin,node} "$CACHE/npm"
    local version manager
    version=""
    if [[ -f .nvmrc ]]; then version=$(tr -d "[:space:]" < .nvmrc); fi
    version=${version#v}
    if [[ ! $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then version=24.24.0; fi
    if [[ ! -x "$ROOT/node/bin/node" ]] || [[ $("$ROOT/node/bin/node" --version) != "v$version" ]]; then
        (
            cd "$ROOT"
            file="node-v$version-linux-x64.tar.xz"
            curl -fsSL --retry 3 "https://nodejs.org/dist/v$version/$file" -o "$file"
            curl -fsSL --retry 3 "https://nodejs.org/dist/v$version/SHASUMS256.txt" | awk -v f="$file" '$2==f' | sha256sum -c -
            tar xJf "$file" -C node --strip-components=1
            rm "$file"
        )
    fi
    node --version
    if [[ -f pnpm-lock.yaml ]]; then
        manager=$(node -p 'require("./package.json").packageManager?.split("+")[0]??""')
        [[ $manager =~ ^pnpm@[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "Pin pnpm in package.json" >&2; return 1; }
        npm install --no-audit --no-fund --prefix "$ROOT/node" -g "$manager" --force > "$ROOT/manager.log" 2>&1 || { tail -12 "$ROOT/manager.log"; return 1; }
        pnpm install --frozen-lockfile --store-dir="$CACHE/pnpm-store" --prefer-offline --reporter=append-only > "$ROOT/pnpm.log" 2>&1 || { tail -16 "$ROOT/pnpm.log"; return 1; }
    elif [[ -f package-lock.json ]]; then
        npm ci --no-audit --no-fund --prefer-offline
    else
        echo "Node profiles require a package-lock.json or pnpm-lock.yaml" >&2; return 1
    fi
}

android_sdk() {
    if ! command -v sdkmanager >/dev/null || [[ ! -x /usr/lib/jvm/java-21-openjdk-amd64/bin/javac ]]; then
        sudo -n apt-get update -qq
        sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq openjdk-21-jdk-headless unzip libnss3 libpulse0 libx11-6 libgl1 libxcomposite1 libxdamage1 libxrandr2 libxtst6 libxkbcommon0 libxcb-cursor0 libvulkan1 >"$ROOT/apt.log" 2>&1 || { tail -16 "$ROOT/apt.log"; return 1; }
    fi
    JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64
    export JAVA_HOME PATH="$JAVA_HOME/bin:$PATH"
    printf '%s\n' "$JAVA_HOME" > "$ROOT/java-home"
    mkdir -p "$ANDROID_HOME"/cmdline-tools "$ANDROID_AVD_HOME" "$GRADLE_USER_HOME"
    if [[ ! -x "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" ]]; then
        (
            cd "$ANDROID_HOME/cmdline-tools"
            curl -fsSL --retry 3 https://dl.google.com/android/repository/commandlinetools-linux-17093898_latest.zip -o sdk.zip
            echo '004febf4fc1c08a429c3a8bb9811ce5b48c69652  sdk.zip' | sha1sum -c -
            unzip -qo sdk.zip
            mv cmdline-tools latest
            rm sdk.zip
        )
    fi
    local system_image="system-images;android-34;google_apis;x86_64"
    local versions=node_modules/react-native/gradle/libs.versions.toml
    local sdk build_tools ndk
    sdk=$(awk -F'"' '/^compileSdk = / {print $2}' "$versions")
    build_tools=$(awk -F'"' '/^buildTools = / {print $2}' "$versions")
    ndk=$(awk -F'"' '/^ndkVersion = / {print $2}' "$versions")
    [[ $sdk =~ ^[0-9]+$ && $build_tools =~ ^[0-9.]+$ && $ndk =~ ^[0-9.]+$ ]] || { echo "Missing React Native Android versions" >&2; return 1; }
    if (( sdk >= 37 )); then sdk="$sdk.0"; fi
    sdkmanager --sdk_root="$ANDROID_HOME" "platform-tools" "platforms;android-$sdk" "build-tools;$build_tools" "ndk;$ndk" "cmake;3.22.1" "emulator" "$system_image" >"$ROOT/sdk.log" 2>&1 || { tail -c 1300 "$ROOT/sdk.log"; return 1; }
    # Android Gradle Plugin invokes the SDK's Ninja directly, bypassing CMake's
    # parallelism setting. Limit just this sandbox's private SDK to two compilers.
    local ninja="$ANDROID_HOME/cmake/3.22.1/bin/ninja"
    if ! grep -aq 'fleet-ninja' "$ninja"; then
        test -x "$ninja"
        cp "$ninja" "$ninja.real"
        cat >"$ninja.new" <<'SH'
#!/bin/sh
# fleet-ninja
exec "$0.real" -j2 "$@"
SH
        chmod 755 "$ninja.new"
        mv "$ninja.new" "$ninja"
    fi
    if [[ ! -f "$ANDROID_AVD_HOME/$avd_name.ini" ]]; then
        echo no | avdmanager create avd -n "$avd_name" -d pixel_6 -k "$system_image"
    fi
}

build_apk() {
    if [[ ! -x android/gradlew ]]; then
        pnpm exec expo prebuild --platform android --no-install >"$ROOT/prebuild.log" 2>&1 || { tail -20 "$ROOT/prebuild.log"; return 1; }
    fi
    (
        cd android
        CMAKE_BUILD_PARALLEL_LEVEL=1 ./gradlew :app:assembleDebug --max-workers=1 --no-daemon --no-parallel -Pkotlin.compiler.execution.strategy=in-process \
          -Dorg.gradle.jvmargs="-Xmx2500m -XX:ActiveProcessorCount=2 -XX:+UseSerialGC -XX:MaxMetaspaceSize=768m -Dfile.encoding=UTF-8" \
          -PreactNativeArchitectures=x86_64 -x lint -x test >"$ROOT/gradle.log" 2>&1 || { tail -45 "$ROOT/gradle.log"; exit 1; }
    )
    cp android/app/build/outputs/apk/debug/app-debug.apk "$ROOT/dev.apk"
    test -s "$ROOT/dev.apk"
    echo "Development APK ready (x86_64)"
}

prepare() {
    [[ $profile != shell ]] || return 0
    node_install
    if [[ $profile == android ]]; then
        android_sdk
        build_apk
    fi
    verify
}

warm() {
    [[ $profile != shell ]] || return 0
    test -x "$ROOT/node/bin/node"
    test -d node_modules
    if [[ $profile == node && ${MARINA_SERVER:-} == 1 && ${action:-} != prepare ]]; then
        test -s server/vendor/autoload.php && test -s server/database/database.sqlite || { echo "Server backend is missing." >&2; return 1; }
        if [[ ! -e server/.env ]]; then
            local key
            key=$(openssl rand -base64 32)
            (umask 077; printf '%s\n' 'APP_ENV=local' "APP_KEY=base64:$key" 'APP_DEBUG=false' 'APP_URL=http://127.0.0.1:8181' 'SESSION_SECURE_COOKIE=false' >server/.env)
        fi
    fi
    node --version
    if [[ $profile == android ]]; then
        test -s "$ROOT/dev.apk" && test -x "$ANDROID_HOME/emulator/emulator" || { echo "Android cache incomplete" >&2; return 1; }
        echo 'APK and SDK ready. Use marina android to boot the device.'
    fi
}
verify() {
    warm
    export npm_config_offline=true COREPACK_ENABLE_NETWORK=0
    if [[ $profile == android ]]; then
        emulator -accel-check
        emulator -list-avds | grep -x "$avd_name"
    elif [[ $profile == node ]]; then
        if [[ -f pnpm-lock.yaml ]]; then pnpm --version; else npm --version; fi
    fi
}
expo_asset_schema() {
    # Expo uses a separate, week-long cache for the public SDK manifest
    # schema. Without it, offline Metro silently omits icons from the client.
    # Let the installed CLI read its cache or fill it before the first request.
    timeout 12 node -e '
        const path = require("node:path");
        const sdk = require("expo/package.json").version.split(".")[0] + ".0.0";
        const cli = require("node:module").createRequire(require.resolve("expo/package.json"));
        const dir = path.dirname(cli.resolve("@expo/cli/package.json"));
        require(path.join(dir, "build/src/api/getExpoSchema.js")).getAssetSchemasAsync(sdk)
            .then(fields => { if (!fields.length) process.exitCode = 1; });
    ' >"$ROOT/schema.log" 2>&1 || echo 'Expo schema unavailable. Manifest icons may be missing.' >&2
}
# Only changes to these values or the priming request affect the transform cache.
metro_config=(
    "TMPDIR=$CACHE/metro"
    "MARINA_METRO_ENV=${MARINA_ANDROID_ENV:-}"
)
if [[ -n ${MARINA_ANDROID_ENV:-} ]]; then
    while IFS= read -r entry; do metro_config+=("$entry"); done <<< "$MARINA_ANDROID_ENV"
fi
frontend() {
    if [[ $profile != android ]]; then echo 'Use the project-specific run command for this profile.' >&2; return 1; fi
    if curl -fsS --max-time 3 http://127.0.0.1:8081/status 2>/dev/null | grep -q packager-status:running; then
        # Do not accidentally reuse a Metro process with a different API target.
        if ! local_metro; then
            echo "Port 8081 is running an unrecognized Metro. Stop it before opening this app." >&2
            return 1
        fi
    else
        # Expo's --offline flag forces LAN, but EXPO_OFFLINE suppresses
        # network lookups while keeping the dev server on loopback.
        mkdir -p "$CACHE/metro"
        expo_asset_schema &
        local schema_pid=$!
        # Expo 57 resolves localhost itself. Match the IPv4 loopback address
        # used by Expo 58, the health check, the manifest and adb reverse.
        env -u CI EXPO_OFFLINE=1 NODE_OPTIONS=--dns-result-order=ipv4first "${metro_config[@]}" \
            nohup setsid pnpm exec expo start --dev-client --localhost --port 8081 --max-workers 2 </dev/null >"$ROOT/metro.log" 2>&1 &
        local metro_pid=$!
        echo "$metro_pid" >"$ROOT/metro.pid"
        # A first read of Metro's dependency graph may overlap the restore of
        # the SDK. Poll readiness, keeping the ceiling above a cold restore.
        for i in {1..240}; do
            if curl -fsS --max-time 3 http://127.0.0.1:8081/status 2>/dev/null | grep -q packager-status:running; then
                wait "$schema_pid"
                local_metro
                return
            fi
            kill -0 "$metro_pid" 2>/dev/null || break
            sleep 1
        done
        if local_metro; then kill -TERM -- "-$metro_pid" || :; fi
        rm -f "$ROOT/metro.pid"
        tail -20 "$ROOT/metro.log"
        return 1
    fi
}
local_metro() {
    local pid
    test -s "$ROOT/metro.pid" || return 1
    pid=$(cat "$ROOT/metro.pid")
    [[ $pid =~ ^[1-9][0-9]*$ && $(readlink "/proc/$pid/cwd") == "$APP" ]] &&
        python3 - "$pid" "${MARINA_ANDROID_ENV:-}" <<'PY' &&
import pathlib, sys
env = pathlib.Path("/proc", sys.argv[1], "environ").read_bytes().split(b"\0")
expected = sys.argv[2].encode()
if b"MARINA_METRO_ENV=" + expected not in env or not all(line in env for line in expected.splitlines()):
    sys.exit(1)
PY
        grep -zFxq 'expo' "/proc/$pid/cmdline"
}
prime_metro() (
    # Run only while preparing a clean derived Android template.
    [[ $profile == android && -e "$ROOT/prepared" && ! -e "$ROOT/current.patch" && ! -e "$ROOT/metro.pid" ]]
    frontend
    trap 'if local_metro; then kill -TERM -- "-$(cat "$ROOT/metro.pid")" || :; fi; rm -f "$ROOT/metro.pid"' EXIT
    local url
    url=$(curl -fsS --max-time 60 -H 'Expo-Platform: android' -H 'Accept: application/expo+json' http://127.0.0.1:8081/ |
        python3 -c 'import json,sys;print(json.load(sys.stdin)["launchAsset"]["url"])')
    [[ $url == http://127.0.0.1:8081/*.bundle\?* ]] || { echo 'Unexpected Expo bundle location.' >&2; exit 1; }
    curl -fsS --max-time 360 --output /dev/null --write-out 'Android bundle %{http_code} in %{time_total}s\n' "$url"
    test -d "$CACHE/metro/metro-cache"
    du -sh "$CACHE/metro"
)
android() {
    warm
    frontend
    emulator -accel-check
    if [[ $(adb -s emulator-5554 get-state 2>/dev/null || :) != device ]]; then
        local display_options=()
        if [[ -z ${DISPLAY:-} && -S /tmp/.X11-unix/X0 ]]; then export DISPLAY=:0; fi
        if [[ -z ${DISPLAY:-} ]]; then
            echo "No X display. Booting headless. Use a linked Android device for interaction." >&2
            display_options=(-no-window)
        fi
        nohup setsid emulator -avd "$avd_name" -port 5554 -cores 2 -memory 2560 -no-audio -no-snapshot -no-boot-anim -gpu software "${display_options[@]}" </dev/null >"$ROOT/emulator.log" 2>&1 &
    fi
    install_android
}
install_android() {
    [[ $profile == android ]] && test -s "$ROOT/dev.apk" || return 1
    for i in {1..150}; do
        if [[ $(adb -s emulator-5554 shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || :) == 1 ]]; then
            adb -s emulator-5554 reverse tcp:8081 tcp:8081
            adb -s emulator-5554 reverse tcp:8181 tcp:8181
            adb -s emulator-5554 install -r "$ROOT/dev.apk"
            echo "Android 14 ready. Metro on 8081. Development API on 8181 when connected."
            return 0
        fi
        sleep 1
    done
    if [[ -f "$ROOT/emulator.log" ]]; then tail -20 "$ROOT/emulator.log"; fi
    echo "Waiting for Android timed out. Open $avd_name in T3, then run marina install NAME." >&2
    return 1
}

server_frontend() {
    local port=${1:-8181} host=127.0.0.1
    [[ $port =~ ^[1-9][0-9]{3,4}$ ]] && (( port >= 1024 && port <= 65535 )) || return 1
    if [[ $port != 8181 ]]; then host="marina-$port.localhost"; fi
    warm
    sed -i "s|^APP_URL=.*|APP_URL=http://$host:$port|" server/.env
    if ! curl -fsS --max-time 3 "http://127.0.0.1:8000${MARINA_SERVER_HEALTH_PATH:-/}" -o /dev/null 2>/dev/null; then
        (cd server && exec nohup setsid php artisan serve --host=127.0.0.1 --port=8000) </dev/null >"$ROOT/api.log" 2>&1 &
    fi
    if ! curl -fsS --max-time 3 http://127.0.0.1:8181/@vite/client -o /dev/null 2>/dev/null; then
        nohup setsid npm run dev -- --host 127.0.0.1 --port 8181 --strictPort </dev/null >"$ROOT/vite.log" 2>&1 &
    fi
    for i in {1..90}; do
        if curl -fsS --max-time 3 "http://127.0.0.1:8181${MARINA_SERVER_HEALTH_PATH:-/}" -o /dev/null 2>/dev/null; then
            echo "Vite frontend and development API ready."
            return
        fi
        sleep 1
    done
    tail -10 "$ROOT/api.log" "$ROOT/vite.log" || :
    return 1
}
