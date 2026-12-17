"""Create isolated, warm Boat sandboxes from local Git projects."""

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import __version__, jobs, local, onboard, publish, recovery
from . import bundle as src
from . import provider as b

BASE = Path(__file__).resolve().parent
PROJECTS = Path.home() / ".config/t3-marina/projects.json"
# Stable VM disk layout. Existing installs, mounts and snapshots use absolute paths.
REMOTE = "/home/user/fleet"
TTL = b.DEFAULT_TTL
PROFILES = onboard.PROFILES
DOCKER_PINS = {
    "sail-8.4/app:latest": "MARINA_SAIL_ID",
    "fleet-sail-8.4:cached": "MARINA_FAST_ID",
    "mysql:8.4": "MARINA_MYSQL_ID",
    "redis:alpine": "MARINA_REDIS_ID",
}


@contextlib.contextmanager
def preview_port(requested=None):
    """Reserve a loopback port across the remote setup and lifetime of the tunnel."""
    if requested is not None and not 1024 <= requested <= 65535:
        raise ValueError("A preview port must be between 1024 and 65535")
    b.STATE.mkdir(parents=True, mode=0o700, exist_ok=True)
    for port in [requested] if requested is not None else range(8181, 8281):
        with (b.STATE / f"preview-{port}.lock").open("a") as lease:
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            yield port
            return
    raise RuntimeError("No free preview port. Choose another with --local PORT.")


def projects():
    return json.loads(PROJECTS.read_text()) if PROJECTS.exists() else {}


def project(name):
    items = projects()
    if name not in items:
        raise ValueError("Unknown project. Use marina projects or marina register.")
    return items[name]


def register(a):
    path = Path(
        src.git(a.directory, "rev-parse", "--show-toplevel").decode().strip()
    ).resolve()
    sha = src.resolve(path, a.ref)
    cfg = {"repo": str(path), "ref": a.ref, "profile": a.profile}
    if a.setup:
        cfg["setup"] = str(Path(a.setup).expanduser().absolute())
        setup_script(cfg)
    if a.composer_dir:
        folder = Path(a.composer_dir)
        if (
            not a.setup
            or a.profile not in ("node", "shell")
            or folder.is_absolute()
            or not src.allowed(str(folder))
            or not re.fullmatch(r"[a-zA-Z0-9_./-]+", str(folder))
        ):
            raise ValueError(
                "--composer-dir needs a local setup script and a relative directory in the project"
            )
        src.composer_lock(path, sha, folder)
        cfg["composer_dir"] = str(folder)
    with b.lock("projects"):
        items = projects()
        if a.name in items:
            raise ValueError("Project already exists")
        items[b.safe_name(a.name)] = cfg
        b.write_json(PROJECTS, items)
    print(f"Registered {a.name} at {path} ({sha[:10]})")


def setup_script(cfg):
    """Only an explicitly selected, local provisioning script runs on preparation."""
    if cfg.get("recipe"):
        if cfg["recipe"] not in onboard.RECIPES or cfg.get("setup"):
            raise ValueError("Choose a single approved recipe")
        p = BASE / "recipes" / (cfg["recipe"] + ".sh")
    elif cfg.get("setup"):
        p = Path(cfg["setup"])
    else:
        return b""
    if (
        not p.is_file()
        or p.is_symlink()
        or not src.allowed(p.name)
        or p.stat().st_size > 65536
    ):
        raise ValueError("Choose a regular setup script up to 64 KiB")
    data = p.read_bytes()
    if not data or b"\x00" in data:
        raise ValueError("Expected a nonempty Bash script")
    src.check_bytes("setup script", data)
    subprocess.run(["bash", "-n"], input=data, env=b.ENV, check=True)
    return data


def image_environment(obj):
    env = []
    for tag, digest in obj.get("images", {}).items():
        if tag not in DOCKER_PINS or not re.fullmatch("sha256:[a-f0-9]{64}", digest):
            raise ValueError("Invalid cached Docker image identity")
        env.append(f"{DOCKER_PINS[tag]}={digest}")
    return env


def read_image_ids(obj):
    # Boat may restore an image by content ID without restoring its Docker tag.
    # Record the IDs on the verified template, never guess on a live fork.
    if obj.get("fast_sail"):
        tags = ["fleet-sail-8.4:cached"]
        pins = {k: obj["images"][k] for k in ("mysql:8.4", "redis:alpine")}
    else:
        tags = ["sail-8.4/app:latest", "mysql:8.4", "redis:alpine"]
        pins = {}
    command = shlex.join(["docker", "image", "inspect", "--format", "{{.Id}}", *tags])
    ids = b.execute(obj, command, capture=True).decode().splitlines()
    pins.update(zip(tags, ids, strict=True))
    image_environment({"images": pins})
    return pins


def runtime(obj, *args, timeout=600, capture=False, detach=False):
    options = {}
    if args[0] != "exec" and obj.get("project"):
        options = local.options(obj["project"], project(obj["project"]))
    if args[0] == "exec":
        args = (
            "exec",
            "env",
            f"MARINA_CACHE={REMOTE}/cache",
            f"COMPOSER_CACHE_DIR={REMOTE}/cache/composer",
            *args[1:],
        )
    return b.execute(
        obj,
        shlex.join(
            [
                "env",
                *image_environment(obj),
                *(f"{key}={value}" for key, value in options.items()),
                "bash",
                REMOTE + "/runtime.sh",
                *map(str, args),
            ]
        ),
        timeout,
        capture,
        detach,
    )


def script_names(profile):
    return ("runtime.sh", "sail.sh" if profile == "sail" else "node.sh")


def tooling_version(profile):
    return hashlib.sha256(
        b"\0".join(
            (BASE / name).read_bytes() for name in (*script_names(profile), "remote.py")
        )
    ).hexdigest()


def tools(obj):
    files = (*script_names(obj["profile"]), "remote.py")
    version = tooling_version(obj["profile"])
    with tempfile.TemporaryDirectory() as td:
        import tarfile

        path = Path(td) / "tooling.tgz"
        with tarfile.open(path, "w:gz") as tar:
            for name in files:
                tar.add(BASE / name, name)
        b.put(obj, path, "/home/user/fleet-tooling.tgz")
        b.execute(
            obj,
            "mkdir -p ~/fleet; tar xzf ~/fleet-tooling.tgz -C ~/fleet && rm ~/fleet-tooling.tgz && printf '%s\\n' "
            + shlex.quote(obj["profile"])
            + " > ~/fleet/profile",
        )
    obj["tooling"] = version
    b.save(obj)


def ensure_tools(obj):
    if obj.get("tooling") != tooling_version(obj["profile"]):
        tools(obj)


def pack(name, rev, td):
    cfg = project(name)
    count = src.archive(cfg["repo"], rev, td / "source.tar.gz")
    print(f"Source  {count} tracked files at {rev[:12]}", flush=True)
    if (
        cfg["profile"] == "sail"
        or cfg.get("recipe") == "server"
        or cfg.get("composer_dir")
    ):
        directory = (
            "server" if cfg.get("recipe") == "server" else cfg.get("composer_dir", ".")
        )
        lock = src.composer_lock(cfg["repo"], rev, directory)
        if lock is None:
            print(
                "Library ignores composer.lock. Dependencies will resolve once inside the new template.",
                flush=True,
            )
            return
        count = src.composer_seed(
            cfg["repo"],
            rev,
            td / "composer.tar",
            lock,
            private=cfg.get("private_packages"),
        )
        print(f"Composer  {count} locked archives, no auth files", flush=True)


def project_patch(name, cfg, repo, rev, target=None):
    return src.patch(
        repo,
        rev,
        target,
        composer_dir=cfg.get("composer_dir"),
        compose_files=local.compose_files(local.options(name, cfg)),
    )


