"""Thread isolation and Git recovery against an actual local Git repository."""

import base64
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_session

from t3_marina import cli, provider, recovery


class Remote(unittest.TestCase):
    git = test_session.Session.git
    cmd = test_session.Session.cmd

    def setUp(self):
        test_session.Session.setUp(self)
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@localhost")
        self.base = self.output("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        cfg = cli.projects()
        cfg["local"].update(remote=True, ref="origin/main")
        provider.write_json(cli.PROJECTS, cfg)
        self.enterContext(
            patch.dict(os.environ, T3CODE_THREAD_ID="alpha", MARINA_SESSION="")
        )
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(
            patch.object(recovery, "IDENTITY", self.root / "identity.json")
        )

    def output(self, *args):
        return subprocess.check_output(["git", *args]).decode().strip()

    def send(self, data, *args):
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(data))):
            return self.cmd(*args)

    def task(self):
        return provider.get(self.cmd("here"), "task")

    def test_threads_are_isolated_and_ignore_dirty_host_across_restarts(self):
        (self.repo / "message").write_text("private local edit")
        (self.repo / "package.json").write_text("unstaged runtime dependency")
        self.git("add", "package.json")
        self.assertTrue(json.loads(self.cmd("context"))["remote"])
        self.assertFalse((self.root / "calls").exists())
        self.assertEqual(self.cmd("exec", "cat", "message"), "initial")
        first = self.task()
        self.send(b"one\n", "write", "message")
        with patch.dict(os.environ, T3CODE_THREAD_ID="beta"):
            self.assertNotEqual(self.cmd("here"), first["name"])
            self.assertEqual(self.cmd("exec", "cat", "message"), "initial")
            self.assertNotEqual(first["id"], self.task()["id"])
            self.assertEqual(self.cmd("status"), "")
            self.cmd("down")
        self.assertEqual(self.cmd("exec", "--", "cat", "message"), "one")
        self.cmd("down")
        self.assertEqual(self.cmd("exec", "cat", "message"), "one")
        self.assertEqual((self.repo / "message").read_text(), "private local edit")
        self.assertEqual(
            self.output("show", ":package.json"), "unstaged runtime dependency"
        )
        self.assertEqual((self.root / "calls").read_text().splitlines().count("new"), 1)

    def test_save_includes_new_files_modes_deletion_and_binary_but_preserves_index(
        self,
    ):
        (self.repo / "message").write_text("staged")
        self.git("add", "message")
        (self.repo / "message").write_text("unstaged")
        before = (self.repo / ".git/index").read_bytes()
        self.send(b"\x00binary\xff", "write", "--new", "dir/a b")
        with self.assertRaises(provider.RemoteError):
            self.send(b"overwrite", "write", "--new", "dir/a b")
        self.cmd("exec", "--", "bash", "-c", "chmod +x 'dir/a b' && rm message")
        self.assertIn("D\tmessage", self.cmd("status"))
        self.assertIn("GIT binary patch", self.cmd("diff"))
        self.cmd("save", "--branch", "work/one", "-m", "first")
        self.assertEqual(self.output("rev-parse", "work/one^"), self.base)
        self.assertEqual(self.output("show", "work/one:.env"), "not-for-upload")
        self.assertEqual(self.output("ls-tree", "work/one", "message"), "")
        self.assertIn("100755", self.output("ls-tree", "work/one", "dir/a b"))
        self.assertEqual(
            subprocess.check_output(["git", "show", "work/one:dir/a b"]),
            b"\x00binary\xff",
        )
        self.assertEqual(self.cmd("status"), "")
        self.assertIn("D\tmessage", self.cmd("status", "--base"))
        self.assertIn("No new changes", self.cmd("save", "-m", "no-op"))
        self.send(b"restored\n", "write", "message")
        self.cmd("save", "-m", "second")
        self.assertEqual(self.output("show", "work/one:message"), "restored")
        self.assertEqual(self.output("rev-parse", "work/one^^"), self.base)
        self.assertEqual((self.repo / ".git/index").read_bytes(), before)
        self.assertEqual(self.output("show", ":message"), "staged")
        self.assertEqual((self.repo / "message").read_text(), "unstaged")
        self.assertEqual(self.output("branch", "--show-current"), "main")
        self.assertEqual(
            self.output("worktree", "list", "--porcelain").count("worktree "), 1
        )

    def test_recovery_after_upgrade_preserves_and_continues_prior_checkpoints(self):
        obj = {
            "id": "bx_example",
            "name": "example",
            "target": self.base,
            "session": "test",
        }
        (self.repo / "message").write_text("old work")
        self.git("add", "message")
        tree = self.output("write-tree")
        old = recovery.commit(self.repo, tree, self.base, "old", backup=True)
        legacy = "refs/fleet/checkpoints/bx_example"
        self.git("update-ref", legacy, old)
        with contextlib.redirect_stdout(io.StringIO()):
            recovery.recover(obj, self.repo, "before")
        self.assertEqual(self.output("show", "before:message"), "old work")
        recovery.checkpoint(obj, self.repo, recovery.tree_of(self.repo, self.base))
        with contextlib.redirect_stdout(io.StringIO()):
            recovery.recover(obj, self.repo, "after")
        self.assertEqual(self.output("rev-parse", "after^"), old)
        self.assertEqual(self.output("show", "after:message"), "initial")
        self.assertEqual(self.output("rev-parse", legacy), old)
        self.assertFalse((self.root / "calls").exists())

    def test_apply_and_offline_recovery_on_stop(self):
        self.send(b"initial\n", "write", "message")
        diff = b"--- a/message\n+++ b/message\n@@ -1 +1 @@\n-initial\n+checkpoint\n"
        self.send(diff, "apply")
        self.assertIn("+checkpoint", self.cmd("diff"))
        self.cmd("down")
        calls = (self.root / "calls").read_bytes()
        self.cmd("recover", "rescued")
        self.assertEqual(self.output("show", "rescued:message"), "checkpoint")
        self.assertEqual((self.root / "calls").read_bytes(), calls)
        self.assertEqual(self.output("show", "HEAD:message"), "initial")

    def test_save_blocks_existing_moved_checked_out_and_protected_branches(self):
        self.send(b"first", "write", "message")
        self.git("branch", "occupied")
        for branch in ("main", "master", "-bad", "occupied", "refs/../x"):
            with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                self.cmd("save", "--branch=" + branch, "-m", "blocked")
        self.cmd("save", "--branch", "own", "-m", "first")
        self.send(b"second", "write", "message")
        self.git("switch", "-q", "own")
        with self.assertRaisesRegex(ValueError, "checked out"):
            self.cmd("save", "-m", "changed")
        self.git("switch", "-q", "main")
        self.git("update-ref", "refs/heads/own", self.base)
        with self.assertRaisesRegex(ValueError, "moved"):
            self.cmd("save", "-m", "changed")
        self.assertEqual(self.output("rev-parse", "own"), self.base)

    def test_reused_template_is_anchored_to_pinned_commit_and_keeps_its_base(self):
        self.cmd("prepare", "local", "--name", "base")
        (self.repo / "other").write_text("second")
        self.git("add", "other")
        self.git("commit", "-qm", "second")
        self.cmd("up", "--ref", "HEAD")
        self.assertEqual(self.cmd("status"), "")
        self.assertEqual(self.cmd("exec", "git", "status", "--short"), "")
        self.assertEqual(self.cmd("exec", "cat", "other"), "second")
        with self.assertRaisesRegex(ValueError, "different base"):
            self.cmd("up", "--ref", "origin/main")
        self.cmd(
            "exec",
            "bash",
            "-c",
            "echo third > other; git add other; git -c user.name=T -c user.email=t@localhost commit -qm remote",
        )
        self.cmd("save", "-m", "new changes")
        branch = self.task()["branch"]
        self.assertEqual(self.output("show", branch + ":other"), "third")
        self.assertEqual(
            self.output("rev-parse", branch + "^"), self.output("rev-parse", "HEAD")
        )
        self.assertEqual((self.root / "calls").read_text().splitlines().count("new"), 1)

    def test_rejects_protected_upload_before_starting_and_refuses_symlinks(self):
        for path in (
            ".env",
            "dir/../name",
            "/etc/passwd",
            ".git/config",
            "vendor/a",
            "a/.ssh/id_rsa",
        ):
            with self.assertRaises(ValueError):
                self.send(b"test", "write", path)
        with self.assertRaises(ValueError):
            self.send(b"-----BEGIN " + b"PRIVATE KEY-----", "write", "code")
        with self.assertRaises(ValueError):
            self.send(b"--- /dev/null\n+++ b/.env\n@@ -0,0 +1 @@\n+fake\n", "apply")
        self.assertFalse((self.root / "calls").exists())
        self.cmd("exec", "ln", "-s", "..", "redirect")
        with self.assertRaises(provider.RemoteError):
            self.send(b"test", "write", "redirect/out")
        with self.assertRaises(provider.RemoteError):
            self.cmd("save", "-m", "bad")
        with self.assertRaises(provider.RemoteError):
            self.cmd("down")
        self.assertEqual(provider.state(self.task()), "stopped")

    def test_no_fallback_to_shared_checkout_without_thread_id(self):
        with patch.dict(os.environ, T3CODE_THREAD_ID=""):
            with self.assertRaisesRegex(ValueError, "session"):
                self.cmd("up")
            self.assertIn("-t-", self.cmd("--session", "standalone", "here"))
        self.assertFalse((self.root / "calls").exists())

    def test_untrusted_snapshot_rejects_stale_or_dangerous_inputs(self):
        def add(path):
            return [path, "000000", recovery.ZERO, "100644", ""]

        oid = self.output("rev-parse", "HEAD:message")
        secret = base64.b64encode(b"-----BEGIN " + b"PRIVATE KEY-----").decode()
        for changes in (
            [add("message")],
            [add(".git/HEAD")],
            [add("a/../../b")],
            [add(".env")],
            [add("a"), add("a")],
            [add("message/other")],
            [add(".env/other")],
            [add("A\nb")],
            [add("sub//file")],
            [add("dir/.git/config")],
            [["message", "100644", oid, "120000", ""]],
            [["message", "100644", oid, "100644", secret]],
            [["message", "100644", "f" * 40, "000000", ""]],
            [["delete", "000000", recovery.ZERO, "000000", ""]],
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                recovery.tree(self.repo, self.base, changes)
        self.assertEqual(self.output("status", "--short"), "")
        self.assertEqual(self.output("rev-parse", "HEAD"), self.base)


if __name__ == "__main__":
    unittest.main()
