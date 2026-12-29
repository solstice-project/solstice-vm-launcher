"""Synthetic System/38 filename and storage guards; no guest media or IPL."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import solstice_launcher as core
import solstice_s38_storage as s38


class S38StorageTests(unittest.TestCase):
    def setUp(self):
        location = tempfile.TemporaryDirectory()
        self.addCleanup(location.cleanup)
        self.vm = Path(location.name)
        self.storage = self.vm / "storage"
        self.storage.mkdir()
        self.chassis = self.vm / "chassis.toml"
        self.chassis.write_text('[machine]\nmodel = "S38"\nimage = "s38"\n')

    def add(self, model, ou):
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            return s38.add_blank_drive(self.vm, model, ou)

    def test_both_models_file_declarations_and_no_overwrite(self):
        first = self.add(1, 0xC0)
        second = self.add(2, 0xC8)
        self.assertEqual(first.name, "3370-C0.img")
        self.assertEqual(second.name, "3370-2-C8.img")
        self.assertEqual(first.stat().st_size, 0)
        self.assertEqual(second.stat().st_size, 0)
        self.assertFalse((self.storage / "3370-C1.img").exists())
        first.write_bytes(b"existing guest data")
        for model in (1, 2):
            with self.assertRaisesRegex(ValueError, "occupied"):
                self.add(model, 0xC0)
        self.assertEqual(first.read_bytes(), b"existing guest data")
        self.assertEqual(len(s38.inventory(self.vm)), 2)

    def test_odd_invalid_and_occupied_second_actuator(self):
        (self.storage / "3370-2-C3.img").touch()
        for model, ou in ((1, 0xC2), (1, 0xC1), (3, 0xC4), (1, 0xD0)):
            with self.assertRaises(ValueError):
                self.add(model, ou)
        self.assertEqual(s38.image_names(self.vm), ["3370-2-C3.img"])

    def test_9332_9335_string_conflict_and_other_string(self):
        (self.storage / "9332-C5.img").touch()
        self.assertEqual(s38.available_ous(self.vm), [0xC8, 0xCA, 0xCC, 0xCE])
        with self.assertRaisesRegex(ValueError, "occupied"):
            self.add(1, 0xC0)
        (self.storage / "9335-CF.img").touch()
        self.assertEqual(s38.available_ous(self.vm), [])

    def test_running_protected_and_non_system38_refused(self):
        for state in ("running", "unknown"):
            with patch("solstice_media_manager.machine_state", return_value=state):
                with self.assertRaisesRegex(ValueError, "stopped"):
                    s38.add_blank_drive(self.vm, 1, 0xC0)
        (self.vm / core.TEMPLATE_MARKER).touch()
        with self.assertRaisesRegex(ValueError, "Protected"):
            self.add(1, 0xC0)
        (self.vm / core.TEMPLATE_MARKER).unlink()
        self.chassis.write_text('[machine]\nimage = "cisc-v3r2-tape"\n')
        with self.assertRaisesRegex(ValueError, "System/38"):
            self.add(1, 0xC0)
        self.assertEqual(list(self.storage.iterdir()), [])

    def test_symlink_and_hardlink_refused_for_clone_and_add(self):
        source = self.storage / "62PC1.img"
        source.write_bytes(b"guest disk")
        link = self.storage / "3370-2-C1.img"
        link.symlink_to(source)
        with self.assertRaisesRegex(ValueError, "private regular"):
            self.add(1, 0xC2)
        with self.assertRaisesRegex(ValueError, "private regular"):
            core.validate_clone_storage(self.vm)
        link.unlink()
        import os
        os.link(source, link)
        with self.assertRaisesRegex(ValueError, "private regular"):
            core.validate_clone_storage(self.vm)
        self.assertEqual(source.read_bytes(), b"guest disk")

    def test_clone_copies_without_inode_sharing(self):
        self.add(1, 0xC0).write_bytes(b"copy me")
        with tempfile.TemporaryDirectory() as dest:
            target = Path(dest) / "copy"
            core.clone_vm(self.vm, target, None, prefer_reflink=False)
            clone = target / "storage" / "3370-C0.img"
            clone.write_bytes(b"changed")
            self.assertEqual((self.storage / "3370-C0.img").read_bytes(), b"copy me")