def fingerprint(cfg, rev, name=None):
    profile = cfg["profile"]
    h = hashlib.sha256(src.fingerprint(cfg["repo"], rev).encode())
    h.update(profile.encode())
    options = local.options(name, cfg)
    compose = local.compose_files(options)
    if compose:
        h.update(src.git(cfg["repo"], "ls-tree", rev, "--", *compose))
    options.pop("MARINA_SERVER_HEALTH_PATH", None)
    if options and profile != "android":
        h.update(local.digest(options))
    if profile == "node" and src.git(
        cfg["repo"], "ls-tree", rev, "--", "pnpm-lock.yaml"
    ):
        # Existing npm, Metro (pnpm 10) and Sail snapshots remain compatible.
        h.update(b"pnpm-policy-cache-in-xdg-v1")
    # The SQLite database is part of a warm template. Reusing an older or
    # newer schema with the same dependency locks would test the wrong app.
    if profile == "sail" or cfg.get("recipe") == "server":
        root = "server/database/" if cfg.get("recipe") == "server" else "database/"
        h.update(
            src.git(
                cfg["repo"],
                "ls-tree",
                "-r",
                rev,
                "--",
                *(root + k for k in ("migrations", "schema", "seeders")),
            )
        )
    if cfg.get("setup") or cfg.get("recipe"):
        h.update(hashlib.sha256(setup_script(cfg)).digest())
    if cfg.get("composer_dir"):
        directory = cfg["composer_dir"]
        h.update(directory.encode())
        h.update(
            src.git(
                cfg["repo"],
                "ls-tree",
                rev,
                "--",
                *(
                    str(Path(directory) / name)
                    for name in ("composer.json", "composer.lock")
                ),
            )
        )
    # The scripts separate preparation from actions taken on a running task.
    # A change to a preview command must not rebuild an APK or the Sail image.
    for script_name, marker in zip(
        script_names(profile), (b"\nupdate_workspace() {", b"\nwarm() {"), strict=True
    ):
        contents = (BASE / script_name).read_bytes()
        h.update(contents.partition(marker)[0])
    return h.hexdigest()


def template_path(name, digest):
    return b.STATE / "templates" / b.safe_name(name) / (digest + ".json")


def template_lock(name, digest):
    # Different lockfiles may prepare in parallel. Exact matches must share
    # the same admission lock so one preparation services all waiting tasks.
    return b.lock(f"template-{b.safe_name(name)}-{digest[:16]}")


def prepare_runtime(obj):
    try:
        runtime(obj, "prepare", timeout=6100)
    except b.RemoteError:
        # A restored pnpm store may transiently lose a hardlink before all
        # files settle. Repeat the frozen install once, on this same VM.
        if obj["profile"] not in ("android", "node") or not obj.get("cache_source"):
            raise
        check = """cd ~/fleet && if test -f app/pnpm-lock.yaml && test -f pnpm.log && tail -20 pnpm.log | grep -q 'ERR_PNPM_ENOENT.*pnpm-store/'; then echo retry; fi"""
        if b.execute(obj, check, capture=True).strip() != b"retry":
            raise
        print("Retrying a missing pnpm store file in the same sandbox.", flush=True)
        runtime(obj, "prepare", timeout=6100)


def cache_source(project_name, profile):
    # Only fork stopped, verified preparations in this project. Never use a task as a cache.
    folder = b.STATE / "templates" / b.safe_name(project_name)
    previous = []
    for path in folder.glob("*.json"):
        obj = json.loads(path.read_text())
        if (
            obj.get("kind") == "template"
            and obj.get("project") == project_name
            and obj.get("profile") == profile
            and obj.get("ready")
            and obj.get("state") == "stopped"
            and time.time() - obj["stopped"] < 14 * 86400
        ):
            previous.append(obj)
    return max(previous, key=lambda x: x["stopped"], default=None)


def prepare(a):
    cfg = project(a.project)
    if a.sail_image and (cfg["profile"] != "sail" or not a.sail_image.is_file()):
        raise ValueError(
            "--sail-image requires a Sail project and an existing image archive"
        )
    if a.retry and getattr(a, "cold", False):
        raise ValueError("Choose either --retry or --cold")
    rev = src.resolve(cfg["repo"], a.ref or cfg["ref"])
    digest = fingerprint(cfg, rev, a.project)
    slot = template_path(a.project, digest)
    name = b.safe_name(a.name or "base-" + a.project[:30] + "-" + str(int(time.time())))
    with template_lock(a.project, digest):
        if (
            not a.refresh
            and not a.retry
            and not getattr(a, "cold", False)
            and slot.is_file()
        ):
            base = json.loads(slot.read_text())
            if (
                base["fingerprint"] == digest
                and time.time() - base["stopped"] < 12 * 86400
            ):
                print(
                    f"Warm template {base['name']} already matches. Use --refresh to replace."
                )
                return
        if a.retry:
            obj = b.get(a.retry, "template")
            if (
                obj.get("ready")
                or obj.get("source")
                or obj["project"] != a.project
                or obj["rev"] != rev
            ):
                raise ValueError(
                    "Retry requires an unfinished template at the selected revision"
                )
            name = obj["name"]
            obj["fingerprint"] = digest
        else:
            obj = {
                "name": name,
                "kind": "template",
                "project": a.project,
                "rev": rev,
                "profile": cfg["profile"],
                "fingerprint": digest,
                "ready": False,
            }
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            if not a.retry:
                b.budget(b.limits(), 7200)
                pack(a.project, rev, td)
            try:
                if a.retry:
                    if b.state(obj) in ("stopped", "archived"):
                        b.resume(obj, 7200)
                    else:
                        b.extend(obj, 7200)
                else:
                    prior = (
                        None
                        if getattr(a, "cold", False)
                        else cache_source(a.project, cfg["profile"])
                    )
                    if prior:
                        obj["cache_source"] = prior["id"]
                        if prior.get("images"):
                            obj["images"] = prior["images"]
                        print(
                            "Reusing download caches from " + prior["name"], flush=True
                        )
                    b.create(obj, source=obj.get("cache_source"), ttl=7200)
                tools(obj)
                if obj.get("cache_source") and not obj.get("reset"):
                    runtime(obj, "reset-template", obj["id"])
                    obj["reset"] = True
                    b.save(obj)
                if not obj.get("uploaded"):
                    if a.retry:
                        pack(a.project, rev, td)
                    for p in td.iterdir():
                        b.put(obj, p, REMOTE + "/" + p.name)
                    obj["uploaded"] = True
                    b.save(obj)
                if a.sail_image:
                    b.put(obj, a.sail_image, REMOTE + "/sail.tar.zst")
                prepare_runtime(obj)
                if cfg.get("setup") or cfg.get("recipe"):
                    script = td / "custom-setup.sh"
                    script.write_bytes(setup_script(cfg))
                    if fingerprint(cfg, rev, a.project) != digest:
                        raise ValueError(
                            "Preparation inputs changed. Retry with stable inputs."
                        )
                    b.put(obj, script, REMOTE + "/custom-setup.sh")
                    runtime(
                        obj,
                        "exec",
                        "env",
                        "MARINA_COMPOSER_DIR=" + cfg.get("composer_dir", ""),
                        *(f"{k}={v}" for k, v in local.options(a.project, cfg).items()),
                        "bash",
                        "-eu",
                        REMOTE + "/custom-setup.sh",
                        timeout=900,
                    )
                if obj["profile"] == "sail":
                    obj["images"] = read_image_ids(obj)
                    runtime(obj, "save-images", timeout=470)
                    obj["archived_images"] = True
                if fingerprint(cfg, rev, a.project) != digest:
                    raise ValueError(
                        "Preparation inputs changed. Retry with stable inputs."
                    )
                b.stop(obj)
                obj["ready"] = True
                b.save(obj)
                b.write_json(slot, obj)
                print("Ready template", name, flush=True)
            except BaseException:
                if obj.get("id") and obj.get("state") in ("running", "starting"):
                    print(
                        f"Stopping incomplete template. Resume preparation with marina prepare {a.project} --ref {rev} --retry {name}",
                        file=sys.stderr,
                    )
                    b.stop(obj)
                raise


