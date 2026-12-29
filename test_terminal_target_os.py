"""Terminal title placeholders use only the VM's read-only catalog metadata."""
from pathlib import Path
import json
import sqlite3
from contextlib import closing
from unittest.mock import patch, Mock
import tempfile
import unittest

import solstice_launcher as launcher
import solstice_lineage as lineage


class TargetOSTerminalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.vm = Path(temp.name) / "test-vm"
        self.vm.mkdir()

    def render(self):
        return launcher.terminal_command(
            'client --title "{vm_name} - {target_os}" --connect {address}',
            "127.0.0.1", 2325, self.vm)

    def test_title_updates_with_catalog_release(self):
        lineage.set_target_release(self.vm, "V3R2M0")
        path = self.vm / lineage.FILENAME
        original = path.read_bytes()
        self.assertEqual(self.render(),
                         ["client", "--title", "test-vm - V3R2M0",
                          "--connect", "127.0.0.1:2325"])
        self.assertEqual(path.read_bytes(), original)
        lineage.set_target_release(self.vm, "V1R1")
        self.assertEqual(self.render()[2], "test-vm - V1R1")

    def test_unknown_and_invalid_metadata_are_safe(self):
        path = self.vm / lineage.FILENAME
        self.assertEqual(self.render()[2], "test-vm - Unknown")
        self.assertFalse(path.exists())
        lineage.set_target_release(self.vm, None)
        self.assertEqual(self.render()[2], "test-vm - Unknown")
        path.write_text("invalid json")
        self.assertEqual(self.render()[2], "test-vm - Unknown")
        self.assertEqual(path.read_text(), "invalid json")

    def test_existing_commands_unchanged(self):
        lineage.set_target_release(self.vm, "V2R3")
        self.assertEqual(launcher.terminal_command(
            'ttermlinux -p "Solstice {port}"', "127.0.0.1", 2325, self.vm),
            ["ttermlinux", "-p", "Solstice 2325"])
        self.assertEqual(launcher.terminal_command(
            'client --title "{vm_name}" {address}', "127.0.0.1", 2325, self.vm),
            ["client", "--title", "test-vm", "127.0.0.1:2325"])


    def test_managed_name_validation(self):
        lineage.set_target_release(self.vm, "V3R2")
        command = 'ttermlinux -p "{vm_name} - {target_os} - {port}" -m'
        args, name = launcher.tterm_profile_command(command, "127.0.0.1", 2325, self.vm)
        self.assertEqual(name, "test-vm - V3R2 - 2325")
        self.assertEqual(args, ["ttermlinux", "-p", name, "-m"])
        for bad in ('ttermlinux -p "Solstice {target_os}"',
                    'ttermlinux -p "Solstice {port}, other"',
                    'ttermlinux -p "Solstice {port}" -d',
                    'other -p "Solstice {port}"',
                    'ttermlinux -p "Solstice {port} {address}"'):
            with self.subTest(command=bad), self.assertRaises(ValueError):
                launcher.tterm_managed_template(bad)
        self.assertEqual(launcher.tterm_profile_command(
            'ttermlinux -p "Solstice {port}"', "127.0.0.1", 2325, self.vm)[1],
            "Solstice 2325")

    def test_managed_launch_creates_exact_profile_and_reuses_it(self):
        import solstice_hardware as hw
        (self.vm / "chassis.toml").write_text(
            hw.chassis("D02", 8, ["6103-030"], "6341-001", "3179-2", 2325))
        lineage.set_target_release(self.vm, "V3R2M0")
        db_path = self.vm.parent / "tterm.db"
        with closing(sqlite3.connect(db_path)) as db, db:
            db.executescript("""
                CREATE TABLE keymap (id INTEGER PRIMARY KEY, name TEXT, emulation TEXT, prop TEXT);
                CREATE TABLE profile (id INTEGER PRIMARY KEY, name TEXT, description TEXT,
                    host TEXT, emul TEXT, comms TEXT, keymap_id INTEGER REFERENCES keymap(id),
                    comms_prop TEXT, emul_prop TEXT, session_prop TEXT);
            """)
            db.execute("INSERT INTO keymap VALUES (?, ?, ?, ?)",
                       (1, "Keyboard", "ibm5250", json.dumps({"ibm5250": {"Keys": [1]}})))
            db.execute("INSERT INTO profile VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (1, "Source", "user template", "original", "ibm5250", "telnet", 1,
                        json.dumps({"telnet": {"Host": "original", "PortNo": "23", "Password": "secret"}}),
                        json.dumps({"ibm5250": {"IBM 5250 Mode": "54"}}),
                        json.dumps({"AutoConnect": "false", "StartMacro": "secret"})))
        settings = {"terminal": {"command": 'ttermlinux -p "Solstice {target_os} - {port}"'},
                    "tterm": {"enabled": True, "db_path": str(db_path),
                              "template": "Source", "prefix": "Solstice"}}
        name = "Solstice V3R2M0 - 2325"
        with patch.object(launcher.subprocess, "Popen", return_value=Mock(pid=123)) as spawn:
            launcher.launch_terminal(self.vm, settings, check_ready=False)
            self.assertEqual(spawn.call_args.args[0], ["ttermlinux", "-p", name])
            launcher.launch_terminal(self.vm, settings, check_ready=False)
        with closing(sqlite3.connect(db_path)) as db:
            rows = db.execute("SELECT name, host, keymap_id, comms_prop, session_prop FROM profile ORDER BY id").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][:3], ("Source", "original", 1))
        self.assertEqual(rows[1][:3], (name, "127.0.0.1", 1))
        comms = json.loads(rows[1][3])["telnet"]
        self.assertEqual(comms["PortNo"], "2325")
        self.assertEqual(comms["Password"], "")
        self.assertEqual(json.loads(rows[1][4])["StartMacro"], "")
        self.assertEqual(len(list(db_path.parent.glob("tterm.db.backup-*"))), 1)

        # A manually created profile with the same name must never be overwritten.
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("UPDATE profile SET description = 'manual' WHERE name = ?", (name,))
        with patch.object(launcher.subprocess, "Popen") as spawn:
            with self.assertRaises(ValueError):
                launcher.launch_terminal(self.vm, settings, check_ready=False)
            spawn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
