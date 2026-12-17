"""Project guidance stays on the host. Only declared runtime inputs may leave it."""

import os
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from t3_marina import bundle, cli, local, provider


class ProjectSettings(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(local, "ROOT", self.root / "projects"))
        self.folder = local.ROOT / "example"
        self.folder.mkdir(parents=True)
        self.settings = self.folder / "runtime.toml"
        (self.folder / "AGENTS.md").write_text("Host only instructions")
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "app").write_text("starter")
        self.commit()
        self.sail = {"profile": "sail", "repo": self.repo}
        self.android = {"profile": "android", "repo": self.repo}
        self.enterContext(patch.object(cli, "project", return_value=self.android))
        self.server = {"profile": "node", "recipe": "server", "repo": self.repo}

    def git(self, *args):
        return bundle.git(self.repo, *args)

    def commit(self):
        self.git("add", ".")
        self.git(
            "-c",
            "user.name=Example",
            "-c",
            "user.email=test@localhost",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        )

    def digest(self, cfg):
        return cli.fingerprint(cfg, "HEAD", "example")

    def test_empty_initial_runtime_preserves_defaults_and_template_for_every_profile(
        self,
    ):
        for cfg in (
            self.sail,
            self.android,
            self.server,
            {"profile": "node", "repo": self.repo},
            {"profile": "shell", "repo": self.repo},
        ):
            with self.subTest(profile=cfg["profile"], recipe=cfg.get("recipe")):
                self.settings.unlink(missing_ok=True)
                digest = self.digest(cfg)
                expected = local.options("example", cfg)
                for data in (b"", local.initial_runtime(cfg)):
                    self.settings.write_bytes(data)
                    self.assertEqual(expected, local.options("example", cfg))
                    self.assertEqual(self.digest(cfg), digest)

    def test_guidance_never_changes_template_or_reaches_vm_arguments(self):
        self.settings.write_text(
            '[sail]\ncompose=["one.yaml", "two.yml"]\nseeder="ExampleSeeder"\n'
            '[sail.env]\nFOO="dev"\nBAR="false"\n'
        )
        digest = self.digest(self.sail)
        (self.folder / "AGENTS.md").write_text("Confidential guidance")
        self.assertEqual(digest, self.digest(self.sail))
        with (
            patch.object(cli, "project", return_value=self.sail),
            patch.object(provider, "execute") as execute,
        ):
            obj = {"project": "example"}
            cli.runtime(obj, "warm")
            cmd = execute.call_args.args[1]
            self.assertNotIn("Confidential", cmd)
            self.assertNotIn("runtime.toml", cmd)
            self.assertIn("MARINA_SAIL_COMPOSE=one.yaml:two.yml", shlex.split(cmd))
            self.assertIn("MARINA_SAIL_ENV=BAR=false\nFOO=dev", shlex.split(cmd))
            cli.runtime(obj, "exec", "true")
            self.assertNotIn("MARINA_SAIL_ENV", execute.call_args.args[1])

    def test_configured_compose_files_are_pinned_in_templates_and_mirrors(self):
        original = self.digest(self.sail)
        self.settings.write_text('[sail]\ninfra_compose=["custom.yaml"]\n')
        digest = self.digest(self.sail)
        self.assertNotEqual(original, digest)
        (self.repo / "custom.yaml").write_text("services: {}")
        self.commit()
        self.assertNotEqual(digest, self.digest(self.sail))
        with self.assertRaisesRegex(ValueError, "Runtime inputs"):
            cli.project_patch("example", self.sail, self.repo, "HEAD~", "HEAD")
        (self.repo / "custom.yaml").write_text("modified")
        with self.assertRaisesRegex(ValueError, "Runtime inputs"):
            cli.project_patch("example", self.sail, self.repo, "HEAD")

    def test_server_scripts_are_opt_in_and_affect_preparation(self):
        before = self.digest(self.server)
        self.assertEqual(local.options("example", self.server), {"MARINA_SERVER": "1"})
        self.settings.write_text('[server]\nhealth_path="/api"\n')
        self.assertEqual(before, self.digest(self.server))
        self.settings.write_text(
            '[server]\nnpm_script="build:data"\ncomposer_script="setup"\nhealth_path="/status"\n'
        )
        options = local.options("example", self.server)
        self.assertEqual(options["MARINA_SERVER_NPM_SCRIPT"], "build:data")
        self.assertEqual(options["MARINA_SERVER_COMPOSER_SCRIPT"], "setup")
        self.assertNotEqual(before, self.digest(self.server))
        self.assertEqual({}, local.options("another", self.sail))

    def test_android_probe_does_not_rebuild_apk_or_invalidate_metro(self):
        digest = self.digest(self.android)
        metro = cli.fast_version("android", "example")
        self.settings.write_text(
            '[android]\nprobe_path="/api/ping"\nprobe_status=204\n'
        )
        self.assertEqual(
            local.options("example", self.android)["MARINA_ANDROID_PROBE_STATUS"], "204"
        )
        self.assertEqual(cli.fast_version("android", "example"), metro)
        self.settings.write_text('[android.env]\nEXPO_PUBLIC_TARGET="test"\n')
        self.assertNotEqual(cli.fast_version("android", "example"), metro)
        self.assertEqual(digest, self.digest(self.android))

    def test_unsafe_settings_do_not_reach_boat(self):
        for cfg, text in (
            (self.sail, '[sail]\ncompose=["../host.yaml"]'),
            (self.sail, "[sail]\ncompose=[]"),
            (self.sail, '[sail]\ngenerate_key="APP_KEY"'),
            (self.sail, '[sail.env]\nDB_HOST="example"'),
            (self.sail, '[sail.env]\nDOCKER_HOST="example"'),
            (self.sail, '[sail.env]\nFOO="$(id)"'),
            (self.sail, '[sail.env]\nACCESS_TOKEN="example"'),
            (self.sail, '[sail]\nsetup="malicious"'),
            (self.android, '[android.env]\nEXPO_PUBLIC_API_KEY="value"'),
            (self.android, '[android.env]\nPRIVATE="value"'),
            (self.android, "[android]\nprobe_status=true"),
            (self.android, "[android]\nprobe_status=600"),
            (self.server, '[server]\nnpm_script="build; id"'),
            (self.server, '[server]\ncomposer_script="--help"'),
            (self.server, '[server]\nhealth_path="//host/path?bad"'),
            (self.server, '[sail]\napp_name="wrong"'),
        ):
            self.settings.write_text(text)
            with (
                self.subTest(text=text),
                patch.object(cli, "project", return_value=cfg),
                patch.object(provider, "execute") as execute,
            ):
                with self.assertRaises(ValueError):
                    cli.runtime({"project": "example"}, "prepare")
                execute.assert_not_called()

    def test_symlinks_traversal_and_oversized_files_are_rejected(self):
        with self.assertRaises(ValueError):
            local.local_path("../other", "AGENTS.md")
        (local.ROOT / "alias").symlink_to(self.folder, target_is_directory=True)
        with self.assertRaises(ValueError):
            local.local_path("alias", "AGENTS.md")
        self.settings.symlink_to(self.folder / "AGENTS.md")
        with self.assertRaises(ValueError):
            local.options("example", self.sail)
        self.settings.unlink()
        self.settings.write_text("#" * 16385)
        with self.assertRaisesRegex(ValueError, "too large"):
            local.options("example", self.sail)

    def test_session_and_inventory_respect_existing_disks_and_unrelated_owners(self):
        with patch.dict(os.environ, MARINA_SESSION="", FLEET_SESSION="old"):
            old = cli.session_key(self.sail, self.repo)
            os.environ["MARINA_SESSION"] = "new"
            self.assertNotEqual(old, cli.session_key(self.sail, self.repo))
            os.environ["MARINA_SESSION"] = "old"
            self.assertEqual(old, cli.session_key(self.sail, self.repo))
        rows = [
            {"labels": {"owner": name}} for name in ("t3-fleet", "t3-marina", "other")
        ] + [{}]
        with patch.object(provider, "query", return_value={"sandboxes": rows}):
            self.assertEqual(provider.inventory(), rows[:2])
