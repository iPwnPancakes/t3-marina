"""Offline contract checks. No user account calls, billing or real repository changes."""

import contextlib
import io
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from t3_marina import bundle, cli, provider


class Source(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.repo = self.base / "src"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@localhost")
        self.git("config", "user.name", "Test")
        for name, data in [
            ("app.txt", "before\n"),
            ("composer.lock", "{}"),
            (".env", "private"),
            ("auth.json", "{}"),
            (".env.example", "SAMPLE="),
            ("storage/app/x.rsa", "private"),
            ("storage/logs/.gitignore", "*"),
            ("package.json", "{}"),
        ]:
            file = self.repo / name
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_text(data)
        (self.repo / "link").symlink_to("/etc/passwd")
        self.git("add", "-f", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "initial")
        self.rev = bundle.resolve(self.repo, "HEAD")
        self.artifact = self.base / "src.tar.gz"

    def git(self, *args):
        return bundle.git(self.repo, *args)

    def test_only_committed_source_is_packed(self):
        (self.repo / "new.txt").write_text("local")
        (self.repo / "app.txt").write_text("changed")
        bundle.archive(self.repo, self.rev, self.artifact)
        with tarfile.open(self.artifact) as src:
            self.assertEqual(
                set(src.getnames()),
                {
                    "app.txt",
                    "composer.lock",
                    "package.json",
                    "storage/logs/.gitignore",
                    ".env.example",
                },
            )
            self.assertEqual(src.extractfile("app.txt").read(), b"before\n")

    def test_tracked_changes_reach_mirror_and_reversion_works(self):
        root = self.base / "fleet"
        app = root / "app"
        root.mkdir()
        (root / "profile").write_text("sail")
        bundle.archive(self.repo, self.rev, root / "source.tar.gz")
        for name in ["runtime.sh", "sail.sh"]:
            (root / name).write_bytes((cli.BASE / name).read_bytes())
        env = {**os.environ, "HOME": str(self.base)}
        subprocess.run(
            [
                "bash",
                "-c",
                'source <(sed "/^action=/,\\$d" "$HOME/fleet/runtime.sh"); source_files',
            ],
            env=env,
            check=True,
        )

        def sync():
            (root / "next.patch").write_bytes(bundle.patch(self.repo, self.rev))
            return subprocess.run(
                ["bash", root / "runtime.sh", "sync"],
                env=env,
                stderr=subprocess.PIPE,
                check=False,
            )

        (self.repo / "app.txt").write_text("changed\n")
        (self.repo / "new.txt").write_text("new\n")
        self.git("add", "-N", "new.txt")
        self.assertEqual(sync().returncode, 0)
        self.assertEqual((app / "app.txt").read_text(), "changed\n")
        self.assertEqual((app / "new.txt").read_text(), "new\n")
        (self.repo / "app.txt").write_text("before\n")
        (self.repo / "new.txt").unlink()
        self.assertEqual(sync().returncode, 0)
        self.assertEqual((app / "app.txt").read_text(), "before\n")
        self.assertFalse((app / "new.txt").exists())
        (app / "app.txt").write_text("remote edit\n")
        (self.repo / "app.txt").write_text("new local edit\n")
        self.assertNotEqual(sync().returncode, 0)
        self.assertEqual((app / "app.txt").read_text(), "remote edit\n")

    def test_secret_is_refused(self):
        (self.repo / "app.txt").write_text("-----BEGIN " + "PRIVATE KEY-----\n")
        with self.assertRaisesRegex(ValueError, "credential"):
            bundle.patch(self.repo, self.rev)
        self.git("add", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
        with self.assertRaisesRegex(ValueError, "credential"):
            bundle.archive(self.repo, bundle.resolve(self.repo, "HEAD"), self.artifact)

    def test_changed_manifest_requires_refresh(self):
        (self.repo / "package.json").write_text('{"version":"2"}')
        with self.assertRaisesRegex(ValueError, "Runtime inputs"):
            bundle.patch(self.repo, self.rev)

    def test_node_cache_uses_the_snapshot_for_pnpm_policy_metadata(self):
        root = self.base / "fleet"
        root.mkdir()
        (root / "profile").write_text("node")
        (root / "node.sh").write_bytes((cli.BASE / "node.sh").read_bytes())
        value = subprocess.check_output(
            ["bash", cli.BASE / "runtime.sh", "exec", "printenv", "XDG_CACHE_HOME"],
            env={**os.environ, "HOME": str(self.base)},
        )
        self.assertEqual(value.decode().strip(), str(root / "cache/xdg"))

    def test_workspace_dependencies_and_uv_locks_invalidate_the_prepared_runtime(self):
        (self.repo / "pnpm-workspace.yaml").write_text("packages:\n  - apps/*\n")
        self.git("add", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "workspace")
        for name in (
            "apps/sample/package.json",
            "packages/client/composer.json",
            "uv.lock",
            ".python-version",
            "pyproject.toml",
        ):
            rev = bundle.resolve(self.repo, "HEAD")
            file = self.repo / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("changed")
            self.git("add", name)
            with self.assertRaisesRegex(ValueError, "Runtime inputs"):
                bundle.patch(self.repo, rev)
            self.git("-c", "commit.gpgsign=false", "commit", "-qm", "dependency")
            self.assertNotEqual(
                bundle.fingerprint(self.repo, rev),
                bundle.fingerprint(self.repo, "HEAD"),
            )

    def test_ignored_library_lock_is_resolved_only_in_the_vm(self):
        lib = self.repo / "lib"
        lib.mkdir()
        (lib / "composer.json").write_text("{}")
        self.git("add", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "library")
        with self.assertRaisesRegex(ValueError, "tracked composer.lock"):
            bundle.composer_lock(self.repo, "HEAD", "lib")
        (lib / ".gitignore").write_text("/composer.lock\n")
        self.git("add", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "lock policy")
        (lib / "composer.lock").write_text("private untracked local lock")
        self.assertIsNone(bundle.composer_lock(self.repo, "HEAD", "lib"))
        self.assertEqual(bundle.composer_lock(self.repo, "HEAD", "."), "composer.lock")
        bundle.archive(self.repo, "HEAD", self.artifact)
        with tarfile.open(self.artifact) as archive:
            self.assertNotIn("lib/composer.lock", archive.getnames())
        (lib / "composer.json").write_text("changed")
        with self.assertRaisesRegex(ValueError, "Runtime inputs"):
            bundle.patch(self.repo, "HEAD", composer_dir="lib")

    def test_sqlite_snapshot_is_specific_to_its_preparation_inputs(self):
        cfg = {"profile": "sail", "repo": self.repo}
        before = cli.fingerprint(cfg, self.rev)
        changed = self.repo / "database" / "schema" / "schema.sql"
        changed.parent.mkdir(parents=True)
        changed.write_text("snapshot inputs")
        self.git("add", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
        self.assertNotEqual(cli.fingerprint(cfg, "HEAD"), before)
        self.assertEqual(
            bundle.fingerprint(self.repo, self.rev),
            bundle.fingerprint(self.repo, "HEAD"),
        )

    def test_credentials_and_symlinks_are_refused_on_sync(self):
        (self.repo / ".env").write_text("new secret")
        with self.assertRaisesRegex(ValueError, "protected"):
            bundle.patch(self.repo, self.rev)
        (self.repo / ".env").write_text("private")
        (self.repo / "app.txt").unlink()
        (self.repo / "app.txt").symlink_to("/etc/passwd")
        with self.assertRaisesRegex(ValueError, "symlink"):
            bundle.patch(self.repo, self.rev)


class Provider(unittest.TestCase):
    def setUp(self):
        self.ok = {
            "canStart": True,
            "nextStartDollars": 0,
            "activeSandboxes": 0,
            "subscriptionRemainingSeconds": 90000,
        }
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = patch.object(provider, "STATE", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def test_no_paid_starts(self):
        provider.budget(self.ok, 1800)
        for args in [
            {"canStart": False},
            {"currentLimits": {"activeSandboxes": 2}, "activeSandboxes": 2},
            {"starts": {"hour": {"remaining": 0}}},
            {"nextStartDollars": 0.01},
            {"nextStartDollars": None},
            {"subscriptionRemainingSeconds": 1900},
            {"activeSandboxes": 2, "subscriptionRemainingSeconds": 3100},
        ]:
            with self.subTest(args=args), self.assertRaises(RuntimeError):
                provider.budget({**self.ok, **args}, 1800)
        for ttl in (0, 59, 7201):
            with self.assertRaises(ValueError):
                provider.budget(self.ok, ttl)

    def test_trial_remaining(self):
        self.assertEqual(
            provider.remaining(
                {
                    "subscriptionStatus": "trialing",
                    "trialComputeCapSeconds": 90000,
                    "trialComputeUsedSeconds": 1800,
                    "subscriptionRemainingSeconds": 2000000,
                }
            ),
            88200,
        )
        self.assertEqual(
            provider.remaining(
                {
                    "billingStatus": "subscription_required",
                    "trialComputeCapSeconds": 90000,
                }
            ),
            0,
        )

    def test_fail_closed_when_budget_is_unknown(self):
        for fields in [
            {"subscriptionRemainingSeconds": 0, "trialComputeUsedSeconds": 3},
            {"subscriptionRemainingSeconds": 2000000},
            {"trialComputeUsedSeconds": 8},
        ]:
            self.assertEqual(
                provider.remaining(
                    dict(
                        billingStatus="trialing", trialComputeCapSeconds=90000, **fields
                    )
                ),
                0,
            )
        with (
            patch.object(provider, "limits", return_value={}),
            patch.object(provider.subprocess, "run") as fake,
        ):
            with self.assertRaises(RuntimeError):
                provider.create({"name": "check", "kind": "task"})
            fake.assert_not_called()

    def test_only_explicit_safe_forks_and_no_duplicate_starts(self):
        fake_data = (
            b'{"event":"created","id":"bx_test"}\n{"event":"ready","id":"bx_test"}\n'
        )
        with (
            patch.object(provider, "limits", return_value=self.ok),
            patch.object(
                provider.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, fake_data),
            ) as run,
        ):
            with contextlib.redirect_stdout(io.StringIO()):
                provider.create({"name": "first", "kind": "task"}, source="bx_base")
            self.assertEqual(provider.get("first")["id"], "bx_test")
            cmd = run.call_args.args[0]
            self.assertIn("--no-env", cmd)
            self.assertIn("--no-monitoring", cmd)
            self.assertIn("bx_base", cmd)
            self.assertNotIn("current", cmd)
            self.assertEqual(cmd[cmd.index("--ttl") + 1], "1800")
            self.assertEqual(
                set(run.call_args.kwargs["env"]),
                {"BOAT_NO_UPDATE", "LANG", "HOME", "PATH"},
            )
            with self.assertRaises(ValueError):
                provider.create({"name": "first", "kind": "task"})
            self.assertEqual(run.call_count, 1)
            with self.assertRaises(ValueError):
                provider.get("first", "template")

    def test_only_new_task_forks_can_disable_snapshot_retention(self):
        with patch.object(provider, "limits") as limits:
            for kind, source in [("template", "bx_template"), ("task", None)]:
                with self.assertRaisesRegex(ValueError, "new task fork"):
                    provider.create(
                        {"name": "new", "kind": kind, "disposable": True}, source=source
                    )
            limits.assert_not_called()

    def test_stop_waits_for_snapshot(self):
        obj = {"name": "first", "kind": "template", "id": "bx_test"}
        with (
            patch.object(provider, "cli"),
            patch.object(
                provider, "state", side_effect=["running", "stopping", "stopped"]
            ),
            patch.object(provider.time, "sleep") as waited,
        ):
            provider.stop(obj)
            self.assertEqual(provider.get("first")["state"], "stopped")
            waited.assert_called_once()
        with (
            patch.object(provider, "cli"),
            patch.object(provider, "state", return_value="failed"),
        ):
            with self.assertRaises(RuntimeError):
                provider.stop(obj)
            self.assertNotEqual(provider.get("first")["state"], "stopped")

    def test_orphan_cleanup_requires_owned_live_task_and_missing_root(self):
        base = Path(self.tmp.name)
        (base / "still-here").mkdir()
        (base / "broken-link").symlink_to(base / "missing")
        catalog = []
        for name, path in [
            ("alive", base / "still-here"),
            ("gone", base / "missing"),
            ("link", base / "broken-link"),
            ("mount", base / "absent" / "missing"),
            ("base", base / "never"),
        ]:
            obj = {
                "name": name,
                "id": "bx_" + name,
                "workspace": str(path),
                "kind": "template" if name == "base" else "task",
            }
            provider.save(obj)
            catalog.append({"id": obj["id"], "state": "running"})
        catalog.append({"id": "bx_unknown", "state": "running"})
        with (
            patch.object(provider, "inventory", return_value=catalog),
            patch.object(provider, "stop") as stop,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cli.gc(False)
            stop.assert_not_called()
            cli.gc(True)
            stop.assert_called_once_with(provider.get("gone"))

    def test_timed_out_start_preserves_known_id_and_does_not_retry(self):
        output = b'{"event":"created","id":"bx_pending"}'
        with (
            patch.object(provider, "limits", return_value=self.ok),
            patch.object(
                provider.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(
                    ["boat", "new"], 20, output=output
                ),
            ) as run,
        ):
            with self.assertRaisesRegex(RuntimeError, "before retrying"):
                provider.create({"name": "check", "kind": "task"})
            self.assertEqual(provider.get("check")["id"], "bx_pending")
            self.assertEqual(run.call_count, 1)

    def test_explicit_ids_only(self):
        for name in ("..", "/", "--org", "a b", "A", "name;rm"):
            with self.assertRaises(ValueError):
                provider.safe_name(name)
        for name in ("current", "self", "--help", None):
            with self.assertRaises(ValueError):
                provider.sid(name)

    def test_lost_start_response_recovers_only_one_matching_attempt(self):
        with (
            patch.object(provider, "limits", return_value=self.ok),
            patch.object(
                provider.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(["boat"], 240),
            ),
            patch.object(
                provider, "query", return_value={"sandboxes": [{"id": "bx_lost"}]}
            ) as recover,
        ):
            with self.assertRaisesRegex(RuntimeError, "before retrying"):
                provider.create({"name": "timed-out", "kind": "task"})
            self.assertEqual(provider.get("timed-out")["id"], "bx_lost")
            self.assertIn("owner=t3-marina", recover.call_args.args)
            self.assertRegex(recover.call_args.args[-1], r"^attempt=[a-f0-9]{24}$")
        with patch.object(
            provider,
            "query",
            return_value={"sandboxes": [{"id": "bx_first"}, {"id": "bx_second"}]},
        ):
            other = {"name": "ambiguous", "kind": "task"}
            provider.recover_attempt(other, "test", 600)
            self.assertNotIn("id", other)
            self.assertFalse(provider.record("ambiguous").exists())

    def test_concurrent_previews_have_distinct_ports(self):
        with cli.preview_port() as first, cli.preview_port() as second:
            self.assertNotEqual(first, second)
            with self.assertRaises(RuntimeError), cli.preview_port(first):
                self.fail("double reservation")
        with cli.preview_port(first) as reopened:
            self.assertEqual(first, reopened)
        for invalid in (0, 1, 65536):
            with self.assertRaises(ValueError), cli.preview_port(invalid):
                self.fail("invalid port")

    def test_stop_already_asleep_does_not_reissue_or_reset_retention(self):
        obj = {
            "name": "task",
            "kind": "task",
            "id": "bx_one",
            "state": "stopped",
            "stopped": 100,
        }
        with (
            patch.object(provider, "state", return_value="stopped"),
            patch.object(provider, "cli") as cli,
        ):
            provider.stop(obj)
            cli.assert_not_called()
            self.assertEqual(obj["stopped"], 100)

    def test_sail_exact_stop_and_existing_auto_stop(self):
        obj = {
            "name": "task",
            "kind": "task",
            "id": "bx_one",
            "state": "running",
            "profile": "sail",
        }
        with (
            patch.object(
                provider,
                "state",
                side_effect=["running", "stopped", "stopping", "stopped"],
            ),
            patch.object(provider, "cli") as cli,
        ):
            provider.stop(obj)
            self.assertIn("--exact", cli.call_args.args)
            provider.stop(obj)
            self.assertEqual(cli.call_count, 1)


if __name__ == "__main__":
    unittest.main()
