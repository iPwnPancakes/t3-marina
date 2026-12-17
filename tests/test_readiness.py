"""Service probes on resumed Monitor sandboxes, with no Docker daemon required."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from boat_fleet import fleet

SAIL = """#!/bin/bash
echo "$@" >>calls
case "$1" in
    up) [[ " $* " != *" --wait "* ]] ;;
    exec)
        case "$3" in
            mysql)
                [[ "$*" == *"SELECT 1"* ]] || exit 11
                if test -f mysql-down; then exit 1; fi
                if test -f starting; then rm starting; exit 1; fi
                echo 1 ;;
            redis)
                [[ "$*" == *"ping"* ]] || exit 12
                if test -f redis-down; then echo NOAUTH; else echo PONG; fi ;;
            *) exit 13 ;;
        esac ;;
    ps) echo "mysql unhealthy"; echo "redis unhealthy" ;;
    *) exit 14 ;;
esac
"""


class Readiness(unittest.TestCase):
    def probe(self, flag, limit="5"):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "sail").write_text(SAIL)
        (root / "sail").chmod(0o700)
        (root / flag).touch()
        result = subprocess.run(
            [
                "bash",
                "-euo",
                "pipefail",
                "-c",
                """
                source "$1"
                ensure_infra_images() { :; }
                sleep() { :; }
                SAIL=./sail
                infra_up "$2"
            """,
                "test",
                fleet.BASE / "monitor.sh",
                limit,
            ],
            cwd=root,
            check=False,
            text=True,
            capture_output=True,
            timeout=8,
        )
        return result, (root / "calls").read_text()

    def test_transient_failure_and_stale_container_health_allow_real_readiness(self):
        result, calls = self.probe("starting")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls.count("up -d"), 1)
        self.assertGreaterEqual(calls.count("exec -T mysql"), 2)
        self.assertIn("exec -T redis", calls)
        self.assertIn("--pull never", calls)

    def test_either_unresponsive_service_stops_startup_with_diagnostics(self):
        for service in ("mysql", "redis"):
            with self.subTest(service=service):
                result, calls = self.probe(service + "-down", "0")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(service + " unhealthy", result.stderr)
                self.assertIn(service + "=waiting", result.stderr)
                self.assertNotIn("down", calls)
                self.assertNotIn("logs", calls)
