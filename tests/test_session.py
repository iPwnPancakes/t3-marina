"""Exercise task provisioning and runtime commands without starting real Boat compute."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from t3_marina import cli, local, provider

FAKE_BOAT = r"""#!/usr/bin/python3
import json,os,pathlib,subprocess,sys,shutil
from pathlib import Path
base=Path(__file__).resolve().parent
cmd,*a=sys.argv[1:]
with (base/"calls").open("a") as log: print(cmd,file=log)
def show(**data): print(json.dumps(data))
if cmd=="limits":
    show(canStart=True,nextStartDollars=0,activeSandboxes=0,subscriptionRemainingSeconds=200000,billingStatus="ok")
elif cmd in ("new","fork"):
    dest=base/("bx_"+str(len(list(base.glob("bx_*")))))
    assert "--no-env" in a and "--no-monitoring" in a and "--ttl" in a
    if cmd=="new": dest.mkdir()
    else:
        assert (base/a[0]/"state").read_text()=="stopped"
        shutil.copytree(base/a[0],dest)
    (dest/"state").write_text("running")
    if "--no-snapshots" in a:
        assert cmd=="fork"
        (dest/"disposable").touch()
    show(event="created",id=dest.name)
    show(event="ready",id=dest.name)
elif cmd=="files" and a[0]=="put":
    shutil.copyfile(a[2],base/a[1]/a[3].removeprefix("/home/user/"))
elif cmd=="exec":
    home=base/a[0]
    assert (home/"state").read_text()=="running"
    c=a[-1].replace("/home/user/fleet/",str(home/"fleet")+"/")
    assert "--stream" in a and "--json" in a
    result=subprocess.run(["bash","-c",c],env={**os.environ,"HOME":str(home)},cwd=home,capture_output=True,text=True)
    show(type="stdout",data=result.stdout)
    show(type="stderr",data=result.stderr)
    show(type="exit",exitCode=result.returncode,success=not result.returncode)
    sys.exit(result.returncode)
elif cmd=="info":
    show(sandbox={"state":(base/a[0]/"state").read_text()})
elif cmd=="list":
    show(sandboxes=[{"id":x.name,"labels":{"owner":"t3-marina"},"state":(x/"state").read_text(),"snapshots":not (x/"disposable").exists()} for x in base.glob("bx_*")])
elif cmd in ("stop","resume","extend"):
    (base/a[0]/"state").write_text("stopped" if cmd=="stop" else "running")
    if cmd=="stop" and (base/a[0]/"disposable").exists():
        shutil.rmtree(base/a[0])
else:
    raise SystemExit("unexpected command "+cmd)
