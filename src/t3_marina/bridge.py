"""Optional, foreground-only T3 connection over a private Boat port forward."""

import contextlib
import json
import re
import shlex
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from . import provider as b

T3 = Path.home() / ".local/bin/t3"
WORK = "/home/user/fleet"
PORT = 3773


def distribution():
    version = (
        subprocess.check_output([T3, "--version"], text=True)
        .strip()
        .split()[-1]
        .removeprefix("v")
    )
    if not re.fullmatch(r"[0-9A-Za-z._-]+", version):
        raise RuntimeError("Unexpected installed T3 version")
    path = Path.home() / ".t3/runtime/versions" / version
    if not (path / ".install-complete").is_file():
        raise RuntimeError("T3 runtime is not ready")
    return path


def install(obj):
    root = distribution()
    dest = f"{WORK}/t3-{root.name}"
    if (
        b.execute(obj, f"test ! -x {dest}/t3 || echo installed", capture=True).strip()
        != b"installed"
    ):
        print(f"Sending T3 {root.name} runtime files only", flush=True)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t3-runtime.tar.gz"
            # An explicit allowlist excludes all local T3 user data, projects, providers and sessions.
            subprocess.run(
                [
                    "tar",
                    "-C",
                    root,
                    "--use-compress-program=gzip -1",
                    "-cf",
                    path,
                    "t3",
                    "client",
                    "lib",
                    "node_modules",
                    "resource-monitor",
                ],
                check=True,
            )
            b.put(obj, path, WORK + "/t3-runtime.tar.gz")
        b.execute(
            obj,
            f"mkdir -p {dest} && tar -xzf {WORK}/t3-runtime.tar.gz -C {dest} && rm {WORK}/t3-runtime.tar.gz && {dest}/t3 --version",
            timeout=180,
        )
    return dest + "/t3"


def local_links():
    return json.loads(
        subprocess.check_output([T3, "environment", "list", "--json"], timeout=60)
    )


