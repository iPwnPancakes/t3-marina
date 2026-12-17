# Runtime guidance

## Caches and lifecycle

Run `fleet doctor` and `fleet ls` before diagnosing missing compute. A stopped disk has a 14-day guarantee. The first new session from day 12 refreshes a matching base. Keep work in Git. The auto-stop timer runs even while a preview or device is open. Renew an authorized live session with `fleet extend NAME --ttl 1800`. If a login expires use a T3 private secret card with file delivery and `boat login --key-stdin < "$file"`.

`fleet prepare PROJECT --ref REF` prepares a trusted commit. `--refresh` borrows an earlier verified download cache. `--cold` starts clean. Inspect an unfinished preparation before using its named `--retry NAME`. Use `fleet optimize PROJECT --ref REF` for the faster Sail image or primed Metro bundle. A different dependency manifest or SQLite schema needs a compatible committed base. Do not commit merely to provision a VM. For intentional dependency edits reinstall and verify in the task before saving.

Use `fleet cache-test NAME` to reinstall in a disposable directory from saved caches. `fleet usage NAME` measures the running VM. `fleet disk --worktrees --docker` measures local storage. `fleet gc` is a dry run. Only an explicit `fleet gc --apply` stops tasks whose mirrored checkout disappeared. Never prune unrelated checkouts or Docker volumes.

## Sail and previews

The Sail profile runs `./vendor/bin/sail` in the remote project. `fleet verify NAME` checks the toolchain in an isolated container. Run the project tests separately. `fleet infra NAME` switches a dedicated task to MySQL and Redis. Use a fresh SQLite task to go back. The faster variant mounts a read-only toolchain under /usr. Choose `fleet up --standard` for system changes on a new task. `fleet preview` also supports the Vite plus Laravel server recipe. For other apps use `fleet forward NAME PORT` with the correct private project service.

## Android

1. Run `fleet device` in a foreground terminal and leave it open. It registers a temporary pinned host and prepares Metro. Use T3 `device_list`, then `device_open` with the returned host and device IDs. Let T3 boot the Fleet emulator. Wait for the APK installation. If installation timed out, use `fleet install NAME` after boot.
2. Follow T3's device rules. Use its exact bound agent-device command for app launches, deep links and all interaction. Inspect the app config for the Android package and Expo development client scheme. Open the app with the local Metro URL `http://127.0.0.1:8081` encoded in that scheme. Use `device_screenshot` to inspect. Close only a session you opened.
3. For a matching Sail API, `fleet mobile-api ANDROID_TASK SAIL_TASK` links private forwards at `http://127.0.0.1:8181/mobile` and expects an unauthenticated 401. This uses two slots. Use synthetic data.
4. Ctrl+C removes the temporary SSH identity and device host. Run `fleet down` for the current task and stop any other task started for this work. A desktop link is a credential. iOS Simulator requires a Mac.

## Recovery

For a missing or stopped task check `fleet context`, `fleet ls`, then `fleet up` for that thread. If the VM has expired, use `fleet recover rescue/name` or the saved Git branch on the host. A stale or checked-out branch cannot be updated. Save the task to a new branch and inspect the diff. Never replace the shared checkout. For a selected artifact use `fleet get NAME /home/user/fleet/app/path NEW_LOCAL_PATH` outside shared source. A stopped disk is not a permanent backup.