"""


class Session(unittest.TestCase):
    def setUp(self):
        ctx = contextlib.ExitStack()
        self.addCleanup(ctx.close)
        self.root = Path(ctx.enter_context(tempfile.TemporaryDirectory()))
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.boat = self.root / "boat"
        self.boat.write_text(FAKE_BOAT)
        self.boat.chmod(0o700)
        ctx.enter_context(patch.dict(os.environ, FLEET_SESSION="", MARINA_SESSION=""))
        ctx.enter_context(patch.object(local, "ROOT", self.root / "guides"))
        ctx.enter_context(patch.object(provider, "STATE", self.root / "state"))
        ctx.enter_context(patch.object(provider, "BOAT", self.boat))
        ctx.enter_context(patch.object(cli, "PROJECTS", self.root / "projects.json"))
        ctx.enter_context(contextlib.chdir(self.repo))
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        self.git("init", "-q", "-b", "main")
        (self.repo / "message").write_text("initial")
        (self.repo / ".env").write_text("not-for-upload")
        self.git("add", ".")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@localhost",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        )
        self.cmd("register", "local", str(self.repo))

    def git(self, *args):
        subprocess.run(["git", *args], check=True)

    def cmd(self, *args):
        with (
            patch.object(sys, "argv", ["marina", *args]),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            cli.main()
            return out.getvalue().strip()

    def test_current_checkout_exec_checks_args_then_reuses_the_same_fork(self):
        for args in [("exec",), ("exec", "--ttl", "0", "--", "false"), ("exec", "--")]:
            with self.assertRaises(ValueError):
                self.cmd(*args)
        self.assertFalse((self.root / "calls").exists())
        self.assertTrue(self.cmd("exec", "--", "cat", "message").endswith("initial"))
        (self.repo / "message").write_text("updated")
        self.assertTrue(
            self.cmd("exec", "--ttl", "180", "--", "cat", "message").endswith("updated")
        )
        task = self.cmd("here")
        self.assertEqual(provider.get(task)["ttl"], 180)
        self.cmd("down")
        self.assertTrue(self.cmd("exec", "cat", "message").endswith("updated"))
        calls = (self.root / "calls").read_text().splitlines()
        self.assertEqual(calls.count("fork"), 1)
        self.assertEqual(calls.count("resume"), 1)

    def test_once_runs_in_a_disposable_copy_and_never_sleeps_my_live_checkout(self):
        self.cmd("up")
        task = provider.get(self.cmd("here"))
        (self.repo / "message").write_text("from the checkout")
        with contextlib.redirect_stderr(io.StringIO()):
            result = self.cmd("once", "--", "cat", "message")
        self.assertTrue(result.endswith("from the checkout"))
        self.assertEqual(provider.state(task), "running")
        self.assertEqual(
            (self.root / task["id"] / "fleet/app/message").read_text(), "initial"
        )
        self.assertEqual(len(list(self.root.glob("bx_*"))), 2)
        self.assertEqual(len(list((provider.STATE / "machines").glob("*.json"))), 2)
        self.assertNotIn("delete", (self.root / "calls").read_text().splitlines())

    def test_once_discards_a_failed_command_and_returns_its_status(self):
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(provider.RemoteError) as failure,
        ):
            self.cmd("once", "--", "bash", "-c", "exit 37")
        self.assertEqual(failure.exception.status, 37)
        self.assertEqual(len(list(self.root.glob("bx_*"))), 1)
        self.assertEqual((self.root / "bx_0/state").read_text(), "stopped")
        self.assertFalse(provider.record(self.cmd("here")).exists())

    def test_once_protects_the_command_if_snapshot_opt_out_is_not_confirmed(self):
        self.boat.write_text(
            FAKE_BOAT.replace('if "--no-snapshots" in a:', "if False:")
        )
        with self.assertRaisesRegex(RuntimeError, "no-snapshots"):
            self.cmd("once", "--", "touch", "never")
        self.assertFalse((self.root / "bx_1/fleet/app/never").exists())
        self.assertEqual((self.root / "bx_1/state").read_text(), "stopped")
        self.assertNotIn("delete", (self.root / "calls").read_text().splitlines())

    def test_sync_renews_a_live_task_without_implicitly_resuming_it(self):
        self.cmd("up")
        task = self.cmd("here")
        self.cmd("sync", task)
        self.cmd("down")
        with self.assertRaisesRegex(ValueError, "asleep"):
            self.cmd("sync", task)
        calls = (self.root / "calls").read_text().splitlines()
        self.assertIn("extend", calls)
        self.assertNotIn("resume", calls)

    def test_forks_are_independent_and_edits_resync_after_sleep(self):
        self.cmd("up")
        task = self.cmd("here")
        first = self.root / provider.get(task)["id"] / "fleet/app"
        self.assertFalse((first / ".env").exists())
        self.cmd("create", "local", "other")
        second = self.root / provider.get("other")["id"] / "fleet/app"
        self.assertNotEqual(first, second)
        (self.repo / "message").write_text("new edits")
        self.cmd(
            "run", task, "--", "bash", "-c", "test \"$(cat message)\" = 'new edits'"
        )
        self.assertEqual((first / "message").read_text(), "new edits")
        self.assertEqual((second / "message").read_text(), "initial")
        self.cmd("down")
        self.assertEqual(provider.state(provider.get(task)), "stopped")
        (self.repo / "message").write_text("after sleep")
        self.cmd("up")
        self.assertEqual((first / "message").read_text(), "after sleep")
        self.cmd("down")
        self.cmd("stop", "other")
        calls = (self.root / "calls").read_text().splitlines()
        self.assertEqual(calls.count("new"), 1)
        self.assertEqual(calls.count("fork"), 2)
        self.assertEqual(calls.count("resume"), 1)
        self.assertNotIn("delete", calls)

    def test_refresh_keeps_cache_and_replaces_only_the_derived_source(self):
        self.cmd("prepare", "local", "--name", "original")
        old = self.root / provider.get("original")["id"] / "fleet"
        (old / "cache" / "dependency").write_text("cached")
        (self.repo / "message").write_text("updated")
        self.git("add", "message")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@localhost",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "update",
        )
        self.cmd("prepare", "local", "--name", "updated", "--refresh")
        new = self.root / provider.get("updated")["id"] / "fleet"
        self.assertEqual((new / "app/message").read_text(), "updated")
        self.assertEqual((old / "app/message").read_text(), "initial")
        self.assertEqual((new / "cache/dependency").read_text(), "cached")
        self.assertEqual((self.root / "calls").read_text().splitlines().count("new"), 1)
        self.cmd("prepare", "local", "--name", "separate", "--cold")
        cold = self.root / provider.get("separate")["id"] / "fleet"
        self.assertFalse((cold / "cache/dependency").exists())

    def test_dirty_manifest_is_rejected_before_start(self):
        (self.repo / "composer.lock").write_text("changed")
        self.git("add", "-N", "composer.lock")
        with self.assertRaisesRegex(ValueError, "Runtime inputs"):
            self.cmd("up")
        self.assertFalse((self.root / "calls").exists())

    def test_explicit_setup_runs_only_in_template_and_changes_invalidate_it(self):
        setup = self.root / "provision.sh"
        setup.write_text('echo prepared >> "$HOME/fleet/cache/count"\n')
        self.cmd("register", "special", str(self.repo), "--setup", str(setup))
        self.cmd("prepare", "special", "--name", "special-template")
        self.cmd("create", "special", "special-fork")
        self.cmd("resume", "special-fork")
        home = self.root / provider.get("special-fork")["id"]
        self.assertEqual((home / "fleet/cache/count").read_text(), "prepared\n")
        setup.write_text("echo update\n")
        with self.assertRaisesRegex(ValueError, "No template"):
            self.cmd("create", "special", "other")
        setup.write_text("echo -----BEGIN " + "PRIVATE KEY-----\n")
        with self.assertRaisesRegex(ValueError, "credential"):
            self.cmd("prepare", "special")

    def test_nested_composer_cache_is_sent_to_only_the_selected_setup(self):
        backend = self.repo / "backend"
        backend.mkdir()
        (backend / "composer.json").write_text("{}")
        (backend / "composer.lock").write_text('{"packages": [],"packages-dev":[]}')
        self.git("add", "backend")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@localhost",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "deps",
        )
        script = self.root / "setup.sh"
        script.write_text(
            'test "$MARINA_COMPOSER_DIR" = backend && test -s "$HOME/fleet/composer.tar" || exit 1\ntouch "$HOME/fleet/checked"\n'
        )
        args = ("--setup", str(script), "--composer-dir")
        for bad in ("../backend", "/tmp", "missing"):
            with self.assertRaises(ValueError):
                self.cmd("register", "bad", str(self.repo), *args, bad)
        self.cmd("register", "nested", str(self.repo), *args, "backend")
        self.cmd("prepare", "nested", "--name", "prepared")
        self.assertTrue((self.root / "bx_0/fleet/checked").exists())

    def test_runtime_change_updates_fork_without_rebuilding_dependencies(self):
        import shutil

        new_tools = self.root / "tooling"
        new_tools.mkdir()
        for file in ("runtime.sh", "node.sh", "remote.py"):
            shutil.copyfile(cli.BASE / file, new_tools / file)
        self.cmd("prepare", "local", "--name", "original")
        original = provider.get("original")
        with patch.object(cli, "BASE", new_tools):
            with (new_tools / "node.sh").open("a") as f:
                f.write("\n# changed live preview\n")
            self.cmd("create", "local", "warm")
            updated = provider.get("warm")
            self.assertNotEqual(original["tooling"], updated["tooling"])
            self.assertEqual(original["fingerprint"], updated["fingerprint"])
            self.assertIn(
                "changed live preview",
                (self.root / updated["id"] / "fleet/node.sh").read_text(),
            )
            self.assertEqual(
                (self.root / "calls").read_text().splitlines().count("new"), 1
            )
            script = new_tools / "node.sh"
            script.write_text("# changed install\n" + script.read_text())
            with self.assertRaisesRegex(ValueError, "No template"):
                self.cmd("create", "local", "incompatible")

    def test_automatic_stop_then_explicit_run_resumes_and_syncs(self):
        self.cmd("up")
        task = self.cmd("here")
        home = self.root / provider.get(task)["id"]
        (home / "state").write_text("stopped")
        (self.repo / "message").write_text("resumed")
        out = self.cmd("run", task, "--", "cat", "message")
        self.assertTrue(out.endswith("resumed"))
        self.assertIn("Synced tracked changes", out)
        self.assertEqual((home / "fleet/app/message").read_text(), "resumed")
        self.assertEqual(
            (self.root / "calls").read_text().splitlines().count("resume"), 1
        )

    def test_fresh_start_preserves_old_disk_and_refuses_live_replacement(self):
        self.cmd("up")
        task = self.cmd("here")
        old = provider.get(task)["id"]
        with self.assertRaisesRegex(ValueError, "marina down"):
            self.cmd("up", "--fresh")
        self.assertEqual(provider.get(task)["id"], old)
        self.cmd("down")
        self.cmd("up", "--fresh")
        self.assertNotEqual(provider.get(task)["id"], old)
        prior = list((provider.STATE / "machines").glob("prior-*.json"))
        self.assertEqual(len(prior), 1)
        self.assertEqual(provider.get(prior[0].stem)["id"], old)
        self.assertEqual((self.root / old / "state").read_text(), "stopped")
        self.assertNotIn("delete", (self.root / "calls").read_text().splitlines())

    def test_recovered_start_applies_an_interrupted_fixed_ref_patch(self):
        self.cmd("prepare", "local", "--name", "base")
        (self.repo / "message").write_text("changed")
        self.git("add", "message")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@localhost",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "changed",
        )
        with (
            patch.object(cli, "send_patch", side_effect=RuntimeError("disconnected")),
            self.assertRaisesRegex(RuntimeError, "disconnected"),
        ):
            self.cmd("create", "local", "recovered")
        self.cmd("resume", "recovered")
        obj = provider.get("recovered")
        self.assertTrue(obj["initialized"])
        self.assertEqual(
            (self.root / obj["id"] / "fleet/app/message").read_text(), "changed"
        )


if __name__ == "__main__":
    unittest.main()