def fast_slot(base):
    original = template_path(base["project"], base["fingerprint"])
    return original.parent / "fast" / original.name


def fast_version(profile, name=None):
    if profile == "sail":
        source = (BASE / "fast-sail.sh").read_bytes()
    else:
        # The listening address and readiness probe do not affect JS transforms.
        script = (BASE / "node.sh").read_bytes()
        config = script.split(b"\nmetro_config=(\n", 1)[1].split(b"\n)", 1)[0]
        prime = script.split(b"\nprime_metro() (\n", 1)[1].split(b"\n)", 1)[0]
        cfg = project(name) if name else {"profile": profile}
        env = local.options(name, cfg).get("MARINA_ANDROID_ENV", "")
        source = config + b"\0" + prime + b"\0" + env.encode()
    return hashlib.sha256(source).hexdigest()


def fast_field(profile):
    return "fast_sail" if profile == "sail" else "metro_cache"


def optimized(base):
    if base["profile"] not in ("sail", "android") or not fast_slot(base).is_file():
        return None
    obj = json.loads(fast_slot(base).read_text())
    if (
        obj.get("ready")
        and obj.get("state") == "stopped"
        and obj.get("source") == base["id"]
        and obj.get(fast_field(base["profile"]))
        == fast_version(base["profile"], base["project"])
        and time.time() - obj["stopped"] < 14 * 86400
    ):
        return obj


def optimize(a):
    cfg = project(a.project)
    profile = cfg["profile"]
    if profile not in ("sail", "android"):
        raise ValueError("Additional preparation is available for Sail and Android")
    rev = src.resolve(cfg["repo"], a.ref or cfg["ref"])
    digest = fingerprint(cfg, rev, a.project)
    with template_lock(a.project, digest):
        base = template(a.project, digest, standard=True)
        installed = optimized(base)
        if installed:
            print("Already optimized as", installed["name"])
            return
        name = b.safe_name(a.name or f"fast-{a.project[:30]}-{int(time.time())}")
        obj = {
            "name": name,
            "kind": "template",
            "profile": profile,
            "project": a.project,
            "fingerprint": digest,
            "rev": base["rev"],
            "source": base["id"],
            "ready": False,
        }
        obj[fast_field(profile)] = fast_version(profile, a.project)
        if base.get("images"):
            obj["images"] = base["images"]
        try:
            b.create(obj, source=base["id"], ttl=TTL)
            if obj["id"] == base["id"]:
                raise RuntimeError("Expected a separate template fork")
            tools(obj)
            if profile == "sail":
                runtime(obj, "wait-images", timeout=570)
                script = REMOTE + "/fast-sail.sh"
                b.put(obj, BASE / "fast-sail.sh", script)
                b.execute(obj, "bash " + script, timeout=540)
                obj["images"] = read_image_ids(obj)
                runtime(obj, "warm", timeout=180)
                runtime(obj, "exec", "./vendor/bin/sail", "down")
                b.execute(obj, "cd ~/fleet/app && test -s .env && rm .env")
                runtime(obj, "save-images", timeout=470)
                obj["archived_images"] = True
            else:
                runtime(obj, "prime-metro", timeout=850)
            b.stop(obj)
            obj["ready"] = True
            b.save(obj)
            b.write_json(fast_slot(base), obj)
            print(f"Ready fast template {name}. Standard fallback {base['name']}.")
        except BaseException:
            if (
                obj.get("id")
                and obj["id"] != base["id"]
                and obj.get("state") in ("running", "starting")
            ):
                b.stop(obj)
            raise


def template(project_name, digest, standard=False):
    path = template_path(project_name, digest)
    if not path.is_file():
        raise ValueError(f"No template. Run marina prepare {project_name}")
    obj = json.loads(path.read_text())
    if not obj["ready"] or time.time() - obj["stopped"] >= 14 * 86400:
        raise ValueError(
            "Template past guaranteed retention. Refresh it with marina prepare."
        )
    return obj if standard else (optimized(obj) or obj)


def workspace(cfg, workdir):
    path = Path(workdir).resolve()

    def common(p):
        return Path(
            src.git(p, "rev-parse", "--path-format=absolute", "--git-common-dir")
            .decode()
            .strip()
        ).resolve()

    if common(path) != common(cfg["repo"]):
        raise ValueError("This directory belongs to a different Git project")
    return Path(
        src.git(path, "rev-parse", "--show-toplevel").decode().strip()
    ).resolve()


def send_patch(obj, data):
    digest = hashlib.sha256(data).hexdigest()
    if obj.get("patch", hashlib.sha256(b"").hexdigest()) == digest:
        return
    with tempfile.NamedTemporaryFile() as f:
        f.write(data)
        f.flush()
        b.put(obj, f.name, REMOTE + "/next.patch")
    runtime(obj, "sync")
    obj["patch"] = digest
    b.save(obj)
    print("Synced tracked changes", flush=True)


def sync(obj):
    if not obj.get("workspace"):
        raise ValueError(
            "This sandbox uses a fixed ref. Create one with --worktree PATH for local edits."
        )
    cfg = project(obj["project"])
    folder = workspace(cfg, obj["workspace"])
    data = project_patch(obj["project"], cfg, folder, obj["rev"])
    if b.state(obj) not in b.RUNNING:
        raise ValueError(
            "This task is asleep. Use marina up or marina resume NAME to sync."
        )
    b.extend(obj)
    ensure_tools(obj)
    send_patch(obj, data)


def create(a):
    at = time.monotonic()
    cfg = project(a.project)
    if a.android and cfg["profile"] != "android":
        raise ValueError("--android requires an Android profile")
    if a.infra and (cfg["profile"] != "sail" or a.verify):
        raise ValueError("--infra requires a Sail task without --verify")
    if (
        a.frontend
        and cfg["profile"] not in ("sail", "android")
        and cfg.get("recipe") != "server"
    ):
        raise ValueError("This project has no preview configured")
    rev = (
        src.resolve(workspace(cfg, a.worktree), "HEAD")
        if a.worktree
        else src.resolve(cfg["repo"], a.ref or cfg["ref"])
    )
    base = template(
        a.project,
        fingerprint(cfg, rev, a.project),
        standard=getattr(a, "standard", False),
    )
    name = b.safe_name(a.name)
    obj = {
        "name": name,
        "kind": "task",
        "profile": base["profile"],
        "project": a.project,
        "rev": base["rev"],
        "source": base["id"],
        "fingerprint": base["fingerprint"],
        "tooling": base.get("tooling"),
        "fast_sail": base.get("fast_sail"),
        "metro_cache": base.get("metro_cache"),
        "images": base.get("images", {}),
    }
    if getattr(a, "disposable", False):
        obj["disposable"] = True
    if getattr(a, "session", None):
        if a.worktree:
            raise ValueError("Remote thread tasks cannot mirror host files")
        obj["session"] = a.session
    if a.worktree:
        directory = workspace(cfg, a.worktree)
        obj["workspace"] = str(directory)
        data = project_patch(a.project, cfg, directory, base["rev"])
    else:
        data = project_patch(a.project, cfg, cfg["repo"], base["rev"], rev)
        obj["target"] = rev
    try:
        b.create(obj, base["id"], ttl=a.ttl)
        if obj.get("disposable"):
            row = b.disposable_row(obj)
            if not row or row.get("snapshots") is not False:
                raise RuntimeError(
                    "Boat did not confirm a disposable VM. Command skipped."
                )
        forked = time.monotonic()
        ensure_tools(obj)
        send_patch(obj, data)
        recovery.anchor(obj)
        runtime(obj, "warm")
        obj["initialized"] = True
        b.save(obj)
        if a.infra:
            runtime(obj, "infra")
        if a.frontend:
            runtime(obj, "frontend")
        if a.android:
            runtime(obj, "android")
        print(
            f"Fork {forked - at:.1f}s, runtime ready {time.monotonic() - at:.1f}s total",
            flush=True,
        )
        if a.verify:
            runtime(obj, "verify")
            print(f"Verified in {time.monotonic() - at:.1f}s total")
    except BaseException:
        if obj.get("id") and obj.get("state") in ("running", "starting"):
            b.stop(obj)
        raise


