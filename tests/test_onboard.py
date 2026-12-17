"""Project adoption, trusted recipes and skill packaging never need cloud access."""

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from boat_fleet import fleet, onboard, provider, recovery


class Onboard(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "demo"
        self.repo.mkdir()
        self.enterContext(contextlib.chdir(self.repo))
        self.enterContext(
            patch.dict(os.environ, T3CODE_THREAD_ID="new-thread", FLEET_SESSION="")
        )
        self.enterContext(patch.object(provider, "STATE", self.root / "state"))
        self.enterContext(patch.object(fleet, "PROJECTS", self.root / "registry.json"))
        self.enterContext(
            patch.object(recovery, "IDENTITY", self.root / "identity.json")
        )
        self.enterContext(
            patch.object(provider, "cli", side_effect=AssertionError("No Boat access"))
        )
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "test@localhost")
        Path("AGENTS.md").write_text("# Existing rules\n")
        Path("skills-lock.json").write_text(
            '{"version":1,"skills":{"original":{"source":"local"}}}'
        )
        Path("t3.json").write_text(
            '{"iconPath":"app.svg","scripts":[{"name":"Check","command":"true"}]}'
        )
        self.git("add", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "first")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

    def git(self, *args):
        return subprocess.check_output(["git", *args]).decode().strip()

    def cmd(self, *args):
        with (
            patch.object(sys, "argv", ["fleet", *args]),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            fleet.main()
            return out.getvalue()

    def test_remote_registration_guidance_and_lock_are_portable_and_idempotent(self):
        self.cmd(
            "init", "--ttl", "600", "--private-package", "acme/widget=acme/private"
        )
        self.assertTrue(json.loads(self.cmd("context"))["remote"])
        self.assertEqual(fleet.project("demo")["ttl"], 600)
        self.assertEqual(
            fleet.project("demo")["private_packages"], {"acme/widget": "acme/private"}
        )
        text = Path("fleet.toml").read_text()
        self.assertNotIn(str(self.root), text)
        self.assertNotIn("acme", text)
        self.assertEqual(tomllib.loads(text)["ref"], "origin/main")
        self.assertIn("Existing rules", Path("AGENTS.md").read_text())
        self.assertEqual(Path("AGENTS.md").read_text().count(onboard.MARK), 1)
        lock = json.loads(Path("skills-lock.json").read_text())
        self.assertEqual(lock["skills"]["original"]["source"], "local")
        self.assertEqual(lock["skills"]["boat-fleet"]["source"], "iPwnPancakes/fleet")
        self.assertEqual(
            lock["skills"]["boat-fleet"]["computedHash"],
            onboard.skill_hash(onboard.skill_files()),
        )
        self.assertTrue(
            Path(".agents/skills/boat-fleet/references/runtime.md").is_file()
        )
        project = json.loads(Path("t3.json").read_text())
        self.assertEqual(project["iconPath"], "app.svg")
        self.assertEqual(project["scripts"][0], dict(name="Check", command="true"))
        self.assertEqual(len(project["scripts"]), 4)
        self.assertNotIn("defaultThreadEnvMode", project)
        self.assertFalse(any(i.get("runOnWorktreeCreate") for i in project["scripts"]))
        before = self.git("diff")
        self.cmd("init")
        self.assertEqual(before, self.git("diff"))
        fleet.PROJECTS.unlink()
        self.cmd("trust")
        self.assertNotIn("private_packages", fleet.project("demo"))
        self.assertEqual(fleet.project("demo")["ttl"], 600)

    def test_branch_setup_keeps_host_dirty_work_and_can_repeat_without_commits(self):
        Path("AGENTS.md").write_text("dirty host instructions")
        self.git("add", "AGENTS.md")
        Path("AGENTS.md").write_text("unstaged instructions")
        previous = (self.repo / ".git/index").read_bytes()
        args = ("init", "--branch", "fleet/setup")
        self.cmd(*args, "--dry-run")
        self.assertFalse(fleet.PROJECTS.exists())
        self.assertEqual(self.git("branch", "--list", "fleet/setup"), "")
        self.cmd(*args)
        head = self.git("rev-parse", "fleet/setup")
        self.assertEqual(
            self.git("rev-parse", "fleet/setup^"), self.git("rev-parse", "origin/main")
        )
        self.assertTrue(
            self.git("show", "fleet/setup:AGENTS.md").startswith("# Existing rules")
        )
        self.assertNotIn("dirty", self.git("show", "fleet/setup:AGENTS.md"))
        self.assertIn("Already prepared", self.cmd(*args))
        self.assertEqual(head, self.git("rev-parse", "fleet/setup"))
        self.assertEqual(previous, (self.repo / ".git/index").read_bytes())
        self.assertEqual(Path("AGENTS.md").read_text(), "unstaged instructions")
        self.assertFalse(Path("fleet.toml").exists())

    def test_host_only_keeps_project_untouched_and_installs_trusted_recipes(self):
        Path("pyproject.toml").write_text("[project]\n")
        Path("uv.lock").write_text("version = 1")
        self.git("add", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "uv")
        self.cmd("init", "--host-only", "--ref", "HEAD")
        self.assertEqual(self.git("status", "--short"), "")
        cfg = fleet.project("demo")
        self.assertEqual(cfg["recipe"], "uv")
        self.assertIn(b"sync --locked --all-groups", fleet.setup_script(cfg))
        self.assertNotIn("setup", cfg)

    def test_unknown_keys_paths_and_arbitrary_commands_are_never_trusted(self):
        base = 'version=1\nproject="demo"\nref="HEAD"\nprofile="shell"\n'
        for setting in (
            'setup="/tmp/run"',
            'repo="/tmp"',
            'recipe="../exec"',
            "ttl=7201",
            "ttl=false",
            'recipe="composer"\ncomposer_dir="../../other"',
            'private_packages={x="other"}',
        ):
            Path("fleet.toml").write_text(base + setting)
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                self.cmd("trust")
            self.assertFalse(fleet.PROJECTS.exists())

    def test_symlinked_skill_or_foreign_content_never_overwritten(self):
        (self.root / "outside").mkdir()
        Path(".agents").symlink_to(self.root / "outside", target_is_directory=True)
        with self.assertRaises(ValueError):
            self.cmd("init")
        self.assertFalse(Path("fleet.toml").exists())
        self.assertFalse(list((self.root / "outside").iterdir()))
        Path(".agents").unlink()
        skill = Path(".agents/skills/boat-fleet/SKILL.md")
        skill.parent.mkdir(parents=True)
        skill.write_text("custom")
        with self.assertRaisesRegex(ValueError, "differs"):
            self.cmd("init")
        self.assertEqual(skill.read_text(), "custom")

    def test_install_skill_preserves_user_instructions_and_detects_custom_edits(self):
        path = self.root / ".codex/AGENTS.md"
        path.parent.mkdir()
        path.write_text("User policies\n")
        with patch.object(Path, "home", return_value=self.root):
            self.cmd("install-skill", "--route")
            self.assertIn("Updated 0", self.cmd("install-skill", "--route"))
            self.assertTrue(path.read_text().startswith("User policies"))
            self.assertEqual(path.read_text().count(onboard.MARK), 1)
            skill = self.root / ".claude/skills/boat-fleet/SKILL.md"
            self.assertTrue(skill.is_file())
            skill.write_text("custom")
            with self.assertRaisesRegex(ValueError, "differs"):
                self.cmd("install-skill")
            self.assertEqual(skill.read_text(), "custom")

    def test_skill_digest_uses_byte_lengths_and_lf(self):
        expected = hashlib.sha256(b"SKILL.md\x004\x00a\n\xc3\xa9").hexdigest()
        self.assertEqual(onboard.skill_hash({"SKILL.md": "a\r\né".encode()}), expected)

    def test_private_package_url_must_match_host_permission(self):
        with patch.object(subprocess, "run") as proc:
            with self.assertRaises(ValueError):
                fleet.src.github_archive(
                    "acme/widget", "a" * 40, "https://example.org/unrelated"
                )
            proc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
