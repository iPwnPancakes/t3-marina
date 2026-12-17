"""Tests for restored templates, Android, private port forwarding and lease displays."""

import contextlib
import io
import subprocess
import tempfile
import time
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from t3_marina import bridge, cli
from t3_marina import provider as b


class Optimized(unittest.TestCase):
    def setUp(self):
        self.enter = contextlib.ExitStack()
        self.addCleanup(self.enter.close)
        root = Path(self.enter.enter_context(tempfile.TemporaryDirectory()))
        self.enter.enter_context(patch.object(b, "STATE", root))
        self.enter.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.base = {
            "name": "original",
            "id": "bx_original",
            "kind": "template",
            "profile": "sail",
            "project": "test",
            "rev": "a" * 40,
            "ready": True,
            "state": "stopped",
            "stopped": int(time.time()),
            "fingerprint": "b" * 64,
        }
        self.digest = self.base["fingerprint"]
        self.slot = cli.template_path("test", self.digest)
        self.args = Namespace(project="test", name="fast", ref=None)
        self.enter.enter_context(
            patch.object(
                cli,
                "project",
                side_effect=lambda _: {
                    "repo": "example",
                    "ref": "main",
                    "profile": self.base["profile"],
                },
            )
        )
        self.enter.enter_context(
            patch.object(cli.src, "resolve", return_value=self.base["rev"])
        )
        self.enter.enter_context(
            patch.object(cli, "fingerprint", return_value=self.digest)
        )

        def fork(obj, source, ttl):
            self.assertEqual(source, self.base["id"])
            self.assertEqual(ttl, b.DEFAULT_TTL)
            obj.update(id="bx_derived", state="running")
            b.save(obj)

        def stop(obj):
            self.assertEqual(obj["id"], "bx_derived")
            obj.update(state="stopped", stopped=int(time.time()))
            b.save(obj)

        self.fork = self.enter.enter_context(
            patch.object(b, "create", side_effect=fork)
        )
        self.stop = self.enter.enter_context(patch.object(b, "stop", side_effect=stop))
        self.execute = self.enter.enter_context(patch.object(b, "execute"))
        self.put = self.enter.enter_context(patch.object(b, "put"))
        self.runtime = self.enter.enter_context(patch.object(cli, "runtime"))
        self.enter.enter_context(patch.object(cli, "read_image_ids", return_value={}))
        self.enter.enter_context(patch.object(cli, "tools"))
        b.write_json(self.slot, self.base)

    def test_fast_fork_is_optional_and_never_replaces_or_mutates_the_full_image(self):
        cli.optimize(self.args)
        self.assertEqual(self.stop.call_count, 1)
        self.assertEqual(cli.template("test", self.digest)["id"], "bx_derived")
        self.assertEqual(cli.template("test", self.digest, standard=True), self.base)
        self.assertEqual(cli.cache_source("test", "sail"), self.base)
        self.assertTrue(self.put.call_args.args[1].name == "fast-sail.sh")
        self.assertEqual(self.runtime.call_args_list[0].args[1], "wait-images")
        self.assertEqual(self.runtime.call_args_list[1].args[1], "warm")
        for call in self.execute.call_args_list:
            self.assertEqual(call.args[0]["id"], "bx_derived")
        cli.optimize(self.args)
        self.assertEqual(self.fork.call_count, 1)
        self.assertEqual(self.stop.call_count, 1)

    def test_doctor_checks_boat_for_the_actual_stopped_disk(self):
        def status(rows):
            return cli.cache_status("test", self.digest, rows)

        self.assertIn("missing in this account", status({}))
        for fields, message in [
            ({"state": "stopped", "snapshotAvailable": True}, "original |"),
            ({"state": "stopped", "snapshotAvailable": False}, "no usable disk"),
            ({"state": "stopped", "dataExpiredAt": "2026-08-02"}, "no usable disk"),
            ({"state": "stopping"}, "wait for it to stop"),
        ]:
            self.assertIn(message, status({"bx_original": fields}))

    def test_optimizations_are_tied_to_the_exact_original_and_version(self):
        cli.optimize(self.args)
        with patch.object(cli, "fast_version", return_value="other"):
            self.assertEqual(cli.template("test", self.digest), self.base)
        updated = {**self.base, "id": "bx_new"}
        b.write_json(self.slot, updated)
        self.assertEqual(cli.template("test", self.digest), updated)
        b.write_json(self.slot, self.base)
        opt = cli.optimized(self.base)
        for bad in [{"state": "starting"}, {"ready": False}, {"stopped": 0}]:
            b.write_json(cli.fast_slot(self.base), {**opt, **bad})
            self.assertEqual(cli.template("test", self.digest), self.base)

    def test_failed_preparation_stops_only_the_unfinished_copy(self):
        self.runtime.side_effect = b.RemoteError(2)
        with self.assertRaises(b.RemoteError):
            cli.optimize(self.args)
        self.stop.assert_called_once()
        self.assertEqual(cli.template("test", self.digest), self.base)
        self.assertFalse(b.get("fast")["ready"])
        self.assertFalse(cli.fast_slot(self.base).exists())

    def test_metro_preparation_does_not_invoke_docker_or_boot_a_device(self):
        self.base["profile"] = "android"
        b.write_json(self.slot, self.base)
        cli.optimize(self.args)
        self.assertEqual(self.runtime.call_count, 1)
        self.assertEqual(self.runtime.call_args.args[1], "prime-metro")
        self.assertIn("metro_cache", cli.template("test", self.digest))
        self.assertNotIn("fast_sail", cli.template("test", self.digest))
        self.execute.assert_not_called()
        self.put.assert_not_called()

    def test_metro_cache_key_includes_api_target_but_excludes_dns(self):
        original = (cli.BASE / "node.sh").read_bytes()
        expected = cli.fast_version("android")
        self.assertIn(b"NODE_OPTIONS=--dns-result-order=ipv4first", original)
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(cli, "BASE", Path(tmp)),
        ):
            script = Path(tmp) / "node.sh"
            script.write_bytes(original.replace(b"ipv4first", b"verbatim"))
            self.assertEqual(expected, cli.fast_version("android"))
            script.write_bytes(
                original.replace(b"MARINA_METRO_ENV=", b"OTHER_METRO_ENV=")
            )
            self.assertNotEqual(expected, cli.fast_version("android"))

    def test_unsupported_profile_fails_before_start(self):
        self.base["profile"] = "node"
        with self.assertRaises(ValueError):
            cli.optimize(self.args)
        self.fork.assert_not_called()


