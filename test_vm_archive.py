import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import solstice_launcher as launcher


class ArchiveTests(unittest.TestCase):
    def test_archive_restore_and_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vm = root / "vm"
            vm.mkdir()
            (vm / "chassis.toml").write_text("")
            disk = vm / "disk.img"
            disk.write_bytes(b"preserved")
            path = root / "settings.json"
            settings = launcher.load_settings(path)
            settings["vm_root"] = str(root)
            with patch("solstice_media_manager.machine_state", return_value="stopped"):
                launcher.set_vm_archived(vm, settings, path, True)
            settings = launcher.load_settings(path)
            self.assertEqual(launcher.partition_vms(root, settings), ([], [vm]))
            self.assertEqual(launcher.list_vms(root), [vm])
            self.assertEqual(disk.read_bytes(), b"preserved")
            launcher.set_vm_archived(vm, settings, path, False)
            self.assertEqual(launcher.partition_vms(root, launcher.load_settings(path)), ([vm], []))

    def test_running_or_unknown_cannot_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vm = root / "vm"
            vm.mkdir()
            (vm / "chassis.toml").write_text("")
            path = root / "settings.json"
            settings = launcher.load_settings(path)
            settings["vm_root"] = str(root)
            for state in ("running", "unknown"):
                with patch("solstice_media_manager.machine_state", return_value=state):
                    with self.assertRaises(ValueError):
                        launcher.set_vm_archived(vm, settings, path, True)
            self.assertEqual(launcher.partition_vms(root, settings), ([vm], []))
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
