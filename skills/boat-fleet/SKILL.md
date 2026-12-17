---
name: boat-fleet
description: Develop, edit, test, or preview in a Fleet-enabled T3 Code project on Boat.dev. Use for implementation in remote projects, parallel sessions, private previews, Android devices, dependency caches, Git recovery, or Fleet diagnostics. Read-only questions do not authorize compute.
---

# Fleet development

Run `fleet context` in the project root before editing. It reads local configuration only. In a remote T3 thread the host checkout is shared and read-only for application work. The agent, GitHub credentials and delivery tools stay on T3. Every edit and project command belongs in this thread's Boat workspace. Read project instructions and preserve their testing, review, evidence and delivery rules. A Fleet VM provides isolation in place of a local worktree. Never run local setup, `git switch`, `git add`, host edit tools, or another agent just to provision one.

## Work in this thread

1. Check `git status --short --branch` and `fleet context`. If required routing or access is missing, stop before editing and diagnose. Never silently use the shared checkout. For investigation use read-only Git commands on the requested ref. Start compute only when needed and authorized.
2. For a new task, `fleet up` uses the registered committed ref. Use `fleet up --ref REF` for a specified feature commit. Inspect the target and its instructions. Host edits do not travel. Existing sessions keep their original base across restarts. For unrelated work start a different T3 thread. Outside T3 export a unique `FLEET_SESSION`.
3. Read or run with `fleet exec -- COMMAND ARG...`. For pipelines, redirects, or multiple commands use `fleet exec -- bash -euc '...'` so the shell runs remotely. Follow repo wrappers inside the VM, including `fleet exec -- ./vendor/bin/sail ...` for Sail. No production credentials, user data or real devices.
4. Pipe a complete file to `fleet write path` or `fleet write --new path`. Pipe a standard unified Git diff with a/ and b/ paths to `fleet apply`. Use quoted heredocs. Commands like `fleet exec -- python3 -c '...'` can make precise edits. Remote Git has a filtered synthetic root. Do not push from it.
5. Check `fleet status` and `fleet diff`, including new files. Add `--base` for all changes since the pinned commit. Check for generated files, secrets, unintended deletions and stale dependencies. Run the project's required verification. Preserve partial work with `fleet checkpoint` before a long pause.
6. When authorized to commit, use `fleet save --branch feature/name -m "Message"` once, then `fleet save -m "Message"` for follow-ups. This creates or advances a local branch without switching the shared checkout. Inspect `git show feature/name` on T3. Only when authorized, push that exact branch from the host with `git push origin refs/heads/feature/name:refs/heads/feature/name`. Use project delivery tools for an authorized PR. Do not force-push.
7. Finish with `fleet down` unless the user is using the VM. It backs up changed files to a local Git ref before stopping a live remote task. Confirm `fleet ls` and report the branch or checkpoint. Automatic expiry cannot checkpoint work. Use `fleet recover new-branch` in the same thread to restore a checkpoint without starting compute. If checkpointing fails, the disk is kept. Resume promptly, resolve the cause and verify the save.

## Operations

- `fleet doctor` shows budget and template freshness. `fleet here` prints the task name. A command renews its lease. Use `fleet exec --ttl 5400 -- COMMAND` for a long test. Never change billing, copy authentication into a VM, or bypass a blocked start.
- `fleet once -- COMMAND` uses a disposable fork of the committed base in a remote project. Use `fleet exec` to test in-progress changes. `fleet up --fresh` replaces a stopped binding and keeps its prior record. Save first.
- `fleet preview` is a foreground private tunnel. Use its printed URL. `fleet link "$(fleet here)"` optionally links a running VM to T3 with approval-required access. Remote providers need their own login. Ctrl+C closes a foreground connection. Stop compute separately.
- Consult [runtime guidance](references/runtime.md) for cold starts, disk and cache checks, Sail infrastructure, Android devices and recovery.

The package and project setup live at [iPwnPancakes/fleet](https://github.com/iPwnPancakes/fleet).
