"""Regression tests. Run from the package root: python3 -m unittest discover -s tests -v"""

import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import unittest
from unittest import mock

import solstice_launcher as launcher


SAMPLE = '''# Solstice sample chassis
format = 2

[machine]
model = "D02"
feature = "2584"
main_store = 16       # MB
environment = "hardware"
image = "cisc-v3r2-tape"

[station."0.0"]
device = "3179-2"
port = 2325           # console listener

[listen]
addresses = ["127.0.0.1"] # socket addresses

[disk_unit.1]
type = "6104-030"
image = "storage/dasd0.qcow2"
load_source = true

[tape]
type = "6343-001"
'''


class LauncherTests(unittest.TestCase):
    def test_explicit_media_root_does_not_scan_other_checkouts(self):
        media = self.root / "media"
        media.mkdir()
        with mock.patch.object(launcher, "discover_media", return_value=[]) as discover:
            with mock.patch.object(launcher, "ask", return_value="-"):
                self.assertEqual(launcher.select_tape(media_root=media), "")
        discover.assert_called_once_with(media, "tapes")

    def test_lineage_migration_blank_path_cancels(self):
        settings = {"vm_root": str(self.root), "archived_vms": {}}
        with mock.patch.object(launcher, "ask", side_effect=["m", "", "b"]):
            launcher.lineage_menu(settings)
        self.assertFalse((self.vm / "vm-lineage.json").exists())

    def test_confirmation_accepts_short_yes_and_defaults_to_no(self):
        for answer, expected in (("y", True), ("Y", True), ("yes", True), ("YES", True),
                                 ("", False), ("n", False), ("no", False), ("typo", False)):
            with self.subTest(answer=answer), mock.patch("builtins.input", return_value=answer):
                self.assertEqual(launcher.confirm("Proceed?"), expected)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.vm = self.make_vm("demo-v2r3")

    def make_vm(self, name):
        vm = self.root / name
        vm.mkdir()
        (vm / "chassis.toml").write_text(SAMPLE, encoding="utf-8")
        (vm / "storage").mkdir()
        (vm / "storage" / "dasd0.qcow2").write_bytes(b"solstice-qcow2-test-placeholder")
        return vm

    @unittest.skipUnless(launcher.deletion_supported(), "safe deletion requires Linux")
    def test_delete_vm_preserves_other_files_and_clears_preferences(self):
        other = self.make_vm("keep-me")
        shared = self.root / "shared.tap"
        shared.write_bytes(b"shared media")
        (self.vm / "external.tap").symlink_to(shared)
        (self.vm / "other-vm").symlink_to(other, target_is_directory=True)
        settings_path = self.root / "settings.json"
        settings = launcher.load_settings(settings_path)
        settings.update(vm_root=str(self.root), media_root=str(self.root))
        key, keep = str(self.vm.resolve()), str(other.resolve())
        for field in ("archived_vms", "vm_builds", "boot"):
            settings[field] = {key: {}, keep: {}}
        settings["sessions"] = [{"vm": key}, {"vm": keep}]
        launcher.save_settings(settings_path, settings)
        target, identity = launcher.deletion_target(self.vm, settings_path)
        self.assertTrue(target.is_dir())
        launcher.delete_vm(target, settings_path, identity)
        self.assertFalse(self.vm.exists())
        self.assertTrue((other / "storage" / "dasd0.qcow2").is_file())
        self.assertEqual(shared.read_bytes(), b"shared media")
        self.assertFalse(list(self.root.glob(".deleting-*")))
        saved = launcher.load_settings(settings_path)
        for field in ("archived_vms", "vm_builds", "boot"):
            self.assertEqual(saved[field], {keep: {}})
        self.assertEqual(saved["sessions"], [{"vm": keep}])

    @unittest.skipUnless(launcher.deletion_supported(), "safe deletion requires Linux")
    def test_delete_vm_refuses_protected_running_changed_and_mounts(self):
        import fcntl
        settings_path = self.root / "settings.json"
        settings = launcher.load_settings(settings_path)
        settings.update(vm_root=str(self.root), media_root=str(self.root))
        launcher.save_settings(settings_path, settings)
        target, identity = launcher.deletion_target(self.vm, settings_path)
        marker = self.vm / launcher.TEMPLATE_MARKER
        marker.touch()
        with self.assertRaisesRegex(ValueError, "Protected template"):
            launcher.delete_vm(target, settings_path, identity)
        marker.unlink()
        with (self.vm / ".lock").open("wb") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, "running or unknown"):
                launcher.delete_vm(target, settings_path, identity)
        with self.assertRaisesRegex(ValueError, "changed after confirmation"):
            launcher.delete_vm(target, settings_path, (identity[0], identity[1] + 1))
        with mock.patch.object(launcher, "_reject_vm_mounts", side_effect=ValueError("mount point")):
            with self.assertRaisesRegex(ValueError, "mount point"):
                launcher.delete_vm(target, settings_path, identity)
        alias = self.root / "alias"
        alias.symlink_to(self.vm, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "real VM directory"):
            launcher.deletion_target(alias, settings_path)
        self.assertTrue((self.vm / "storage" / "dasd0.qcow2").is_file())

    def make_tterm_db(self):
        """Minimal representative copy of the uploaded TTerm profile schema."""
        path = self.root / "tterm.db"
        with sqlite3.connect(path) as db:
            db.executescript("""
                CREATE TABLE keymap (id INTEGER PRIMARY KEY, name TEXT, emulation TEXT, prop TEXT);
                CREATE TABLE profile (
                    id INTEGER PRIMARY KEY, user_id INTEGER, parent_id INTEGER,
                    name TEXT, description TEXT, comms TEXT, emul TEXT, host TEXT,
                    keymap_id INTEGER REFERENCES keymap(id), session_prop TEXT,
                    comms_prop TEXT, emul_prop TEXT
                );
            """)
            db.execute("INSERT INTO keymap VALUES (6, ?, ?, ?)",
                       ("My right-Ctrl to Enter map", "ibm5250",
                        json.dumps({"ibm5250": {"Keys": {"269": "52"}}})))
            db.execute("""INSERT INTO profile (
                id,name,description,comms,emul,host,keymap_id,session_prop,comms_prop,emul_prop
            ) VALUES (1,?,?,?,?,?,?,?,?,?)""",
                       ("working-v2r3", "Original profile", "telnet", "ibm5250", "localhost", 6,
                        json.dumps({"AutoConnect": "false", "Password": "test-secret",
                                    "ConnectMacro": "test-login-macro"}),
                        json.dumps({"telnet": {"Host": "localhost", "PortNo": "2325",
                                               "Password": "test-secret"}}),
                        json.dumps({"ibm5250": {"IBM 5250 Mode": "54", "MapEnterToFieldPlus": "true"}})))
        return path

    def test_detect_vm_and_read_console(self):
        self.assertEqual(launcher.list_vms(self.root), [self.vm])
        chassis = launcher.read_chassis(self.vm)
        self.assertEqual(launcher.console_port(chassis), 2325)
        self.assertIn("RAM=16 MB", launcher.vm_summary(self.vm))

    def test_edit_console_preserves_comments_and_creates_backup(self):
        before = (self.vm / "chassis.toml").read_text()
        backup = launcher.update_chassis(self.vm, 'station."0.0"', "port", "2405")
        after = (self.vm / "chassis.toml").read_text()
        self.assertEqual(backup.read_text(), before)
        self.assertIn("port = 2405", after)
        self.assertIn("# console listener", after)
        self.assertEqual(launcher.console_port(launcher.read_chassis(self.vm)), 2405)
        self.assertEqual(launcher.read_chassis(self.vm)["machine"]["main_store"], 16)

    def test_edit_memory_and_bind_address(self):
        launcher.update_chassis(self.vm, "machine", "main_store", "32")
        launcher.update_chassis(self.vm, "listen", "addresses", '["0.0.0.0"]')
        cfg = launcher.read_chassis(self.vm)
        self.assertEqual(cfg["machine"]["main_store"], 32)
        self.assertEqual(cfg["listen"]["addresses"], ["0.0.0.0"])
        self.assertEqual(cfg["disk_unit"]["1"]["image"], "storage/dasd0.qcow2")

    def test_invalid_edit_never_changes_chassis(self):
        source = self.vm / "chassis.toml"
        before = source.read_bytes()
        with self.assertRaises(ValueError):
            launcher.update_chassis(self.vm, 'station."9.9"', "port", "2405")
        with self.assertRaises(launcher.tomllib.TOMLDecodeError):
            launcher.update_chassis(self.vm, "machine", "main_store", "not-a-number")
        self.assertEqual(before, source.read_bytes())

    def test_clone_copies_storage_and_changes_port_only_in_clone(self):
        target = self.root / "demo-v2r3-clone"
        self.assertEqual(launcher.clone_vm(self.vm, target, new_port=2326, prefer_reflink=False), target)
        self.assertEqual((target / "storage" / "dasd0.qcow2").read_bytes(), b"solstice-qcow2-test-placeholder")
        self.assertEqual(launcher.console_port(launcher.read_chassis(self.vm)), 2325)
        self.assertEqual(launcher.console_port(launcher.read_chassis(target)), 2326)
        with self.assertRaises(FileExistsError):
            launcher.clone_vm(self.vm, target, new_port=2327, prefer_reflink=False)

    def test_clone_inherits_target_release_with_independent_lineage(self):
        import solstice_lineage as lineage
        parent = lineage.set_target_release(self.vm, "V2R1M0")
        target = self.root / "v2r1-clone"
        launcher.clone_vm(self.vm, target, new_port=2326, prefer_reflink=False)
        child = lineage.read(target)
        self.assertEqual(child["target_os400_release"], "V2R1M0")
        self.assertEqual(child["parent_id"], parent["id"])
        self.assertNotEqual(child["id"], parent["id"])
        self.assertEqual(child["name"], target.name)
        lineage.set_target_release(target, "V3R1")
        self.assertEqual(lineage.read(self.vm)["target_os400_release"], "V2R1M0")
        self.assertEqual(lineage.read(target)["target_os400_release"], "V3R1")

    def test_clone_preserves_unknown_target_release(self):
        import solstice_lineage as lineage
        for index, explicit in enumerate((False, True)):
            source = self.make_vm(f"unknown-source-{index}")
            if explicit:
                lineage.set_target_release(source, "Unknown")
            target = self.root / f"unknown-clone-{index}"
            launcher.clone_vm(source, target, new_port=2326 + index, prefer_reflink=False)
            child = lineage.read(target)
            self.assertIsNone(child.get("target_os400_release"))
            self.assertEqual("target_os400_release" in child, explicit)

    def test_clone_rejects_external_or_linked_disk_images(self):
        chassis = self.vm / "chassis.toml"
        original = chassis.read_text()
        chassis.write_text(original.replace('image = "storage/dasd0.qcow2"', 'image = "/tmp/shared.qcow2"'))
        with self.assertRaisesRegex(ValueError, "absolute path"):
            launcher.clone_vm(self.vm, self.root / "unsafe", new_port=2326, prefer_reflink=False)
        chassis.write_text(original)
        (self.vm / "storage" / "dasd0.qcow2").rename(self.vm / "storage" / "original.qcow2")
        try:
            (self.vm / "storage" / "dasd0.qcow2").symlink_to("original.qcow2")
        except (OSError, NotImplementedError):
            self.skipTest("Symlink creation not permitted on this platform")
        with self.assertRaisesRegex(ValueError, "linked disk"):
            launcher.clone_vm(self.vm, self.root / "unsafe", new_port=2326, prefer_reflink=False)

    def test_port_selection_avoids_existing_vm_config(self):
        self.make_vm("v3r1-installed")
        self.assertNotEqual(launcher.suggest_port(self.root, 2325), 2325)

    def test_port_selection_avoids_bound_socket(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            allocated = sock.getsockname()[1]
            if allocated >= 1024:
                self.assertFalse(launcher.port_is_available(allocated))
                suggested = launcher.suggest_port(self.root, allocated)
                self.assertNotEqual(suggested, allocated)

    def test_risc_chassis_profiles_and_optical_boot(self):
        import solstice_hardware as hw
        import tomllib
        for model, feature in hw.RISC_MODELS.items():
            config = tomllib.loads(hw.chassis(model, 128, ["6607-050", "6719-050"],
                                             "6380-001", "3179-2", 2325))
            self.assertTrue(hw.risc_chassis(config))
            self.assertEqual(config["machine"]["feature"], feature)
            self.assertEqual(config["disk_controller"]["type"], "6717-050")
            if model != "150":
                self.assertEqual(config["machine"]["hardware_model"], "150")
        sim = tomllib.loads(hw.chassis("150", 512, ["6607-050"], None,
                                     "3179-2", 2325, environment="simulator"))
        self.assertEqual(sim["machine"]["environment"], "simulator")
        self.assertNotIn("hardware_model", sim["machine"])
        self.assertEqual(launcher.boot_command("solstice", self.vm, "D", "M",
                                             cdrom="/media/LIC.iso")[-2:],
                         ["--cdrom", "/media/LIC.iso"])
        with self.assertRaises(ValueError):
            hw.chassis("400", 128, ["6607-050"], None, "3179-2", 2325,
                       environment="simulator")

    def test_boot_command_matching_known_solstice_flags(self):
        self.assertEqual(
            launcher.boot_command("solstice", self.vm, "A", "N"),
            ["solstice", "boot", str(self.vm), "--ipl", "A", "--keyswitch", "N"],
        )
        self.assertEqual(launcher.boot_command("solstice", self.vm, "D", "M", "/media/V3R1.tap")[-2:],
                         ["--tape", "/media/V3R1.tap"])
        with self.assertRaises(ValueError):
            launcher.boot_command("solstice", self.vm, "D", "M")
        with self.assertRaisesRegex(ValueError, "exactly one"):
            launcher.boot_command("solstice", self.vm, "D", "M", "/media/tape.tap", cdrom="/media/disc.iso")
        self.assertEqual(launcher.boot_command("solstice", self.vm, "A", "N", "/media/tape.tap", cdrom="/media/disc.iso")[-4:], ["--tape", "/media/tape.tap", "--cdrom", "/media/disc.iso"])

    def test_settings_round_trip(self):
        settings_file = self.root / "launcher.json"
        data = {"vm_root": str(self.root), "solstice": "/bin/solstice", "boot": {}, "sessions": []}
        launcher.save_settings(settings_file, data)
        self.assertEqual(launcher.load_settings(settings_file)["vm_root"], str(self.root))
        self.assertEqual(launcher.load_settings(settings_file)["terminal"]["auto_launch"], False)

    def test_terminal_command_uses_correct_vm_port(self):
        command = launcher.terminal_command(
            '"Terminal Client" --host {host} --port {port} --term {terminal_type} --vm {vm_name}',
            "127.0.0.1", 2326, self.vm,
        )
        self.assertEqual(command, ["Terminal Client", "--host", "127.0.0.1",
                                   "--port", "2326", "--term", "IBM-3179-2", "--vm", self.vm.name])

    def test_terminal_template_handles_ipv6_and_rejects_unknown_placeholders(self):
        self.assertEqual(launcher.terminal_command("client {address}", "::1", 2500, self.vm),
                         ["client", "[::1]:2500"])
        with self.assertRaisesRegex(ValueError, "placeholder"):
            launcher.terminal_command("client {bad_argument} {port}", "localhost", 2325, self.vm)
        with self.assertRaisesRegex(ValueError, "include"):
            launcher.terminal_command("client {host}", "localhost", 2325, self.vm)

    def test_terminal_chooses_localhost_for_wildcard_listeners(self):
        config = launcher.read_chassis(self.vm)
        self.assertEqual(launcher.console_host(config), "127.0.0.1")
        config["listen"]["addresses"] = ["0.0.0.0"]
        self.assertEqual(launcher.console_host(config), "127.0.0.1")

    def test_port_probe_does_not_connect_to_console(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            sock.listen()
            self.assertTrue(launcher.console_reachable("127.0.0.1", port))
            self.assertFalse(launcher.console_reachable("127.0.0.1", 0))

    def test_launch_terminal_uses_argv_without_shell(self):
        settings = {"terminal": {"name": "Test client", "command": "test-client {address}"}}
        with mock.patch.object(launcher.subprocess, "Popen") as process:
            process.return_value.pid = 1234
            launcher.launch_terminal(self.vm, settings, check_ready=False)
        positional, keyword = process.call_args
        self.assertEqual(positional[0], ["test-client", "127.0.0.1:2325"])
        self.assertNotIn("shell", keyword)
        self.assertEqual(keyword["cwd"], self.vm)

    def test_terminal_settings_persist(self):
        cfg = {"terminal": {"name": "", "command": "", "auto_launch": False}}
        path = self.root / "settings.json"
        with mock.patch.object(launcher, "ask", side_effect=["My 5250", "terminal {address}", "y"]):
            launcher.terminal_settings_menu(cfg, path)
        saved = launcher.load_settings(path)["terminal"]
        self.assertEqual(saved["name"], "My 5250")
        self.assertEqual(saved["command"], "terminal {address}")
        self.assertTrue(saved["auto_launch"])

    def test_auto_launch_waits_for_console(self):
        config = {"terminal": {"name": "Test", "command": "client {address}", "auto_launch": True}}
        with mock.patch.object(launcher, "wait_for_console", return_value=True) as wait, \
                mock.patch.object(launcher, "launch_terminal") as launch:
            launcher.maybe_launch_terminal(self.vm, config, mock.Mock())
        wait.assert_called_once()
        launch.assert_called_once_with(self.vm, config, check_ready=False)

    def test_tterm_profile_clone_preserves_custom_keyboard_and_3179_model(self):
        db_path = self.make_tterm_db()
        self.assertEqual(launcher.tterm_profiles(db_path)[0]["keymap_name"],
                         "My right-Ctrl to Enter map")
        name, backup = launcher.ensure_tterm_profile(
            db_path, "working-v2r3", "Solstice", "127.0.0.1", 2326)
        self.assertEqual(name, "Solstice 2326")
        self.assertIsNotNone(backup)
        self.assertTrue(backup.is_file())
        if launcher.os.name != "nt":
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        with sqlite3.connect(db_path) as db:
            db.row_factory = sqlite3.Row
            original = db.execute("SELECT * FROM profile WHERE id=1").fetchone()
            generated = db.execute("SELECT * FROM profile WHERE name=?", (name,)).fetchone()
            self.assertEqual(original["host"], "localhost")
            self.assertEqual(generated["keymap_id"], original["keymap_id"])
            self.assertEqual(generated["emul"], "ibm5250")
            self.assertEqual(generated["host"], "127.0.0.1")
            self.assertEqual(json.loads(generated["emul_prop"])["ibm5250"]["IBM 5250 Mode"], "54")
            self.assertEqual(json.loads(generated["comms_prop"])["telnet"]["PortNo"], "2326")
            self.assertEqual(json.loads(generated["comms_prop"])["telnet"]["Host"], "127.0.0.1")
            self.assertEqual(json.loads(generated["comms_prop"])["telnet"]["Password"], "")
            self.assertEqual(json.loads(generated["session_prop"])["AutoConnect"], "true")
            self.assertEqual(json.loads(generated["session_prop"])["ConnectMacro"], "")
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("SELECT count(*) FROM profile").fetchone()[0], 2)
        with sqlite3.connect(backup) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM profile").fetchone()[0], 1)

        # Reusing the same port is read-only and does not generate another backup.
        self.assertEqual(launcher.ensure_tterm_profile(
            db_path, "working-v2r3", "Solstice", "127.0.0.1", 2326), (name, None))
        self.assertEqual(len(list(self.root.glob("tterm.db.backup-*"))), 1)

    def test_tterm_refuses_to_overwrite_unmanaged_name_or_wrong_model(self):
        db_path = self.make_tterm_db()
        with sqlite3.connect(db_path) as db:
            db.execute("UPDATE profile SET name=? WHERE id=1", ("Solstice 2326",))
        with self.assertRaisesRegex(ValueError, "template"):
            launcher.ensure_tterm_profile(db_path, "working-v2r3", "Solstice", "localhost", 2326)
        with sqlite3.connect(db_path) as db:
            db.execute("UPDATE profile SET name=? WHERE id=1", ("working-v2r3",))
            db.execute("INSERT INTO profile (name,description) VALUES (?,?)",
                       ("Solstice 2326", "Manually created"))
        with self.assertRaisesRegex(ValueError, "will not be overwritten"):
            launcher.ensure_tterm_profile(db_path, "working-v2r3", "Solstice", "localhost", 2326)
        self.assertEqual(list(self.root.glob("tterm.db.backup-*")), [])
        with sqlite3.connect(db_path) as db:
            db.execute("DELETE FROM profile WHERE name='Solstice 2326'")
            db.execute("UPDATE profile SET emul_prop=? WHERE id=1",
                       (json.dumps({"ibm5250": {"IBM 5250 Mode": "62"}}),))
        with self.assertRaisesRegex(ValueError, "3179-2"):
            launcher.ensure_tterm_profile(db_path, "working-v2r3", "Solstice", "localhost", 2326)

    def test_launch_terminal_automatically_creates_tterm_profile(self):
        db_path = self.make_tterm_db()
        settings = {"terminal": {"name": "TTerm for Linux",
                                 "command": 'ttermlinux -p "Solstice {port}"',
                                 "auto_launch": False},
                    "tterm": {"enabled": True, "db_path": str(db_path),
                              "template": "working-v2r3", "prefix": "Solstice"}}
        with mock.patch.object(launcher.subprocess, "Popen") as process:
            process.return_value.pid = 4567
            launcher.launch_terminal(self.vm, settings, check_ready=False)
        self.assertEqual(process.call_args.args[0], ["ttermlinux", "-p", "Solstice 2325"])
        with sqlite3.connect(db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM profile").fetchone()[0], 2)

    def test_tterm_settings_menu_keeps_preferred_keyboard_map(self):
        db_path = self.make_tterm_db()
        settings = {"terminal": {"auto_launch": False}, "tterm": {"enabled": False}}
        path = self.root / "settings.json"
        with mock.patch.object(launcher, "ask", side_effect=[str(db_path), "1", "Solstice {port}", "YES", "y"]):
            launcher.tterm_settings_menu(settings, path)
        result = launcher.load_settings(path)
        self.assertTrue(result["tterm"]["enabled"])
        self.assertEqual(result["tterm"]["template"], "working-v2r3")
        self.assertEqual(result["terminal"]["command"], 'ttermlinux -p "Solstice {port}"')
        self.assertTrue(result["terminal"]["auto_launch"])
        with sqlite3.connect(db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM profile").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
