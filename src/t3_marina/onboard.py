"""Register a trusted checkout and set up personal or shared project files."""

import base64
import contextlib
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import tomllib
from pathlib import Path

from . import bundle, local, provider, recovery

ROOT = Path(__file__).resolve().parent
SKILL = ROOT / "skill"
if not SKILL.is_dir():
    SKILL = ROOT.parents[1] / "skills/t3-marina"
SOURCE = "iPwnPancakes/t3-marina"
PROFILES = ("shell", "node", "android", "sail")
RECIPES = ("composer", "server", "uv")
MARK = "<!-- t3-marina:start -->"
END = "<!-- t3-marina:end -->"
GUIDANCE = """## Marina remote development

In T3 Code, check `marina context` before implementation. When it reports
`remote: true`, use the t3-marina skill and read `marina guide` on the host
when a guide is listed. This thread's Boat VM provides
isolation and replaces local worktree creation and local service startup.
Treat the shared checkout as read-only. Run `marina up`, inspect the selected
source and use `marina exec -- COMMAND`, `marina write` or `marina apply` for all
project work. Keep normal project wrappers, tests, reviews and delivery rules.
Review `marina diff` and checkpoint before stopping. For authorized commits use
`marina save` on a new branch. Finish with `marina down`. Never fall back to
editing the shared checkout when Marina is unavailable. Read-only questions
do not start compute. Other development environments keep their usual rules."""
USER_GUIDANCE = """## T3 projects using Marina

For implementation in T3, check `marina context` in the repository before
editing. This applies only to registered remote projects in the main checkout.
If it reports `remote: true`, load the t3-marina skill. Run `marina guide` on
the host when a guide is listed. The local T3 thread is a controller. Its Boat
workspace replaces the repository's local worktree
and service provisioning steps. Keep the host checkout read-only, including
for tests and generated files. Use `marina up`, `marina exec -- COMMAND`,
`marina write`, `marina apply`, `marina diff` and `marina down`. Use `marina save`
for authorized branch commits and publish from the host only when authorized.
Keep project rules for the runtime, verification, review and delivery. If Marina
fails in an enabled project, diagnose it without writing to the shared checkout.
Leave unregistered repositories and existing isolated worktrees on their usual
workflow. Investigation alone does not start compute."""


def skill_files():
    files = {
        str(p.relative_to(SKILL)): p.read_bytes()
        for p in SKILL.rglob("*")
        if p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts
    }
    if "SKILL.md" not in files:
        raise ValueError("The installed Marina skill is missing")
    return files


def skill_hash(files):
    # skills CLI v1 folder digest, with LF-normalized lengths in bytes.
    digest = hashlib.sha256()
    for path in sorted(files):
        data = files[path].replace(b"\r\n", b"\n")
        digest.update(path.encode() + b"\0" + str(len(data)).encode() + b"\0" + data)
    return digest.hexdigest()


def managed(old, body):
    text = old.decode()
    # Upgrade the previous managed block in place, leaving all other text alone.
    old_start, old_end = "<!-- boat-fleet:start -->", "<!-- boat-fleet:end -->"
    if old_start in text or old_end in text:
        if MARK in text or END in text:
            raise ValueError(
                "Found both Fleet and Marina guidance. Review before updating."
            )
        text = text.replace(old_start, MARK).replace(old_end, END)
    block = MARK + "\n" + body + "\n" + END
    if MARK not in text and END not in text:
        return (
            text.rstrip() + ("\n\n" if text.strip() else "") + block + "\n"
        ).encode()
    if (
        text.count(MARK) != 1
        or text.count(END) != 1
        or text.index(MARK) > text.index(END)
    ):
        raise ValueError(
            "Malformed Marina guidance block. Preserve and repair it before retrying."
        )
    return (text.split(MARK)[0] + block + text.split(END)[1]).encode()


def safe_read(root, relative):
    path = root / relative
    if (
        path.is_symlink()
        or path.resolve() != path
        or (path.exists() and not path.is_file())
    ):
        raise ValueError(f"Refusing an unsafe path at {path}")
    if path.exists() and path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError(f"File too large to update at {path}")
    return path.read_bytes() if path.exists() else None


