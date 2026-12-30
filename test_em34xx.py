import os
from pathlib import Path
import socket
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import solstice_launcher as core


class Em34xxTests(unittest.TestCase):
    def test_legacy_terminal_profiles_are_recovered_independently(self):
        settings = {"terminal": {"name": "em34xx", "mode": "em34xx", "command": sys.executable,
                                 "auto_launch": True, "previous_terminal": {
                                     "name": "TTerm for Linux", "command": 'ttermlinux -p "Demo {port}"'}},
                    "tterm": {"enabled": False, "db_path": "/example/tterm.db", "template": "Source"}}
        profiles = core.terminal_profiles(settings)
        self.assertEqual(core.terminal_mode(settings), "em34xx")
        self.assertEqual(profiles["tterm"]["command"], 'ttermlinux -p "Demo {port}"')
        self.assertEqual(profiles["tterm"]["template"], "Source")
        self.assertEqual(profiles["em34xx"]["command"], sys.executable)
        self.assertNotIn("terminal_profiles", settings)

    def test_profiles_reuse_and_preserve(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EM34XX_USER_DIR": root}):
            vm = Path(root) / "b10-test"
            terminal = core.em34xx_settings(sys.executable, True)
            argv = core.em34xx_command(terminal, "127.0.0.1", 2323, vm, "3179-2", target_os_override="V1R1M0")
            path = Path(argv[1])
            self.assertEqual(path.parent, Path(root).resolve() / "profiles")
            self.assertIn("V1R1M0", path.name)
            profile = tomllib.loads(path.read_text())
            self.assertEqual(profile["model"], "3487-HC")
            self.assertEqual(profile["session"][0], {"host": "127.0.0.1", "port": 2323, "tls": False})
            edited = path.read_text().replace("crt = true", "crt = false")
            path.write_text(edited)
            self.assertEqual(argv, core.em34xx_command(terminal, "127.0.0.1", 2323, vm, "3179-2", target_os_override="V1R1M0"))
            self.assertEqual(path.read_text(), edited)
            path.write_text(edited.replace("port = 2323", "port = 9999"))
            with self.assertRaisesRegex(ValueError, "conflicts"):
                core.em34xx_command(terminal, "127.0.0.1", 2323, vm, "3179-2", target_os_override="V1R1M0")
            self.assertIn("9999", path.read_text())
            other = core.em34xx_command(terminal, "127.0.0.1", 2323, vm, "3477-FC", target_os_override="V1R1M0")
            self.assertNotEqual(argv, other)
            self.assertEqual(tomllib.loads(Path(other[1]).read_text())["model"], "3477-FC")
            with self.assertRaises(ValueError):
                core.em34xx_command(terminal, "127.0.0.1", 2323, vm, "3196-A1")
            self.assertTrue(core.console_compatibility_warning("3477-FC", "V1R1M0"))
            self.assertFalse(core.console_compatibility_warning("3179-2", "V1R1M0"))
            self.assertFalse(core.console_compatibility_warning("3477-FC", "V2R3M0"))

    @patch("solstice_console_focus.mac_sessions", new=lambda command: [])
    def test_twx1_profile_explicit_launch_and_no_probe(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EM34XX_USER_DIR": root}):
            vm = Path(root) / "vm"
            vm.mkdir()
            (vm / "chassis.toml").write_text('[twinax_controller."2"]\n'
                '[twinax_station."2.0.0"]\nlink = "twinax"\nport = 5251\n')
            settings = {"terminal": core.em34xx_settings(sys.executable, True)}
            display = core.hw.console_displays(core.read_chassis(vm))[0]
            with patch.object(core, "console_reachable") as probe, \
                 patch.object(core, "wait_for_console") as wait, \
                 patch.object(core.subprocess, "Popen") as launch:
                with self.assertRaises(ValueError):
                    core.launch_terminal(vm, settings, display=display)
                core.maybe_launch_terminal(vm, settings, None)
                launch.assert_not_called()
                core.launch_terminal(vm, settings, display=display, twx1_model="3487-HC")
                probe.assert_not_called()
                wait.assert_not_called()
                launch.assert_called_once()
                path = Path(launch.call_args.args[0][1])
                profile = tomllib.loads(path.read_text())
                self.assertEqual(profile["format"], 4)
                self.assertEqual(profile["model"], "3487-HC")
                self.assertEqual(profile["session"], [{"host": "127.0.0.1",
                    "port": 5251, "tls": False, "protocol": "twx1"}])
                normal = core.em34xx_command(settings["terminal"], "127.0.0.1", 5251, vm, "3179-2")
                self.assertNotEqual(Path(normal[1]), path)
                path.write_text(path.read_text().replace('protocol = "twx1"', 'protocol = "tn5250"'))
                with self.assertRaisesRegex(ValueError, "conflicts"):
                    core.em34xx_command(settings["terminal"], "127.0.0.1", 5251, vm, "3487-HC", twx1=True)

    @patch("solstice_console_focus.mac_sessions", new=lambda command: [])
    def test_auto_launch_waits_for_console_and_spawns_managed_profile(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EM34XX_USER_DIR": root}):
            vm = Path(root) / "demo-vm"
            vm.mkdir()
            (vm / "chassis.toml").write_text(
                '[station."0.0"]\ndevice = "3179-2"\nport = 2323\n'
                '[listen]\naddresses = ["127.0.0.1"]\n')
            settings = {"terminal": core.em34xx_settings(sys.executable, True),
                        "tterm": {"enabled": True}}
            process = object()
            with patch.object(core, "wait_for_console", return_value=True) as ready, \
                 patch.object(core.subprocess, "Popen") as spawn, \
                 patch.object(core, "ensure_tterm_profile") as tterm:
                core.maybe_launch_terminal(vm, settings, process)
                ready.assert_called_once_with("127.0.0.1", 2323, process)
                spawn.assert_called_once()
                argv = spawn.call_args.args[0]
                self.assertEqual(argv[0], sys.executable)
                self.assertEqual(tomllib.loads(Path(argv[1]).read_text())["model"], "3487-HC")
                self.assertEqual(spawn.call_args.kwargs["cwd"], vm)
                tterm.assert_not_called()

    def test_disabled_or_unavailable_console_does_not_launch(self):
        with tempfile.TemporaryDirectory() as root:
            vm = Path(root) / "demo-vm"
            vm.mkdir()
            (vm / "chassis.toml").write_text(
                '[station."0.0"]\ndevice = "3179-2"\nport = 2323\n'
                '[listen]\naddresses = ["127.0.0.1"]\n')
            process = object()
            with patch.object(core, "wait_for_console", return_value=False) as ready, \
                 patch.object(core, "launch_terminal") as launch:
                core.maybe_launch_terminal(vm, {"terminal": core.em34xx_settings(sys.executable, False)}, process)
                ready.assert_not_called()
                core.maybe_launch_terminal(vm, {"terminal": core.em34xx_settings(sys.executable, True)}, process)
                ready.assert_called_once_with("127.0.0.1", 2323, process)
                launch.assert_not_called()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux socket semantics")
    def test_immediate_reuse_after_server_closes(self):
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            listener.listen()
            self.assertFalse(core.port_is_available(port))
            self.assertTrue(core.console_reachable("127.0.0.1", port))
            with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
                with listener.accept()[0] as server:
                    server.shutdown(socket.SHUT_WR)
                    self.assertEqual(client.recv(1), b"")
                    client.shutdown(socket.SHUT_WR)
                    server.settimeout(2)
                    self.assertEqual(server.recv(1), b"")
        self.assertTrue(core.port_is_available(port))
        self.assertFalse(core.console_reachable("127.0.0.1", port))
        with socket.socket() as next_listener:
            next_listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            next_listener.bind(("127.0.0.1", port))
            next_listener.listen()
            self.assertFalse(core.port_is_available(port))
