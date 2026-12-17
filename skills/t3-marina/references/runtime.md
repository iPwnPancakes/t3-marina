# Runtime guidance

## Caches and lifecycle

Run `marina doctor` and `marina ls` before diagnosing missing compute. A stopped disk has a 14-day guarantee. The first new session from day 12 refreshes a matching base. Keep work in Git. The auto-stop timer runs even while a preview or device is open. Renew an authorized live session with `marina extend NAME --ttl 1800`. If a login expires use a T3 private secret card with file delivery and `boat login --key-stdin < "$file"`.

`marina prepare PROJECT --ref REF` prepares a trusted commit. `--refresh` borrows an earlier verified download cache. `--cold` starts clean. Inspect an unfinished preparation before using its named `--retry NAME`. Use `marina optimize PROJECT --ref REF` for the faster Sail image or primed Metro bundle. A different dependency manifest or SQLite schema needs a compatible committed base. Do not commit merely to provision a VM. For intentional dependency edits reinstall and verify in the task before saving.

Use `marina cache-test NAME` to reinstall in a disposable directory from saved caches. `marina usage NAME` measures the running VM. `marina disk --worktrees --docker` measures local storage. `marina gc` is a dry run. Only an explicit `marina gc --apply` stops tasks whose mirrored checkout disappeared. Never prune unrelated checkouts or Docker volumes.

## Sessions and jobs

`marina here` prints the current task name. For a deliberately disposable check against the committed base use `marina once -- COMMAND`. It does not include remote edits. Use `marina exec` for work in progress. An explicit `marina up --fresh` preserves the old stopped record but creates a new binding. Save first.

A detached check runs inside the current workspace with a timeout 30 seconds shorter than its requested lease. To check progress, let it write to stdout and stderr. If a tool writes its own results file, keep that file in the VM and inspect it once the command exits. The latest job is identified by process ID and start time. A missing result or identity mismatch cannot establish success. When a launch is ambiguous do not rerun until the VM has stopped or the bounded timeout has passed. Foreground work uses the task lock. `marina inspect` can still show service status, free resources and the VM's tracked changes.

## Sail and previews

`marina preview` opens a foreground private tunnel. Use its printed URL. `marina link "$(marina here)"` optionally links a running VM to T3 with approval-required access. Remote providers need a separate login. Ctrl+C closes the tunnel. Stop compute separately.

The Sail profile runs `./vendor/bin/sail` in the remote project. `marina verify NAME` checks the toolchain in an isolated container. Run the project tests separately. `marina infra NAME` switches a dedicated task to MySQL and Redis. If the switch fails, inspect services and resolve the cause before retrying `marina infra NAME`. A successful `marina up` checks service readiness only. It cannot finish an interrupted MySQL setup. Use a fresh SQLite task to go back. The faster variant mounts a read-only toolchain under /usr. Choose `marina up --standard` for system changes on a new task. `marina preview` also supports the Vite plus Laravel server recipe. For other apps use `marina forward NAME PORT` with the correct private project service.

## Android

1. Run `marina device` in a foreground terminal and leave it open. It registers a temporary pinned host and prepares Metro. Use T3 `device_list`, then `device_open` with the returned host and device IDs. Use the emulator listed by T3. Older snapshots can retain their previous device name. Wait for the APK installation. If installation timed out, use `marina install NAME` after boot.
2. Follow T3's device rules. Use its exact bound agent-device command for app launches, deep links and all interaction. Inspect the app config for the Android package and Expo development client scheme. Open the app with the local Metro URL `http://127.0.0.1:8081` encoded in that scheme. Use `device_screenshot` to inspect. Close only a session you opened.
3. For a matching Sail API, `marina mobile-api ANDROID_TASK SAIL_TASK` connects the API privately at `http://127.0.0.1:8181`. The Android project's local `runtime.toml` can set the probe path, expected HTTP status and public Expo variables. This uses two slots. Use synthetic data.
4. Ctrl+C removes the temporary SSH identity and device host. Run `marina down` for the current task and stop any other task started for this work. A desktop link is a credential. iOS Simulator requires a Mac.

## Recovery

For a missing or stopped task check `marina context`, `marina ls`, then `marina up` for that thread. If the VM has expired, use `marina recover rescue/name` or the saved Git branch on the host. A stale or checked-out branch cannot be updated. Save the task to a new branch and inspect the diff. Never replace the shared checkout. For a selected artifact use `marina get NAME /home/user/fleet/app/path NEW_LOCAL_PATH` outside shared source. A stopped disk is not a permanent backup.