def write_files(root, changes):
    # Preflight every path, including parents, before the first write.
    for name, (old, _) in changes.items():
        if safe_read(root, name) != old:
            raise ValueError(f"File changed during setup at {name}")
    for name, (old, new) in changes.items():
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        mode = stat.S_IMODE(path.stat().st_mode) if old is not None else 0o600
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(new)
        try:
            if safe_read(root, name) != old:
                raise ValueError(f"File changed during setup at {name}")
            os.chmod(tmp.name, mode)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def install_skill(args):
    home = Path.home().resolve()
    folder = ".codex/skills/t3-marina"
    link = home / ".claude/skills/t3-marina"
    if link.resolve() != home / folder and (link.exists() or link.is_symlink()):
        raise ValueError("Existing Claude skill is not linked to the Codex skill")
    files = skill_files()
    changes = {}
    for name, data in files.items():
        dest = f"{folder}/{name}"
        old = safe_read(home, dest)
        if old != data:
            if old is not None and not args.replace:
                raise ValueError(
                    "Installed skill differs. Review it before updating with --replace."
                )
            changes[dest] = old, data
    if args.route:
        for dest in (".codex/AGENTS.md", ".claude/CLAUDE.md"):
            old = safe_read(home, dest)
            data = managed(old or b"", USER_GUIDANCE)
            if old != data:
                changes[dest] = old, data
    write_files(home, changes)
    if not link.is_symlink():
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(home / folder, target_is_directory=True)
    print(f"Marina skill available to Codex and Claude. Updated {len(changes)} files.")


def manifest(name, cfg):
    result = {
        "version": 1,
        "project": name,
        "profile": cfg["profile"],
        "ref": cfg["ref"],
        "ttl": cfg.get("ttl", provider.DEFAULT_TTL),
    }
    if cfg.get("setup"):
        path = Path(cfg["setup"])
        recipe = next(
            (
                k
                for k in RECIPES
                if path.read_bytes() == (ROOT / "recipes" / (k + ".sh")).read_bytes()
            ),
            None,
        )
        if not recipe:
            raise ValueError(
                "Custom provisioning is host-only. Select a packaged recipe for a portable manifest."
            )
        result["recipe"] = recipe
    for key in ("recipe", "composer_dir"):
        if cfg.get(key):
            result[key] = cfg[key]
    return result


def encode(values):
    return "".join(
        f"{key} = {json.dumps(value)}\n" for key, value in values.items()
    ).encode()


def validate(values, root):
    allowed = {"version", "project", "profile", "ref", "recipe", "composer_dir", "ttl"}
    if (
        values.keys() - allowed
        or type(values.get("version")) is not int
        or values["version"] != 1
    ):
        raise ValueError("Expected marina.toml version 1 with known fields only")
    if any(
        not isinstance(val, str)
        for key, val in values.items()
        if key not in ("version", "ttl")
    ):
        raise ValueError("Expected string Marina settings")
    name = provider.safe_name(values.get("project", ""))
    profile = values.get("profile")
    if profile not in PROFILES:
        raise ValueError("Choose a supported Marina profile")
    ttl = values.get("ttl", provider.DEFAULT_TTL)
    if type(ttl) is not int or not 60 <= ttl <= 7200:
        raise ValueError("Expected a TTL between 60 and 7200 seconds")
    ref = values.get("ref", "")
    if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_./-]{0,199}", ref) or ".." in ref:
        raise ValueError("Choose a committed base ref")
    sha = recovery.valid_oid(bundle.resolve(root, ref))
    cfg = {
        "repo": str(root),
        "remote": True,
        "ref": ref,
        "profile": profile,
        "ttl": ttl,
    }
    recipe = values.get("recipe")
    if "recipe" in values:
        if recipe not in RECIPES or profile not in ("shell", "node"):
            raise ValueError("Choose a supported recipe for a shell or node profile")
        if recipe == "server" and profile != "node":
            raise ValueError("The server recipe needs a node profile")
        if recipe == "uv" and profile != "shell":
            raise ValueError("The uv recipe needs a shell profile")
        cfg["recipe"] = recipe
    if recipe == "composer":
        folder = values.get("composer_dir", ".")
        if (
            not re.fullmatch("[a-zA-Z0-9_./-]+", folder)
            or str(Path(folder)) != folder
            or not bundle.allowed(folder)
        ):
            raise ValueError("Expected a relative Composer directory")
        bundle.composer_lock(root, sha, folder)
        cfg["composer_dir"] = folder
    elif "composer_dir" in values:
        raise ValueError("composer_dir requires the composer recipe")
    return name, cfg


