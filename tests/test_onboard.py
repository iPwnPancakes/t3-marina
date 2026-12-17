"""Project adoption, trusted recipes and skill packaging never need cloud access."""

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from t3_marina import bundle, cli, local, onboard, provider, recovery


class Onboard(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "demo"
        self.repo.mkdir()
        self.enterContext(contextlib.chdir(self.repo))
        self.enterContext(
            patch.dict(os.environ, T3CODE_THREAD_ID="new-thread", MARINA_SESSION="")
        )
        self.enterContext(patch.object(provider, "STATE", self.root / "state"))
        self.enterContext(patch.object(local, "ROOT", self.root / "guides"))
        self.enterContext(patch.object(cli, "PROJECTS", self.root / "registry.json"))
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
            patch.object(sys, "argv", ["marina", *args]),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            cli.main()
            return out.getvalue()

    def test_default_init_keeps_only_ignore_rule_in_git_and_preserves_personal_files(
        self,
    ):
        args = ("init", "--ttl", "600", "--private-package", "vendor/lib=org/lib")
        before = Path("AGENTS.md").read_bytes()
        preview = self.cmd(*args, "--dry-run")
        for name in (".gitignore", ".marina/AGENTS.md", ".marina/runtime.toml"):
            self.assertIn(name, preview)
            self.assertFalse(Path(name).exists())
        self.assertFalse(cli.PROJECTS.exists())
        self.assertFalse(provider.STATE.exists())
        self.cmd(*args)
        self.assertEqual(self.git("status", "--porcelain"), "?? .gitignore")
        self.assertEqual(Path(".gitignore").read_bytes(), b"/.marina/\n")
        self.assertEqual(Path("AGENTS.md").read_bytes(), before)
        self.assertFalse(Path("marina.toml").exists())
        self.assertFalse(Path(".agents").exists())
        guide = self.repo / ".marina/AGENTS.md"
        runtime = self.repo / ".marina/runtime.toml"
        self.assertEqual(guide.parent.stat().st_mode & 0o777, 0o700)
        for file in (guide, runtime):
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.git("check-ignore", str(file)), str(file))
        self.assertEqual(self.cmd("guide", "--path").strip(), str(guide))
        self.assertEqual(json.loads(self.cmd("context"))["guide"], str(guide))
        self.assertEqual(local.options("demo", cli.project("demo")), {})
        guide.write_text("private note\n")
        runtime.write_text("# private comment\n")
        self.cmd("init")
        self.assertEqual(self.cmd("guide"), "private note\n")
        self.assertEqual(runtime.read_text(), "# private comment\n")
        self.assertEqual(cli.project("demo")["ttl"], 600)
        self.assertEqual(
            cli.project("demo")["private_packages"], {"vendor/lib": "org/lib"}
        )
        self.git("add", ".")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), ".gitignore")
        self.assertEqual(self.git("show", ":.gitignore"), "/.marina/")

    def test_local_init_migrates_only_missing_files_from_matching_host_settings(self):
        self.cmd("init", "--host-only", "--profile", "android")
        old = local.ROOT / "demo"
        old.mkdir(parents=True)
        (old / "AGENTS.md").write_text("personal guide\n")
        (old / "runtime.toml").write_text('[android.env]\nEXPO_PUBLIC_APP="old"\n')
        before = cli.fast_version("android", "demo")
        self.assertEqual(self.cmd("guide"), "personal guide\n")
        Path(".marina").mkdir()
        Path(".marina/AGENTS.md").write_text("edited earlier\n")
        self.cmd("init")
        self.assertEqual(self.cmd("guide"), "edited earlier\n")
        self.assertEqual((old / "AGENTS.md").read_text(), "personal guide\n")
        runtime = Path(".marina/runtime.toml")
        self.assertEqual(runtime.read_bytes(), (old / "runtime.toml").read_bytes())
        self.assertEqual(cli.fast_version("android", "demo"), before)
        runtime.write_text('[android.env]\nEXPO_PUBLIC_APP="new"\n')
        self.assertNotEqual(cli.fast_version("android", "demo"), before)
        self.assertEqual(
            local.options("demo", cli.project("demo"))["MARINA_ANDROID_ENV"],
            "EXPO_PUBLIC_APP=new",
        )
        self.cmd("init", "--host-only")
        self.assertEqual(self.cmd("guide"), "personal guide\n")
        self.assertEqual(cli.fast_version("android", "demo"), before)
        self.cmd("init")
        self.assertIn('="new"', runtime.read_text())

    def test_ignore_rule_is_idempotent_with_crlf_no_final_newline_and_existing_rules(
        self,
    ):
        path = Path(".gitignore")
        for old, expected in (
            (b"# previous\n*.log", b"# previous\n*.log\n/.marina/\n"),
            (b"file\r\n", b"file\r\n/.marina/\r\n"),
            (b".marina/\nother\n", b".marina/\nother\n"),
            (b"/.marina/\n!/.marina/\n", b"/.marina/\n!/.marina/\n/.marina/\n"),
        ):
            path.write_bytes(old)
            self.cmd("init")
            self.cmd("init")
            self.assertEqual(path.read_bytes(), expected)

    def test_migrates_matching_host_notes_without_changing_warm_cache_or_originals(
        self,
    ):
        self.cmd("init", "--host-only", "--profile", "sail")
        old = local.ROOT / "demo"
        old.mkdir(parents=True)
        (old / "AGENTS.md").write_text("private contents\n")
        (old / "runtime.toml").write_text('[sail]\ncompose=["local.yaml"]\n')
        digest = cli.fingerprint(cli.project("demo"), "HEAD", "demo")
        preview = self.cmd("init", "--dry-run")
        self.assertNotIn("private contents", preview)
        self.assertFalse(Path(".marina").exists())
        self.assertNotIn("checkout_settings", cli.project("demo"))
        self.cmd("init")
        for path in old.iterdir():
            self.assertEqual(
                path.read_bytes(), (Path(".marina") / path.name).read_bytes()
            )
        self.assertEqual(cli.fingerprint(cli.project("demo"), "HEAD", "demo"), digest)
        Path(".marina/AGENTS.md").write_text("edited\n")
        self.assertEqual(cli.fingerprint(cli.project("demo"), "HEAD", "demo"), digest)
        self.assertEqual((old / "AGENTS.md").read_text(), "private contents\n")
        self.cmd("init", "--branch", "marina/ignore")
        self.assertEqual(self.cmd("guide"), "edited\n")
        self.assertNotIn(
            ".marina/", self.git("ls-tree", "-r", "--name-only", "marina/ignore")
        )

    def test_unregistered_project_never_imports_host_files_by_name_alone(self):
        old = local.ROOT / "demo"
        old.mkdir(parents=True)
        (old / "AGENTS.md").write_text("other project\n")
        (old / "runtime.toml").write_text("wrong = true\n")
        self.cmd("init")
        self.assertEqual(self.cmd("guide"), "# demo development\n")
        self.assertEqual(local.options("demo", cli.project("demo")), {})

    def test_reinit_keeps_approved_settings_until_the_manifest_is_trusted_again(self):
        self.cmd("init", "--portable", "--ttl", "900")
        path = Path("marina.toml")
        path.write_text(path.read_text().replace("ttl = 900", "ttl = 600"))
        self.cmd("init")
        self.assertEqual(cli.project("demo")["ttl"], 900)
        self.assertIn("ttl = 600", path.read_text())
        with self.assertRaisesRegex(ValueError, "marina trust"):
            self.cmd("init", "--portable")
        self.cmd("trust")
        self.assertEqual(cli.project("demo")["ttl"], 600)
        self.assertTrue(cli.project("demo")["checkout_settings"])

    def test_local_init_retains_host_approved_provisioning_without_exporting_it(self):
        script = self.root / "custom.sh"
        script.write_text("#!/bin/bash\ntrue\n")
        self.cmd(
            "register",
            "demo",
            str(self.repo),
            "--profile",
            "shell",
            "--ref",
            "HEAD",
            "--setup",
            str(script),
        )
        self.cmd("init")
        cfg = cli.project("demo")
        self.assertEqual(cfg["setup"], str(script))
        self.assertTrue(cfg["remote"])
        self.assertTrue(cfg["checkout_settings"])
        self.assertFalse(Path("marina.toml").exists())
        with self.assertRaisesRegex(ValueError, "host-only"):
            self.cmd("init", "--portable")

    def test_trust_preserves_an_explicit_opt_in_but_never_enables_it(self):
        self.cmd("init", "--portable")
        Path(".marina/AGENTS.md").write_text("edited\n")
        self.cmd("trust")
        self.assertEqual(self.cmd("guide"), "edited\n")
        self.cmd("init", "--host-only")
        self.cmd("trust")
        self.assertNotIn("checkout_settings", cli.project("demo"))
        self.assertNotIn("edited", self.cmd("guide"))
        with self.assertRaisesRegex(ValueError, "host-only"):
            self.cmd("init", "--host-only", "--portable")

    def test_concurrent_threads_and_linked_worktrees_use_the_registered_settings(self):
        self.cmd("init", "--profile", "android")
        original = self.repo / ".marina"
        (original / "AGENTS.md").write_text("original\n")
        (original / "runtime.toml").write_text("[android]\nprobe_status=204\n")
        first = json.loads(self.cmd("context"))
        with patch.dict(os.environ, T3CODE_THREAD_ID="second-thread"):
            other = json.loads(self.cmd("context"))
            self.assertNotEqual(first["task"], other["task"])
            self.assertEqual(first["guide"], other["guide"])
        linked = self.root / "other"
        self.git("worktree", "add", "-q", "--detach", str(linked), "HEAD")
        with contextlib.chdir(linked):
            Path(".marina").mkdir()
            Path(".marina/AGENTS.md").write_text("untrusted\n")
            Path(".marina/runtime.toml").write_text("bad = true")
            context = json.loads(self.cmd("context"))
            self.assertFalse(context["remote"])
            self.assertEqual(context["guide"], first["guide"])
            self.assertEqual(self.cmd("guide"), "original\n")
            self.assertEqual(
                local.options("demo", cli.project("demo"))[
                    "MARINA_ANDROID_PROBE_STATUS"
                ],
                "204",
            )

    def test_preflight_rejects_symlinks_and_bad_runtime_before_writing(self):
        outside = self.root / "outside"
        outside.mkdir()
        for name in (
            ".gitignore",
            ".marina",
            ".marina/runtime.toml",
            ".marina/AGENTS.md",
        ):
            path = Path(name)
            path.parent.mkdir(exist_ok=True)
            path.symlink_to(outside)
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.cmd("init", "--portable")
            path.unlink()
            self.assertFalse(Path(".gitignore").exists())
            self.assertFalse(Path("marina.toml").exists())
            self.assertFalse(cli.PROJECTS.exists())
            self.assertFalse(list(outside.iterdir()))
        Path(".marina/runtime.toml").write_text('[sail]\nsetup="untrusted"\n')
        with self.assertRaisesRegex(ValueError, "Invalid sail"):
            self.cmd("init", "--profile", "sail")
        self.assertFalse(Path(".gitignore").exists())
        self.assertFalse(Path(".marina/AGENTS.md").exists())
        self.assertFalse(cli.PROJECTS.exists())

    def test_missing_or_partial_ignore_rule_blocks_use_until_repaired(self):
        self.cmd("init")
        Path(".marina/AGENTS.md").write_text("preserve\n")
        for rule in (
            "",
            "/.marina/*\n!/.marina/AGENTS.md\n",
            "/.marina/*\n!/.marina/runtime.toml\n",
        ):
            Path(".gitignore").write_text(rule)
            with self.subTest(rule=rule), self.assertRaisesRegex(ValueError, "ignore"):
                self.cmd("guide")
            with self.assertRaisesRegex(ValueError, "ignore"):
                local.options("demo", cli.project("demo"))
            self.cmd("init")
            self.assertEqual(self.cmd("guide"), "preserve\n")

    def test_force_added_and_staged_for_deletion_settings_are_never_used(self):
        self.cmd("init")
        self.git("add", "-f", ".marina/AGENTS.md")
        with self.assertRaisesRegex(ValueError, "tracks"):
            self.cmd("context")
        with self.assertRaisesRegex(ValueError, "tracks"):
            self.cmd("init")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "tracked by mistake")
        self.git("rm", "-q", "--cached", ".marina/AGENTS.md")
        with self.assertRaisesRegex(ValueError, "tracks"):
            self.cmd("guide")
        with self.assertRaisesRegex(ValueError, "tracks"):
            self.cmd("init")
        with self.assertRaisesRegex(ValueError, "protected"):
            recovery.path_check(".marina/AGENTS.md")

    def test_private_branch_setup_proposes_only_gitignore(self):
        Path(".gitignore").write_text("uncommitted\n")
        self.cmd("init", "--branch", "marina/ignore")
        self.assertEqual(
            self.git("diff", "--name-only", "HEAD", "marina/ignore"), ".gitignore"
        )
        self.assertEqual(self.git("show", "marina/ignore:.gitignore"), "/.marina/")
        self.assertEqual(Path(".gitignore").read_text(), "uncommitted\n")
        self.assertFalse(Path(".marina").exists())

    def test_remote_registration_guidance_and_lock_are_portable_and_idempotent(self):
        self.cmd(
            "init",
            "--portable",
            "--ttl",
            "600",
            "--private-package",
            "acme/widget=acme/private",
        )
        self.assertTrue(json.loads(self.cmd("context"))["remote"])
        self.assertEqual(cli.project("demo")["ttl"], 600)
        self.assertEqual(
            cli.project("demo")["private_packages"], {"acme/widget": "acme/private"}
        )
        text = Path("marina.toml").read_text()
        self.assertNotIn(str(self.root), text)
        self.assertNotIn("acme", text)
        self.assertEqual(tomllib.loads(text)["ref"], "origin/main")
        self.assertIn("Existing rules", Path("AGENTS.md").read_text())
        self.assertEqual(Path("AGENTS.md").read_text().count(onboard.MARK), 1)
        lock = json.loads(Path("skills-lock.json").read_text())
        self.assertEqual(lock["skills"]["original"]["source"], "local")
        self.assertEqual(
            lock["skills"]["t3-marina"]["source"], "iPwnPancakes/t3-marina"
        )
        self.assertEqual(
            lock["skills"]["t3-marina"]["computedHash"],
            onboard.skill_hash(onboard.skill_files()),
        )
        self.assertTrue(
            Path(".agents/skills/t3-marina/references/runtime.md").is_file()
        )
        project = json.loads(Path("t3.json").read_text())
        self.assertEqual(project["iconPath"], "app.svg")
        self.assertEqual(project["scripts"][0], {"name": "Check", "command": "true"})
        self.assertEqual(len(project["scripts"]), 4)
        self.assertNotIn("defaultThreadEnvMode", project)
        self.assertFalse(any(i.get("runOnWorktreeCreate") for i in project["scripts"]))
        before = self.git("diff")
        self.cmd("init", "--portable")
        self.assertEqual(before, self.git("diff"))
        cli.PROJECTS.unlink()
        self.cmd("trust")
        self.assertNotIn("private_packages", cli.project("demo"))
        self.assertEqual(cli.project("demo")["ttl"], 600)

    def test_branch_setup_keeps_host_dirty_work_and_can_repeat_without_commits(self):
        Path("AGENTS.md").write_text("dirty host instructions")
        self.git("add", "AGENTS.md")
        Path("AGENTS.md").write_text("unstaged instructions")
        previous = (self.repo / ".git/index").read_bytes()
        args = ("init", "--portable", "--branch", "marina/setup")
        self.cmd(*args, "--dry-run")
        self.assertFalse(cli.PROJECTS.exists())
        self.assertEqual(self.git("branch", "--list", "marina/setup"), "")
        self.cmd(*args)
        head = self.git("rev-parse", "marina/setup")
        self.assertEqual(
            self.git("rev-parse", "marina/setup^"), self.git("rev-parse", "origin/main")
        )
        self.assertTrue(
            self.git("show", "marina/setup:AGENTS.md").startswith("# Existing rules")
        )
        self.assertNotIn("dirty", self.git("show", "marina/setup:AGENTS.md"))
        self.assertIn("Already prepared", self.cmd(*args))
        self.assertEqual(head, self.git("rev-parse", "marina/setup"))
        self.assertEqual(previous, (self.repo / ".git/index").read_bytes())
        self.assertEqual(Path("AGENTS.md").read_text(), "unstaged instructions")
        self.assertFalse(Path("marina.toml").exists())

    def test_host_only_keeps_project_untouched_and_installs_trusted_recipes(self):
        Path("pyproject.toml").write_text("[project]\n")
        Path("uv.lock").write_text("version = 1")
        self.git("add", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "uv")
        self.cmd("init", "--host-only", "--ref", "HEAD")
        self.assertEqual(self.git("status", "--short"), "")
        cfg = cli.project("demo")
        self.assertEqual(cfg["recipe"], "uv")
        self.assertIn(b"sync --locked --all-groups", cli.setup_script(cfg))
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
            "checkout_settings=true",
        ):
            Path("marina.toml").write_text(base + setting)
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                self.cmd("trust")
            self.assertFalse(cli.PROJECTS.exists())

    def test_malformed_project_actions_are_rejected_before_writing(self):
        Path("t3.json").write_text('{"scripts":["unexpected"]}')
        with self.assertRaisesRegex(ValueError, "scripts array"):
            self.cmd("init", "--portable")
        self.assertFalse(Path("marina.toml").exists())
        self.assertFalse(cli.PROJECTS.exists())

    def test_symlinked_skill_or_foreign_content_never_overwritten(self):
        (self.root / "outside").mkdir()
        Path(".agents").symlink_to(self.root / "outside", target_is_directory=True)
        with self.assertRaises(ValueError):
            self.cmd("init", "--portable")
        self.assertFalse(Path("marina.toml").exists())
        self.assertFalse(list((self.root / "outside").iterdir()))
        Path(".agents").unlink()
        skill = Path(".agents/skills/t3-marina/SKILL.md")
        skill.parent.mkdir(parents=True)
        skill.write_text("custom")
        with self.assertRaisesRegex(ValueError, "differs"):
            self.cmd("init", "--portable")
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
            skill = self.root / ".claude/skills/t3-marina/SKILL.md"
            self.assertTrue(skill.is_file())
            skill.write_text("custom")
            with self.assertRaisesRegex(ValueError, "differs"):
                self.cmd("install-skill")
            self.assertEqual(skill.read_text(), "custom")

    def test_guide_without_thread_stays_out_of_project_skill_and_archive(self):
        self.cmd("init", "--host-only")
        with patch.dict(
            os.environ, T3CODE_THREAD_ID="", MARINA_SESSION="", FLEET_SESSION=""
        ):
            path = Path(self.cmd("guide", "--path").strip())
            self.assertFalse(path.exists())
            self.assertEqual(path, local.ROOT / "demo/AGENTS.md")
            self.assertEqual(str(path), self.cmd("guide", "--init").strip())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            path.write_text("private-project-note")
            self.cmd("guide", "--init")
            self.assertEqual(self.cmd("guide"), "private-project-note")
        self.assertEqual(self.git("status", "--short"), "")
        self.assertEqual(json.loads(self.cmd("context"))["guide"], str(path))
        self.assertNotIn("private-project-note", self.cmd("context"))
        self.cmd("init", "--portable")
        self.assertIn("marina guide", Path("AGENTS.md").read_text())
        self.assertIn(
            "marina guide", Path(".agents/skills/t3-marina/SKILL.md").read_text()
        )
        self.assertNotIn(
            b"private-project-note", b"".join(onboard.skill_files().values())
        )
        for filename in (
            ".config/t3-marina/projects/demo/AGENTS.md",
            ".marina/runtime.toml",
        ):
            f = Path(filename)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("private-project-note")
        self.git("add", ".")
        self.git("add", "-f", ".marina")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "portable")
        archive = self.root / "source.tar.gz"
        bundle.archive(self.repo, "HEAD", archive)
        with tarfile.open(archive) as files:
            self.assertIn("marina.toml", files.getnames())
            self.assertFalse(any(p.startswith(".marina/") for p in files.getnames()))
            for item in files:
                self.assertNotIn(
                    b"private-project-note", files.extractfile(item).read()
                )

    def test_managed_fleet_guidance_and_default_scripts_upgrade_in_place(self):
        Path("fleet.toml").write_text(
            'version=1\nproject="demo"\nref="HEAD"\nprofile="shell"\n'
        )
        Path("AGENTS.md").write_text(
            "Before\n<!-- boat-fleet:start -->\nold\n<!-- boat-fleet:end -->\nAfter\n"
        )
        scripts = onboard.scripts({"profile": "shell"})
        for item in scripts:
            item["command"] = item["command"].replace("marina ", "fleet ")
        scripts[0]["command"] = "custom"
        Path("t3.json").write_text(json.dumps({"scripts": scripts}))
        self.cmd("trust")
        self.cmd("init", "--portable")
        rules = Path("AGENTS.md").read_text()
        self.assertTrue(rules.startswith("Before\n"))
        self.assertTrue(rules.endswith("\nAfter\n"))
        self.assertEqual(rules.count(onboard.MARK), 1)
        self.assertNotIn("boat-fleet", rules)
        actions = json.loads(Path("t3.json").read_text())["scripts"]
        self.assertEqual(actions[0]["command"], "custom")
        self.assertEqual(actions[1:], onboard.scripts({"profile": "shell"})[1:])
        self.assertTrue(Path("fleet.toml").is_file())

    def test_skill_digest_uses_byte_lengths_and_lf(self):
        expected = hashlib.sha256(b"SKILL.md\x004\x00a\n\xc3\xa9").hexdigest()
        self.assertEqual(onboard.skill_hash({"SKILL.md": "a\r\né".encode()}), expected)

    def test_private_package_url_must_match_host_permission(self):
        with patch.object(subprocess, "run") as proc:
            with self.assertRaises(ValueError):
                cli.src.github_archive(
                    "acme/widget", "a" * 40, "https://example.org/unrelated"
                )
            proc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