def gc(apply):
    # Only missing roots on managed, bound tasks qualify. No volume or checkout removal.
    live = {i["id"]: i.get("state") for i in b.inventory()}
    count = 0
    for path in sorted((b.STATE / "machines").glob("*.json")):
        obj = b.get(path.stem)
        if (
            obj.get("kind") != "task"
            or not obj.get("workspace")
            or live.get(obj["id"]) not in b.RUNNING
        ):
            continue
        root = Path(obj["workspace"])
        if not root.is_absolute() or not root.parent.is_dir():
            continue
        with b.lock("task-" + obj["name"]):
            try:
                root.lstat()
            except FileNotFoundError:
                if apply:
                    b.stop(obj)
                count += 1
                print(
                    ("Stopped " if apply else "Would stop ")
                    + obj["name"]
                    + " (checkout missing)"
                )
    if count == 0:
        print("No running tasks with a confirmed missing checkout.")
    if not apply:
        print(
            "Dry run. Use marina gc --apply to stop these tasks and retain their disks."
        )


def lifecycle(item):
    state = item.get("state", item.get("status", "unknown"))
    if item.get("dataExpiredAt"):
        return "disk expired"
    if item.get("snapshots") is False and state in ("stopped", "archived"):
        return "stopped · no disk retained"
    if state in b.RUNNING:
        if item.get("archiveAfter"):
            until = dt.datetime.fromisoformat(item["archiveAfter"]).astimezone(dt.UTC)
            return f"{state} · stops {until:%H:%M UTC}"
        return state + " · check auto-stop"
    if state in ("stopped", "archived") and item.get("snapshotAvailable") is False:
        return state + " · snapshot unavailable"
    if state in ("stopped", "archived") and item.get("stoppedAt"):
        start = dt.datetime.fromisoformat(item["stoppedAt"]).astimezone(dt.UTC)
        until = start + dt.timedelta(days=14)
        guarantee = (
            f"kept through {until:%Y-%m-%d %H:%M UTC}"
            if until > dt.datetime.now(dt.UTC)
            else "past guaranteed retention"
        )
        return state + " · " + guarantee
    return state


def listing():
    machines = b.inventory()
    local = {
        o["id"]: o
        for o in (b.get(p.stem) for p in (b.STATE / "machines").glob("*.json"))
    }
    print("NAME                            PROFILE   ROLE       SANDBOX          STATE")
    for item in sorted(machines, key=lambda x: x.get("state") not in b.RUNNING):
        key = item["id"]
        obj = local.pop(key, {})
        role = obj.get("kind", "?")
        if role == "template" and not obj.get("ready"):
            role = "unfinished"
        print(
            f"{obj.get('name', '[unrecorded]'):31} {obj.get('profile', '?'):9} {role:10} {key:16} {lifecycle(item)}"
        )
    for key, obj in local.items():
        print(
            f"{obj['name']:31} {obj.get('profile', '?'):9} {obj.get('kind', '?'):10} {key:16} not listed"
        )
    if not machines:
        print("No Marina resources found in this account.")


def disk_usage(paths):
    """Count allocated blocks once. Skip vanished worktrees, never follow symlinks."""
    paths = sorted(
        {
            Path(p)
            for p in paths
            if Path(p).is_absolute() and not Path(p).is_symlink() and Path(p).is_dir()
        }
    )
    if not paths:
        return []
    result = subprocess.run(
        [
            "nice",
            "-n",
            "15",
            "du",
            "--summarize",
            "--one-file-system",
            "--block-size=1",
            "--null",
            "--",
            *paths,
        ],
        stdout=subprocess.PIPE,
        timeout=480,
        check=False,
    )
    if result.returncode:
        print("Some file sizes could not be read", file=sys.stderr)
    rows = []
    for item in result.stdout.split(b"\0"):
        if item:
            size, path = item.split(b"\t", 1)
            rows.append((int(size), os.fsdecode(path)))
    return sorted(rows, reverse=True)


def t3_folders(root):
    """Include T3's grouped folders and direct checkouts, even after Git forgets one."""
    if root.is_symlink() or not root.is_dir():
        return set()
    result = set()
    for entry in root.iterdir():
        if entry.is_symlink() or not entry.is_dir():
            continue
        if (entry / ".git").exists() or (entry / ".git").is_symlink():
            result.add(entry)
        else:
            result.update(
                p for p in entry.iterdir() if not p.is_symlink() and p.is_dir()
            )
    return result