def pair(url, credential):
    if (
        not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", url)
        or not credential
        or any(c.isspace() for c in credential)
    ):
        raise ValueError("Bad pairing endpoint or credential")
    existing = {row["environmentId"] for row in local_links()}
    result = subprocess.run(
        [T3, "environment", "link", "--access", "approval-required", "--from", "-"],
        capture_output=True,
        input=f"{url} {credential}\n".encode(),
        timeout=60,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(
            "Could not establish the T3 link. Check the local T3 service and retry."
        )
    rows = [
        row
        for row in local_links()
        if row["environmentId"] not in existing
        and any(s.rstrip("/") == url for s in row.get("urls", []))
    ]
    if len(rows) != 1:
        raise RuntimeError("No unique new T3 link detected. Check t3 environment list.")
    return rows[0]


def revoke(row):
    subprocess.run(
        [T3, "environment", "unlink", row["environmentId"]],
        timeout=30,
        check=True,
        stdout=subprocess.DEVNULL,
    )


@contextlib.contextmanager
def tunnel(obj, listen_port, target_port, reverse=False):
    # Boat 1.0.161 uses --local as the listener for both -L and -R.
    # In reverse mode the listener is on the VM. Probe it before announcing it.
    proc = subprocess.Popen(
        [
            b.BOAT,
            "forward",
            b.sid(obj["id"]),
            *(["--reverse"] if reverse else []),
            "--remote",
            str(target_port),
            "--local",
            str(listen_port),
            "--bind",
            "127.0.0.1",
        ],
        env=b.ENV,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        yield proc
    finally:
        if proc.poll() is None:
            import os

            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()


@contextlib.contextmanager
def forward(obj, remote_port=PORT):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with tunnel(obj, port, remote_port) as proc:
        for _ in range(90):
            if proc.poll() is not None:
                raise RuntimeError("Boat port forward did not start")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                time.sleep(0.5)
        else:
            raise RuntimeError("Timed out opening the T3 tunnel")
        yield proc, f"http://127.0.0.1:{port}"


def mobile(android, sail, probe_path, probe_status):
    """Relay the development API between two private, loopback-only Boat endpoints."""
    b.execute(
        android,
        """python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",8181))'""",
    )
    with forward(sail, 8181) as (upstream, url):
        port = int(url.rsplit(":", 1)[1])
        with tunnel(android, 8181, port, reverse=True) as downstream:
            b.execute(
                android,
                shlex.join(
                    ["set", "--", "http://127.0.0.1:8181" + probe_path, probe_status]
                )
                + """
set -eu
for i in {1..30}; do
    code=$(curl -s --max-time 4 -H 'Accept: application/json' -o /dev/null -w '%{http_code}' "$1" || :)
    if [[ $code == "$2" ]]; then
        test "$(ss -lntH 'sport = :8181' | awk '{print $4}')" = '127.0.0.1:8181'
        exit 0
    fi
    sleep 1
done
echo "Expected HTTP $2 from the isolated development API. Last status $code" >&2
exit 1""",
                timeout=170,
            )
            print(
                f"{android['name']} → {sail['name']} at http://127.0.0.1:8181 (private). Ctrl+C disconnects.",
                flush=True,
            )
            while upstream.poll() is None and downstream.poll() is None:
                try:
                    downstream.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    if (
                        b.state(android) not in b.RUNNING
                        or b.state(sail) not in b.RUNNING
                    ):
                        return
            raise RuntimeError("A mobile API tunnel closed. Check marina ls.")


def connect(obj):
    b.extend(obj)
    binary = install(obj)
    home = WORK + "/t3-data"
    # All credentials stay on stdin or private disk. Never log a pairing link.
    env = f"export ANDROID_HOME={WORK}/sdk ANDROID_AVD_HOME={WORK}/avd PATH={WORK}/node/bin:{WORK}/sdk/platform-tools:{WORK}/sdk/emulator:$PATH; "
    run = (
        env
        + f"umask 077; cd {WORK}/app && exec {binary} serve --base-dir {home} --host 127.0.0.1 --port {PORT} --no-browser {WORK}/app >/dev/null 2>&1"
    )
    ready = f"curl -fsS --max-time 3 http://127.0.0.1:{PORT}/ >/dev/null 2>&1"
    if (
        b.execute(obj, ready + " && echo online || :", capture=True).strip()
        != b"online"
    ):
        b.execute(obj, run, detach=True, capture=True)
    b.execute(
        obj,
        f"for i in {{1..60}}; do {ready} && exit 0; sleep 1; done; exit 1",
        timeout=90,
    )
    b.execute(
        obj,
        f"if [ ! -e {home}/registered ]; then {binary} project add --base-dir {home} --title {shlex.quote(obj['name'])} {WORK}/app && touch {home}/registered; fi && "
        f"{binary} environment name --base-dir {home} {shlex.quote('Boat ' + obj['name'])}",
        timeout=45,
        capture=True,
    )
    with forward(obj) as (proc, url):
        token = json.loads(
            b.execute(
                obj,
                f"{binary} auth pairing create --base-dir {home} --ttl 2m --label marina --json",
                capture=True,
            )
        )
        row = pair(url, token["credential"])
        try:
            if (
                row.get("status") != "reachable"
                or row.get("access") != "approval-required"
            ):
                raise RuntimeError("The new link did not have the expected access")
            print(
                "Linked this task in T3 with approval-required access. Ctrl+C revokes the link and closes the tunnel.",
                flush=True,
            )
            print(
                "Remote model providers require their own authorization. The VM still auto-stops.",
                flush=True,
            )
            while proc.poll() is None:
                try:
                    proc.wait(timeout=45)
                except subprocess.TimeoutExpired:
                    if b.state(obj) not in b.RUNNING:
                        break
        except KeyboardInterrupt:
            pass
        finally:
            revoke(row)