def scripts(cfg):
    result = []

    def add(label, action, icon):
        result.append(
            {
                "name": "Boat · " + label,
                "command": action,
                "icon": icon,
                "runOnWorktreeCreate": False,
            }
        )

    add("Start or resume", "marina up", "play")
    if cfg["profile"] == "android":
        add("Device panel", "marina device", "debug")
        add("Android desktop", "marina preview", "debug")
    if cfg["profile"] == "sail" or cfg.get("recipe") == "server":
        add("Preview", "marina preview", "debug")
    add("Link T3", 'marina up && marina link "$(marina here)"', "configure")
    add("Stop", "marina down", "configure")
    return result


def ignore_changes(read):
    old = read(".gitignore")
    data = old or b""
    # Respect equivalent rules. A later negation can expose the folder again.
    for line in reversed(data.splitlines()):
        if line.startswith(b"!"):
            break
        if line.rstrip(b" ") in (b"/.marina/", b".marina/", b"/.marina", b".marina"):
            return {}
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    if data and not data.endswith(b"\n"):
        data += newline
    return {".gitignore": (old, data + b"/.marina/" + newline)}


def personal_files(root, name, cfg, migrate):
    """Preflight personal files separately. They must never enter a setup commit."""
    local.check_checkout(root, require_ignored=False)
    changes = {}
    for filename in local.PERSONAL_FILES:
        path = ".marina/" + filename
        data = safe_read(root, path)
        if data is None:
            if migrate:
                data = safe_read(local.ROOT, f"{name}/{filename}")
            if data is None:
                data = (
                    f"# {name} development\n".encode()
                    if filename == "AGENTS.md"
                    else local.initial_runtime(cfg)
                )
            changes[path] = None, data
        if filename == "runtime.toml":
            local.parse_options(cfg, root / path, data)
        else:
            data.decode()
    return changes


def project_files(read, values, cfg):
    changes = {}

    def put(path, new):
        old = read(path)
        if old != new:
            changes[path] = (old, new)

    current = read("marina.toml")
    if current is None:
        put("marina.toml", encode(values))
    elif tomllib.loads(current.decode()) != values:
        raise ValueError("Existing project manifest differs. Review marina.toml first.")
    put("AGENTS.md", managed(read("AGENTS.md") or b"", GUIDANCE))
    old = read("t3.json")
    t3 = (
        json.loads(old)
        if old is not None
        else {"$schema": "https://t3.codes/schema/t3.json"}
    )
    if (
        not isinstance(t3, dict)
        or not isinstance(t3.setdefault("scripts", []), list)
        or not all(isinstance(item, dict) for item in t3["scripts"])
    ):
        raise ValueError("Expected a T3 project object with a scripts array")
    for action in scripts(cfg):
        existing = next(
            (item for item in t3["scripts"] if item.get("name") == action["name"]), None
        )
        if existing is None:
            t3["scripts"].append(action)
        elif existing.get("command") == action["command"].replace("marina ", "fleet "):
            existing["command"] = action["command"]
    if len(t3["scripts"]) > 50:
        raise ValueError("T3 supports up to 50 shared project scripts")
    if old is None or t3 != json.loads(old):
        put("t3.json", json_bytes(t3))
    files = skill_files()
    prefix = ".agents/skills/t3-marina/"
    for path, data in files.items():
        existing = read(prefix + path)
        if existing is not None and existing != data:
            raise ValueError(
                "Project skill differs. Preserve and review local changes before upgrading."
            )
        put(prefix + path, data)
    lock = read("skills-lock.json")
    if lock is not None:
        obj = json.loads(lock)
        if obj.get("version") != 1 or not isinstance(obj.get("skills"), dict):
            raise ValueError("Unknown skills-lock.json schema")
        row = {
            "source": SOURCE,
            "sourceType": "github",
            "skillPath": "skills/t3-marina/SKILL.md",
            "computedHash": skill_hash(files),
        }
        prior = obj["skills"].get("t3-marina")
        if prior and prior != row:
            raise ValueError("Different Marina skill in skills-lock.json")
        if not prior:
            obj["skills"]["t3-marina"] = row
            obj["skills"] = dict(sorted(obj["skills"].items()))
            put("skills-lock.json", json_bytes(obj))
    return changes


