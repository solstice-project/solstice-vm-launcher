"""First-class TN5250 client configuration and console launch tests."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import solstice_hardware as hardware
import solstice_launcher as core
import solstice_remote_manager as remote


class ConsoleClientTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.settings_path = self.root / "settings.json"
        self.vm = self.root / "vm"
        self.vm.mkdir()
        self.chassis = self.vm / "chassis.toml"
        self.chassis.write_text(hardware.chassis("D02", 8, ["6103-030"], "6341-001", "3179-2", 2323))
        config = patch.object(core, "default_settings_path", return_value=self.settings_path)
        config.start()
        self.addCleanup(config.stop)

    def test_3476_conventional_only_and_exact_terminal_type(self):
        cfg = core.tomllib.loads(hardware.chassis("D02", 8, ["6103-030"], "6341-001", "3476-EA", 2323))
        self.assertEqual(core.console_device(cfg), "3476-EA")
        self.assertNotIn("3476-EA", hardware.CABLE_DISPLAYS)
        self.assertNotIn("3476-EA", core.EM34XX_MODELS)
        terminal = core.tn5250_client_settings("tn5250", sys.executable, False)
        self.assertEqual(core.tn5250_client_command(terminal, "localhost", 2323, "3476-EA", foreground=True),
                         [sys.executable, "env.TERM=IBM-3476-EA", "host=telnet:localhost:2323"])
        with self.assertRaisesRegex(ValueError, "No compatible em34xx"):
            core.em34xx_command({"command": sys.executable}, "localhost", 2323, self.vm, "3476-EA")

    def test_profile_schema_exact_model_and_no_overwrite(self):
        terminal = core.tn5250_client_settings("5250ng", sys.executable, False)
        for model, dimensions in [("3179-2", (24, 80)), ("3477-FC", (27, 132)),
                                  ("3477-FG", (27, 132)), ("5251-11", (24, 80)), ("3476-EA", (24, 80))]:
            with self.subTest(model=model):
                args = core.tn5250_client_command(terminal, "::1", 2323, model, create=False)
                self.assertEqual(args[:2], [sys.executable, "--load-session-from-file"])
                profile = Path(args[2])
                self.assertFalse(profile.exists())
                self.assertEqual(core.tn5250_client_command(terminal, "::1", 2323, model), args)
                self.assertEqual(profile.parent, self.root / "5250ng-sessions")
                data = json.loads(profile.read_text())
                self.assertEqual((data["hostname"], data["port"], data["deviceType"]), ("::1", 2323, "IBM-" + model))
                self.assertEqual((data["screenRows"], data["screenCols"]), dimensions)
                self.assertFalse(data["useTLS"])
                self.assertFalse({"username", "password", "mcpAllowed"}.intersection(data))
                self.assertEqual(core.tn5250_client_command(terminal, "::1", 2323, model), args)
                profile.write_text("user contents")
                with self.assertRaisesRegex(ValueError, "Conflicting 5250ng session file"):
                    core.tn5250_client_command(terminal, "::1", 2323, model)
                self.assertEqual(profile.read_text(), "user contents")

    def test_curses_argv_and_path_discovery(self):
        client = str(self.root / "client programs" / "tn5250")
        wrapper = str(self.root / "my terminal")
        with patch.object(core.shutil, "which", side_effect={"tn5250": client, wrapper: wrapper}.get):
            terminal = core.tn5250_client_settings("tn5250", "", True, wrapper)
            argv = core.tn5250_client_command(terminal, "2001:db8::1", 2500, "3477-FC")
        self.assertEqual(argv, [wrapper, "-e", client, "env.TERM=IBM-3477-FC", "host=telnet:[2001:db8::1]:2500"])

    def test_curses_uses_literal_telnet_stream_and_bypasses_profile_names(self):
        terminal = core.tn5250_client_settings("tn5250", sys.executable, False)
        args = core.tn5250_client_command(terminal, "ssl", 2323, "3179-2", foreground=True)
        self.assertEqual(args[-1], "host=telnet:ssl:2323")

    def test_reports_missing_executables_models_and_invalid_endpoint(self):
        for name in core.TN5250_CLIENTS:
            with (self.subTest(client=name),
                  patch.object(core.shutil, "which", return_value=None),
                  self.assertRaisesRegex(ValueError, f"{name} executable not found.*https://")):
                core.tn5250_client_settings(name, "", False)
        terminal = core.tn5250_client_settings("tn5250", sys.executable, False)
        with patch.object(core.shutil, "which", side_effect=lambda path: None if path == "xterm" else path):
            with self.assertRaisesRegex(ValueError, "xterm executable not found"):
                core.tn5250_client_command(terminal, "localhost", 2323, "3179-2")
        for model in ("", "3278-2"):
            with self.assertRaisesRegex(ValueError, "no supported terminal model"):
                core.tn5250_client_command(terminal, "localhost", 2323, model)
        for host in ("-foo", "ssl:host", "env.TERM=other", "host;touch", "host name"):
            with self.subTest(host=host), self.assertRaisesRegex(ValueError, "Invalid console host"):
                core.tn5250_client_command(terminal, host, 2323, "3179-2")

    def test_text_settings_migrate_and_switch_independent_profiles(self):
        old = {"terminal": {"mode": "em34xx", "command": "/optional/em34xx", "auto_launch": True,
                            "previous_terminal": {"name": "Legacy", "command": "legacy {address}"}},
               "tterm": {"db_path": "/optional/tterm.db", "template": "3179-2"}}
        with patch.object(core, "ask", side_effect=["1", sys.executable, "y"]):
            core.tn5250_settings_menu(old, self.settings_path)
        settings = core.load_settings(self.settings_path)
        self.assertEqual(core.terminal_mode(settings), "5250ng")
        self.assertEqual(core.terminal_profiles(settings)["custom"]["command"], "legacy {address}")
        with patch.object(core, "ask", side_effect=["2", sys.executable, sys.executable, "n"]):
            core.tn5250_settings_menu(settings, self.settings_path)
        profiles = core.terminal_profiles(core.load_settings(self.settings_path))
        self.assertEqual(profiles["tterm"]["template"], "3179-2")
        self.assertEqual(profiles["em34xx"]["command"], "/optional/em34xx")
        self.assertTrue(profiles["5250ng"]["auto_launch"])
        self.assertEqual(profiles["tn5250"]["wrapper"], sys.executable)

    def test_auto_launch_discovers_path_only_after_listener_ready(self):
        terminal = {"mode": "5250ng", "name": "5250ng", "command": "", "auto_launch": True}
        with (patch.object(core, "wait_for_console", side_effect=[False, True]) as wait,
              patch.object(core.shutil, "which", return_value=sys.executable),
              patch.object(core.subprocess, "Popen") as popen):
            vm_process = Mock()
            core.maybe_launch_terminal(self.vm, {"terminal": terminal}, vm_process)
            popen.assert_not_called()
            core.maybe_launch_terminal(self.vm, {"terminal": terminal}, vm_process)
        self.assertEqual(wait.call_args.args, ("127.0.0.1", 2323, vm_process))
        args = popen.call_args.args[0]
        self.assertEqual(json.loads(Path(args[2]).read_text())["deviceType"], "IBM-3179-2")

    def test_text_foreground_uses_inherited_tty_and_waits(self):
        terminal = core.tn5250_client_settings("tn5250", sys.executable, False)
        with (patch.object(core, "console_reachable", return_value=True),
              patch.object(core.sys.stdin, "isatty", return_value=True),
              patch.object(core.sys.stdout, "isatty", return_value=True),
              patch.object(core.sys.stderr, "isatty", return_value=True),
              patch.object(core.subprocess, "Popen") as popen):
            popen.return_value.wait.return_value = 0
            core.launch_terminal(self.vm, {"terminal": terminal}, interactive=True)
        popen.assert_called_once_with([sys.executable, "env.TERM=IBM-3179-2", "host=telnet:127.0.0.1:2323"], cwd=self.vm)
        popen.return_value.wait.assert_called_once_with()
        self.assertFalse((self.vm / "launcher-logs").exists())

    def test_remote_uses_observed_listener_and_station(self):
        profile = SimpleNamespace(console_host="guest.example", host="user@ssh.example")
        row = {"name": "Remote VM", "port": 2477, "listeners": ["0.0.0.0"], "console_device": "3477-FG"}
        terminal = core.tn5250_client_settings("tn5250", sys.executable, False, sys.executable)
        with (patch.object(core, "read_chassis", side_effect=AssertionError("remote read local chassis")),
              patch.object(remote.subprocess, "Popen") as popen):
            remote.launch_console(profile, row, {"terminal": terminal})
            popen.assert_called_once()
            self.assertEqual(popen.call_args.args[0],
                             [sys.executable, "-e", sys.executable, "env.TERM=IBM-3477-FG", "host=telnet:guest.example:2477"])
            with self.assertRaisesRegex(ValueError, "loopback-only"):
                remote.launch_console(profile, dict(row, listeners=["127.0.0.1"]), {"terminal": terminal})
            with self.assertRaisesRegex(ValueError, "listener not observed"):
                remote.launch_console(profile, dict(row, listeners=[]), {"terminal": terminal})

    def test_remote_5250ng_uses_ssh_host_when_no_console_host_is_set(self):
        profile = SimpleNamespace(console_host="", host="user@ssh.example")
        row = {"name": "VM", "port": 2477, "listeners": ["::"], "console_device": "3477-FC"}
        terminal = core.tn5250_client_settings("5250ng", sys.executable, False)
        with patch.object(remote.subprocess, "Popen") as popen:
            remote.launch_console(profile, row, {"terminal": terminal})
        data = json.loads(Path(popen.call_args.args[0][2]).read_text())
        self.assertEqual((data["hostname"], data["port"], data["deviceType"]),
                         ("ssh.example", 2477, "IBM-3477-FC"))

    @unittest.skipIf(os.name == "nt", "fixture uses a POSIX executable script")
    def test_wrapper_exit_does_not_stop_vm_and_console_can_reopen(self):
        wrapper = self.root / "terminal wrapper"
        wrapper.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        wrapper.chmod(0o700)
        vm_process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(vm_process.wait)
        self.addCleanup(vm_process.terminate)
        terminal = core.tn5250_client_settings("tn5250", sys.executable, False, str(wrapper))
        with patch.object(core, "console_reachable", return_value=True):
            for _ in range(2):
                client = core.launch_terminal(self.vm, {"terminal": terminal})
                self.assertEqual(client.wait(timeout=5), 0)
                self.assertIsNone(vm_process.poll())
        logs = list((self.vm / "launcher-logs").glob("*.log"))
        self.assertEqual(len(logs), 2)
        for log in logs:
            self.assertEqual(log.read_text().splitlines(),
                             ["-e", sys.executable, "env.TERM=IBM-3179-2", "host=telnet:127.0.0.1:2323"])
