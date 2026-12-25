"""Tests for config persistence and lazy bridge connection.

These exercise the real filesystem in a temp directory rather than mocking
builtins.open — save_config() writes via a tempfile + os.replace(), so patching
open() would test nothing that matches production behaviour.
"""
import json
import os
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hue_lib


class ConfigDirTestCase(unittest.TestCase):
    """Point hue_lib's module-level config paths at a scratch directory."""

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_dir = hue_lib.CONFIG_DIR
        self._orig_file = hue_lib.CONFIG_FILE
        hue_lib.CONFIG_DIR = os.path.join(self._tmp.name, ".hue-mcp")
        hue_lib.CONFIG_FILE = os.path.join(hue_lib.CONFIG_DIR, "config.json")
        os.makedirs(hue_lib.CONFIG_DIR, exist_ok=True)

    def tearDown(self):
        hue_lib.CONFIG_DIR = self._orig_dir
        hue_lib.CONFIG_FILE = self._orig_file
        self._tmp.cleanup()


class TestConfigIO(ConfigDirTestCase):

    def test_round_trip(self):
        cfg = {"bridges": [{"bridge_ip": "192.168.1.50", "username": "abc"}]}
        hue_lib.save_config(cfg)
        self.assertEqual(hue_lib.load_config(), cfg)

    def test_missing_file_returns_empty(self):
        self.assertEqual(hue_lib.load_config(), {})

    def test_corrupt_file_returns_empty_instead_of_raising(self):
        with open(hue_lib.CONFIG_FILE, "w") as f:
            f.write("")  # the exact state a truncating concurrent writer produced
        self.assertEqual(hue_lib.load_config(), {})

        with open(hue_lib.CONFIG_FILE, "w") as f:
            f.write("{not json")
        self.assertEqual(hue_lib.load_config(), {})

    def test_non_dict_json_returns_empty(self):
        with open(hue_lib.CONFIG_FILE, "w") as f:
            json.dump(["unexpected"], f)
        self.assertEqual(hue_lib.load_config(), {})

    def test_save_leaves_no_temp_files(self):
        hue_lib.save_config({"bridges": []})
        leftovers = [n for n in os.listdir(hue_lib.CONFIG_DIR) if n != "config.json"]
        self.assertEqual(leftovers, [])

    def test_concurrent_writes_never_expose_a_partial_file(self):
        """The regression that sent readers into the link-button loop."""
        cfg = {"bridges": [{"bridge_ip": f"10.0.0.{i}", "username": "u" * 40}
                           for i in range(12)]}
        hue_lib.save_config(cfg)

        stop = threading.Event()
        corrupt = []

        def writer():
            while not stop.is_set():
                hue_lib.save_config(cfg)

        def reader():
            while not stop.is_set():
                if not hue_lib.load_config().get("bridges"):
                    corrupt.append(1)

        threads = [threading.Thread(target=writer) for _ in range(2)]
        threads += [threading.Thread(target=reader) for _ in range(2)]
        for t in threads:
            t.start()
        stop.wait(1.5)
        stop.set()
        for t in threads:
            t.join()

        self.assertEqual(corrupt, [], "a reader observed a truncated config file")


class TestConnectBridge(ConfigDirTestCase):
    """connect_bridge() selects a bridge by subnet and persists the result."""

    def setUp(self):
        super().setUp()
        # The v2 API is called directly rather than through the mocked Bridge.
        patcher = patch("hue_lib.clip_v2_request", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def _bridge(self, ip, username="user-token"):
        bridge = MagicMock()
        bridge.ip = ip
        bridge.username = username
        bridge.get_light.return_value = {"1": {"name": "Lamp"}}
        return bridge

    @patch("hue_lib.get_local_ip", return_value="192.168.1.5")
    @patch("hue_lib.Bridge")
    def test_selects_bridge_on_local_subnet(self, mock_bridge_cls, _ip):
        hue_lib.save_config({"bridges": [
            {"bridge_ip": "10.9.9.9", "username": "offsubnet"},
            {"bridge_ip": "192.168.1.50", "username": "onsubnet"},
        ]})
        mock_bridge_cls.return_value = self._bridge("192.168.1.50", "onsubnet")

        bridge, info = hue_lib.connect_bridge()

        self.assertEqual(bridge.ip, "192.168.1.50")
        self.assertEqual(info, {"1": {"name": "Lamp"}})
        # Constructed with the stored username, not sent to re-register.
        _, kwargs = mock_bridge_cls.call_args
        self.assertEqual(kwargs.get("username"), "onsubnet")

    @patch("hue_lib.get_local_ip", return_value="192.168.1.5")
    @patch("hue_lib.Bridge")
    def test_existing_entry_updated_in_place(self, mock_bridge_cls, _ip):
        hue_lib.save_config({"bridges": [
            {"bridge_ip": "192.168.1.50", "username": "stale"},
        ]})
        mock_bridge_cls.return_value = self._bridge("192.168.1.50", "refreshed")

        hue_lib.connect_bridge()

        bridges = hue_lib.load_config()["bridges"]
        self.assertEqual(len(bridges), 1)
        self.assertEqual(bridges[0]["username"], "refreshed")

    @patch("hue_lib.get_local_ip", return_value="192.168.1.5")
    @patch("hue_lib.Bridge")
    def test_other_subnet_entries_are_preserved(self, mock_bridge_cls, _ip):
        """A second machine's bridge must survive this machine writing its own."""
        hue_lib.save_config({"bridges": [
            {"bridge_ip": "10.9.9.9", "username": "elsewhere"},
        ]})
        mock_bridge_cls.return_value = self._bridge("192.168.1.50", "here")

        hue_lib.connect_bridge()

        stored = {b["bridge_ip"]: b["username"] for b in hue_lib.load_config()["bridges"]}
        self.assertEqual(stored, {"10.9.9.9": "elsewhere", "192.168.1.50": "here"})


class TestPairing(ConfigDirTestCase):
    """First-time pairing, run against the real phue with only its HTTP requests faked."""

    def setUp(self):
        super().setUp()
        self.registrations = 0
        self.button_pressed_on_attempt = None
        # A bridge the user added by address only, so it has no username yet.
        hue_lib.save_config({"bridges": [{"bridge_ip": "192.168.1.50"}]})
        for patcher in (
            patch.dict(os.environ, {"HOME": self._tmp.name}),  # phue keeps its own file there
            patch("phue.Bridge.request", self._request),
            patch("hue_lib.get_local_ip", return_value="192.168.1.5"),
            patch("hue_lib.clip_v2_request", return_value=[]),
            patch("hue_lib.time.sleep"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _request(self, mode="GET", address=None, data=None):
        if (mode, address) != ("POST", "/api"):
            return {}
        self.registrations += 1
        if self.registrations == self.button_pressed_on_attempt:
            return [{"success": {"username": "new-key"}}]
        return [{"error": {"type": 101, "description": "link button not pressed"}}]

    def test_waits_for_the_link_button_then_remembers_the_bridge(self):
        self.button_pressed_on_attempt = 3
        hue_lib.connect_bridge()
        self.assertEqual(hue_lib.load_config(),
                         {"bridges": [{"bridge_ip": "192.168.1.50", "username": "new-key"}]})

    def test_gives_up_after_the_allowed_attempts(self):
        with self.assertRaises(RuntimeError) as cm:
            hue_lib.connect_bridge(link_button_attempts=2)
        self.assertIn("link button", str(cm.exception))
        self.assertEqual(self.registrations, 2)


if __name__ == "__main__":
    unittest.main()
