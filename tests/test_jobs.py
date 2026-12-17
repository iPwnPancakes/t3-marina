"""Thread-local background checks and nonblocking observation."""

import json
import os
import unittest
from unittest.mock import patch

import test_remote

from boat_fleet import fleet, provider


class Jobs(unittest.TestCase):
    git = test_remote.Remote.git
    output = test_remote.Remote.output
    cmd = test_remote.Remote.cmd
    task = test_remote.Remote.task
    send = test_remote.Remote.send

    def setUp(self):
        test_remote.Remote.setUp(self)
        self.cmd("up")
        self.row = {"pid": 1234, "startedAt": "2026-12-01T09:30:00Z", "success": True}
        self.state = dict(
            **self.row,
            running=True,
            known=True,
            status="running",
            stdout="first\nsecond\n",
            stderr="",
            exitCode=None,
        )
        self.query = provider.query

        def query(*args, **kwargs):
            if args[0] == "exec":
                self.assertEqual(args, ("exec", self.task()["id"], "--status", "1234"))
                return self.state
            return self.query(*args, **kwargs)

        self.enterContext(patch.object(provider, "query", side_effect=query))

    def launch(self):
        with patch.object(
            fleet, "runtime", return_value=json.dumps(self.row).encode()
        ) as run:
            result = self.cmd(
                "exec", "--detach", "--ttl", "900", "--", "mytool", "two words"
            )
            self.assertIn("1234", result)
            self.assertTrue(run.call_args.kwargs["detach"])
            self.assertEqual(run.call_args.args[-2:], ("mytool", "two words"))
            self.assertIn("870", run.call_args.args)
            self.assertEqual(self.task()["ttl"], 900)
            self.assertNotIn("mytool", json.dumps(self.task()))

    def test_job_protects_the_workspace_while_inspect_and_logs_are_nonblocking(self):
        self.launch()
        calls = self.root / "calls"
        offset = len(calls.read_text())
        with patch.object(
            provider, "lock", side_effect=AssertionError("must not block")
        ):
            self.assertIn("running", self.cmd("inspect"))
            self.assertIn("second", self.cmd("logs", "--lines", "1"))
            self.assertNotIn("first", self.cmd("logs", "--lines", "1"))
            with self.assertRaisesRegex(RuntimeError, "still running"):
                self.cmd("wait", "--timeout", "0")
        self.assertNotIn("extend", calls.read_text()[offset:])
        for args in (
            ("exec", "true"),
            ("exec", "--detach", "true"),
            ("down",),
            ("stop", self.task()["name"]),
            ("save", "-m", "premature"),
            ("run", self.task()["name"], "--", "true"),
            ("up",),
        ):
            with (
                self.subTest(args=args),
                self.assertRaisesRegex(RuntimeError, "running"),
            ):
                self.cmd(*args)
        self.assertEqual(provider.state(self.task()), "running")
        with (
            patch.dict(os.environ, T3CODE_THREAD_ID="other"),
            self.assertRaisesRegex(ValueError, "workspace"),
        ):
            self.cmd("logs")
        self.state.update(running=False, exitCode=0, status="exited")
        self.assertIn("second", self.cmd("wait"))
        self.assertEqual(self.cmd("exec", "cat", "message"), "initial")
        self.cmd("down")
        self.assertEqual(provider.state(self.task()), "stopped")

    def test_pending_job_blocks_publication_but_dry_runs_stay_local(self):
        self.send(b"work", "write", "message")
        self.cmd("save", "--branch", "fix/one", "-m", "Fix one")
        self.git("remote", "add", "origin", "https://github.com/acme/test.git")
        self.launch()
        for args in (("publish",), ("pr", "--draft")):
            with (
                self.subTest(args=args),
                patch.object(provider, "query", side_effect=AssertionError("network")),
            ):
                self.assertIn(self.task()["saved"], self.cmd(*args, "--dry-run"))
            with (
                patch.object(fleet.publish, "push", side_effect=AssertionError("push")),
                patch.object(
                    fleet.publish, "github", side_effect=AssertionError("api")
                ),
                self.assertRaisesRegex(RuntimeError, "running"),
            ):
                self.cmd(*args)
        self.state.update(running=False, exitCode=0, status="exited")
        with patch.object(fleet.publish, "push") as push:
            self.cmd("publish")
            push.assert_called_once()
        self.cmd("down")
        with (
            patch.object(provider, "query", side_effect=AssertionError("network")),
            patch.object(fleet.publish, "push") as push,
        ):
            self.cmd("publish")
            push.assert_called_once()

    def test_incomplete_status_cannot_report_a_passing_check(self):
        self.launch()
        self.state.update(running=False, exitCode=0, status="exited", success=False)
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            self.cmd("wait")
        self.state.update(success=True, timedOut=True)
        with self.assertRaises(provider.RemoteError):
            self.cmd("wait")

    def test_failure_propagates_and_lost_or_reused_pid_never_leaks_logs(self):
        self.launch()
        self.state.update(running=False, exitCode=17, status="exited")
        with self.assertRaises(provider.RemoteError) as failure:
            self.cmd("wait")
        self.assertEqual(failure.exception.status, 17)
        self.state.update(startedAt="unrelated", stdout="another job")
        with self.assertRaisesRegex(RuntimeError, "identity|unavailable"):
            self.cmd("logs")
        with self.assertRaisesRegex(RuntimeError, "identity|unavailable"):
            self.cmd("exec", "true")
        (self.root / self.task()["id"] / "state").write_text("stopped")
        self.assertIn("stopped", self.cmd("inspect"))
        with self.assertRaisesRegex(RuntimeError, "stopped|unavailable"):
            self.cmd("logs")
        self.assertEqual(provider.state(self.task()), "stopped")
        self.cmd("up")
        self.assertNotIn("job", self.task())

    def test_ambiguous_start_blocks_further_writes_and_never_repeats_command(self):
        with patch.object(fleet, "runtime", return_value=b"{}") as run:
            with self.assertRaisesRegex(RuntimeError, "confirm"):
                self.cmd("exec", "--detach", "--", "test-tool")
            self.assertEqual(run.call_count, 1)
        with self.assertRaisesRegex(RuntimeError, "confirm"):
            self.cmd("exec", "--", "true")

    def test_failed_warm_is_retried_before_the_next_command(self):
        self.cmd("down")
        original = fleet.runtime

        def failed(obj, action, *args, **kwargs):
            if action == "warm":
                raise provider.RemoteError(1)
            return original(obj, action, *args, **kwargs)

        with patch.object(fleet, "runtime", side_effect=failed):
            with self.assertRaises(provider.RemoteError):
                self.cmd("up")
            with self.assertRaises(provider.RemoteError):
                self.cmd("exec", "touch", "should-not-run")
        self.assertEqual(self.cmd("exec", "test", "!", "-f", "should-not-run"), "")
        self.assertFalse(self.task().get("needs_warm"))
