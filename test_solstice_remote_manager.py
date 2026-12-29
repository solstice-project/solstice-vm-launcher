import json
import sys
import tempfile
from pathlib import Path
import shlex
import unittest
from unittest.mock import patch
import solstice_remote_manager as mgr
from solstice_remote_hosts import HostProfile


class RemoteManagerTests(unittest.TestCase):
    def setUp(self):
        self.profile = HostProfile("Lab", "user@lab.home", direct_lan=True)
        self.row = {"name": "v3r2-a02", "port": 2325, "listeners": ["0.0.0.0"],
                    "service": {"unit": "solstice-v3r2.service", "FragmentPath": "/etc/systemd/system/solstice-v3r2.service",
                                "ExecStart": "boot", "MainPID": "5", "ActiveState": "active"}}

    def test_backward_compatible_profile(self):
        self.assertFalse(HostProfile.from_record("Old", {"host": "host"}).direct_lan)
        self.assertEqual(HostProfile.from_record("Lab", self.profile.record()), self.profile)

    def test_console_endpoint(self):
        self.assertEqual(mgr.console_endpoint(self.profile, self.row), ("lab.home", 2325))
        with self.assertRaisesRegex(ValueError, "loopback"):
            mgr.console_endpoint(self.profile, {**self.row, "listeners": ["127.0.0.1"]})
        with self.assertRaises(ValueError):
            mgr.console_endpoint(self.profile, {**self.row, "listeners": []})

    def test_service_mapping_and_shutdown_confirmation(self):
        with self.assertRaises(ValueError):
            mgr.control_command(self.profile, self.row, "restart")
        argv = mgr.control_command(self.profile, self.row, "restart", True)
        args = shlex.split(argv[-1])
        self.assertIn("-t", argv)
        self.assertEqual(args[-3], "control")
        payload = json.loads(args[-1])
        self.assertEqual(payload["unit"], "solstice-v3r2.service")
        self.assertEqual(payload["name"], "v3r2-a02")
        self.assertEqual(payload["pid"], "5")
        compile(mgr.REMOTE, "<remote>", "exec")

    def test_native_panel_uses_associated_service_with_ssh_tty(self):
        row = {**self.row, "model": "B10", "state": "running", "protected": False}
        argv = mgr.panel_command(self.profile, row)
        self.assertIn("-t", argv)
        parts = shlex.split(argv[-1])
        self.assertEqual(parts[-3], "panel")
        self.assertEqual(json.loads(parts[-1]), mgr.selection(row))
        for changes in ({"state": "stopped"}, {"protected": True}, {"model": "S38"}):
            with self.assertRaises(ValueError):
                mgr.panel_command(self.profile, {**row, **changes})

    def test_hybrid_secondary_console_preserves_remote_endpoint_protocol(self):
        row = {**self.row, "displays": [
            {"group": "station", "address": "0.0", "device": "3179-2", "port": 2325,
             "primary": True, "listeners": ["0.0.0.0"]},
            {"group": "twinax_station", "address": "4.0.0", "device": "3196-A1", "port": 2326,
             "primary": False, "listeners": ["0.0.0.0"]},
        ]}
        primary, cable = mgr.console_displays(row)
        self.assertTrue(primary.primary)
        with patch.object(mgr.core, "plain_telnet_command", return_value=["telnet-client"]) as plain, \
             patch.object(mgr.subprocess, "Popen") as popen:
            mgr.launch_console(self.profile, mgr.display_row(row, cable), {})
        plain.assert_called_once_with("lab.home", 2326, settings={})
        self.assertEqual(popen.call_args.args[0], ["telnet-client"])

    def test_twx1_secondary_requires_manual_client_and_keeps_listener_checks(self):
        row = {**self.row, "displays": [
            {"group": "twinax_station", "address": "4.0.0", "device": "External display",
             "port": 2326, "primary": False, "link": "twinax", "listeners": ["0.0.0.0"]},
        ]}
        target = mgr.display_row(row, mgr.console_displays(row)[0])
        self.assertEqual(target["console_protocol"], "TWX1")
        with patch.object(mgr.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(ValueError, "TWX1.*lab.home:2326"):
                mgr.launch_console(self.profile, target, {"terminal": {"mode": "em34xx"}})
            with self.assertRaisesRegex(ValueError, "loopback"):
                mgr.launch_console(self.profile, {**target, "listeners": ["127.0.0.1"]}, {})
        popen.assert_not_called()

    def test_one_time_ipl_command_and_stopped_requirement(self):
        service = {**self.row["service"], "ActiveState": "inactive",
                   "ExecStart": "{ path=/usr/bin/solstice ; argv[]=/usr/bin/solstice boot /home/user/v3r2-a02 --ipl A --keyswitch N ; ignore_errors=no ; pid=0 ; }"}
        row = {**self.row, "service": service, "state": "stopped"}
        argv = mgr.ipl_once_command(self.profile, row, "A", "M")
        self.assertIn("-t", argv)
        args = shlex.split(argv[-1])
        self.assertEqual(args[-3], "ipl_once")
        payload = json.loads(args[-1])
        self.assertEqual((payload["ipl"], payload["keyswitch"]), ("A", "M"))
        with self.assertRaises(ValueError):
            mgr.ipl_once_command(self.profile, {**row, "state": "running"}, "A", "M")
        with self.assertRaises(ValueError):
            mgr.ipl_once_command(self.profile, row, "D", "M")

    def test_legacy_unit_mapping_uses_actual_boot_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vm = root / "v3r2-a02"
            vm.mkdir()
            scope = {}
            # Load remote definitions without executing inventory or service operations.
            with patch.object(sys, "argv", ["remote", "inventory", temp, "{}"]):
                exec(mgr.REMOTE.rsplit("rows = inventory()", 1)[0], scope)
            props = {"LoadState": "loaded", "User": scope["account"], "NeedDaemonReload": "no",
                     "ExecStart": "{ path=/usr/bin/solstice ; argv[]=/usr/bin/solstice boot "
                                  + str(vm) + " --ipl A --keyswitch N ; ignore_errors=no ; pid=42 ; }"}
            self.assertEqual(scope["boot_vm"](props), ("v3r2-a02", "/usr/bin/solstice"))
            self.assertIsNone(scope["boot_vm"]({**props, "NeedDaemonReload": "yes"}))
            self.assertIsNone(scope["boot_vm"]({**props, "User": "not-the-ssh-account"}))
            self.assertIsNone(scope["boot_vm"]({**props, "ExecStart": props["ExecStart"].replace(" boot ", " config ")}))

    @patch.object(mgr.subprocess, "Popen")
    def test_generic_direct_console(self, popen):
        mgr.launch_console(self.profile, self.row, {"terminal":{"command":"client {address}"}})
        self.assertEqual(popen.call_args.args[0], ["client", "lab.home:2325"])

    def test_no_shell_or_localhost_only_generic_command(self):
        with self.assertRaises(ValueError):
            mgr.launch_console(self.profile, self.row, {"terminal":{"command":"client localhost:{port}"}})


if __name__ == "__main__":
    unittest.main()
