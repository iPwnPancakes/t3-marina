"""Host-only project guidance and declarative, non-secret runtime options."""

import hashlib
import json
import re
import subprocess
import tomllib
from pathlib import Path

from . import bundle, provider, recovery

ROOT = Path.home() / ".config/t3-marina/projects"
PERSONAL_FILES = ("AGENTS.md", "runtime.toml")


def check_checkout(root, *, require_ignored=True):
    """Never use committed or redirected project files as a developer's settings."""
    folder = root / ".marina"
    if (
        folder.is_symlink()
        or folder.resolve() != folder
        or (folder.exists() and not folder.is_dir())
    ):
        raise ValueError(f"Expected a private directory at {folder}")
    # Include paths staged for deletion as well as anything in the current index.
    if recovery.git(root, "ls-files", "--with-tree=HEAD", "-z", "--", ".marina"):
        raise ValueError(
            "Git tracks .marina files. Review them before using personal settings."
        )
    if require_ignored:
        # check-ignore refuses Git's literal pathspec mode. Use a fixed path and
        # a clean environment so an inherited alternate index cannot bypass it.
        paths = [".marina/", *(".marina/" + name for name in PERSONAL_FILES)]
        check = subprocess.run(
            [
                "git",
                "-C",
                root,
                "-c",
                "core.fsmonitor=false",
                "check-ignore",
                "--no-index",
                "--",
                *paths,
            ],
            env=provider.ENV,
            capture_output=True,
            text=True,
            check=False,
        )
        if check.returncode or check.stdout.splitlines() != paths:
            raise ValueError(
                "Git must ignore /.marina/ before use. Run marina init to restore the rule."
            )
    return folder


def local_path(name, filename, cfg=None):
    # Only a local registration can opt in. Never resolve relative to the
    # caller's branch, linked worktree, or a directory named by the manifest.
    if cfg and cfg.get("checkout_settings"):
        directory = check_checkout(Path(cfg["repo"]))
    else:
        directory = ROOT / provider.safe_name(name)
    path = directory / filename
    if (
        path.is_symlink()
        or path.resolve() != path
        or (path.exists() and not path.is_file())
    ):
        raise ValueError(f"Expected a regular local file at {path}")
    return path


def guide(name, cfg, args):
    path = local_path(name, "AGENTS.md", cfg)
    if args.init:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists():
            with path.open("x", encoding="utf-8") as f:
                path.chmod(0o600)
                f.write(f"# {name} development\n")
    if args.path or args.init:
        print(path)
    elif path.is_file():
        print(path.read_text(encoding="utf-8"), end="")
    else:
        print("No local project guidance. Use marina guide --init to create it.")


# Values are passed as individual environment assignments to a remote script.
# Project manifests can neither set these options nor specify a file to read.
NAME = r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*"
SCRIPT = r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]*"
PATH = r"/(?:[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*/?)?"
FIELDS = {
    "sail": {
        "app_name": NAME,
        "project": r"[a-z0-9][a-z0-9_-]*",
        "database": r"[A-Za-z0-9_]+",
        "seeder": r"[A-Za-z_][A-Za-z0-9_]*",
        "config_dir": NAME,
        "generate_key": r"[A-Z][A-Z0-9_]*_(?:KEY|SECRET)",
    },
    "server": {
        "npm_script": SCRIPT,
        "composer_script": SCRIPT,
        "health_path": PATH,
    },
    "android": {"probe_path": PATH},
}


def assignments(values, profile):
    result = []
    for key, value in sorted(values.items()):
        if (
            not re.fullmatch(r"[A-Z][A-Z0-9_]*", key)
            or re.search(
                r"(?:SECRET|PASSW(?:OR)?D|TOKEN|PRIVATE|CREDENTIAL|_KEY$|AUTHORIZATION)",
                key,
            )
            or not isinstance(value, str)
            or not re.fullmatch(r"[-A-Za-z0-9_./:]{1,512}", value)
        ):
            raise ValueError("Use non-secret, single-line development settings")
        if profile == "android":
            if not key.startswith("EXPO_PUBLIC_"):
                raise ValueError("Android settings must be public Expo variables")
        elif key.startswith(
            (
                "DB_",
                "APP_",
                "COMPOSE_",
                "MARINA_",
                "WWW",
                "REDIS_",
                "PATH",
                "DOCKER_",
                "BASH_",
                "LD_",
                "SHELL",
                "ENV",
                "IFS",
                "HOME",
            )
        ):
            raise ValueError("Cannot override reserved Sail settings")
        result.append(f"{key}={value}")
    return "\n".join(result)


def runtime_kind(cfg):
    return "server" if cfg.get("recipe") == "server" else cfg["profile"]


def initial_runtime(cfg):
    kind = runtime_kind(cfg)
    text = "# Personal development settings. Keep credentials out of this file.\n"
    if kind in FIELDS:
        text += f"[{kind}]\n"
    return text.encode()


def options(name, cfg):
    """Only return the selected profile's validated runtime parameters."""
    path = local_path(name, "runtime.toml", cfg) if name else None
    if path is None or not path.exists():
        return parse_options(cfg, path, b"")
    with path.open("rb") as runtime:
        return parse_options(cfg, path, runtime.read(16385))


def parse_options(cfg, path, data):
    kind = runtime_kind(cfg)
    result = {"MARINA_SERVER": "1"} if kind == "server" else {}
    if len(data) > 16384:
        raise ValueError(f"Runtime configuration too large at {path}")
    if not data:
        return result
    bundle.check_bytes("local runtime settings", data)
    config = tomllib.loads(data.decode())
    if not config:
        return result
    if (
        kind not in FIELDS
        or set(config) != {kind}
        or not isinstance(config[kind], dict)
    ):
        raise ValueError(f"Expected only the [{kind}] table in {path}")
    for key, value in config[kind].items():
        if key == "env" and kind in ("android", "sail") and isinstance(value, dict):
            value = assignments(value, kind)
        elif key in ("compose", "infra_compose") and kind == "sail":
            if (
                not isinstance(value, list)
                or not value
                or not all(
                    isinstance(item, str) and re.fullmatch(NAME + r"\.ya?ml", item)
                    for item in value
                )
            ):
                raise ValueError(
                    "Expected a list of Compose filenames in the project root"
                )
            value = ":".join(value)
        elif key == "probe_status" and kind == "android":
            if type(value) is not int or not 100 <= value <= 599:
                raise ValueError("Expected an HTTP status code")
            value = str(value)
        elif (
            key not in FIELDS[kind]
            or not isinstance(value, str)
            or not re.fullmatch(FIELDS[kind][key], value)
        ):
            raise ValueError(f"Invalid {kind} runtime option {key} in {path}")
        result[f"MARINA_{kind.upper()}_{key.upper()}"] = value
    if kind == "sail":
        generated = config[kind].get("generate_key")
        if generated and (
            generated.startswith(("APP_", "DB_", "COMPOSE_", "REDIS_"))
            or generated in config[kind].get("env", {})
        ):
            raise ValueError("Generated key would override a reserved variable")
    return result


def compose_files(options):
    return sorted(
        {
            filename
            for key in ("MARINA_SAIL_COMPOSE", "MARINA_SAIL_INFRA_COMPOSE")
            for filename in options.get(key, "").split(":")
            if filename
        }
    )


def digest(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).digest()
