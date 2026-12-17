"""Publish this session's saved commit from the host, independent of HEAD."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlencode

from . import bundle, recovery


def git(repo, *args):
    # Unlike the plumbing used for saves, publication must honor pre-push hooks.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0"
    )
    return (
        subprocess.check_output(["git", "-C", str(repo), *args], env=env)
        .decode()
        .strip()
    )


def destination(repo):
    fetch = git(repo, "remote", "get-url", "--all", "origin").splitlines()
    push = git(repo, "remote", "get-url", "--push", "--all", "origin").splitlines()
    if (
        len(fetch) != 1
        or push != fetch
        or git(
            repo,
            "config",
            "--bool",
            "--default",
            "false",
            "--get",
            "remote.origin.mirror",
        )
        != "false"
    ):
        raise ValueError(
            "Expected one matching fetch and push URL on a non-mirror origin"
        )
    return fetch[0]


def github_repo(remote):
    match = re.fullmatch(
        r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)"
        r"([A-Za-z0-9-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?",
        remote,
        re.IGNORECASE,
    )
    if not match or match[1].split("/")[1] in (".", ".."):
        raise ValueError(
            "marina pr requires a github.com origin with no embedded credentials"
        )
    return match[1]


def github(repo, path, payload=None):
    # Bind every operation to origin. Keep tokens and PR contents out of argv.
    args = ["gh", "api", "--hostname", "github.com", path]
    data = None
    if payload is not None:
        args.extend(["--method", "POST", "--input", "-"])
        data = json.dumps(payload).encode()
    return json.loads(
        subprocess.check_output(
            args, cwd=repo, input=data, env={**os.environ, "GH_PROMPT_DISABLED": "1"}
        )
    )


def issue_fields(issue, title, body):
    if not issue:
        return title, body
    if not re.fullmatch(r"(?:[A-Z][A-Z0-9]{0,15}-|#)[1-9][0-9]*", issue):
        raise ValueError(
            "Use --issue GH-123, '#123' or an external project key like DEV-123"
        )
    key = "GH-" + issue[1:] if issue.startswith("#") else issue
    prefix = f"[{key}]"
    if re.match(r"^\[[A-Z][A-Z0-9]{0,15}-\d+\]", title) and not title.startswith(
        prefix
    ):
        raise ValueError("The issue prefix and --issue do not match")
    if not title.startswith(prefix):
        title = f"{prefix} {title}"
    closing = "Closes " + (key.replace("GH-", "#", 1) if key.startswith("GH-") else key)
    if closing not in body.splitlines():
        body = body.rstrip() + "\n\n" + closing + "\n"
    return title, body


def has_template(repo, sha):
    # GitHub accepts mixed case at the root and in .github/ or docs/.
    root = git(repo, "ls-tree", "--name-only", sha)
    nested = git(repo, "ls-tree", "-r", "--name-only", sha, "--", ".github", "docs")
    return any(
        re.fullmatch(
            r"(?:(?:\.github|docs)/)?pull_request_template(?:\.(?:md|txt)|/.*)?",
            path,
            re.IGNORECASE,
        )
        for path in root.splitlines() + nested.splitlines()
    )


def request(repo, cfg, args, branch, sha):
    base = args.base
    if base is None and cfg["ref"].startswith("origin/"):
        base = cfg["ref"].removeprefix("origin/")
    if (
        not base
        or base == branch
        or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9._/-]*", base)
    ):
        raise ValueError(
            "Choose a distinct target branch with --base, e.g. --base main"
        )
    git(repo, "check-ref-format", "refs/heads/" + base)
    title = (
        args.title
        if args.title is not None
        else git(repo, "show", "-s", "--format=%s", sha)
    )
    if args.body_file is None:
        if not args.draft or has_template(repo, sha):
            raise ValueError("Supply a reviewed --body-file for this PR")
        body = git(repo, "show", "-s", "--format=%b", sha) or title
    elif args.body_file == "-":
        body = sys.stdin.read(65537)
    else:
        path = Path(args.body_file)
        if not path.is_file() or path.is_symlink() or not bundle.allowed(path.name):
            raise ValueError("Use a regular PR body file or --body-file -")
        with path.open(encoding="utf-8") as f:
            body = f.read(65537)
    if not body.strip() or not title.strip():
        raise ValueError("Supply a nonempty PR title and body")
    title, body = issue_fields(args.issue, title, body)
    if "\n" in title or "\r" in title or len(title) > 256:
        raise ValueError("Expected a one-line PR title up to 256 characters")
    if "\x00" in body or len(body) > 65536:
        raise ValueError("Expected a nonempty Markdown body up to 65536 characters")
    bundle.check_bytes("PR title and body", (title + "\n" + body).encode())
    return {
        "base": base,
        "head": branch,
        "title": title,
        "body": body,
        "draft": args.draft,
    }


def push(repo, ref, sha, target, base=None):
    base_ref = "refs/heads/" + base if base else None
    advertised = git(
        repo,
        "ls-remote",
        "--symref",
        "origin",
        "HEAD",
        ref,
        *([base_ref] if base_ref else []),
    )
    refs = {}
    for line in advertised.splitlines():
        value, name = line.split("\t", 1)
        if name == "HEAD" and value == "ref: " + ref:
            raise ValueError("Refusing to update the default branch of origin")
        refs[name] = value
    if base and base_ref not in refs:
        raise ValueError(f"Missing base branch origin/{base}")
    if refs.get(ref) != sha:
        if (
            ref in refs
            and refs[ref]
            not in git(
                repo, "rev-list", "--first-parent", target + ".." + sha
            ).splitlines()
        ):
            raise ValueError("The branch on origin is not a previous save of this task")
        # Pin the source SHA even if another process moves the local branch.
        git(
            repo,
            "push",
            "--porcelain",
            "--no-follow-tags",
            "--recurse-submodules=no",
            "origin",
            sha + ":" + ref,
        )
    if git(repo, "ls-remote", "--refs", "origin", ref) != sha + "\t" + ref:
        raise ValueError("Could not verify the published SHA on origin")


def verify_pair(pr, slug, payload):
    for key in ("head", "base"):
        side = pr[key]
        repository = (side.get("repo") or {}).get("full_name", "")
        if side["ref"] != payload[key] or repository.lower() != slug.lower():
            raise ValueError(
                f"Unexpected PR {key} or repository. Resolve it on GitHub first."
            )


def run(args, cfg, obj):
    branch, sha = obj.get("branch"), obj.get("saved")
    if not branch or not sha or not obj.get("session"):
        raise ValueError(
            "Use marina save to create a branch in this thread before publishing"
        )
    repo = cfg["repo"]
    ref = recovery.branch_ref(repo, branch)
    target = recovery.valid_oid(obj["target"])
    if recovery.oid_of(repo, ref) != recovery.valid_oid(sha):
        raise ValueError(
            "The local branch moved outside Marina. Review it before publishing."
        )
    if cfg["ref"] in (branch, "origin/" + branch, ref) or sha == target:
        raise ValueError(
            "Refusing to publish the configured base branch or an empty save"
        )
    git(repo, "merge-base", "--is-ancestor", target, sha)
    remote = destination(repo)
    if args.cmd == "publish":
        if args.dry_run:
            return print(f"Would push {sha} to origin/{branch}")
        push(repo, ref, sha, target)
        return print(f"Verified origin/{branch} at {sha}")

    slug = github_repo(remote)
    data = request(repo, cfg, args, branch, sha)
    if args.dry_run:
        kind = "draft PR" if data["draft"] else "PR"
        return print(
            f"Would publish {sha} and open or reuse a {kind} on {slug} from {branch} into {data['base']}"
        )
    if args.issue and args.issue.startswith(("GH-", "#")):
        number = int(args.issue.removeprefix("GH-").removeprefix("#"))
        issue = github(repo, f"repos/{slug}/issues/{number}")
        if issue.get("number") != number or "pull_request" in issue:
            raise ValueError("Expected a GitHub issue in the destination repository")
    pulls = f"repos/{slug}/pulls"
    query = urlencode({"state": "open", "head": slug.split("/")[0] + ":" + branch})
    matches = github(repo, pulls + "?" + query)
    if not isinstance(matches, list) or len(matches) > 1:
        raise ValueError("Could not identify a unique open PR for this branch")
    if matches:
        verify_pair(matches[0], slug, data)
    push(repo, ref, sha, target, data["base"])
    pr = matches[0] if matches else github(repo, pulls, data)
    number = pr["number"]
    if type(number) is not int or number <= 0:
        raise ValueError("Invalid GitHub PR number")
    url = f"https://github.com/{slug}/pull/{number}"
    actual = github(repo, f"{pulls}/{number}")
    verify_pair(actual, slug, data)
    if (
        actual["html_url"].lower() != url.lower()
        or actual["state"] != "open"
        or actual["head"]["sha"] != sha
    ):
        raise ValueError(
            f"Could not verify open PR and head SHA at {url}. Check before retrying."
        )
    if not matches and (
        actual["title"] != data["title"]
        or actual["draft"] != data["draft"]
        or (actual["body"] or "").replace("\r\n", "\n").strip()
        != data["body"].replace("\r\n", "\n").strip()
    ):
        raise ValueError(
            f"Created {url}, but the published title, draft state or body differs"
        )
    print(f"PR_NUMBER={number} PR_URL={url} HEAD_SHA={sha}")