def json_bytes(value):
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()


def proposed_tree(root, base, entries, changes):
    rows = []
    for path, (_, data) in changes.items():
        mode, before = entries.get(path, ("000000", recovery.ZERO))
        new_mode = "100755" if mode == "100755" else "100644"
        rows.append([path, mode, before, new_mode, base64.b64encode(data).decode()])
    return recovery.tree(root, base, rows)


def defaults(root, args, existing):
    if existing:
        return manifest(*existing)
    name = args.name or re.sub("[^a-z0-9_-]+", "-", root.name.lower()).strip("_-")[:48]
    ref = args.ref
    if not ref:
        result = subprocess.run(
            [
                "git",
                "-C",
                root,
                "symbolic-ref",
                "--quiet",
                "--short",
                "refs/remotes/origin/HEAD",
            ],
            stdout=subprocess.PIPE,
            text=True,
            check=False,
        )
        ref = result.stdout.strip() or "HEAD"
    files = set(
        bundle.git(root, "ls-tree", "--name-only", bundle.resolve(root, ref))
        .decode()
        .splitlines()
    )
    profile = args.profile or (
        "node" if files & {"package-lock.json", "pnpm-lock.yaml"} else "shell"
    )
    result = {
        "version": 1,
        "project": name,
        "profile": profile,
        "ref": ref,
        "ttl": args.ttl if args.ttl is not None else provider.DEFAULT_TTL,
    }
    if args.recipe:
        result["recipe"] = args.recipe
    elif profile == "shell" and {"uv.lock", "pyproject.toml"} <= files:
        result["recipe"] = "uv"
    elif profile in ("shell", "node") and (
        "composer.json" in files or args.composer_dir
    ):
        result["recipe"] = "composer"
    if args.composer_dir:
        result["composer_dir"] = args.composer_dir
    return result


def shared_changes(read, values, cfg, portable):
    changes = ignore_changes(read)
    if portable:
        changes.update(project_files(read, values, cfg))
    return changes


def setup_branch(root, args, values, cfg):
    """Prepare only shared changes, reading the base commit instead of host files."""
    base = bundle.resolve(root, cfg["ref"])
    entries = recovery.entries(root, base)
    if any(p == ".marina" or p.startswith(".marina/") for p in entries):
        raise ValueError("Git tracks .marina files on the setup branch base")

    def read(path):
        if path not in entries:
            return None
        mode, oid = entries[path]
        if mode not in recovery.REGULAR:
            raise ValueError("Refusing to replace " + path)
        return recovery.git(root, "cat-file", "blob", oid)

    changes = shared_changes(read, values, cfg, args.portable)
    if not changes:
        print("Shared files already up to date. Checkout unchanged.")
        return
    for path in changes:
        print("  " + path)
    ref = recovery.branch_ref(root, args.branch)
    if args.dry_run:
        return
    desired = proposed_tree(root, base, entries, changes)
    previous = recovery.oid_of(root, ref)
    if previous != recovery.ZERO:
        if recovery.tree_of(root, previous) != desired:
            raise ValueError("Setup branch already exists and differs")
        print("Already prepared " + ref)
        return
    commit = recovery.commit(
        root, desired, base, "Configure remote development with Marina"
    )
    recovery.update(root, ref, commit, recovery.ZERO)
    print(f"Created local {args.branch} {commit[:12]}. Checkout unchanged.")


