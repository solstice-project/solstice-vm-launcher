import hashlib
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import solstice_remote_manager as mgr
from solstice_remote_hardware import RemoteHardwareEdit
from solstice_remote_hosts import HostProfile


class RemoteHardwareTests(unittest.TestCase):
    def setUp(self):
        self.profile = HostProfile("Lab", "user@host")
        self.row = {"name": "vm", "service": {"unit": "solstice-vm.service", "FragmentPath": "/etc/systemd/system/solstice-vm.service",
                                              "ExecStart": "boot", "MainPID": "0"}}
        text = '[machine]\nmodel = "820"\nmain_store = 128\n[lan]\ntype = "2723-001"\ntap = "sol45"\n[disk_unit.1]\nimage = "storage/disk.hda"\n'
        self.snapshot = {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}

    def test_stage_and_send_remote_only(self):
        e = RemoteHardwareEdit(self.profile, self.row, self.snapshot)
        e.set("machine", "main_store", 256)
        self.assertIn("+main_store = 256", e.diff())
        self.assertEqual(e.config["disk_unit"]["1"]["image"], "storage/disk.hda")
        with patch.object(mgr, "request", return_value="/remote/backup") as request:
            e.validate()
            self.assertEqual(request.call_args.args[1], "hardware_validate")
            self.assertEqual(request.call_args.args[2]["sha256"], self.snapshot["sha256"])
            self.assertEqual(e.commit(), "/remote/backup")
            self.assertEqual(request.call_args.args[1], "hardware_edit")
        self.assertFalse(e.diff())

    def test_printer_address_change_uses_shared_staged_editor(self):
        e = RemoteHardwareEdit(self.profile, self.row, self.snapshot)
        e.configure_printer("3.0", "3812-1", "printers/3.0")
        e.configure_printer("4.0", "3812-1", "printers/3.0", previous="3.0")
        self.assertNotIn("3.0", e.config["printer"])
        self.assertEqual(e.config["printer"]["4.0"]["output"], "printers/3.0")
        self.assertIn('[printer."4.0"]', e.payload()["text"])
        self.assertEqual(e.config["lan"]["tap"], "sol45")

    def test_storage_and_tap_edits_refused(self):
        e = RemoteHardwareEdit(self.profile, self.row, self.snapshot)
        for section, key, value in (("disk_unit.1", "image", "other"), ("disk_controller", "type", "bad"),
                                    ("lan", "tap", "other")):
            with self.assertRaises(ValueError):
                e.set(section, key, value)
        with self.assertRaises(ValueError):
            e.remove("lan")

    def test_remote_transaction_validates_then_backs_up_and_refuses_stale(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vm = root / "vm"
            vm.mkdir()
            chassis = vm / "chassis.toml"
            old = '[machine]\nmain_store = 128\n'
            new = old.replace("128", "256")
            chassis.write_text(old)
            row = {**self.row, "state": "stopped", "protected": False}
            svc = {**row["service"], "ActiveState": "inactive", "executable": "/fake/solstice"}
            row["service"] = svc
            payload = {**mgr.selection(row), "text": new,
                       "sha256": hashlib.sha256(old.encode()).hexdigest()}
            import json
            scope = {}
            with patch.object(sys, "argv", ["remote", "hardware_edit", directory, json.dumps(payload)]):
                exec(mgr.REMOTE.rsplit("rows = inventory()", 1)[0], scope)
            scope["rows"] = [row]
            scope["props"] = lambda unit: svc
            scope["inventory"] = lambda: [row]
            def native(args, timeout=15):
                self.assertEqual(args[:3], ["/fake/solstice", "config", "--config"])
                self.assertEqual(Path(args[3]).read_text(), new)
                return "OK"
            scope["checked"] = native
            self.assertEqual(scope["edit"](row, svc, hardware=True, validate_only=True),
                             "Native configuration validation passed")
            self.assertEqual(chassis.read_text(), old)
            self.assertFalse(list(vm.glob("chassis.toml.before-remote-edit-*")))
            backup = Path(scope["edit"](row, svc, hardware=True))
            self.assertEqual(backup.read_text(), old)
            self.assertEqual(chassis.read_text(), new)
            with self.assertRaisesRegex(ValueError, "Chassis changed"):
                scope["edit"](row, svc, hardware=True)
            self.assertFalse(list(vm.glob(".chassis-review-*")))

    def test_remote_disk_staging_and_capacity(self):
        import solstice_hardware as hw
        text = ('[machine]\nmodel = "820"\n[disk_controller]\ntype = "6607-050"\n'
                '[disk_unit.1]\ntype = "6607-050"\nimage = "storage/original.hda"\nload_source = true\n')
        size = hw.RISC_DISKS["6607-050"] * 520
        snap = {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "storage": {"entries": [{"name": "original.hda", "private": True, "size": size},
                                        {"name": "dasd-added-2.hda", "private": True, "size": size},
                                        {"name": "shared.hda", "private": False, "size": size}],
                            "free": size, "error": ""}}
        e = RemoteHardwareEdit(self.profile, self.row, snap)
        self.assertEqual(e.available_images(), ["storage/dasd-added-2.hda"])
        self.assertEqual(e.suggest_blank_path(2), "storage/dasd-added-2-1.hda")
        e.add_disk(2, "6607-050", blank=True)
        self.assertEqual(e.payload()["blank"], {"storage/dasd-added-2-1.hda": size})
        self.assertTrue(e.payload()["disk_operations"])
        with self.assertRaisesRegex(ValueError, "free space"):
            e.add_disk(3, "6607-050", blank=True)
        with self.assertRaisesRegex(ValueError, "load source"):
            e.detach_disk(1)
        e.load_source(2)
        e.detach_disk(1)
        self.assertTrue(e.config["disk_unit"]["2"]["load_source"])
        with self.assertRaisesRegex(ValueError, "detachment"):
            e.add_disk(1, "6607-050", blank=True)

    def test_remote_disk_transaction_and_validation_only(self):
        import json
        with tempfile.TemporaryDirectory() as directory:
            vm = Path(directory) / "vm"
            storage = vm / "storage"
            storage.mkdir(parents=True)
            old = ('[machine]\nmodel = "820"\n[disk_unit.1]\ntype = "6607-050"\n'
                   'image = "storage/original.hda"\nload_source = true\n')
            new = old + ('[disk_unit.2]\ntype = "6607-050"\nimage = "storage/new.hda"\nload_source = false\n')
            chassis = vm / "chassis.toml"
            chassis.write_text(old)
            original_file = storage / "original.hda"
            original_file.write_bytes(b"untouched")
            row = {**self.row, "state": "stopped", "protected": False}
            svc = {**row["service"], "ActiveState": "inactive", "executable": "/fake/solstice"}
            row["service"] = svc
            payload = {**mgr.selection(row), "text": new, "sha256": hashlib.sha256(old.encode()).hexdigest(),
                       "disk_operations": True, "blank": {"storage/new.hda": 1040}}
            scope = {}
            with patch.object(sys, "argv", ["remote", "hardware_edit", directory, json.dumps(payload)]):
                exec(mgr.REMOTE.rsplit("rows = inventory()", 1)[0], scope)
            scope["RISC_DISKS"] = {"6607-050": 2}
            scope["rows"] = [row]
            scope["props"] = lambda unit: svc
            scope["inventory"] = lambda: [row]
            scope["checked"] = lambda args, timeout=15: "OK"
            scope["edit"](row, svc, hardware=True, validate_only=True)
            self.assertFalse((storage / "new.hda").exists())
            self.assertEqual(chassis.read_text(), old)
            backup = Path(scope["edit"](row, svc, hardware=True))
            self.assertEqual(backup.read_text(), old)
            self.assertEqual(chassis.read_text(), new)
            self.assertEqual((storage / "new.hda").stat().st_size, 1040)
            self.assertEqual(original_file.read_bytes(), b"untouched")
            # Subsequent detach keeps both files and only updates chassis.
            scope["data"] = {**payload, "text": old, "sha256": hashlib.sha256(new.encode()).hexdigest(), "blank": {}}
            scope["edit"](row, svc, hardware=True)
            self.assertTrue((storage / "new.hda").exists())
            self.assertEqual(chassis.read_text(), old)

    def test_remote_disk_rejects_geometry_links_and_existing_destinations(self):
        import os
        import tomllib
        with tempfile.TemporaryDirectory() as directory:
            vm = Path(directory) / "vm"
            storage = vm / "storage"
            storage.mkdir(parents=True)
            scope = {}
            with patch.object(sys, "argv", ["remote", "hardware_edit", directory, "{}"]):
                exec(mgr.REMOTE.rsplit("rows = inventory()", 1)[0], scope)
            scope["RISC_DISKS"] = {"6607-050": 2}
            old = tomllib.loads('[machine]\nmodel = "820"\n[disk_unit.1]\ntype = "6607-050"\n'
                                'image = "storage/original.hda"\nload_source = true\n')
            new = {**old, "disk_unit": {**old["disk_unit"], "2": {
                "type": "6607-050", "image": "storage/new.hda", "load_source": False}}}
            path = storage / "new.hda"
            path.write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "geometry"):
                scope["disk_plan"](vm, old, new, {})
            with self.assertRaisesRegex(ValueError, "already exists"):
                scope["disk_plan"](vm, old, new, {"storage/new.hda": 1040})
            path.write_bytes(bytes(1040))
            os.link(path, storage / "hardlink.hda")
            with self.assertRaisesRegex(ValueError, "hard links"):
                scope["disk_plan"](vm, old, new, {})
            (storage / "hardlink.hda").unlink()
            self.assertEqual(scope["disk_plan"](vm, old, new, {}), [])
            path.unlink()
            path.symlink_to(storage / "original.hda")
            with self.assertRaisesRegex(ValueError, "Symbolic link"):
                scope["disk_plan"](vm, old, new, {})

    def test_remote_policy_rejects_disk_and_port_conflicts(self):
        with tempfile.TemporaryDirectory() as directory:
            scope = {}
            with patch.object(sys, "argv", ["remote", "inventory", directory, "{}"]):
                exec(mgr.REMOTE.rsplit("rows = inventory()", 1)[0], scope)
            policy = scope["hardware_policy"]
            original = {"machine": {"main_store": 128}, "disk_unit": {"1": {"image": "old"}},
                        "station": {"0.0": {"port": 9500}}, "lan": {"tap": "sol45"}}
            policy(original, {**original, "machine": {"main_store": 256}}, self.row, [])
            with self.assertRaises(ValueError):
                policy(original, {**original, "disk_unit": {}}, self.row, [])
            with self.assertRaises(ValueError):
                policy(original, {**original, "lan": {"tap": "other"}}, self.row, [])
            with self.assertRaises(ValueError):
                policy(original, original, self.row, [{"name": "other", "ports": [9500]}])
            with self.assertRaises(ValueError):
                policy(original, {**original, "station": {"0.0": {"port": 9500}, "1.0": {"port": 9500}}}, self.row, [])

if __name__ == "__main__":
    unittest.main()
