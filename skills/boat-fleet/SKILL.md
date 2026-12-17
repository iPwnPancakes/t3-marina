---
name: boat-fleet
description: Develop, test, preview, recover or publish work in Fleet-enabled T3 Code projects on Boat.dev. Use for remote implementation, parallel sessions, background checks, saved branches, GitHub PRs, Android and cache diagnostics. Read-only questions do not authorize compute.
---

# Fleet development

Run `fleet context` before implementation. For `remote: true`, keep the T3 host checkout read-only. The thread's Boat workspace replaces local worktree creation and service provisioning. Keep GitHub credentials on the host. Read the project's instructions for the pinned revision and preserve its testing, review and delivery requirements.

## Work in this thread

1. Check `git status --short --branch` and `fleet context`. If Fleet fails, diagnose it without editing the shared checkout. For investigations use read-only Git commands on the requested ref. Leave unregistered projects and existing isolated worktrees on their normal workflow.
2. For a new task, check the intended base on the host. `fleet up` uses the registered committed ref. Use `fleet up --ref REF` for a specified feature commit. Host edits stay local. A resumed thread keeps its original base. Start unrelated tasks in different threads. Outside T3 choose a unique `FLEET_SESSION`.
3. Run commands with `fleet exec -- COMMAND ARG...`. For pipelines and redirects use `fleet exec -- bash -euc '...'`. Follow project wrappers inside the VM, including `fleet exec -- ./vendor/bin/sail ...` for Sail. Keep secrets, production credentials and user data out of the VM.
4. **BigD Monitor only** with profile `monitor` — read [Monitor setup](references/monitor.md) before database-backed tests, benchmarks or delivery. Prepare the unit and report catalogs on a fresh database. Switching to MySQL creates a separate database.
5. Pipe complete contents to `fleet write path` or `fleet write --new path`. Pipe plain unified diffs to `fleet apply`. Use quoted heredocs. Make precise edits inside `fleet exec`. The VM's Git history is synthetic. Never push from it.
6. Review `fleet status` and `fleet diff`, including new files. Add `--base` for the full task. Run project checks. Use `fleet checkpoint` before a long pause. Automatic expiry cannot checkpoint.

## Long checks and diagnostics

Use `fleet exec --detach --ttl 5400 -- COMMAND` for a long test. Check `fleet logs --lines 40`, then `fleet wait --timeout 300` for the exit status. A local wait timeout leaves the command running. Wait again without starting a duplicate. Capture evidence before another job or shutdown. Keep one job per workspace. Check the result before changing files, saving, publishing or stopping.

`fleet inspect` shows VM resources, services and tracked changes even while an ordinary command holds the task lock. Inspection, logs and waiting never start or renew compute. If startup fails, inspect the services and retry `fleet up` once after resolving the cause. Check `fleet doctor` for limits. Never change billing or bypass blocked starts.

## Save and deliver

- When authorized to commit, use `fleet save --branch feature/name -m "Message"`, then `fleet save -m "Follow-up"`. Inspect `git show feature/name` on T3. Verify that the saved tree matches the intended change before publishing.
- With push authorization, `fleet publish` pushes only this thread's saved commit and verifies the remote SHA. With PR authorization, `fleet pr --body-file /path/to/reviewed.md` also publishes the saved branch. Use `--draft`, `--base`, `--issue` and `--title` as appropriate. Both commands support `--dry-run` and work after shutdown. Never force-push.
- Follow the project's issue, PR template, evidence and review rules and the host's required PR tools. For an authorized Fleet PR, pass the reviewed Markdown from the host. Repeating the command reuses a matching open PR. Immediately link the returned URL to the T3 thread with `link_pull_request`. Use the host PR tools to verify and handle updates. A saved branch normally has no local checkout.
- Finish with `fleet down` unless the user is using the VM. It checkpoints live changes before stopping. Confirm `fleet ls` and report the branch or checkpoint. If a checkpoint fails, the disk is kept. Resolve the cause before expiry. Use `fleet recover new-branch` for an existing checkpoint without starting compute.

See [runtime guidance](references/runtime.md) for caches, disposable checks, project previews, device access and recovery. The package is maintained at [iPwnPancakes/fleet](https://github.com/iPwnPancakes/fleet).
