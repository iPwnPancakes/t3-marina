"""A temporary, pinned SSH host for the local T3 Android Device panel."""

import contextlib
import json
import os
import re
import secrets
import shlex
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import provider as b

SETTINGS = Path.home() / ".t3/userdata/settings.json"
KNOWN = Path.home() / ".ssh/known_hosts"


def endpoint(info):
    addr = info.get("sshEndpoint") or ""
    if addr:
        host, _, raw_port = addr.rpartition(":")
        port = int(raw_port)
    else:
        host, port = info.get("ip", ""), 22
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", host) or not 1 <= port <= 65535:
        raise ValueError("No usable SSH endpoint")
    return host, port


def edit(path, change):
    """Merge the one Marina entry back into the latest file, preserving other hosts."""
    with b.lock("device-settings"):
        if path.is_symlink():
            raise RuntimeError("Refusing a symlink for " + str(path))
        old = path.read_bytes() if path.exists() else b""
        new = change(old)
        if new == old:
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        try:
            if (path.read_bytes() if path.exists() else b"") != old:
                raise RuntimeError(f"{path.name} changed while saving. Retry.")
            os.chmod(f.name, mode)
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


@contextlib.contextmanager
def host_entry(row):
    original = None
    installed = None

    def add(old):
        nonlocal original, installed
        if not old:
            raise RuntimeError("Could not locate T3 settings")
        data = json.loads(old)
        hosts = data.setdefault("deviceHosts", [])
        if any(i["id"] == row["id"] for i in hosts):
            raise ValueError("This Boat device is registered already")
        hosts.append(row)
        original = old
        installed = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()
        return installed

    def remove(old):
        if old == installed:
            return original
        data = json.loads(old)
        hosts = data.get("deviceHosts", [])
        if row not in hosts:
            return old
        hosts.remove(row)
        if not hosts and "deviceHosts" not in json.loads(original):
            data.pop("deviceHosts", None)
        return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()

    edit(SETTINGS, add)
    try:
        yield
    finally:
        edit(SETTINGS, remove)


@contextlib.contextmanager
def pinned_host(host, port, key, tag):
    fields = key.split()
    if (
        len(fields) < 2
        or fields[0] != "ssh-ed25519"
        or not re.fullmatch("[A-Za-z0-9+/=]+", fields[1])
    ):
        raise RuntimeError("Invalid host key from the sandbox")
    target = host if port == 22 else f"[{host}]:{port}"
    line = f"{target} ssh-ed25519 {fields[1]} {tag}\n".encode()
    edit(
        KNOWN,
        lambda old: old + (b"\n" if old and not old.endswith(b"\n") else b"") + line,
    )
    try:
        yield
    finally:
        edit(
            KNOWN,
            lambda old: b"".join(
                entry for entry in old.splitlines(keepends=True) if entry != line
            ),
        )


def connect(obj, install=None):
    """Authorize one temporary device key. Private material never leaves T3."""
    host, port = endpoint(b.query("info", b.sid(obj["id"]))["sandbox"])
    tag = "marina-" + secrets.token_hex(10)
    with tempfile.TemporaryDirectory(dir=b.STATE, prefix="device-") as folder:
        key = Path(folder) / "id_ed25519"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-C", tag, "-f", key, "-N", ""],
            check=True,
        )
        public = key.with_suffix(".pub").read_text().strip()
        # These default search paths let a non-interactive SSH session discover
        # the same private SDK and AVD as Marina without changing a shell profile.
        setup = (
            """set -eu
umask 077
mkdir -p ~/.ssh ~/Android ~/.android
test -x ~/fleet/sdk/platform-tools/adb
test -x ~/fleet/sdk/emulator/emulator
test -f ~/fleet/avd/Marina.ini || test -f ~/fleet/avd/Fleet.ini
if [ ! -e ~/Android/Sdk ]; then ln -s ~/fleet/sdk ~/Android/Sdk; fi
if [ ! -e ~/.android/avd ]; then ln -s ~/fleet/avd ~/.android/avd; fi
test "$(realpath ~/Android/Sdk)" = "$HOME/fleet/sdk"
test "$(realpath ~/.android/avd)" = "$HOME/fleet/avd"
cat /etc/ssh/ssh_host_ed25519_key.pub
printf '\\n%s\\n' """
            + shlex.quote("no-agent-forwarding,no-X11-forwarding " + public)
            + " >> ~/.ssh/authorized_keys"
        )
        try:
            hostkey = b.execute(obj, setup, capture=True, timeout=30).decode()
            target = "user@" + host
            row = {
                "kind": "ssh",
                "id": "boat-" + obj["id"],
                "label": "Boat " + obj["name"],
                "target": target,
                "port": port,
                "identityFile": str(key),
            }
            with pinned_host(host, port, hostkey, tag):
                subprocess.run(
                    [
                        "ssh",
                        "-T",
                        "-o",
                        "BatchMode=yes",
                        "-o",
                        "ConnectTimeout=10",
                        "-o",
                        "IdentitiesOnly=yes",
                        "-o",
                        "ForwardAgent=no",
                        "-o",
                        "StrictHostKeyChecking=yes",
                        "-p",
                        str(port),
                        "-i",
                        key,
                        target,
                        "true",
                    ],
                    timeout=20,
                    check=True,
                )
                with host_entry(row):
                    print(
                        f"T3 Device host {row['label']} is connected. Ctrl+C removes this host and its temporary key.",
                        flush=True,
                    )
                    if install:
                        print(
                            "Open the emulator on this host in the T3 Device panel. Installing the APK after Android boots.",
                            flush=True,
                        )
                        try:
                            install()
                        except (
                            RuntimeError,
                            OSError,
                            subprocess.SubprocessError,
                        ) as exc:
                            print(
                                f"Installation deferred ({exc}). Once Android is open, run marina install {obj['name']}.",
                                file=sys.stderr,
                            )
                    while True:
                        time.sleep(15)
                        if b.state(obj) not in b.RUNNING:
                            break
        finally:
            try:
                if b.state(obj) in b.RUNNING:
                    b.execute(
                        obj,
                        "sed -i '/ " + tag + "$/d' ~/.ssh/authorized_keys",
                        capture=True,
                        timeout=30,
                    )
            except (RuntimeError, OSError, subprocess.SubprocessError):
                print(
                    "Remote key cleanup unavailable. The temporary private key is discarded locally.",
                    file=sys.stderr,
                )
