"""Transfer validated source blobs. Never apply a remote patch to the host checkout."""

import base64
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

from . import bundle
from . import provider as boat
from .remote import FILES, LIMIT

HELPER = "/home/user/fleet/remote.py"
ZERO = "0" * 40
REGULAR = ("100644", "100755")
IDENTITY = Path.home() / ".config/t3-marina/identity.json"


def remote(obj, *args, capture=True):
    return boat.execute(
        obj,
        shlex.join(["python3", HELPER, *args]),
        timeout=180,
        capture=capture,
        max_output=2 * LIMIT,
    )


def anchor(obj):
    if obj.get("session") and not obj.get("anchor"):
        value = remote(obj, "start").strip().decode()
        if not re.fullmatch("[a-f0-9]{40}", value):
            raise ValueError("Invalid remote Git anchor")
        obj["anchor"] = value
        boat.save(obj)


def path_check(path):
    if (
        not isinstance(path, str)
        or not path
        or path == "."
        or str(PurePosixPath(path)) != path
        or "\\" in path
        or len(path.encode()) > 4096
        or any(ord(c) < 32 or ord(c) == 127 for c in path)
        or not bundle.allowed(path)
    ):
        raise ValueError("Unsafe or protected file path " + ascii(path)[:120])


def read_input(path=None):
    if path is not None:
        path_check(path)
    data = sys.stdin.buffer.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Upload exceeds 32 MiB")
    bundle.check_bytes(path or "patch", data)
    if path is None:
        # Validate paths locally without reading or changing any checkout.
        with tempfile.TemporaryDirectory() as folder:
            names = subprocess.check_output(
                ["git", "apply", "-z", "--numstat", "-"], cwd=folder, input=data
            )
        if not names or re.search(
            rb"(?m)^(?:GIT binary patch|(?:old mode|new mode|new file mode|deleted file mode) (?:120000|160000)|(?:rename|copy) (?:from|to) )",
            data,
        ):
            raise ValueError("Use a plain text patch without symlinks or renames")
        for item in names.split(b"\0")[:-1]:
            path_check(item.split(b"\t", 2)[-1].decode())
    return data


def send(obj, data, path=None, new=False):
    destination = "/home/user/fleet/incoming-" + secrets.token_hex(12)
    with tempfile.NamedTemporaryFile() as upload:
        upload.write(data)
        upload.flush()
        boat.put(obj, upload.name, destination)
    args = (
        ["apply", destination]
        if path is None
        else ["new" if new else "write", destination, path]
    )
    remote(obj, *args, capture=False)


def git(repo, *args, data=None, index=None, identity=None):
    # Never inherit a caller's alternate checkout, index, Git namespace or object store.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_LITERAL_PATHSPECS="1",
    )
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    options = [
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.splitIndex=false",
        "-c",
        "commit.gpgsign=false",
    ]
    if identity:
        options.extend(
            [
                "-c",
                "user.name=" + identity["name"],
                "-c",
                "user.email=" + identity["email"],
            ]
        )
    return subprocess.check_output(
        ["git", "-C", str(repo), *options, *args], env=env, input=data
    )


def valid_oid(oid):
    if not isinstance(oid, str) or not re.fullmatch("[0-9a-f]{40}", oid):
        raise ValueError("Expected an exact SHA-1 object ID")
    return oid


def entries(repo, base):
    result = {}
    for item in git(repo, "ls-tree", "-rz", valid_oid(base)).split(b"\0")[:-1]:
        meta, path = item.split(b"\t", 1)
        mode, _, oid = meta.decode().split()
        result[os.fsdecode(path)] = (mode, oid)
    return result


def tree(repo, base, changes):
    """Apply a bounded set of regular file changes to the exact original tree."""
    if not isinstance(changes, list) or len(changes) > FILES:
        raise ValueError("Invalid changes or too many files")
    before = entries(repo, base)
    seen, rows, total = set(), [], 0
    for row in changes:
        if (
            not isinstance(row, list)
            or len(row) != 5
            or not all(isinstance(v, str) for v in row)
        ):
            raise ValueError("Invalid file record")
        name, old, old_oid, mode, payload = row
        path_check(name)
        if (
            name in seen
            or old not in (*REGULAR, "000000")
            or mode not in (*REGULAR, "000000")
        ):
            raise ValueError("Expected distinct regular files only")
        seen.add(name)
        if before.get(name, ("000000", ZERO)) != (old, old_oid):
            raise ValueError(
                f"{name} does not match the original source. Check for generated files."
            )
        # An index update must never silently evict a protected ancestor or descendant.
        if old == "000000" and (
            any(str(p) in before for p in PurePosixPath(name).parents)
            or any(p.startswith(name + "/") for p in before)
        ):
            raise ValueError(
                "Cannot replace an existing file or directory with another type"
            )
        content = base64.b64decode(payload, validate=True)
        total += len(content)
        if total > LIMIT:
            raise ValueError("Changes exceed 32 MiB")
        if mode == "000000":
            if old == "000000" or content:
                raise ValueError("Invalid deletion")
            mode, oid = "0", ZERO
        else:
            bundle.check_bytes(name, content)
            oid = (
                git(repo, "hash-object", "-w", "--no-filters", "--stdin", data=content)
                .strip()
                .decode()
            )
        rows.append(f"{mode} {oid}\t{name}\0".encode())
    with tempfile.TemporaryDirectory() as directory:
        index = Path(directory) / "index"
        git(repo, "read-tree", base, index=index)
        git(
            repo, "update-index", "-z", "--index-info", data=b"".join(rows), index=index
        )
        result = git(repo, "write-tree", index=index).strip().decode()
    changed = git(
        repo, "diff-tree", "-r", "--no-renames", "--name-only", "-z", base, result, "--"
    )
    if any(os.fsdecode(p) not in seen for p in changed.split(b"\0") if p):
        raise ValueError("Unexpected change outside the validated file set")
    return valid_oid(result)