def docker_orphans(root):
    result = subprocess.run(
        [
            "docker",
            "ps",
            "--filter",
            "label=com.docker.compose.project.working_dir",
            "--format",
            '{{.Names}}\t{{.Label "com.docker.compose.project.working_dir"}}',
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=45,
    )
    missing = []
    for line in result.stdout.splitlines():
        name, sep, folder = line.partition("\t")
        path = Path(folder)
        if (
            not sep
            or not path.is_relative_to(root)
            or ".." in path.parts
            or not path.parent.is_dir()
        ):
            continue
        try:
            path.lstat()
        except FileNotFoundError:
            missing.append((name, path))
    return missing


def disk(a):
    size = shutil.disk_usage(Path.home())
    unit = 1024**3
    print(
        f"T3 home filesystem  {size.free / unit:.1f} GiB free of {size.total / unit:.1f} GiB"
    )
    if size.free < max(10 * unit, size.total * 0.1):
        print("Low space. Inspect large checkouts before preparing a new environment.")
    roots = set()
    for name, cfg in projects().items():
        try:
            data = src.git(cfg["repo"], "worktree", "list", "--porcelain", "-z")
        except subprocess.CalledProcessError:
            print(f"{name}  unavailable")
            continue
        worktrees = [
            os.fsdecode(x[9:]) for x in data.split(b"\0") if x.startswith(b"worktree ")
        ]
        print(f"{name}  {len(worktrees)} registered Git checkouts")
        roots.update(worktrees)
    t3root = Path.home() / ".t3/worktrees"
    folders = t3_folders(t3root)
    unregistered = [
        p
        for p in folders
        if not (p / ".git").exists() and not (p / ".git").is_symlink()
    ]
    print(
        f"All T3 projects  {len(folders)} worktree folders, {len(unregistered)} without a .git entry"
    )
    for p in sorted(unregistered):
        print("Inspect manually, no Git metadata  " + str(p))
    if a.worktrees:
        print("Allocated space by checkout and Marina cache, largest first", flush=True)
        sizes = disk_usage([*roots, *folders, src.CACHE])
        for amount, path in sizes:
            print(f"{amount / unit:8.2f} GiB  {path}")
        total = sum(amount for amount, path in sizes if Path(path) in folders)
        print(f"Measured space in T3 worktree folders  {total / unit:.2f} GiB")
    else:
        print(
            "Use marina disk --worktrees for sizes and --docker for images, volumes and build cache."
        )
    if a.docker:
        missing = docker_orphans(t3root)
        print(
            f"Running Compose containers pointing to missing T3 worktrees  {len(missing)}",
            flush=True,
        )
        for name, folder in missing:
            print(f"{name}  {folder}", flush=True)
        subprocess.run(["docker", "system", "df"], check=True, timeout=180)


def cache_status(name, digest, inventory):
    try:
        obj = template(name, digest)
    except ValueError:
        return "needs preparation"
    row = inventory.get(obj["id"])
    if not row:
        return f"{obj['name']} missing in this account | check marina ls"
    if row.get("dataExpiredAt") or row.get("snapshotAvailable") is False:
        return f"{obj['name']} has no usable disk | check marina ls"
    if row["state"] not in ("stopped", "archived"):
        return f"{obj['name']} is {row['state']} | wait for it to stop"
    age = (time.time() - obj["stopped"]) / 86400
    status = f"{obj['name']} | {age:.1f} days old"
    if obj.get("fast_sail"):
        status += " | fast Sail"
    if obj.get("archived_images"):
        status += " | offline Docker recovery"
    if obj.get("metro_cache"):
        status += " | Metro primed"
    if age >= 12:
        status += " | refresh due"
    return status


def doctor():
    d = b.limits()
    limit = d.get("currentLimits", {}).get("activeSandboxes")
    slots = f"/{limit}" if limit is not None else ""
    print(
        f"Boat  {d['billingStatus']} | {b.remaining(d) / 3600:.2f} included hours remaining | {d['activeSandboxes']}{slots} active"
    )
    if d.get("subscriptionCurrentPeriodEnd"):
        until = dt.datetime.fromisoformat(d["subscriptionCurrentPeriodEnd"]).astimezone(
            dt.UTC
        )
        print(
            f"Current period ends {until:%Y-%m-%d %H:%M UTC} | Marina declines paid starts"
        )
    starts = d.get("starts", {})
    if all(period in starts for period in ("minute", "hour", "day")):
        print(
            "Included starts remaining  "
            + " | ".join(
                f"{starts[p]['remaining']}/{starts[p]['limit']} per {p}"
                for p in ("minute", "hour", "day")
            )
        )
    try:
        b.budget(d, TTL)
        print("Compute admission  OK")
    except RuntimeError as e:
        print("Compute admission  " + str(e))
    inventory = {row["id"]: row for row in b.inventory()}
    for project_name, cfg in projects().items():
        try:
            rev = src.resolve(cfg["repo"], cfg["ref"])
            digest = fingerprint(cfg, rev, project_name)
            status = cache_status(project_name, digest, inventory)
            print(f"{project_name}  {cfg['profile']}  {cfg['ref']} {rev[:9]}  {status}")
            head = src.resolve(cfg["repo"], "HEAD")
            if (
                head != rev
                and (other := fingerprint(cfg, head, project_name)) != digest
            ):
                print(
                    f"  Current checkout {head[:9]}  {cache_status(project_name, other, inventory)}"
                )
        except (OSError, subprocess.CalledProcessError, ValueError):
            print(f"{project_name}  check repository, registered ref and setup script")


def stop_task(obj):
    jobs.require_idle(obj)
    if obj.get("anchor") and b.state(obj) in b.RUNNING:
        repo = project(obj["project"])["repo"]
        try:
            recovery.checkpoint(obj, repo, recovery.snapshot(obj, repo))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            print(
                "Checkpoint failed. Stopping with the Boat disk retained. Resume and save before expiry.",
                file=sys.stderr,
            )
            shutdown(obj)
            raise
    return shutdown(obj)


def shutdown(obj):
    # A stopped Compose container referencing a registry image makes Boat
    # re-pull that image on restore. Keep the images and named volumes instead.
    if (
        obj.get("profile") == "sail"
        and obj.get("initialized")
        and b.state(obj) in b.RUNNING
    ):
        try:
            runtime(obj, "exec", "./vendor/bin/sail", "down", timeout=90)
        except (RuntimeError, subprocess.SubprocessError):
            print(
                "Compose shutdown failed. Requesting Boat's normal snapshot protection.",
                file=sys.stderr,
            )
    return b.stop(obj)


def task(a):
    obj = b.get(a.name, "task")
    cmd = a.cmd
    if cmd in ("tools", "sync", "link"):
        jobs.require_idle(obj)
    if cmd == "stop":
        return stop_task(obj)
    if cmd == "resume":
        return activate(obj, a.ttl)
    if cmd == "extend":
        return b.extend(obj, a.ttl)
    if cmd == "link":
        from . import bridge

        with b.lock("link-" + obj["name"]):
            return bridge.connect(obj)
    if cmd == "forward":
        return b.cli(
            "forward",
            obj["id"],
            "--bind",
            "127.0.0.1",
            "--remote",
            a.remote,
            "--local",
            a.local or a.remote,
            timeout=None,
        )
    if cmd == "desktop":
        return b.cli("desktop", obj["id"])
    if cmd == "tools":
        return tools(obj)
    if cmd == "sync":
        return sync(obj)
    if cmd == "run":
        if not a.args:
            raise ValueError("Supply a command to run")
        activate(obj, a.ttl, warm_running=False)
        return runtime(obj, "exec", *a.args, timeout=a.ttl - 30)
    if cmd == "get":
        if Path(a.dest).exists() or Path(a.dest).is_symlink():
            raise ValueError("Choose a new destination")
        return b.cli(
            "files", "get", obj["id"], a.path, Path(a.dest).absolute(), timeout=900
        )
    if cmd in ("android", "install") and obj["profile"] != "android":
        raise ValueError("Choose an Android task")
    if cmd == "infra" and obj["profile"] != "sail":
        raise ValueError("Choose a Sail task")
    if cmd in ("android", "install", "frontend", "verify", "infra", "cache-test"):
        activate(obj, TTL, warm_running=False)
    if cmd == "infra":
        obj["needs_warm"] = True
        b.save(obj)
        runtime(obj, cmd)
        obj.pop("needs_warm")
        b.save(obj)
        return
    return runtime(obj, cmd)


def device_panel(a):
    from . import device

    if a.name:
        key = a.name
        obj = b.get(key, "task")
        profile = obj["profile"]
    else:
        name, cfg, root, key = current_project()
        profile = cfg["profile"]
    if profile != "android":
        raise ValueError("Choose an Android task")
    with b.lock("device-" + key):
        with b.lock("task-" + key):
            if a.name:
                obj = b.get(key, "task")
                activate(obj)
            else:
                obj = checkout_up(name, cfg, root, key)

        def install():
            # Let T3 boot the emulator while Metro loads the module graph.
            with b.lock("task-" + key):
                runtime(obj, "frontend")
            runtime(obj, "install", timeout=240)

        return device.connect(obj, install)


def mobile_api(a):
    from . import bridge

    android = b.get(a.android, "task")
    sail = b.get(a.sail, "task")
    if android["profile"] != "android" or sail["profile"] != "sail":
        raise ValueError("Use marina mobile-api ANDROID_TASK API_TASK")
    with b.lock("api-" + a.android):
        with b.lock("task-" + a.sail):
            sail = b.get(a.sail, "task")
            activate(sail)
            if not b.execute(
                sail,
                "curl -sf --max-time 3 http://127.0.0.1:8181/@vite/client -o /dev/null && echo ready || :",
                capture=True,
            ).strip():
                runtime(sail, "frontend")
        with b.lock("task-" + a.android):
            android = b.get(a.android, "task")
            activate(android)
            runtime(android, "frontend")
        options = local.options(android["project"], project(android["project"]))
        return bridge.mobile(
            android,
            sail,
            options.get("MARINA_ANDROID_PROBE_PATH", "/"),
            options.get("MARINA_ANDROID_PROBE_STATUS", "200"),
        )


def session_key(cfg, root):
    label = os.environ.get("MARINA_SESSION") or os.environ.get("FLEET_SESSION")
    if not label and cfg.get("remote") and Path(cfg["repo"]).resolve() == root:
        label = os.environ.get("T3CODE_THREAD_ID")
        if not label:
            raise ValueError(
                "No T3 thread ID. Use marina --session NAME outside T3 or export MARINA_SESSION."
            )
    if label:
        if not label.strip() or len(label) > 256:
            raise ValueError("Invalid session name")
        return hashlib.sha256(
            os.fsencode(Path(cfg["repo"]).resolve()) + b"\0thread\0" + label.encode()
        ).hexdigest()


def registered_checkout():
    root = Path(src.git(".", "rev-parse", "--show-toplevel").decode().strip()).resolve()
    for name, cfg in projects().items():
        try:
            workspace(cfg, root)
        except (ValueError, subprocess.CalledProcessError):
            continue
        return name, cfg, root
    raise ValueError("No project is registered for this checkout. See marina projects.")


def current_project():
    name, cfg, root = registered_checkout()
    session = session_key(cfg, root)
    if session:
        return name, cfg, root, name[:26] + "-t-" + session[:18]
    branch = src.git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if branch == b"HEAD":
        branch = src.resolve(root, "HEAD").encode()
    binding = hashlib.sha256(os.fsencode(root) + b"\x00" + branch).hexdigest()[:12]
    return name, cfg, root, name[:32] + "-" + binding


def bound_task(name, cfg, root, key):
    session = session_key(cfg, root)
    if not session or not b.record(key).is_file():
        raise ValueError("No remote workspace in this thread. Start with marina up.")
    obj = b.get(key, "task")
    if obj["project"] != name or obj.get("session") != session or obj["name"] != key:
        raise ValueError("Unexpected workspace binding")
    return obj


def here(a):
    if a.cmd == "guide":
        name, cfg, _ = registered_checkout()
        return local.guide(name, cfg, a)
    if a.cmd == "preview" and a.name:
        obj = b.get(a.name, "task")
        cfg = project(obj["project"])
        key = a.name
        named = True
    else:
        name, cfg, root, key = current_project()
        named = False
    if a.cmd == "here":
        print(key)
        return
    if a.cmd == "context":
        values = {
            "project": name,
            "profile": cfg["profile"],
            "ref": cfg["ref"],
            "task": key,
            "remote": bool(session_key(cfg, root)),
        }
        guide = local.local_path(name, "AGENTS.md", cfg)
        if guide.exists():
            values["guide"] = str(guide)
        if b.record(key).exists():
            obj = b.get(key, "task")
            values.update(
                {k: obj[k] for k in ("target", "branch", "saved", "state") if k in obj}
            )
        print(json.dumps(values, indent=2))
        return
    if a.cmd == "once":
        key = f"once-{name[:25]}-{secrets.token_hex(7)}"
    if a.cmd in ("inspect", "logs", "wait"):
        return jobs.observe(bound_task(name, cfg, root, key), a)
    if a.cmd in ("publish", "pr"):
        with b.lock("task-" + key):
            obj = bound_task(name, cfg, root, key)
            if not a.dry_run and obj.get("state") != "stopped":
                jobs.require_idle(obj)
            return publish.run(a, cfg, obj)
    if a.cmd == "preview":
        if cfg["profile"] not in ("sail", "android") and cfg.get("recipe") != "server":
            raise ValueError("Use marina forward with the project port")
        if a.local is not None and cfg["profile"] == "android":
            raise ValueError("--local is only for a web preview")
        lease = (
            preview_port(a.local)
            if cfg["profile"] != "android"
            else contextlib.nullcontext()
        )
        with lease as port:
            with b.lock("task-" + key):
                if named:
                    obj = b.get(key, "task")
                    activate(obj)
                else:
                    obj = checkout_up(name, cfg, root, key)
                if port is not None:
                    runtime(obj, "frontend", port)
                else:
                    runtime(obj, "android")
            if port is None:
                return b.cli("desktop", obj["id"])
            host = "127.0.0.1" if port == 8181 else f"marina-{port}.localhost"
            print(
                f"Private {obj['project']} preview on http://{host}:{port} (Ctrl+C closes the tunnel)",
                flush=True,
            )
            return b.cli(
                "forward",
                obj["id"],
                "--remote",
                8181,
                "--local",
                port,
                "--bind",
                "127.0.0.1",
                timeout=None,
            )
    with b.lock("task-" + key):
        if a.cmd == "down":
            return stop_task(b.get(key, "task"))
        if a.cmd in (
            "write",
            "apply",
            "diff",
            "status",
            "save",
            "checkpoint",
            "recover",
        ):
            return edit(a, name, cfg, root, key)
        if a.cmd in ("exec", "once"):
            args = a.args[1:] if a.args[:1] == ["--"] else a.args
            if not args:
                raise ValueError("Supply a command to run")
            if a.ttl is None:
                a.ttl = cfg.get("ttl", TTL)
            if not 60 <= a.ttl <= 7200:
                raise ValueError("Time limit must be 60 through 7200 seconds")
            once = a.cmd == "once"
            detach = getattr(a, "detach", False)
            if detach and not session_key(cfg, root):
                raise ValueError("Detached jobs require a remote thread workspace")
            with contextlib.redirect_stdout(sys.stderr):
                obj = checkout_up(
                    name, cfg, root, key, ttl=a.ttl, warm_running=False, disposable=once
                )
            if detach:
                return jobs.start(obj, args, a.ttl, runtime)
            try:
                return runtime(obj, "exec", *args, timeout=a.ttl - 30)
            finally:
                if once:
                    b.stop(obj)
                    print("Disposable task stopped. No disk retained.", file=sys.stderr)
        checkout_up(name, cfg, root, key, fresh=a.fresh, standard=a.standard, ref=a.ref)


def edit(a, name, cfg, root, key):
    if not session_key(cfg, root):
        raise ValueError(
            "Use a remote project or marina --session NAME for isolated edits"
        )
    repo = cfg["repo"]
    if a.cmd == "recover":
        return recovery.recover(b.get(key, "task"), repo, a.branch)
    path = getattr(a, "path", None)
    upload = a.cmd in ("write", "apply")
    if not upload and not b.record(key).exists():
        raise ValueError("No workspace in this thread. Start with marina up.")
    data = recovery.read_input(path) if upload else None
    with contextlib.redirect_stdout(sys.stderr):
        obj = checkout_up(name, cfg, root, key, warm_running=False)
    if upload:
        return recovery.send(obj, data, path, getattr(a, "new", False))
    tree_id = recovery.snapshot(obj, repo)
    if a.cmd == "checkpoint":
        return recovery.checkpoint(obj, repo, tree_id)
    if a.cmd == "save":
        return recovery.save(obj, repo, tree_id, a.branch, a.message)
    return recovery.show(repo, obj, tree_id, status=a.cmd == "status", base=a.base)


def activate(obj, ttl=TTL, warm_running=True):
    data = None
    if obj.get("workspace"):
        cfg = project(obj["project"])
        root = workspace(cfg, obj["workspace"])
        data = project_patch(obj["project"], cfg, root, obj["rev"])
    elif obj.get("target") and not obj.get("initialized"):
        cfg = project(obj["project"])
        data = project_patch(
            obj["project"], cfg, cfg["repo"], obj["rev"], obj["target"]
        )
    state = b.state(obj)
    if state in ("stopping", "archiving"):
        b.wait_stopped(obj)
        state = "stopped"
    jobs.require_idle(obj, state)
    if state in ("stopped", "archived"):
        obj["needs_warm"] = True
        b.resume(obj, ttl)
    elif state in b.RUNNING:
        b.extend(obj, ttl)
    else:
        raise ValueError(
            "Check the current sandbox state with marina ls before continuing"
        )
    ensure_tools(obj)
    if data is not None:
        send_patch(obj, data)
    recovery.anchor(obj)
    if warm_running or obj.get("needs_warm") or not obj.get("initialized"):
        obj["needs_warm"] = True
        b.save(obj)
        runtime(obj, "warm")
        obj.pop("needs_warm")
        obj["initialized"] = True
        b.save(obj)


def preserve_binding(obj):
    # Keep stopped work available by its new local name, including when a
    # previously retained snapshot is no longer listed by Boat.
    row = next((i for i in b.inventory() if i["id"] == obj["id"]), None)
    if row and row.get("state") not in ("stopped", "archived", "error", "deleted"):
        raise ValueError("Use marina down before replacing a live task")
    name = "prior-" + hashlib.sha256(obj["id"].encode()).hexdigest()[:16]
    with b.lock("task-" + name):
        if b.record(name).exists() and b.get(name)["id"] != obj["id"]:
            raise ValueError("Prior task name is already in use")
        b.save({**obj, "name": name})
        b.record(obj["name"]).unlink()
    print("Kept the prior task record as " + name, flush=True)


def checkout_up(
    name,
    cfg,
    root,
    key,
    fresh=False,
    standard=False,
    ttl=None,
    warm_running=True,
    disposable=False,
    ref=None,
):
    ttl = cfg.get("ttl", TTL) if ttl is None else ttl
    session = session_key(cfg, root)
    if ref and not session:
        raise ValueError("Select a ref only in a remote thread workspace")
    if not session:
        rev = src.resolve(root, "HEAD")
        project_patch(name, cfg, root, rev)
    if b.record(key).is_file():
        if disposable:
            raise ValueError("A disposable command requires a new task name")
        obj = b.get(key, "task")
        if (
            obj["project"] != name
            or obj.get("session") != session
            or (not session and obj.get("workspace") != str(root))
        ):
            raise ValueError("Unexpected workspace binding")
        if fresh:
            preserve_binding(obj)
        elif standard and (obj.get("fast_sail") or obj.get("metro_cache")):
            raise ValueError(
                "This task uses an optimized template. Use marina down, then marina up --fresh --standard."
            )
        elif session and ref and src.resolve(root, ref) != obj["target"]:
            raise ValueError(
                "This thread already has a different base. Use a new session or down then up --fresh."
            )
        elif (
            not session
            and obj.get("fingerprint")
            and obj["fingerprint"] != fingerprint(cfg, rev, name)
        ):
            raise ValueError(
                "Runtime inputs changed. Run marina down, then marina up --fresh. The old disk is retained."
            )
        else:
            activate(obj, ttl, warm_running=warm_running)
    if not b.record(key).is_file():
        if session:
            rev = src.resolve(root, ref or cfg["ref"])
            recovery.valid_oid(rev)
        prepare(
            argparse.Namespace(
                project=name,
                ref=rev,
                name=None,
                refresh=False,
                retry=None,
                sail_image=None,
            )
        )
        create(
            argparse.Namespace(
                project=name,
                name=key,
                ref=rev if session else None,
                worktree=None if session else str(root),
                session=session,
                ttl=ttl,
                infra=False,
                frontend=False,
                android=False,
                verify=False,
                standard=standard,
                disposable=disposable,
            )
        )
        obj = b.get(key, "task")
    if warm_running:
        print(f"Ready. Use marina exec -- COMMAND or marina down. Task {key}.")
    return obj


def ttl(p, default=TTL):
    p.add_argument(
        "--ttl",
        type=int,
        default=default,
        help="auto-stop in seconds (60 to 7200, default 1800)",
    )


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(prog="marina", description=__doc__)
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    p.add_argument(
        "--session",
        help="Explicit remote session outside T3 (default uses the T3 thread)",
    )
    subs = p.add_subparsers(dest="cmd", required=True)
    q = subs.add_parser(
        "install-skill", help="Install the bundled skill for Codex and Claude"
    )
    q.add_argument(
        "--replace", action="store_true", help="Update an existing copy of the skill"
    )
    q.add_argument(
        "--route",
        action="store_true",
        help="Add guidance for registered remote projects to user instructions",
    )
    for action, description in (
        (
            "init",
            "Create personal .marina settings, ignore them in Git and register this checkout",
        ),
        ("trust", "Opt this host into an existing marina.toml"),
    ):
        q = subs.add_parser(action, help=description, description=description + ".")
        q.add_argument(
            "--dry-run", action="store_true", help="Show changes without enabling"
        )
        q.add_argument(
            "--private-package",
            action="append",
            default=[],
            metavar="VENDOR/PACKAGE=OWNER/REPO",
            help="Allow a locked Composer archive on this host only",
        )
        if action == "init":
            q.add_argument("--name", type=b.safe_name)
            q.add_argument("--ref")
            q.add_argument("--profile", choices=onboard.PROFILES)
            q.add_argument("--recipe", choices=onboard.RECIPES)
            q.add_argument("--composer-dir")
            ttl(q, None)
            q.add_argument(
                "--portable",
                action="store_true",
                help="Also generate shared manifest, agent instructions, skill and T3 actions",
            )
            group = q.add_mutually_exclusive_group()
            group.add_argument(
                "--host-only",
                action="store_true",
                help="Use host settings without writing to the repository",
            )
            group.add_argument(
                "--branch",
                help="Propose the ignore rule and any requested shared files on a new local branch",
            )
    for cmd, description in [
        ("doctor", "Check access, budget and cache freshness"),
        ("ls", "Show only Marina-owned Boat machines"),
        ("projects", "List registered repositories"),
        ("limits", "Show Boat plan limits"),
    ]:
        subs.add_parser(cmd, help=description)
    for cmd, desc in [
        ("up", "Prepare, fork or resume the current workspace"),
        ("exec", "Run a command in this workspace"),
        ("once", "Run in a separate warm fork that discards its disk on stop"),
        ("down", "Sleep the current checkout’s task"),
        ("here", "Print the current checkout’s marina name"),
        (
            "context",
            "Show local routing and the pinned source without starting compute",
        ),
        ("preview", "Start this checkout and open the private development view"),
    ]:
        q = subs.add_parser(cmd, help=desc)
        if cmd in ("exec", "once"):
            ttl(q, None)
            q.add_argument("args", nargs=argparse.REMAINDER)
        if cmd == "exec":
            q.add_argument(
                "--detach",
                action="store_true",
                help="Start a background command in this remote thread",
            )
        if cmd == "up":
            q.add_argument("--ref", help="Committed base for a new remote workspace")
            q.add_argument(
                "--standard",
                action="store_true",
                help="Bypass optimizations for a new task",
            )
            q.add_argument(
                "--fresh",
                action="store_true",
                help="Replace a stopped or expired checkout binding while retaining its old disk",
            )
        if cmd == "preview":
            q.add_argument(
                "name", nargs="?", type=b.safe_name, help="default: this checkout"
            )
            q.add_argument(
                "--local",
                type=int,
                help="Web preview loopback port (default: first free from 8181)",
            )
    q = subs.add_parser(
        "guide", help="Read this project's private host guidance without compute"
    )
    group = q.add_mutually_exclusive_group()
    group.add_argument(
        "--init",
        action="store_true",
        help="Create missing local notes and print the path",
    )
    group.add_argument(
        "--path", action="store_true", help="Print the path without writing"
    )
    subs.add_parser(
        "inspect",
        help="Read live VM resources, service health and tracked changes without starting or renewing",
    )
    for cmd, desc in (
        ("logs", "Show the latest background job and its recent output"),
        ("wait", "Wait for the latest background job and return its exit status"),
    ):
        q = subs.add_parser(cmd, help=desc)
        q.add_argument(
            "--lines", type=int, default=50, help="Lines per stream, 1 through 1000"
        )
        if cmd == "wait":
            q.add_argument(
                "--timeout",
                type=int,
                default=300,
                help="Local wait in seconds, 0 through 7200. Never cancels the job.",
            )
    q = subs.add_parser("write", help="Write stdin to a remote file")
    q.add_argument("--new", action="store_true", help="Require a new destination")
    q.add_argument("path")
    subs.add_parser("apply", help="Apply a regular text Git diff from stdin remotely")
    for command in ("diff", "status"):
        q = subs.add_parser(command, help=f"Show remote {command}, including new files")
        q.add_argument(
            "--base",
            action="store_true",
            help="Compare with the original committed source",
        )
    q = subs.add_parser(
        "save", help="Commit remote changes to a local branch without checkout"
    )
    q.add_argument(
        "--branch", help="New local branch, default marina/<task> or last saved branch"
    )
    q.add_argument("-m", "--message", required=True)
    for cmd, desc in (
        ("publish", "Push and verify the last saved branch without checking it out"),
        ("pr", "Publish a saved branch and open or reuse its GitHub PR"),
    ):
        q = subs.add_parser(cmd, help=desc)
        q.add_argument(
            "--dry-run",
            action="store_true",
            help="Local validation only, no network or changes",
        )
        if cmd == "pr":
            q.add_argument("--title", help="Default: saved commit subject")
            q.add_argument(
                "--body-file", help="Reviewed Markdown file on the host, or - for stdin"
            )
            q.add_argument(
                "--issue",
                help="Apply a GitHub or external issue title prefix and closing line",
            )
            q.add_argument(
                "--base", help="Target branch, defaults to the registered origin branch"
            )
            q.add_argument(
                "--draft", action="store_true", help="Open a new PR as a draft"
            )
    subs.add_parser("checkpoint", help="Back up changes to a private local Git ref")
    q = subs.add_parser(
        "recover", help="Restore a local checkpoint to a new branch without compute"
    )
    q.add_argument("branch")
    q = subs.add_parser("gc", help="Find orphan tasks. Dry run unless --apply.")
    q.add_argument(
        "--apply",
        action="store_true",
        help="Stop confirmed orphans without deleting disks",
    )
    q = subs.add_parser(
        "disk", help="Read-only disk and Git worktree inventory of the T3 host"
    )
    q.add_argument(
        "--worktrees",
        action="store_true",
        help="Measure each local checkout and Marina cache",
    )
    q.add_argument(
        "--docker", action="store_true", help="Include the Docker disk summary"
    )
    q = subs.add_parser("register", help="Register a local Git repository")
    q.add_argument("name", type=b.safe_name)
    q.add_argument("directory")
    q.add_argument("--profile", choices=PROFILES, default="shell")
    q.add_argument(
        "--composer-dir",
        help="Relative folder with a Composer lock to seed for the setup script",
    )
    q.add_argument(
        "--setup",
        help="Optional local Bash file for custom cache preparation, run only in Boat",
    )
    q.add_argument("--ref", default="HEAD")
    q = subs.add_parser("prepare", help="Build and stop a reusable project template")
    q.add_argument("project", type=b.safe_name)
    q.add_argument("--ref")
    q.add_argument("--name", type=b.safe_name)
    q.add_argument("--refresh", action="store_true")
    q.add_argument(
        "--cold",
        action="store_true",
        help="Start a blank preparation without borrowing an older template",
    )
    q.add_argument("--retry", type=b.safe_name)
    q.add_argument(
        "--sail-image", type=Path, help="optional zstd-compressed Docker save archive"
    )
    q = subs.add_parser(
        "optimize",
        help="Prepare a faster Sail or Android template and keep the original",
    )
    q.add_argument("project", type=b.safe_name)
    q.add_argument("--ref")
    q.add_argument("--name", type=b.safe_name)
    q = subs.add_parser(
        "mobile-api",
        help="Link an Android application to a private Sail development API",
    )
    q.add_argument("android", type=b.safe_name)
    q.add_argument("sail", type=b.safe_name)
    q = subs.add_parser("create", help="Fork a fresh task and start its runtime")
    q.add_argument("project", type=b.safe_name)
    q.add_argument("name", type=b.safe_name)
    group = q.add_mutually_exclusive_group()
    group.add_argument("--ref")
    group.add_argument(
        "--worktree",
        help="Mirror tracked edits from this existing local checkout before each run",
    )
    for flag in ["verify", "frontend", "infra", "android", "standard"]:
        q.add_argument("--" + flag, action="store_true")
    ttl(q)
    for cmd, description in [
        ("stop", "Stop and preserve disk"),
        ("resume", "Resume a task"),
        ("extend", "Renew a bounded session"),
        ("run", "Sync tracked edits and run a command"),
        ("sync", "Upload tracked edits only"),
        ("verify", "Test the warm install"),
        (
            "cache-test",
            "Reinstall offline in a disposable directory using the saved caches",
        ),
        ("frontend", "Start frontend on this task"),
        ("infra", "Use Sail MySQL and Redis"),
        ("android", "Start emulator and install the development client"),
        (
            "install",
            "Install the cached APK and port forwards on a T3-booted Android device",
        ),
        ("link", "Link remote T3 privately for this terminal session"),
        ("device", "Make this remote Android host available in the T3 Device panel"),
        ("forward", "Forward a port on loopback until interrupted"),
        ("desktop", "Open the Boat desktop"),
        ("get", "Download a selected artifact to a new file"),
        ("usage", "Show remote disk use"),
        ("tools", "Replace only Marina runtime scripts"),
        ("id", "Print the Boat sandbox ID"),
    ]:
        q = subs.add_parser(cmd, help=description)
        if cmd in ("run", "resume", "extend"):
            ttl(q)
        if cmd == "device":
            q.add_argument(
                "name", nargs="?", type=b.safe_name, help="default: this checkout"
            )
        else:
            q.add_argument("name", type=b.safe_name)
        if cmd == "run":
            q.add_argument("args", nargs=argparse.REMAINDER)
        if cmd == "forward":
            q.add_argument("remote", type=int)
            q.add_argument("--local", type=int)
        if cmd == "get":
            q.add_argument("path")
            q.add_argument("dest")
    a = p.parse_args()
    if a.cmd in ("logs", "wait") and not 1 <= a.lines <= 1000:
        p.error("--lines must be between 1 and 1000")
    if a.cmd == "wait" and not 0 <= a.timeout <= 7200:
        p.error("--timeout must be between 0 and 7200")
    if a.cmd == "install-skill":
        return onboard.install_skill(a)
    if a.cmd in ("trust", "init"):
        return onboard.configure(a, PROJECTS)
    if a.session is not None:
        if not a.session.strip():
            raise ValueError("Choose a nonempty session")
        os.environ["MARINA_SESSION"] = a.session
    if a.cmd in (
        "up",
        "down",
        "here",
        "preview",
        "exec",
        "once",
        "context",
        "guide",
        "inspect",
        "logs",
        "wait",
        "publish",
        "pr",
        "write",
        "apply",
        "diff",
        "status",
        "save",
        "checkpoint",
        "recover",
    ):
        return here(a)
    if a.cmd == "register":
        return register(a)
    if a.cmd == "doctor":
        return doctor()
    if a.cmd == "ls":
        return listing()
    if a.cmd == "gc":
        return gc(a.apply)
    if a.cmd == "disk":
        return disk(a)
    if a.cmd == "projects":
        return print(json.dumps(projects(), indent=2))
    if a.cmd == "limits":
        return b.cli("limits")
    if a.cmd == "prepare":
        return prepare(a)
    if a.cmd == "optimize":
        return optimize(a)
    if a.cmd == "mobile-api":
        return mobile_api(a)
    if a.cmd == "id":
        return print(b.get(a.name)["id"])
    if a.cmd == "device":
        return device_panel(a)
    if a.cmd in ("link", "forward", "desktop", "usage", "get"):
        return task(a)
    with b.lock("task-" + a.name):
        if a.cmd == "create":
            return create(a)
        return task(a)


def entrypoint():
    import signal

    def disconnect(signum, frame):
        raise KeyboardInterrupt

    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, disconnect)
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except b.RemoteError as ex:
        print("marina:", ex, file=sys.stderr)
        sys.exit(ex.status)
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
        KeyError,
    ) as ex:
        print("marina:", ex, file=sys.stderr)
        sys.exit(1)
