#!/usr/bin/env bash
# Transform only a clean, disposable fork of a verified Monitor template.
# Keep the full Sail image on the original base. Boat can then lazily load the
# toolchain from the snapshot instead of importing a 3 GiB Docker image first.
set -euo pipefail
cd "$HOME/fleet"
image=sail-8.4/app:latest
fast_image=fleet-sail-8.4:cached
target=/opt/fleet-sail-usr
test -f prepared && test -f sail-inputs && test -f initialized
test ! -e app/.env && test ! -e current.patch && test ! -e "$target"
test ! -e cache/fast-sail-8.4.tar
for image_name in "$image" mysql:8.4 redis:alpine; do
    for i in {1..120}; do
        if docker image inspect "$image_name" >/dev/null 2>&1; then break; fi
        sleep 1
    done
    docker image inspect --format '{{.Id}}' "$image_name"
done
test -z "$(docker ps -aq --filter label=com.docker.compose.project=fleetmonitor)"
test -z "$(docker ps -aq --filter "ancestor=$image")"
if [[ ! -s cache/infra.tar ]]; then docker image save -o cache/infra.tar mysql:8.4 redis:alpine; fi
test -s cache/infra.tar
scratch=$(mktemp -d /var/tmp/fleet-sail-XXXXXXXX)
cid=$(docker create "$image" true)
cleanup() {
    if [[ -n "$cid" ]]; then docker rm "$cid" >/dev/null || :; fi
    sudo -n python3 -c 'import shutil,sys;shutil.rmtree(sys.argv[1])' "$scratch"
}
trap cleanup EXIT
mkdir "$scratch/root"
docker export "$cid" | sudo -n tar --xattrs --xattrs-include='*' -xf - -C "$scratch/root"
docker rm "$cid" >/dev/null
cid=""
test -x "$scratch/root/usr/bin/php8.4"
test -x "$scratch/root/usr/local/bin/start-container"
sudo -n mv "$scratch/root/usr" "$target"
sudo -n mkdir "$scratch/root/usr"
sudo -n tar -C "$scratch/root" --exclude='./root/.cache' --exclude='./root/.npm' \
    --exclude='./root/.local' --exclude='./var/cache/*' --xattrs -cf - . > "$scratch/image.tar"
python3 - "$image" "$fast_image" "$scratch/image.tar" <<'PY'
import json,subprocess,sys
source,target,archive=sys.argv[1:]
cfg=json.loads(subprocess.check_output(["docker","image","inspect",source]))[0]["Config"]
if cfg.get("Volumes") or cfg.get("Healthcheck") or cfg.get("OnBuild"):
    raise SystemExit("This Sail image requires a full image. Skipping optimization.")
cmd=["docker","image","import"]
for field in ("WorkingDir", "User", "StopSignal"):
    if cfg.get(field):
        cmd.extend(["--change",dict(WorkingDir="WORKDIR",User="USER",StopSignal="STOPSIGNAL")[field]+" "+cfg[field]])
for port in cfg.get("ExposedPorts") or []:
    cmd.extend(["--change","EXPOSE "+port])
for env in cfg["Env"]:
    key,value=env.split("=",1)
    cmd.extend(["--change","ENV "+key+"="+json.dumps(value)])
for field in ("Entrypoint","Cmd"):
    if cfg.get(field):
        cmd.extend(["--change",field.upper()+" "+json.dumps(cfg[field])])
subprocess.run([*cmd,archive,target],check=True)
after=json.loads(subprocess.check_output(["docker","image","inspect",target]))[0]["Config"]
for field in ("WorkingDir","User","Entrypoint","Cmd","StopSignal","ExposedPorts"):
    if (cfg.get(field) or None)!=(after.get(field) or None):
        raise SystemExit("Image metadata mismatch in "+field)
if set(cfg["Env"])!=set(after["Env"]):
    raise SystemExit("Image environment changed")
PY
docker run --rm --pull never --mount type=bind,source="$target",destination=/usr,readonly \
    --entrypoint /bin/bash "$fast_image" -ec 'test -x /usr/bin/php8.4; test -x /usr/local/bin/start-container; command -v pnpm; command -v npm; command -v composer'
docker image rm "$image" mysql:8.4 redis:alpine >/dev/null
# The optimized copy has its own small recovery image.
rm -f cache/sail-8.4.tar
docker image inspect --format '{{.Id}} {{.Size}} bytes' "$fast_image"
echo 'Fast Sail template prepared with a read-only /usr and cached MySQL and Redis.'
