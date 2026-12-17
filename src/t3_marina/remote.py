"""Standalone helper shipped to the VM. No host paths or credentials."""

import base64
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ANCHOR = "refs/fleet/start"
LIMIT = 32 * 1024 * 1024
FILES = 2000


def git(*args, data=None):
    return subprocess.check_output(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args],
        input=data,
    )


def start():
    """Anchor the *target*, which can be newer than the filtered template."""
    if not git("for-each-ref", "--format=%(refname)", ANCHOR).strip():
        parent = git("rev-parse", "HEAD").strip().decode()
        patch = Path("../current.patch")
        if patch.exists() and patch.stat().st_size:
            # Leave the real index alone until the two refs advance atomically.
            with tempfile.TemporaryDirectory() as folder:
                os.environ["GIT_INDEX_FILE"] = folder + "/index"
                git("read-tree", parent)
                git("apply", "--cached", "--whitespace=nowarn", str(patch))
                tree = git("write-tree").strip().decode()
                del os.environ["GIT_INDEX_FILE"]
            new = (
                git(
                    "-c",
                    "user.name=Marina",
                    "-c",
                    "user.email=marina@localhost",
                    "commit-tree",
                    tree,
                    "-p",
                    parent,
                    "-m",
                    "Selected source",
                )
                .strip()
                .decode()
            )
        else:
            new = parent
        git(
            "update-ref",
            "--stdin",
            data=f"update HEAD {new} {parent}\ncreate {ANCHOR} {new}\n".encode(),
        )
    # Only called during initial provisioning, before a session accepts edits.
    git("read-tree", ANCHOR)
    print(git("rev-parse", ANCHOR).decode().strip())


def snapshot(anchor):
    """Use a throwaway index to include non-ignored new files and in-VM commits."""
    if git("rev-parse", ANCHOR).strip().decode() != anchor:
        raise ValueError("The remote source anchor changed")
    if git("ls-files", "--unmerged", "-z"):
        raise ValueError("Resolve unmerged files before checkpointing")
    with tempfile.TemporaryDirectory() as folder:
        # Start from the live index so even deliberately added, ignored files
        # and changes committed inside the sandbox are visible.
        index = git("write-tree").strip().decode()
        os.environ["GIT_INDEX_FILE"] = folder + "/index"
        git("read-tree", index)
        git("add", "--all", "--", ".")
        diff = git(
            "diff-index",
            "--cached",
            "--no-renames",
            "-z",
            "--raw",
            "--no-abbrev",
            anchor,
            "--",
        )
        parts = diff.split(b"\0")[:-1]
        if len(parts) > 2 * FILES:
            raise ValueError("Too many changes. Check for generated files.")
        changed = []
        total = 0
        for meta, path in zip(parts[::2], parts[1::2], strict=True):
            old_mode, mode, before, after, kind = meta[1:].decode().split()
            if kind not in ("A", "M", "D") or mode not in (
                "000000",
                "100644",
                "100755",
            ):
                raise ValueError("Only regular file changes are supported")
            data = b""
            if kind != "D":
                total += int(git("cat-file", "-s", after))
                if total > LIMIT:
                    raise ValueError("Changes exceed the 32 MiB checkpoint limit")
                data = git("cat-file", "blob", after)
            changed.append(
                [path.decode(), old_mode, before, mode, base64.b64encode(data).decode()]
            )
        # Keep JSON events small even if a changed file contains a large binary.
        raw = json.dumps({"anchor": anchor, "changes": changed}, separators=(",", ":"))
        for i in range(0, len(raw), 32768):
            sys.stdout.write(raw[i : i + 32768])
            sys.stdout.flush()


def receive(action, source, name=None):
    upload = Path(source)
    try:
        if action == "apply":
            git("apply", "--whitespace=nowarn", str(upload))
            return
        target = Path(name)
        if (
            target.is_absolute()
            or ".." in target.parts
            or ".git" in target.parts
            or target.absolute() != target.resolve()
            or target.is_symlink()
        ):
            raise ValueError("Expected a regular relative path without symlinks")
        if target.exists() and (action == "new" or not target.is_file()):
            raise ValueError("Destination exists or is not a regular file")
        target.parent.mkdir(exist_ok=True, parents=True)
        mode = stat.S_IMODE(target.stat().st_mode) & 0o777 if target.exists() else 0o644
        upload.chmod(mode)
        if action == "new":
            os.link(upload, target)
        else:
            os.replace(upload, target)
    finally:
        upload.unlink(missing_ok=True)


if __name__ == "__main__":
    os.chdir(Path.home() / "fleet/app")
    try:
        command, *args = sys.argv[1:]
        if command == "start":
            start()
        elif command == "snapshot":
            snapshot(*args)
        elif command in ("write", "new", "apply"):
            receive(command, *args)
        else:
            raise ValueError("Unknown remote operation")
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
