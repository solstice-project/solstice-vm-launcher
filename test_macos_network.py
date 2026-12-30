import unittest
from unittest.mock import patch
from pathlib import Path
import sys


@unittest.skipUnless(sys.platform == "darwin", "native macOS")
class NativeTests(unittest.TestCase):
    def test_network(self):
        import solstice_network as net
        names = net.bridge_interfaces()
        self.assertTrue(names is None or all(isinstance(n, str) for n in names))
        lan = dict(mode="bridged", interface="en0", guest_address="10.1.0.2/24")
        with patch.object(net, "bridge_interfaces", return_value=[]):
            self.assertEqual(net.tap_checks({"lan": lan})[0].status, "ERROR")
        with self.assertRaises(ValueError):
            net.validate_wire("bridged", dict(lan, gateway="192.168.0.1"))

    def test_reattached_cable(self):
        import solstice_network as net
        import subprocess
        with patch("solstice_launcher.require_mutable"), patch("solstice_launcher.read_chassis", return_value={"lan": {"type": "2617", "mode": "shared"}}), patch("solstice_media_manager.machine_state", return_value="running"), patch("solstice_media_manager.current_media_session", return_value="session"), patch("solstice_media_manager.running_executable", return_value="/bin/sh") as verify, patch.object(net.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "solstice lan DIR down | up", "")) as run:
            net.change_lan_cable({}, Path("/vm"), False, "session")
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(run.call_args.args[0][-1], "down")