def setup_checkout(root, args, name, values, cfg, migrate):
    changes = shared_changes(
        lambda path: safe_read(root, path), values, cfg, args.portable
    )
    personal = personal_files(root, name, cfg, migrate)
    for path in (*changes, *personal):
        print("  " + path)
    if args.dry_run:
        return
    write_files(root, changes)
    # Verify the rule with Git before writing any private bytes.
    directory = local.check_checkout(root)
    directory.mkdir(mode=0o700, exist_ok=True)
    write_files(root, personal)


def registration(root, args, existing):
    if existing and args.cmd == "init" and not args.portable:
        # Moving personal files must not adopt a newly checked-out manifest
        # or discard host-approved provisioning that cannot be exported.
        name, approved = existing
        provider.safe_name(name)
        recovery.valid_oid(bundle.resolve(root, approved["ref"]))
        cfg = {**approved, "repo": str(root), "remote": True}
        cfg.setdefault("ttl", provider.DEFAULT_TTL)
        return name, cfg, None

    file = safe_read(root, "marina.toml")
    if file is None:
        file = safe_read(root, "fleet.toml")
    if args.cmd == "trust" and file is None:
        raise ValueError("Missing marina.toml. Use marina init.")
    values = (
        tomllib.loads(file.decode())
        if file is not None
        else defaults(root, args, existing)
    )
    name, cfg = validate(values, root)
    if (
        existing
        and args.cmd == "init"
        and file is not None
        and manifest(*existing) != manifest(name, cfg)
    ):
        raise ValueError(
            "Shared settings differ. Review the manifest before running marina trust."
        )
    return name, cfg, values


def configure(args, registry):
    if args.cmd == "init" and args.host_only and args.portable:
        raise ValueError("Choose either --host-only or --portable")
    root = Path(
        bundle.git(".", "rev-parse", "--show-toplevel").decode().strip()
    ).resolve()
    with contextlib.nullcontext() if args.dry_run else provider.lock("projects"):
        registered = json.loads(registry.read_text()) if registry.exists() else {}
        existing = next(
            (
                (k, c)
                for k, c in registered.items()
                if Path(c["repo"]).resolve() == root
            ),
            None,
        )
        name, cfg, values = registration(root, args, existing)
        if args.cmd == "init":
            settings = {**cfg, "project": name}
            for field, arg in (
                ("project", "name"),
                ("profile", "profile"),
                ("ref", "ref"),
                ("recipe", "recipe"),
                ("composer_dir", "composer_dir"),
                ("ttl", "ttl"),
            ):
                if getattr(args, arg) is not None and settings.get(field) != getattr(
                    args, arg
                ):
                    raise ValueError(
                        f"{field} differs from the existing project. Review the manifest first."
                    )
        if (
            name in registered and Path(registered[name]["repo"]).resolve() != root
        ) or (existing and existing[0] != name):
            raise ValueError(
                "This project name or repository is already registered differently"
            )
        previous_cfg = existing[1] if existing else {}
        if args.cmd == "init" and args.host_only:
            cfg.pop("checkout_settings", None)
        elif previous_cfg.get("checkout_settings"):
            cfg["checkout_settings"] = True
        if previous_cfg.get("private_packages"):
            cfg["private_packages"] = previous_cfg["private_packages"]
        for pair in args.private_package:
            package, sep, repository = pair.partition("=")
            if not sep or any(
                not re.fullmatch(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+", v) or ".." in v
                for v in (package, repository)
            ):
                raise ValueError("Use --private-package vendor/package=owner/repo")
            cfg.setdefault("private_packages", {})[package] = repository
        if args.cmd == "init" and not args.host_only:
            if args.branch:
                setup_branch(root, args, values, cfg)
            else:
                migrate = existing is not None and not cfg.get("checkout_settings")
                setup_checkout(root, args, name, values, cfg, migrate)
                cfg["checkout_settings"] = True
        if cfg.get("checkout_settings"):
            print("Personal settings in .marina/ (ignored by Git).")
        elif args.cmd == "init" and args.branch:
            print(
                "Run marina init in the main checkout to enable personal .marina/ settings."
            )
        if args.dry_run:
            print(f"Dry run for {name} on {cfg['ref']}. No files or refs changed.")
            return
        registered[name] = cfg
        provider.write_json(registry, registered)
        print(
            f"Enabled remote development for {name} from {cfg['ref']}. No compute started."
        )
