"""Materialize selected Git content and pinned Composer dist files. Never copy Git metadata."""

import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

HOME = Path.home()
CACHE = HOME / ".cache/t3-boat"
SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----|gh[pousr]_[a-zA-Z0-9_]{32}|github_pat_\w{50,}|AKIA[A-Z0-9]{16}|sk-proj-[a-zA-Z0-9_-]{20}|xox[bp]-[a-zA-Z0-9-]{20}|https?://[^/\s:@]+:[^/\s@]+@(?:github\.com|gitlab\.com)|(?:_authToken|_auth)\s*=\s*[a-zA-Z0-9._-]{14,}"
)
DENY_EXT = {
    ".pem",
    ".rsa",
    ".key",
    ".p12",
    ".p8",
    ".pfx",
    ".jks",
    ".bundle",
    ".keystore",
    ".kdbx",
    ".sqlite",
    ".sqlite3",
    ".ovpn",
    ".gpg",
}
DENY_NAMES = {
    "id_rsa",
    "id_ed25519",
    "auth.json",
    ".npmrc",
    ".netrc",
    ".pypirc",
    "credentials.json",
    "google-services.json",
    "googleservice-info.plist",
    "local.properties",
    ".git-credentials",
}
MANIFESTS = (
    "composer.lock",
    "composer.json",
    "pnpm-lock.yaml",
    "package.json",
    "pnpm-workspace.yaml",
    "package-lock.json",
    "yarn.lock",
    "compose.yaml",
    ".nvmrc",
    "app.config.js",
    "app.json",
    "server/composer.json",
    "server/composer.lock",
    "Dockerfile",
    ".node-version",
    ".python-version",
    "pyproject.toml",
    "requirements.lock",
    "uv.lock",
)


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), *args],
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"},
    )


def resolve(repo, ref):
    return (
        git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
        .decode()
        .strip()
    )


def allowed(name):
    path = PurePosixPath(name.lower())
    if (
        path.is_absolute()
        or ".." in path.parts
        or set(path.parts)
        & {
            ".git",
            ".ssh",
            ".aws",
            ".gnupg",
            ".t3",
            ".codex",
            ".config",
            ".claude",
            ".marina",
            ".fleet",
            "node_modules",
            "vendor",
        }
    ):
        return False
    if (
        path.name in DENY_NAMES
        or path.suffix in DENY_EXT
        or (path.name.startswith(".env") and not path.name.endswith(".example"))
    ):
        return False
    return (
        not str(path).startswith(("storage/", "server/storage/"))
        or path.name == ".gitignore"
    )


def check_bytes(name, data):
    if SECRET.search(data):
        raise ValueError(f"Potential credential in {name}. Refusing upload.")


def archive(repo, rev, dest):
    """Include regular, committed files only. No symlinks or untracked files."""
    with tempfile.TemporaryFile() as raw:
        subprocess.run(
            ["git", "-C", str(repo), "archive", "--format=tar", rev],
            stdout=raw,
            check=True,
        )
        raw.seek(0)
        count = 0
        with (
            tarfile.open(fileobj=raw) as source,
            tarfile.open(dest, "w:gz", compresslevel=2) as out,
        ):
            for item in source:
                if not item.isfile() or not allowed(item.name):
                    continue
                data = source.extractfile(item).read()
                check_bytes(item.name, data)
                out.addfile(item, io.BytesIO(data))
                count += 1
        if not count:
            raise ValueError("No safe files in this commit")
        return count


def workspace_packages(repo, rev):
    # A pnpm config can also be used for a single project. Only a workspace
    # with a packages list installs the manifests below its root.
    manifest = "pnpm-workspace.yaml"
    if not git(repo, "ls-tree", rev, "--", manifest):
        return False
    return bool(
        re.search(rb"(?m)^packages\s*:", git(repo, "show", rev + ":" + manifest))
    )


def nested_input(p, apps):
    return (
        p.startswith("packages/") or (apps and p.startswith("apps/"))
    ) and PurePosixPath(p).name in MANIFESTS


