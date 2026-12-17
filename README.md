# T3 Marina

Marina gives each T3 Code thread an isolated [Boat](https://boat.dev/) development VM. T3 runs the agent and keeps GitHub credentials on your machine. The remote workspace contains a filtered copy of a committed revision, development dependencies, a local Git baseline and the project runtime. Two threads in the same project can change the same file independently.

## Install on a Linux T3 host

Use Python 3.11+, Bash, Git, [uv](https://docs.astral.sh/uv/), the [Boat CLI](https://docs.boat.dev/ai-tools) in `~/.local/bin`, and Git access to this private repository. Authenticate Git on the host first. For a private Composer archive, also authenticate GitHub CLI. Set a Git author name and email in each repository that needs branch commits.

```sh
uv tool install 'git+https://github.com/iPwnPancakes/t3-marina.git@marina-v0.1.0'
boat login
marina install-skill --route
marina doctor
```

Use a T3 secret card with file delivery and `boat login --key-stdin < "$file"` for a private key. Never put it in a prompt, command argument, Git file, or VM. The optional T3 link and Device panel need a working local T3 installation. Marina uses the account's personal workspace. It never buys credits.

The package includes the [t3-marina skill](skills/t3-marina/SKILL.md). The installer copies it into Codex and links Claude to the same copy. `--route` adds a marked section to each agent's user instructions for registered projects. Use `--replace` to update a previously installed copy after reviewing local changes. Start a fresh thread to pick up new instructions.

## Connect a project

From the project's main checkout, pick the command that fits.

| Situation | Command |
| --- | --- |
| The repository already has a reviewed `marina.toml` | `marina trust` |
| Generate project files and enable this host | `marina init --name demo --ref origin/main` |
| Keep the host checkout unchanged and prepare a new **local** setup branch | `marina init --branch marina/setup --ref origin/main` |
| Enable only this host without writing project files | `marina init --host-only --profile node --ref origin/main` |

Use `--dry-run` first to see the scope. Review the source, lockfiles, install scripts and provider terms before uploading a project. Registration starts no compute. It records the local path and approved settings in `~/.config/t3-marina/projects.json`. Repeat `marina trust` after reviewing changes to the manifest. Arbitrary shell commands, local paths to provisioning scripts and private package grants cannot come from the manifest.

In T3, set the project's **Default thread environment** to **Local**. Keep the global default for everything else. In a new thread, `marina context` should report `"remote": true`. T3 creates a local controller thread in the existing project folder. The agent skill routes edits and commands through Marina. This is an instruction-based integration. T3's built-in editor, native Git panel and terminal still point at the host. Use Marina commands for the remote files. No start hook runs on chat, no new local Git worktree is needed, and a stopped session can be resumed by the same thread.

The portable setup adds `marina.toml`, managed guidance in `AGENTS.md`, a project copy of the skill under `.agents/skills/t3-marina`, a source and hash in an existing `skills-lock.json`, and manual actions in `t3.json`. It preserves other scripts and does not impose a T3 default on teammates. The skill's upstream is `iPwnPancakes/t3-marina` at `skills/t3-marina/SKILL.md`. The CLI and local trust are still required on each host. To opt out on this machine, restore the project's Worktree default and remove only its registration after saving and stopping its tasks. Existing isolated worktrees retain their checkout workflow.

### Example manifest

```toml
version = 1
project = "demo"
profile = "node"
ref = "origin/main"
ttl = 1800
recipe = "composer"
composer_dir = "apps/api"
```

| Profile | Prepared runtime |
| --- | --- |
| `shell` | Filtered source and system tools. Add the `uv` recipe for a locked Python project, or `composer` for PHP. |
| `node` | Locked npm or pnpm, with an exact Node pin in `.nvmrc` when present. Pin pnpm in `package.json`. Add `composer` for a PHP subdirectory or `server` for the supported Vite and Laravel server layout. |
| `sail` | Laravel Sail 8.4 with pnpm, SQLite, and Compose services named `laravel.test` and `vite`. The optional infrastructure uses `mysql` and `redis`. See [sail.sh](src/t3_marina/sail.sh) for the expected layout. |
| `android` | Expo and React Native with pnpm, Java, Android SDK, Gradle caches, x86_64 debug APK and the Marina emulator. |

The optional `composer_dir` is relative to the repository root and requires the `composer` recipe. The PHP library recipe resolves dependencies once if the library explicitly ignores its lockfile. Add a private dependency only on an authorized host with `marina trust --private-package vendor/package=owner/repo`. The exact GitHub zipball URL and locked revision must match. The sandbox receives the archive without the GitHub token. For a custom host-approved Bash installer, see `marina register --help`.

## Private project settings

Keep project-specific instructions and runtime settings in **`~/.config/t3-marina/projects/<project>/`** on each T3 host. The folder name is the registered project key from `marina projects`. Every thread for that project uses the same files. They are optional and independent of the shared `marina.toml`.

- `AGENTS.md` holds local instructions such as database prerequisites, review rules or emulator hints. Run `marina guide --init` once to create a missing file and print its path. Edit it on the host. `marina guide` reads it without starting Boat. `marina context` only reports its path when present. The agent can read these notes, so keep credentials out.
- `runtime.toml` supplies **non-secret** settings for one profile. Marina validates these on the host and passes the selected values to VM setup or runtime commands. It never sends the file or the guide as part of the project. `marina init` and `marina install-skill` do not copy either file. Share any required settings separately with authorized teammates.

Choose one of these examples per project. Omit options you don't need. No project setup command or seeder is selected by default. Review scripts before enabling them. Changes to preparation inputs apply to new templates. Existing tasks keep their files and databases.

```toml
[sail]
app_name = "Example"
project = "example"
compose = ["compose.yaml", "compose.dev.yaml"]
infra_compose = ["compose.yaml", "compose.services.yaml"]
database = "example"
seeder = "DemoSeeder"
generate_key = "DEMO_SECRET"
config_dir = "example-build"

[sail.env]
FEATURE_ENABLED = "false"
```

Compose files must be in the repository root. Both lists default to `["compose.yaml"]`. The database option names the MySQL database. The optional seeder runs on initial setup. The optional generated key is created inside the task. Use string values for extra development variables.

```toml
[server]
npm_script = "build:assets"
composer_script = "setup"
health_path = "/api/status"
```

For the Node `server` recipe, the scripts name existing package scripts at the root and in `server/` respectively. Without a Composer script the recipe creates the SQLite file and runs Laravel migrations. The health check defaults to `/`.

```toml
[android]
probe_path = "/api/status"
probe_status = 200

[android.env]
EXPO_PUBLIC_API_URL = "http://127.0.0.1:8181"
```

The Android probe checks the private API bridge, defaulting to HTTP 200 at `/`. Only `EXPO_PUBLIC_` variables are accepted for Metro. Changing a probe does not invalidate the APK.

### Upgrading from Fleet

Install the tagged package above and run `marina install-skill --route`. The routing block is upgraded in place. Back up any customizations before retiring the old skill. Review existing projects and register them on the new host using their original project names. `marina trust` can read a legacy `fleet.toml` if `marina.toml` is absent. For host-only projects use `marina init --host-only`. Recreate private settings and package permissions on each host. Keep old task records and checkpoints until work is saved. Avoid switching CLIs on the same running task.

Boat snapshots still use `~/fleet` internally so existing installations, volume mounts and SDK paths remain usable. The CLI recognizes both owner labels and can recover an earlier Fleet checkpoint. The registry and optional identity file live under `~/.config/t3-marina/`. The local cache and machine inventory stay under their existing paths. Check `marina doctor` for template status before starting.

## Daily use

A T3 agent gets its session automatically from `T3CODE_THREAD_ID`. In a standalone terminal use `export MARINA_SESSION=feature-name` or `marina --session feature-name COMMAND`. Choose a different name for parallel work. Never reuse a shared session across independent tasks.

```sh
marina context
marina guide                       # host-only notes, when present
marina up                          # or marina up --ref origin/feature
marina exec -- git status --short
marina exec -- cat README.md
printf '%s\n' 'Example' | marina write --new example.txt
marina status
marina diff
marina checkpoint
marina down
```

Use `marina apply < change.diff` for a standard text Git patch and `marina write path` for complete file contents. Use `marina exec -- bash -euc '...'` to place shell redirects and pipelines inside the VM. The first command can create a missing template. Ordinary commands resume and renew the same VM. A new session pins the selected local commit or remote-tracking ref, without sending uncommitted host edits. Fetch the desired ref on the host before starting if it needs updating. `marina once -- COMMAND` runs against a fresh disposable copy of the configured base. It does not include current remote edits.

### Long checks

```sh
marina exec --detach --ttl 3600 -- ./vendor/bin/sail test tests/Feature/ExampleTest.php
marina inspect
marina logs --lines 40
marina wait --timeout 300
```

Pick a command appropriate to the project. `marina inspect` reads live resources and service state without waiting on the normal command lock. Its file list is relative to the VM's Git baseline. Use `marina diff` after verification for the saved-branch comparison. Inspection, logs and waiting do not resume a stopped VM or renew its lease.

One background command can run per remote thread. Marina blocks edits, saves, publishing and shutdown while a job is running. Publication dry runs still work offline. Other threads remain independent. The remote command gets a bounded timeout 30 seconds shorter than the lease. `marina logs` reads the latest job's output. `marina wait` returns the remote exit status, or reports a local timeout without cancelling the job. Wait again as needed. Output is limited to recent lines per stream and can be truncated by Boat. Capture important evidence before shutdown or launching the next check.

A Sail task with MySQL and Redis active checks an authenticated query and a Redis ping on startup. Failed startup is retried before the next ordinary workspace command.

### Save work and publish deliberately

```sh
marina diff
marina save --branch feature/example -m "Explain the change"
git show feature/example
marina down
```

Save again with `marina save -m "Follow-up"`. `marina diff` compares with the last saved branch tip. Add `--base` to compare with the original commit. Nothing pushes automatically. After review, choose the authorized operation on the host. Both commands operate on the last saved branch and work with the VM stopped. Unsaved edits and recovery checkpoints are excluded.

```sh
marina publish --dry-run
marina publish
marina pr --draft --title "Explain the change" --body-file /tmp/reviewed-pr.md
```

`marina publish` pushes the exact saved SHA to the matching branch on `origin` with normal push hooks. Marina checks for a moved branch, an unexpected remote tip and a protected destination. It verifies the remote SHA. Use `marina publish` again after saving review changes.

`marina pr` includes the push. Authenticate the GitHub CLI on the host first. Use a github.com origin with a single matching fetch and push URL. The target defaults to the registered `origin/BRANCH`. Use `--base BRANCH` for another target. The title defaults to the saved commit subject. Provide a reviewed Markdown body with `--body-file PATH` or `--body-file -` for stdin. Only drafts in repositories without a PR template can default to the saved commit message. Use `--issue GH-123` or `--issue '#123'` to check a GitHub issue. An external key such as `--issue DEV-123` is formatted without an API lookup. This adds the title prefix and closing line. Respect project delivery rules.

A repeated request reuses a matching open PR without rewriting its description or changing draft state. Marina verifies the repository, branches, SHA and newly created PR contents. It returns the PR URL for the T3 agent to link. When an API response is lost, inspect the open PR before retrying. Use `--dry-run` for local validation without contacting GitHub, running push hooks or starting compute.

Marina validates changed regular files, executable bits, deletions, binary contents and before-image IDs against the real host commit. It builds a temporary Git index. Filtered files in the host base are preserved. A changed, occupied or checked-out branch is rejected. This uses Git plumbing and bypasses checkout hooks and commit signing. Run required project checks and review the diff before publication. For automatic recovery checkpoints the author is Marina. Explicit saves use the repository's Git identity or a configured fallback in `~/.config/t3-marina/identity.json` with `name` and `email` fields.

Remote Git history is synthetic. The exported result is the aggregate file state, including non-ignored new files. Remote commits, staging boundaries, ignored files, symlinks, gitlinks, and directory-to-file replacements do not transfer as Git operations. The limit is 2,000 files and 32 MiB per snapshot on SHA-1 repositories. Use `marina get NAME REMOTE_PATH NEW_PATH` for selected artifacts. Do not put a secret in tracked files or pass one to a remote command. The path and credential checks are defense in depth and do not guarantee detection of every secret.

## Speed, storage and recovery

- `marina prepare PROJECT` builds a stopped template. Inputs include lockfiles, setup code, and relevant SQLite schema inputs. A compatible source ref is applied as a delta to a warm fork. `--refresh` reuses a previous preparation's downloads. `--cold` forces a clean start. Only a stopped preparation can seed another one.
- `marina optimize PROJECT` primes Metro or builds a faster Sail template with a read-only toolchain. `marina up --standard` selects the regular base on a new task. Sail checks image IDs, restores missing tags, and can reload saved Docker images without pulling during a warm start. npm, pnpm including policy metadata, Composer and Gradle caches live under `~/fleet/cache` in Boat.
- `marina cache-test NAME` checks a clean offline reinstall using a task's caches. `marina verify NAME` checks the profile's toolchain. These checks complement application tests. See the [runtime guide](skills/t3-marina/references/runtime.md) for private previews, infrastructure, Android, and the temporary T3 link.
- The default lease is 30 minutes, capped at two hours. `marina doctor` reports slots, included hours, starts and template status. Marina checks account limits before starts and extensions and rejects paid starts or insufficient included compute. These checks do not cap charges from other clients or change subscription billing.
- `marina down` checkpoints changes on a live remote workspace into `refs/marina/checkpoints/<sandbox-id>` and stops it. `marina recover rescue/name` restores that local checkpoint to a new branch without compute. The provider's automatic stop cannot run a host checkpoint. Use `marina checkpoint` before a pause. If a save fails, resume the retained disk before it expires.
- Stopped disks have a [retention window](https://docs.boat.dev/snapshots/whats-saved). Marina assumes 14 days and refreshes matching bases on demand from day 12. A refresh can require repeating optimization. Use `marina ls` for dates and `marina up --fresh` only after preserving work. It renames the old stopped record without removing its disk.
- `marina disk --worktrees --docker` inventories local space. `marina usage NAME` measures a running VM. `marina gc` previews orphaned mirror tasks. `--apply` stops only those with a confirmed missing checkout. It never removes local worktrees or Docker volumes. Marina stores private inventory in `~/.local/state/t3-boat` and host-side Composer downloads in `~/.cache/t3-boat`. Keep this state private and back it up before migration.

## Develop Marina

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
for file in src/t3_marina/*.sh src/t3_marina/recipes/*.sh; do bash -n "$file" || exit 1; done
uv build
```

The offline tests use temporary Git repositories and a simulated Boat CLI. They require no account or network. Live checks use included compute. See [Boat pricing](https://docs.boat.dev/pricing) and [snapshot contents](https://docs.boat.dev/snapshots/whats-saved) before enabling a project.
