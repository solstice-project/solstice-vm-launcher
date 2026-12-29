import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import solstice_hardware as hw
from solstice_editor import HardwareEdit, set_value, remove_section


class HardwareEditorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vm = self.root / "test-d02"
        self.vm.mkdir()
        (self.vm / "storage").mkdir()
        self.source = self.vm / "chassis.toml"
        self.source.write_text(hw.chassis("D02", 8, ["6103-030"], "6341-001", "3179-2", 2323)
                               .replace("main_store = 8", "main_store = 8 # preserve me")
                               + "\n[log]\nlevel = \"quiet\"\n# keep this too\n")
        self.original = self.source.read_bytes()
        self.mock_state = patch("solstice_media_manager.machine_state", return_value="stopped")
        self.state = self.mock_state.start()
        self.addCleanup(self.mock_state.stop)
        self.validator = patch("solstice_editor.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "accepted", ""))
        self.run = self.validator.start()
        self.addCleanup(self.validator.stop)

    def edit(self):
        return HardwareEdit(self.vm, sys.executable, self.root)

    def test_move_printer_preserves_fields_comments_and_output(self):
        self.source.write_text(self.source.read_text()
                               + '\n[printer."3.0"] # printer comment\ndevice = "3812-1"\n'
                               'output = "printers/3.0"\ncustom = ["keep"] # extra\n')
        original = self.source.read_bytes()
        e = self.edit()
        e.configure_printer("4.1", "3812-1", "printers/3.0", previous="3.0")
        self.assertNotIn("3.0", e.config["printer"])
        self.assertEqual(e.config["printer"]["4.1"],
                         {"device": "3812-1", "output": "printers/3.0", "custom": ["keep"]})
        self.assertIn('[printer."4.1"] # printer comment', e.text)
        self.assertIn('custom = ["keep"] # extra', e.text)
        self.assertEqual(self.source.read_bytes(), original)
        backup = e.commit()
        self.assertEqual(backup.read_bytes(), original)
        self.assertIn('[printer."4.1"]', self.source.read_text())

    def test_printer_move_rejects_conflicts_and_invalid_addresses_atomically(self):
        e = self.edit()
        e.configure_printer("3.0", "3812-1", "custom-output")
        e.configure_printer("4.0", "3812-1", "other-output")
        e.set('station."1.0"', "device", "3179-2")
        e.set('twinax_station."2.0"', "device", "3179-2")
        e.set('work_station."5.0"', "device", "3179-2")
        old = e.text
        for address in ("0.0", "4.0", "04.0", "1.0", "2.0", "5.0", "8.0", "3.7", "bad"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                e.configure_printer(address, "3812-1", "custom-output", previous="3.0")
            self.assertEqual(e.text, old)
        e.configure_printer("3.0", "3812-1", "custom-output", previous="3.0")
        self.assertEqual(e.text, old)

    def test_cancel_stages_only(self):
        e = self.edit()
        e.set("machine", "main_store", 16)
        e.add_disk(2, "6103-030", "storage/new.hda", blank=True)
        self.assertIn("+main_store = 16  # preserve me", e.diff())
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertFalse((self.vm / "storage/new.hda").exists())

    def test_commit_backup_and_preserve_comments(self):
        e = self.edit()
        e.set("machine", "main_store", 16)
        backup = e.commit()
        self.assertEqual(backup.read_bytes(), self.original)
        self.assertIn("main_store = 16  # preserve me", self.source.read_text())
        self.assertIn("# keep this too", self.source.read_text())
        self.assertEqual(e.diff(), "")
        self.assertIsNone(e.commit())

    def test_native_rejection_no_write(self):
        e = self.edit()
        e.set("machine", "main_store", 999)
        self.run.return_value = subprocess.CompletedProcess([], 2, "", "invalid RAM")
        with self.assertRaisesRegex(ValueError, "invalid RAM"):
            e.commit()
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertFalse(list(self.vm.glob("*.bak-*")))

    def test_raw_toml_override_only_native_rejection(self):
        e = self.edit()
        draft = e.text + '\n[experimental]\nvalue = "preserved" # comment\n'
        e.stage_raw(draft)
        self.assertEqual(self.source.read_bytes(), self.original)
        self.run.return_value = subprocess.CompletedProcess([], 2, "", "unknown experimental field")
        with self.assertRaisesRegex(ValueError, "unknown experimental field"):
            e.commit()
        backup = e.commit(allow_native_rejection=True)
        self.assertEqual(backup.read_bytes(), self.original)
        self.assertEqual(self.source.read_text(), draft)
        self.assertIn("unknown experimental field", e.last_native_rejection)

    def test_skip_native_validation_keeps_safety_and_backup(self):
        e = self.edit()
        draft = e.text + '\n[mfiop]\nexperimental = true\n'
        e.stage_raw(draft)
        self.run.reset_mock()
        self.assertIn("skipped", e.validate(skip_native=True))
        self.run.assert_not_called()
        backup = e.commit(skip_native=True)
        self.run.assert_not_called()
        self.assertEqual(backup.read_bytes(), self.original)
        self.assertEqual(self.source.read_text(), draft)
        self.assertIn("skipped", e.last_native_rejection)
        e.stage_raw(draft + "\n# more changes\n")
        self.state.return_value = "running"
        with self.assertRaises(ValueError):
            e.commit(skip_native=True)
        self.assertEqual(self.source.read_text(), draft)

    def test_override_cannot_bypass_syntax_disk_or_state_checks(self):
        e = self.edit()
        original_text = e.text
        with self.assertRaises(ValueError):
            e.stage_raw("[invalid")
        self.assertEqual(e.text, original_text)
        e.text = "[invalid"
        with self.assertRaises(ValueError):
            e.commit(allow_native_rejection=True)
        e.text = original_text
        e.set("disk_unit.1", "image", "../outside.hda")
        with self.assertRaises(ValueError):
            e.commit(allow_native_rejection=True)
        e.text = original_text
        e.set("machine", "main_store", 16)
        self.state.return_value = "running"
        with self.assertRaises(ValueError):
            e.commit(allow_native_rejection=True)
        self.state.return_value = "stopped"
        self.run.side_effect = subprocess.TimeoutExpired([], 30)
        with self.assertRaises(subprocess.TimeoutExpired):
            e.commit(allow_native_rejection=True)
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertFalse(list(self.vm.glob("*.bak-*")))

    def test_protected_running_and_unknown(self):
        marker = self.vm / ".solstice-template"
        marker.touch()
        with self.assertRaises(ValueError):
            self.edit()
        marker.unlink()
        for state in ("running", "unknown"):
            self.state.return_value = state
            with self.assertRaises(ValueError):
                self.edit()
        self.state.return_value = "stopped"
        e = self.edit()
        e.set("machine", "main_store", 16)
        marker.touch()
        with self.assertRaises(ValueError):
            e.commit()
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_external_change_refused(self):
        e = self.edit()
        e.set("machine", "main_store", 16)
        self.source.write_bytes(self.original + b"\n# concurrent edit\n")
        with self.assertRaisesRegex(ValueError, "externally"):
            e.commit()

    def test_explicit_blank_disk_and_detach_preserves_file(self):
        e = self.edit()
        image = self.vm / "storage/new.hda"
        e.add_disk(2, "6103-030", "storage/new.hda", blank=True)
        e.commit()
        self.assertEqual(image.stat().st_size, hw.CISC_DISKS["6103-030"] * 520)
        e.detach_disk(2)
        e.commit()
        self.assertTrue(image.is_file())
        self.assertNotIn("2", e.config["disk_unit"])

    def test_load_source_and_external_path_guards(self):
        e = self.edit()
        with self.assertRaises(ValueError):
            e.detach_disk(1)
        with self.assertRaises(ValueError):
            e.add_disk(2, "6103-030", "../outside.hda", blank=True)
        e.add_disk(2, "6103-030", "storage/new.hda", blank=True)
        e.load_source(2)
        self.assertTrue(e.config["disk_unit"]["2"]["load_source"])
        self.assertFalse(e.config["disk_unit"]["1"]["load_source"])

    def test_risc_catalog_native_model_without_legacy_image(self):
        for model in hw.RISC_MODELS:
            with self.subTest(model=model):
                self.source.write_text(hw.chassis(model, 512, ["6607-050"],
                                                 "6380-001", "3179-2", 2323)
                                       .replace('image = "risc-i-base"\n', ""))
                e = self.edit()
                self.assertEqual(e.disk_catalog(), hw.RISC_DISKS)
                e.add_disk(2, "6718-050", blank=True)
                self.assertEqual(e.config["disk_controller"]["type"], "6717-050")
                self.assertEqual(e.config["disk_unit"]["1"]["type"], "6607-050")
                self.assertTrue(e.config["disk_unit"]["1"]["load_source"])
                self.assertFalse(e.config["disk_unit"]["2"]["load_source"])
                self.assertEqual(e.blank[e.config["disk_unit"]["2"]["image"]],
                                 hw.RISC_DISKS["6718-050"] * 520)
                self.assertNotIn("[disk_unit.2]", self.source.read_text())

    def test_unknown_disk_catalog_still_refused(self):
        self.source.write_text('[machine]\nmodel = "UNKNOWN"\n')
        with self.assertRaisesRegex(ValueError, "Unknown disk catalog"):
            self.edit().disk_catalog()

    def test_attach_geometry_mismatch(self):
        e = self.edit()
        (self.vm / "storage/small.hda").write_bytes(b"\0" * 520)
        with self.assertRaisesRegex(ValueError, "geometry"):
            e.add_disk(2, "6103-030", "storage/small.hda")

    def test_noop_and_unknown_fields(self):
        original = self.source.read_text() + '\n[custom]\nflag = "keep"\n'
        self.assertEqual(set_value(original, "machine", "main_store", 8), original)
        edited = set_value(original, "log", "bus_trace", True)
        self.assertIn('[custom]\nflag = "keep"', edited)
        removed = remove_section(edited, "log")
        self.assertIn("# keep this too", removed)
        self.assertIn('[custom]\nflag = "keep"', removed)


    def test_automatic_blank_path_avoids_existing_and_detached_images(self):
        e = self.edit()
        self.assertEqual(e.suggest_blank_path(2), "storage/dasd-added-2.hda")
        old = self.vm / "storage/dasd-added-2.qcow2"
        old.write_bytes(b"preserve")
        e.add_disk(2, "6103-030", blank=True)
        relative = e.config["disk_unit"]["2"]["image"]
        self.assertEqual(relative, "storage/dasd-added-2-1.hda")
        self.assertFalse((self.vm / relative).exists())
        e.commit()
        self.assertEqual((self.vm / relative).stat().st_size, hw.CISC_DISKS["6103-030"] * 520)
        e.detach_disk(2)
        e.commit()
        self.assertEqual(e.suggest_blank_path(2), "storage/dasd-added-2-2.hda")
        self.assertEqual(old.read_bytes(), b"preserve")

    def test_automatic_blank_path_reserves_configured_and_staged_images(self):
        e = self.edit()
        e.set("disk_unit.1", "image", "storage/dasd-added-2.hda")
        self.assertEqual(e.suggest_blank_path(2), "storage/dasd-added-2-1.hda")
        e.add_disk(2, "6103-030", blank=True)
        self.assertEqual(e.suggest_blank_path(2), "storage/dasd-added-2-2.hda")
        self.assertEqual(self.source.read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main()