def snapshot(obj, repo):
    if not obj.get("session") or not obj.get("anchor"):
        raise ValueError("This operation requires a remote thread workspace")
    anchor_oid = valid_oid(obj["anchor"])
    result = json.loads(remote(obj, "snapshot", anchor_oid))
    if not isinstance(result, dict) or result.get("anchor") != anchor_oid:
        raise ValueError("Remote snapshot belongs to another source")
    return tree(repo, obj["target"], result.get("changes"))


def oid_of(repo, ref):
    value = git(
        repo, "for-each-ref", "--format=%(refname) %(objectname) %(symref)", ref
    )
    for line in value.decode().splitlines():
        name, oid, symref = line.split(" ", 2)
        if name == ref:
            if symref:
                raise ValueError("Refusing to update a symbolic ref")
            return valid_oid(oid)
    return ZERO


def tree_of(repo, commit):
    return git(repo, "rev-parse", valid_oid(commit) + "^{tree}").strip().decode()


def branch_ref(repo, branch):
    if not re.fullmatch(
        "[a-zA-Z0-9][a-zA-Z0-9_./-]{0,199}", branch
    ) or branch.casefold() in {
        "head",
        "main",
        "master",
        "trunk",
        "develop",
        "production",
        "release",
    }:
        raise ValueError("Choose a new, non-protected branch")
    ref = "refs/heads/" + branch
    git(repo, "check-ref-format", ref)
    active = git(repo, "worktree", "list", "--porcelain", "-z").split(b"\0")
    if ("branch " + ref).encode() in active:
        raise ValueError("That branch is checked out. Choose a new branch.")
    return ref


def commit(repo, tree_id, parent, message, *, backup=False):
    if not message.strip():
        raise ValueError("Supply a commit message")
    identity = {"name": "Marina", "email": "marina@localhost"} if backup else None
    if not backup and IDENTITY.exists():
        # Prefer a configured repository identity over the optional Marina fallback.
        try:
            git(repo, "config", "--get", "user.email")
            git(repo, "config", "--get", "user.name")
        except subprocess.CalledProcessError:
            identity = json.loads(IDENTITY.read_text())
    return valid_oid(
        git(
            repo,
            "commit-tree",
            valid_oid(tree_id),
            "-p",
            valid_oid(parent),
            "-F",
            "-",
            data=message.encode(),
            identity=identity,
        )
        .strip()
        .decode()
    )


def update(repo, ref, new, expected):
    git(
        repo,
        "update-ref",
        "--no-deref",
        "-m",
        "Marina workspace",
        ref,
        valid_oid(new),
        valid_oid(expected),
    )


def checkpoint_ref(obj):
    return "refs/marina/checkpoints/" + boat.sid(obj["id"])


def legacy_checkpoint(obj, repo):
    return oid_of(repo, "refs/fleet/checkpoints/" + boat.sid(obj["id"]))


def checkpoint(obj, repo, tree_id):
    ref = checkpoint_ref(obj)
    last = oid_of(repo, ref)
    # Continue a previous checkpoint chain even when the next change is a
    # return to the original base. Leave the older ref intact for old clients.
    parent = last if last != ZERO else legacy_checkpoint(obj, repo)
    if parent == ZERO:
        parent = obj["target"]
    if tree_of(repo, parent) == tree_id:
        return
    new = commit(repo, tree_id, parent, "Checkpoint " + obj["name"], backup=True)
    update(repo, ref, new, last)
    print(f"Local recovery checkpoint {ref} {new[:12]}", file=sys.stderr)


def show(repo, obj, tree_id, *, status=False, base=False):
    start = obj["target"] if base else obj.get("saved", obj["target"])
    flags = ["--name-status"] if status else ["--binary", "--full-index"]
    data = git(
        repo,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        *flags,
        start,
        tree_id,
        "--",
    )
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(data)
    else:
        sys.stdout.write(data.decode(errors="replace"))


def save(obj, repo, tree_id, branch, message):
    branch = branch or obj.get("branch") or "marina/" + obj["name"]
    ref = branch_ref(repo, branch)
    previous = obj.get("saved") if obj.get("branch") == branch else None
    current = oid_of(repo, ref)
    if current != (previous or ZERO):
        raise ValueError(
            "Branch already exists or moved outside Marina. Choose a new branch."
        )
    parent = previous or obj["target"]
    if tree_of(repo, parent) == tree_id:
        print("No new changes to save.")
        return
    new = commit(repo, tree_id, parent, message)
    update(repo, ref, new, current)
    obj.update(branch=branch, saved=new)
    boat.save(obj)
    print(f"Saved {branch} {new}. Host working tree and index unchanged.")


def recover(obj, repo, branch):
    if not obj.get("session"):
        raise ValueError("Expected a remote thread workspace")
    ref = branch_ref(repo, branch)
    latest = oid_of(repo, checkpoint_ref(obj))
    if latest == ZERO:
        latest = legacy_checkpoint(obj, repo)
    if latest == ZERO:
        raise ValueError("No checkpoint found. Inspect the task or a saved branch.")
    update(repo, ref, latest, ZERO)
    print(f"Recovered {branch} {latest}")