class Images(unittest.TestCase):
    def test_only_exact_valid_ids_from_the_template_are_allowed(self):
        digest = "sha256:" + "a" * 64
        with patch.object(b, "execute", return_value=(digest + "\n").encode() * 3):
            images = cli.read_image_ids({"profile": "sail"})
        self.assertEqual(
            set(images), {"sail-8.4/app:latest", "mysql:8.4", "redis:alpine"}
        )
        for data in (
            {"other:tag": digest},
            {"redis:alpine": "latest"},
            {"mysql:8.4": digest + "\nhidden"},
        ):
            with self.assertRaises(ValueError):
                cli.image_environment({"images": data})
        fast = "sha256:" + "b" * 64
        with patch.object(b, "execute", return_value=(fast + "\n").encode()):
            actual = cli.read_image_ids(
                {"profile": "sail", "fast_sail": "optimized", "images": images}
            )
        self.assertEqual(
            actual,
            {
                "fleet-sail-8.4:cached": fast,
                "mysql:8.4": digest,
                "redis:alpine": digest,
            },
        )

    def test_matching_untagged_sail_image_is_repaired_without_pull(self):
        result = subprocess.run(
            [
                "bash",
                "-euc",
                """
            source "$1"
            MARINA_SAIL_ID="sha256:$(printf 'a%.0s' {1..64})"
            docker() {
                case "$1 $2" in
                    "image inspect")
                        if [[ $5 == "$IMAGE" ]]; then return 1; fi
                        printf '%s\\n' "$5"
                        ;;
                    "image tag") echo "tagged $3 as $4" ;;
                    *) echo "unexpected command"; exit 1 ;;
                esac
            }
            wait_image "$IMAGE"
        """,
                "_",
                str(cli.BASE / "sail.sh"),
            ],
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "tagged sha256:" + "a" * 64 + " as sail-8.4/app:latest", result.stdout
        )

    def test_existing_different_image_is_not_overwritten(self):
        result = subprocess.run(
            [
                "bash",
                "-euc",
                """
            source "$1"
            MARINA_MYSQL_ID="sha256:$(printf 'b%.0s' {1..64})"
            docker() {
                [[ $2 == inspect ]] || exit 2
                echo "sha256:$(printf 'a%.0s' {1..64})"
            }
            wait_image mysql:8.4
        """,
                "_",
                str(cli.BASE / "sail.sh"),
            ],
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Keeping it unchanged", result.stderr)


class Connections(unittest.TestCase):
    def test_disk_audit_includes_unregistered_folders_without_following_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "worktrees"
            worktree = root / "project" / "task"
            left = root / "project" / "left"
            single = root / "direct"
            for p in (worktree, left, single):
                p.mkdir(parents=True)
            for p in (worktree, single):
                (p / ".git").touch()
            (root / "linked").symlink_to(root / "project")
            (root / "project" / "linked").symlink_to(root / "unknown")
            self.assertEqual(cli.t3_folders(root), {single, worktree, left})
            data = "\n".join(
                "service-" + str(i) + "\t" + str(p)
                for i, p in enumerate(
                    (
                        worktree,
                        left,
                        root / "project" / "gone",
                        root / "project" / "linked",
                        root / "mounted" / "unknown",
                        root / ".." / "other",
                        Path(tmp) / "outside",
                    )
                )
            )
            with patch.object(
                cli.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, data),
            ) as docker:
                self.assertEqual(
                    cli.docker_orphans(root),
                    [("service-2", root / "project" / "gone")],
                )
                self.assertEqual(docker.call_args.args[0][:2], ["docker", "ps"])

    def test_missing_pnpm_store_file_gets_one_same_vm_retry_only(self):
        obj = {"profile": "android", "id": "bx_one", "cache_source": "bx_base"}
        with (
            patch.object(cli, "runtime", side_effect=[b.RemoteError(1), None]) as run,
            patch.object(b, "execute", return_value=b"retry\n"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cli.prepare_runtime(obj)
            self.assertEqual(run.call_count, 2)
            self.assertTrue(all(c.args == (obj, "prepare") for c in run.call_args_list))
        with (
            patch.object(cli, "runtime", side_effect=b.RemoteError(1)) as run,
            patch.object(b, "execute", return_value=b"retry\n"),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(b.RemoteError),
        ):
            cli.prepare_runtime(obj)
        self.assertEqual(run.call_count, 2)
        for data, result in [
            (obj, b""),
            ({**obj, "profile": "sail"}, b"retry"),
            ({"profile": "android"}, b"retry"),
        ]:
            with (
                patch.object(cli, "runtime", side_effect=b.RemoteError(1)) as run,
                patch.object(b, "execute", return_value=result),
                self.assertRaises(b.RemoteError),
            ):
                cli.prepare_runtime(data)
            self.assertEqual(run.call_count, 1)

    def test_live_and_stopped_task_status(self):
        self.assertEqual(
            cli.lifecycle(
                {"state": "idle", "archiveAfter": "2026-12-25T12:34:00.000Z"}
            ),
            "idle · stops 12:34 UTC",
        )
        self.assertIn(
            "snapshot unavailable",
            cli.lifecycle({"state": "stopped", "snapshotAvailable": False}),
        )
        self.assertIn(
            "past guaranteed",
            cli.lifecycle(
                {"state": "stopped", "stoppedAt": "2001-01-01T00:00:00.000Z"}
            ),
        )
        self.assertEqual(
            cli.lifecycle({"state": "stopped", "dataExpiredAt": "2026-12-10"}),
            "disk expired",
        )

    def test_only_explicit_loopback_tunnels_and_process_groups(self):
        import os

        for reverse in [False, True]:
            with (
                patch.object(bridge.subprocess, "Popen") as popen,
                patch.object(os, "killpg") as terminate,
            ):
                proc = popen.return_value
                proc.poll.return_value = None
                proc.pid = 1234
                with (
                    self.assertRaises(KeyboardInterrupt),
                    bridge.tunnel({"id": "bx_test"}, 8181, 40001, reverse),
                ):
                    raise KeyboardInterrupt
                args = popen.call_args.args[0]
                self.assertEqual(args[args.index("--local") + 1], "8181")
                self.assertEqual(args[args.index("--remote") + 1], "40001")
                self.assertEqual(args[args.index("--bind") + 1], "127.0.0.1")
                self.assertEqual("--reverse" in args, reverse)
                self.assertTrue(popen.call_args.kwargs["start_new_session"])
                self.assertIs(popen.call_args.kwargs["env"], b.ENV)
                terminate.assert_called_once_with(1234, bridge.signal.SIGTERM)

    def test_unsupported_device_or_api_pair_cannot_start_any_machine(self):
        with (
            patch.object(b, "get", return_value={"profile": "node"}),
            patch.object(cli, "activate") as start,
        ):
            with self.assertRaises(ValueError):
                cli.device_panel(Namespace(name="test"))
            with self.assertRaises(ValueError):
                cli.mobile_api(Namespace(android="a", sail="b"))
            start.assert_not_called()

    def test_device_panel_exposes_host_then_prepares_metro_and_installs_on_connection(
        self,
    ):
        from t3_marina import device

        obj = {"name": "android", "profile": "android", "id": "bx_android"}
        calls = []

        def install(remote, callback):
            calls.append("host")
            callback()

        with (
            tempfile.TemporaryDirectory() as state,
            patch.object(b, "STATE", Path(state)),
            patch.object(b, "get", return_value=obj),
            patch.object(
                cli, "activate", side_effect=lambda _: calls.append("activate")
            ),
            patch.object(
                cli,
                "runtime",
                side_effect=lambda obj, action, **kw: calls.append(action),
            ),
            patch.object(device, "connect", side_effect=install),
        ):
            cli.device_panel(Namespace(name="android"))
        self.assertEqual(calls, ["activate", "host", "frontend", "install"])

    def test_local_metro_refuses_unrecognized_api_target(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "metro.pid").write_text("0")
            result = subprocess.run(
                [
                    "bash",
                    "-ec",
                    'ROOT="$1"; APP="$1"; source "$2"; ! local_metro',
                    "_",
                    root,
                    str(cli.BASE / "node.sh"),
                ],
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
