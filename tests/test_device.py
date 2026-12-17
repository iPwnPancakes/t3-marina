"""Device SSH setup affects only its own entries and survives ordinary failures."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from boat_fleet import device
from boat_fleet import provider


class Device(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = self.root / "settings.json"
        self.known = self.root / "known_hosts"
        self.before = (
            b'{"other":"kept","deviceHosts":[{"id":"personal","label":"existing"}]}\n'
        )
        self.settings.write_bytes(self.before)
        self.original = b"example ssh-ed25519 oldkey\n"
        self.known.write_bytes(self.original)
        for mod, name, path in [
            (provider, "STATE", self.root),
            (device, "SETTINGS", self.settings),
            (device, "KNOWN", self.known),
        ]:
            p = patch.object(mod, name, path)
            p.start()
            self.addCleanup(p.stop)
        self.row = {
            "id": "boat-bx_test",
            "label": "Boat test",
            "kind": "ssh",
            "target": "user@address",
            "port": 10022,
            "identityFile": "/tmp/unused",
        }

    def test_host_and_pin_are_removed_on_interrupt(self):
        with (
            self.assertRaises(KeyboardInterrupt),
            device.pinned_host("example", 10022, "ssh-ed25519 testkey", "test"),
            device.host_entry(self.row),
        ):
            self.assertEqual(
                json.loads(self.settings.read_text())["deviceHosts"][-1], self.row
            )
            self.assertIn(
                b"[example]:10022 ssh-ed25519 testkey test", self.known.read_bytes()
            )
            with self.assertRaises(ValueError), device.host_entry(self.row):
                self.fail("duplicate host")
            raise KeyboardInterrupt
        self.assertEqual(self.settings.read_bytes(), self.before)
        self.assertEqual(self.known.read_bytes(), self.original)

    def test_other_user_changes_survive_during_session(self):
        with device.host_entry(self.row):
            data = json.loads(self.settings.read_bytes())
            data["other"] = "changed"
            data["deviceHosts"].append({"id": "new"})
            self.settings.write_text(json.dumps(data))
        result = json.loads(self.settings.read_bytes())
        self.assertEqual(result["other"], "changed")
        self.assertEqual(
            [entry["id"] for entry in result["deviceHosts"]], ["personal", "new"]
        )

    def test_only_valid_ssh_endpoints(self):
        self.assertEqual(device.endpoint({"ip": "192.0.2.1"}), ("192.0.2.1", 22))
        self.assertEqual(
            device.endpoint({"ip": "192.0.2.1", "sshEndpoint": "example.com:1234"}),
            ("example.com", 1234),
        )
        for value in [
            "--flag:22",
            "host;comment:22",
            "user@host:22",
            "host:-1",
            "host:65536",
            "localhost:test",
        ]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                device.endpoint({"sshEndpoint": value})
