"""Boat CLI adapter, account checks and per-task inventory."""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HOME = Path.home()
STATE = HOME / ".local/state/t3-boat"
BOAT = HOME / ".local/bin/boat"
OWNER = "t3-marina"
DEFAULT_TTL = 1800
RUNNING = ("running", "ready", "active", "idle")
# Boat can otherwise propagate unrelated provider keys already in the agent's environment.
ENV = {
    "HOME": str(HOME),
    "PATH": str(HOME / ".local/bin") + ":/usr/local/bin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "BOAT_NO_UPDATE": "1",
}


def safe_name(name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", name):
        raise ValueError(
            "Use a lowercase name of up to 48 letters, digits, hyphens or underscores"
        )
    return name


def sid(value):
    if not re.fullmatch(r"bx_[a-zA-Z0-9_-]+", value or ""):
        raise ValueError("Missing or invalid sandbox ID")
    return value


@contextlib.contextmanager
def lock(key):
    STATE.mkdir(parents=True, mode=0o700, exist_ok=True)
    if not re.fullmatch(r"[a-z0-9_-]{1,80}", key):
        raise ValueError("Invalid lock name")
    with (STATE / (key + ".lock")).open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def write_json(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def record(name):
    return STATE / "machines" / (safe_name(name) + ".json")


def get(name, kind=None):
    path = record(name)
    if not path.is_file():
        raise ValueError(f"Unknown marina name {name}. See marina ls.")
    obj = json.loads(path.read_text())
    sid(obj["id"])
    if kind and obj.get("kind") != kind:
        raise ValueError(f"{name} is not a {kind}")
    return obj


def save(obj):
    write_json(record(obj["name"]), obj)


def cli(*args, capture=False, timeout=180):
    proc = subprocess.run(
        [str(BOAT), *map(str, args)],
        env=ENV,
        cwd=HOME,
        timeout=timeout,
        stdout=subprocess.PIPE if capture else None,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    if proc.returncode:
        raise RuntimeError(f"boat {args[0]} failed (exit {proc.returncode})")
    return proc.stdout


def query(*args, timeout=90):
    data = cli(*args, "--json", capture=True, timeout=timeout)
    try:
        return json.loads(data)
    except (json.JSONDecodeError, UnicodeError):
        raise RuntimeError(f"Unexpected response from boat {args[0]}") from None


def limits():
    return query("limits")


def remaining(d):
    left = d.get("subscriptionRemainingSeconds") or 0
    if d.get("subscriptionStatus") in ("trialing", "trial") or d.get(
        "billingStatus"
    ) in (
        "trialing",
        "trial",
    ):
        used = d.get("trialComputeUsedSeconds")
        if used is None:
            return 0
        left = min(left, (d.get("trialComputeCapSeconds") or 0) - used)
    return max(0, left)


def budget(d, ttl, starting=True):
    if not 60 <= ttl <= 7200:
        raise ValueError("Time limit must be 60 through 7200 seconds")
    if starting and (d.get("canStart") is not True or d.get("nextStartDollars") != 0):
        raise RuntimeError(
            "Boat start blocked or extra charge required. Check boat limits. "
            + str(d.get("startBlockedReason") or d.get("billingStatus"))
        )
    maximum = d.get("currentLimits", {}).get("activeSandboxes") or d.get(
        "maxActiveSandboxes"
    )
    if starting and maximum is not None and d["activeSandboxes"] >= maximum:
        raise RuntimeError(
            f"All {maximum} concurrent slots in use. Stop a task or wait for a snapshot."
        )
    if starting and any(
        d.get("starts", {}).get(period, {}).get("remaining") == 0
        for period in ("minute", "hour", "day")
    ):
        raise RuntimeError(
            "No included starts left in this window. Check marina limits."
        )
    # Each active Marina VM has a maximum 2h lease. Reserve that much per peer
    # even when a short fork follows a long build. Do not count a wallet balance.
    peers = max(0, int(d["activeSandboxes"]) - (0 if starting else 1))
    if remaining(d) < peers * 7200 + ttl + 120:
        raise RuntimeError(
            "Insufficient included compute for a bounded session. No wallet or extra starts allowed."
        )


def inventory():
    # Restored disks still carry the previous owner label.
    rows = query("list", "--all")["sandboxes"]
    return [
        row
        for row in rows
        if (row.get("labels") or {}).get("owner") in (OWNER, "t3-fleet")
    ]


def recover_attempt(obj, attempt, ttl):
    """Recover a lost creation response only on a unique, per-attempt match."""
    data = query(
        "list", "--all", "--label", "owner=" + OWNER, "--label", "attempt=" + attempt
    )
    rows = data["sandboxes"]
    if len(rows) != 1:
        return
    obj.update(
        id=sid(rows[0]["id"]), created=int(time.time()), state="starting", ttl=ttl
    )
    save(obj)


def create(obj, source=None, ttl=DEFAULT_TTL):
    kind, name = obj["kind"], safe_name(obj["name"])
    if obj.get("disposable") and (not source or kind != "task"):
        raise ValueError("Only a new task fork may be disposable")
    with lock("admission"):
        if record(name).exists():
            raise ValueError(
                f"Name {name} already exists. Use marina resume or choose another name."
            )
        budget(limits(), ttl)
        attempt = secrets.token_hex(12)
        args = (
            ["fork", sid(source), "--wait"]
            if source
            else ["new", "--name", name, "--type", "default", "--personal"]
        )
        if obj.get("disposable"):
            args.append("--no-snapshots")
        args += [
            "--json",
            "--ttl",
            str(ttl),
            "--no-env",
            "--no-monitoring",
            "--label",
            "owner=" + OWNER,
            "--label",
            "task=" + name,
            "--label",
            "kind=" + kind,
            "--label",
            "attempt=" + attempt,
        ]
        # Persist the ID even if readiness times out. Never blindly retry a billed start.
        try:
            result = subprocess.run(
                [str(BOAT), *args],
                env=ENV,
                cwd=HOME,
                stdout=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                timeout=240,
                check=False,
            )
            output = result.stdout
            error = result.returncode != 0
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            output = getattr(exc, "stdout", b"") or b""
            error = True
        for line in output.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if (
                isinstance(event, dict)
                and str(event.get("id", "")).startswith("bx_")
                and not obj.get("id")
            ):
                obj.update(
                    id=sid(event["id"]),
                    created=int(time.time()),
                    state="starting",
                    ttl=ttl,
                )
                save(obj)
        if "id" not in obj:
            with contextlib.suppress(
                RuntimeError, KeyError, OSError, subprocess.SubprocessError
            ):
                recover_attempt(obj, attempt, ttl)
            error = True
        if error:
            raise RuntimeError(
                f"Boat start did not complete. Run marina ls before retrying ({name})."
            )
        obj["state"] = "running"
        save(obj)
        print(f"{name}  {obj['id']}  auto-stop {ttl // 60} min", flush=True)
    return obj


def put(obj, path, remote):
    if Path(path).stat().st_size > 80 * 1024 * 1024:
        # Large runtime archives can exceed a single HTTP upload. Boat pins
        # the SSH host key for SCP. Check the transferred file before use.
        with Path(path).open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        cli(
            "scp",
            Path(path).absolute(),
            sid(obj["id"]) + ":" + remote,
            timeout=1200,
            capture=True,
        )
        execute(
            obj,
            "printf '%s\\n' "
            + shlex.quote(digest + "  " + remote)
            + " | sha256sum -c -",
            capture=True,
        )
        return
    cli("files", "put", sid(obj["id"]), path, remote, timeout=900, capture=True)


class RemoteError(RuntimeError):
    def __init__(self, status):
        self.status = status if 1 <= status <= 255 else 1
        super().__init__(f"Boat command failed (exit {self.status})")


def execute(obj, cmd, timeout=600, capture=False, detach=False, *, max_output=None):
    # Boat also emits JSON on non-TTY stdout. Select one stable format so a
    # pipeline gets the remote bytes and bridge pairing never logs credentials.
    args = ["exec", sid(obj["id"]), "--json"]
    if detach:
        return cli(*args, "--detach", cmd, capture=True, timeout=90)
    args += ["--timeout", str(timeout)]
    output = bytearray()
    status = None
    with subprocess.Popen(
        [str(BOAT), *args, "--stream", cmd],
        cwd=HOME,
        env=ENV,
        stdout=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
    ) as proc:
        limit = threading.Timer(timeout + 90 if timeout else 7500, proc.kill)
        limit.daemon = True
        limit.start()
        try:
            for line in proc.stdout:
                data = json.loads(line)
                event = data.get("type")
                if event in ("stdout", "stderr"):
                    content = data["data"]
                    if capture:
                        if event == "stdout":
                            output.extend(content.encode())
                            if max_output and len(output) > max_output:
                                raise RuntimeError(
                                    "Remote response exceeds the transfer limit"
                                )
                        elif max_output:
                            sys.stderr.write(content)
                    else:
                        stream = sys.stdout if event == "stdout" else sys.stderr
                        stream.write(content)
                        stream.flush()
                elif event == "exit":
                    status = data.get("exitCode")
                    if data.get("oomKilled"):
                        raise RuntimeError("The remote process ran out of memory")
                    if data.get("timedOut"):
                        raise RuntimeError("The remote process reached its time limit")
                    if data.get("success") is False and status == 0:
                        status = 1
                elif event == "error":
                    raise RuntimeError(
                        "Boat rejected the remote command. Check marina ls and marina doctor."
                    )
            rc = proc.wait()
        except BaseException:
            if proc.poll() is None:
                proc.kill()
            raise
        finally:
            limit.cancel()
    if rc or status != 0:
        raise RemoteError(status or rc or 1)
    return bytes(output) if capture else None


def state(obj):
    data = query("info", sid(obj["id"]))
    item = data.get("sandbox", data)
    return item["state"]


def wait_stopped(obj, timeout=1200):
    until = time.monotonic() + timeout
    pause = 2
    while True:
        current = state(obj)
        if current in ("stopped", "archived"):
            return
        if current in ("failed", "error", "deleted") or time.monotonic() >= until:
            raise RuntimeError(
                f"{obj['name']}: snapshot not confirmed ({current}). Check boat info before using it."
            )
        time.sleep(pause)
        pause = min(10, pause + 1)


def disposable_row(obj):
    if obj.get("kind") != "task" or not obj.get("disposable"):
        raise ValueError("Expected a disposable task")
    return next((r for r in inventory() if r["id"] == sid(obj["id"])), None)


def stop_disposable(obj):
    # A --no-snapshots VM can disappear from the API as soon as it stops.
    # Never delete a retained disk to simulate a disposable fork.
    row = disposable_row(obj)
    if row and row.get("snapshots") is not False:
        obj.pop("disposable")
        save(obj)
        stop(obj)
        raise RuntimeError(
            "Boat did not confirm no-snapshots. The stopped disk was kept."
        )
    if row and row["state"] not in ("stopping", "stopped", "deleted", "archived"):
        cli("stop", sid(obj["id"]), "--yes", timeout=150, capture=True)
    end = time.monotonic() + 120
    while row and row["state"] not in ("stopped", "deleted", "archived"):
        row = disposable_row(obj)
        if not row or row["state"] in ("stopped", "deleted", "archived"):
            break
        if time.monotonic() >= end or row["state"] in ("failed", "error"):
            raise RuntimeError(f"Check marina ls for disposal of {obj['name']}")
        time.sleep(2)
    if record(obj["name"]).exists() and get(obj["name"])["id"] == obj["id"]:
        record(obj["name"]).unlink()


def stop(obj):
    if obj.get("disposable"):
        return stop_disposable(obj)
    current = state(obj)
    if current in ("stopped", "archived"):
        if obj.get("state") != "stopped":
            obj["state"] = "stopped"
            obj["stopped"] = int(time.time())
            save(obj)
        return
    if current not in ("stopping", "archiving"):
        # Exact snapshots protect memory-mapped writes (especially SQLite).
        flags = ["--exact"] if obj.get("profile") == "sail" else []
        cli("stop", sid(obj["id"]), "--yes", *flags, timeout=150, capture=True)
    obj["state"] = "stopping"
    save(obj)
    wait_stopped(obj)
    obj["state"] = "stopped"
    obj["stopped"] = int(time.time())
    save(obj)


def resume(obj, ttl=DEFAULT_TTL):
    with lock("admission"):
        budget(limits(), ttl)
        cli(
            "resume",
            sid(obj["id"]),
            "--ttl",
            ttl,
            "--no-env",
            timeout=240,
            capture=True,
        )
        obj["state"] = "running"
        obj["ttl"] = ttl
        save(obj)


def extend(obj, ttl=DEFAULT_TTL):
    with lock("admission"):
        budget(limits(), ttl, False)
        cli("extend", sid(obj["id"]), "--ttl", ttl, capture=True)
        obj.update(state="running", ttl=ttl)
        save(obj)