def patch(repo, rev, target=None, *, composer_dir=None, compose_files=()):
    refs = [rev] + ([target] if target else [])
    base = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames", *refs]
    changed = [
        p.decode()
        for p in git(repo, *base, "--name-only", "-z", "--").split(b"\0")
        if p
    ]
    if any(not allowed(p) for p in changed):
        raise ValueError("Sync contains a protected file. Only sync source changes.")
    apps = any(p.startswith("apps/") for p in changed) and workspace_packages(repo, rev)
    extra = (
        {str(Path(composer_dir) / f) for f in ("composer.json", "composer.lock")}
        if composer_dir
        else set()
    )
    if any(
        p in MANIFESTS
        or p in extra
        or p in compose_files
        or p.startswith(("plugins/", "patches/"))
        or nested_input(p, apps)
        for p in changed
    ):
        raise ValueError(
            "Runtime inputs differ. Prepare a fresh template at that commit."
        )
    if not changed:
        return b""
    data = git(repo, *base, "--binary", "--full-index", "--")
    if re.search(
        rb"^(?:new file mode|old mode|new mode|deleted file mode) (?:120000|160000)",
        data,
        re.MULTILINE,
    ):
        raise ValueError("Refusing symlink/submodule sync")
    check_bytes("Git changes", data)
    for p in changed:
        if target is None:
            f = Path(repo) / p
            if f.is_symlink():
                raise ValueError("Refusing symlink sync")
            if f.is_file():
                check_bytes(p, f.read_bytes())
        elif git(repo, "ls-tree", target, "--", p):
            check_bytes(p, git(repo, "show", target + ":" + p))
    return data


def fingerprint(repo, rev):
    apps = workspace_packages(repo, rev)
    roots = ["packages"] + (["apps"] if apps else [])
    nested = [
        os.fsdecode(name)
        for name in git(
            repo, "ls-tree", "-r", "-z", "--name-only", rev, "--", *roots
        ).split(b"\0")
        if name and nested_input(os.fsdecode(name), apps)
    ]
    return hashlib.sha256(
        git(repo, "ls-tree", "-r", rev, "--", *MANIFESTS, "plugins", "patches", *nested)
    ).hexdigest()


def github_archive(repository, ref, url):
    if (
        not re.fullmatch(r"[\w.-]+/[\w.-]+", repository, re.ASCII)
        or ".." in repository
        or not re.fullmatch("[0-9a-f]{40}", ref)
        or url.lower()
        != f"https://api.github.com/repos/{repository}/zipball/{ref}".lower()
    ):
        raise ValueError("Expected the approved GitHub package and locked revision")
    CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = CACHE / (ref + ".zip")
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=CACHE, delete=False) as tmp:
            try:
                subprocess.run(
                    [
                        "gh",
                        "api",
                        f"repos/{repository}/zipball/{ref}",
                    ],
                    stdout=tmp,
                    check=True,
                )
                tmp.flush()
                if zipfile.ZipFile(tmp.name).comment.decode() != ref:
                    raise ValueError("Private package revision mismatch")
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    return path


def composer_lock(repo, rev, directory):
    """Only libraries explicitly ignoring their lock may resolve it in the VM."""
    root = Path(directory)
    lock = str(root / "composer.lock")
    if git(repo, "ls-tree", rev, "--", lock).startswith(b"100"):
        return lock
    ignore = str(root / ".gitignore")
    if (
        git(repo, "ls-tree", rev, "--", str(root / "composer.json")).startswith(b"100")
        and git(repo, "ls-tree", rev, "--", ignore).startswith(b"100")
        and set(git(repo, "show", rev + ":" + ignore).splitlines())
        & {b"composer.lock", b"/composer.lock"}
    ):
        return None
    raise ValueError(
        "Expected a tracked composer.lock or a library that explicitly ignores it"
    )


def composer_seed(repo, rev, dest, lockfile="composer.lock", *, private=None):
    """Only locked archives. GitHub access is limited to a host-side allowlist."""
    private = private or {}
    lock = json.loads(git(repo, "show", rev + ":" + lockfile))
    copied = 0
    with tarfile.open(dest, "w") as out:
        for pkg in lock["packages"] + lock["packages-dev"]:
            name = pkg["name"]
            dist = pkg.get("dist", {})
            ref = dist.get("reference", "")
            if not re.fullmatch(r"[a-z0-9_.-]+/[a-z0-9_.-]+", name) or ".." in name:
                raise ValueError("Unsafe Composer package name")
            if pkg.get("type") == "metapackage" or dist.get("type") != "zip" or not ref:
                continue
            key = hashlib.sha1(dist["url"].encode()).hexdigest() + ".zip"
            path = CACHE / "composer/files" / name / key
            if not path.is_file():
                path = HOME / ".cache/composer/files" / name / key
            if name in private or (name == "laravel/sail" and not path.is_file()):
                path = github_archive(private.get(name, name), ref, dist["url"])
            if not path.is_file() or path.is_symlink():
                continue
            with zipfile.ZipFile(path) as z:
                if z.comment.decode(errors="replace") != ref:
                    if name in private or name == "laravel/sail":
                        raise ValueError("Bad archive revision for " + name)
                    continue
            out.add(path, "files/" + name + "/" + key, recursive=False)
            copied += 1
    return copied
