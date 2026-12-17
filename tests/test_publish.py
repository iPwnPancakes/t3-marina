"""Publish pinned Marina commits without ever checking out the branch."""

import json
import os
import subprocess
import unittest
from unittest.mock import patch

import test_remote

from t3_marina import publish


class Publish(unittest.TestCase):
    git = test_remote.Remote.git
    output = test_remote.Remote.output
    cmd = test_remote.Remote.cmd
    task = test_remote.Remote.task
    send = test_remote.Remote.send

    def setUp(self):
        test_remote.Remote.setUp(self)
        self.origin = self.root / "origin.git"
        self.git("init", "--bare", "-q", "-b", "main", str(self.origin))
        self.git("remote", "add", "origin", str(self.origin))
        self.git("push", "-q", "origin", "main")
        self.body = self.root / "body.md"
        self.body.write_text("## Evidence\n\nTests passed.\n\nCloses #7\n")
        self.args = ["pr", "--draft", "--body-file", str(self.body)]
        self.branch = "fix/one"
        self.ref = "refs/heads/" + self.branch
        self.send(b"saved", "write", "message")
        self.cmd("save", "--branch", self.branch, "-m", "[GH-7] Fix one")
        self.sha = self.task()["saved"]
        self.cmd("down")
        self.calls = (self.root / "calls").read_bytes()

    def remote_tip(self):
        return self.output("ls-remote", "origin", self.ref).split("\t")[0]

    def test_publish_exact_saved_tip_from_stopped_task_in_dirty_checkout(self):
        (self.repo / "message").write_text("staged")
        self.git("add", "message")
        (self.repo / "message").write_text("dirty")
        index = (self.repo / ".git/index").read_bytes()
        self.git("tag", "-a", "unrelated", self.sha, "-m", "unrelated")
        self.git("config", "push.followTags", "true")
        with patch.dict(os.environ, GIT_INDEX_FILE=str(self.root / "other-index")):
            self.assertIn(self.sha, self.cmd("publish", "--dry-run"))
            self.assertEqual(self.remote_tip(), "")
            self.assertIn(self.sha, self.cmd("publish"))
        self.assertEqual(self.remote_tip(), self.sha)
        self.assertEqual(self.output("ls-remote", "--tags", "origin"), "")
        self.assertEqual(self.output("branch", "--show-current"), "main")
        self.assertEqual((self.repo / ".git/index").read_bytes(), index)
        self.assertEqual((self.repo / "message").read_text(), "dirty")
        self.assertEqual(self.output("worktree", "list").count("\n"), 0)
        self.assertEqual((self.root / "calls").read_bytes(), self.calls)
        self.cmd("publish")
        self.send(b"second", "write", "message")
        self.cmd("save", "-m", "Follow-up")
        self.cmd("publish")
        self.assertEqual(self.remote_tip(), self.task()["saved"])
        self.assertNotEqual(self.remote_tip(), self.sha)

    def test_moved_branch_unbound_session_and_default_destination_are_blocked(self):
        with (
            patch.dict(os.environ, T3CODE_THREAD_ID="someone-else"),
            self.assertRaises(ValueError),
        ):
            self.cmd("publish")
        self.git("update-ref", self.ref, self.base)
        with self.assertRaisesRegex(ValueError, "moved"):
            self.cmd("publish")
        self.git("update-ref", self.ref, self.sha)
        self.git("--git-dir=" + str(self.origin), "symbolic-ref", "HEAD", self.ref)
        self.git("push", "-q", "origin", self.base + ":" + self.ref)
        with self.assertRaisesRegex(ValueError, "default"):
            self.cmd("publish")
        self.assertEqual(self.remote_tip(), self.base)

    def test_never_replaces_an_unrelated_branch_or_bypasses_push_hooks(self):
        hook = self.repo / ".git/hooks/pre-push"
        hook.write_text("#!/bin/sh\nexit 9\n")
        hook.chmod(0o700)
        with self.assertRaises((RuntimeError, subprocess.CalledProcessError)):
            self.cmd("publish")
        self.assertEqual(self.remote_tip(), "")
        hook.unlink()
        self.git("commit", "--allow-empty", "-qm", "another developer")
        self.git("push", "-q", "origin", "HEAD:" + self.ref)
        with self.assertRaisesRegex(ValueError, "origin"):
            self.cmd("publish")
        self.assertEqual(self.remote_tip(), self.output("rev-parse", "HEAD"))

    def test_invalid_input_never_pushes(self):
        for args in (
            self.args,
            ["pr", "--body-file", "-"],
            ["pr", "--body-file", "missing"],
        ):
            with self.assertRaises((ValueError, OSError)):
                self.cmd(*args)
        self.git(
            "remote", "set-url", "--push", "origin", "https://github.com/other/repo"
        )
        with self.assertRaisesRegex(ValueError, "origin"):
            self.cmd("publish")
        self.assertEqual(self.remote_tip(), "")
        self.git("remote", "set-url", "origin", "https://github.com/other/repo")
        with patch.object(publish, "github", side_effect=AssertionError("no network")):
            self.assertIn("other/repo", self.cmd(*self.args, "--dry-run"))
            self.body.write_text("")
            with self.assertRaisesRegex(ValueError, "body"):
                self.cmd(*self.args)
            self.body.write_text("-----BEGIN " + "PRIVATE KEY-----")
            with self.assertRaisesRegex(ValueError, "credential"):
                self.cmd(*self.args)

    def test_draft_respects_lowercase_root_template_in_saved_branch(self):
        self.send(b"## Evidence", "write", "--new", "pull_request_template.md")
        self.cmd("save", "-m", "Add a template")
        self.git("remote", "set-url", "origin", "https://github.com/acme/test.git")
        with self.assertRaisesRegex(ValueError, "body-file"):
            self.cmd("pr", "--draft", "--dry-run")
        self.assertIn("acme/test", self.cmd(*self.args, "--dry-run"))

    def test_create_and_retry_verify_exact_repo_base_head_and_body(self):
        calls = []
        url = "https://github.com/acme/test/pull/42"
        current = []

        def github(repo, path, payload=None):
            calls.append((path, payload))
            if payload:
                self.assertEqual(self.remote_tip(), self.sha)
                self.assertEqual(
                    payload,
                    {
                        "title": "[GH-7] Fix one",
                        "body": self.body.read_text(),
                        "head": self.branch,
                        "base": "main",
                        "draft": True,
                    },
                )
                current.append(
                    {
                        "number": 42,
                        "state": "open",
                        "html_url": url,
                        "head": {
                            "ref": self.branch,
                            "sha": self.sha,
                            "repo": {"full_name": "acme/test"},
                        },
                        "base": {"ref": "main", "repo": {"full_name": "acme/test"}},
                        **{k: payload[k] for k in ("title", "body", "draft")},
                    }
                )
                return current[0]
            if path.endswith("/42"):
                return current[0]
            return list(current)

        with (
            patch.object(publish, "github_repo", return_value="acme/test"),
            patch.object(publish, "github", side_effect=github),
        ):
            self.assertIn(url, self.cmd(*self.args))
            self.assertIn(url, self.cmd(*self.args))
            self.assertEqual(len([p for _, p in calls if p]), 1)
            self.assertTrue(any(p.endswith("/42") for p, _ in calls))
            current[0]["head"]["sha"] = self.base
            with self.assertRaisesRegex(ValueError, "SHA"):
                self.cmd(*self.args)
            current[0]["head"]["sha"] = self.sha
            current[0]["base"]["ref"] = "different"
            with self.assertRaisesRegex(ValueError, "base"):
                self.cmd(*self.args)
        self.assertEqual((self.root / "calls").read_bytes(), self.calls)

    def test_issue_conventions_and_draft_defaults_through_gh_shim(self):
        script = self.root / "gh"
        script.write_text(r"""#!/usr/bin/python3
import json, os, sys
from pathlib import Path
store = Path(__file__).with_suffix(".json")
assert sys.argv[1:4] == ["api", "--hostname", "github.com"]
path = sys.argv[4]
if path.endswith("/issues/7"):
    print(json.dumps(dict(number=7)))
elif path.endswith("/pulls"):
    assert sys.argv[5:] == ["--method", "POST", "--input", "-"]
    payload = json.load(sys.stdin)
    def side(branch):
        return dict(ref=branch, repo=dict(full_name="acme/test"))
    pr = dict(payload, state="open", number=8, html_url="https://github.com/acme/test/pull/8")
    pr.update(head=dict(side(payload["head"]),sha=os.environ["TEST_SHA"]),base=side(payload["base"]))
    store.write_text(json.dumps(pr))
    print(store.read_text())
elif path.endswith("/8"):
    print(store.read_text())
else:
    assert "?state=open&head=acme%3Afix%2Fone" in path
    print("[]")
""")
        script.chmod(0o700)
        with (
            patch.object(publish, "github_repo", return_value="acme/test"),
            patch.dict(
                os.environ,
                PATH=str(self.root) + ":" + os.environ["PATH"],
                TEST_SHA=self.sha,
            ),
        ):
            with self.assertRaisesRegex(ValueError, "prefix"):
                self.cmd(*self.args, "--issue", "GH-19")
            self.assertEqual(self.remote_tip(), "")
            self.assertIn(
                "PR_URL=https://github.com/acme/test/pull/8",
                self.cmd("pr", "--draft", "--issue", "GH-7"),
            )
        posted = json.loads(script.with_suffix(".json").read_text())
        self.assertEqual(posted["title"], "[GH-7] Fix one")
        self.assertTrue(posted["draft"])
        self.assertTrue(posted["body"].endswith("Closes #7\n"))
        self.assertEqual(
            publish.issue_fields("#7", "Fix one", posted["body"]),
            (posted["title"], posted["body"]),
        )
        self.assertEqual(
            publish.issue_fields("DEV-7", "Fix one", "text"),
            ("[DEV-7] Fix one", "text\n\nCloses DEV-7\n"),
        )

    def test_refuse_ambiguous_or_other_github_names(self):
        for remote in (
            "git@github.com:acme/app.git",
            "ssh://git@github.com/acme/app",
            "https://github.com/acme/app.git",
        ):
            self.assertEqual(publish.github_repo(remote), "acme/app")
        for remote in (
            "https://secret@github.com/acme/app.git",
            "https://github.com.invalid/acme/app",
            "https://github.com/acme/../another",
        ):
            with self.assertRaises(ValueError):
                publish.github_repo(remote)


if __name__ == "__main__":
    unittest.main()
