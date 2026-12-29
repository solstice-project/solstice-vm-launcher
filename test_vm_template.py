import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import solstice_launcher as launcher


class TemplateTests(unittest.TestCase):
    def test_protection_and_clone(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "chassis.toml").write_text("")
            disk = source / "disk.img"
            disk.write_bytes(b"baseline")
            with patch("solstice_media_manager.machine_state", return_value="stopped"):
                launcher.set_template(source, True)
                self.assertTrue(launcher.is_template(source))
                for action in (launcher.change_memory, launcher.change_bind):
                    with self.assertRaises(ValueError):
                        action(source)
                with self.assertRaises(ValueError):
                    launcher.change_port(source, root)
                with self.assertRaises(ValueError):
                    launcher.start_vm(source, {}, root / "settings.json")
                clone = launcher.clone_vm(source, root / "clone", None, prefer_reflink=False)
                self.assertFalse(launcher.is_template(clone))
                self.assertTrue(launcher.is_template(source))
                self.assertEqual((clone / "disk.img").read_bytes(), b"baseline")
                (clone / "disk.img").write_bytes(b"changed")
                self.assertEqual(disk.read_bytes(), b"baseline")
                launcher.set_template(source, False)
                self.assertFalse(launcher.is_template(source))

    def test_running_or_unknown_state(self):
        with tempfile.TemporaryDirectory() as directory:
            vm = Path(directory)
            for state in ("running", "unknown"):
                with patch("solstice_media_manager.machine_state", return_value=state):
                    with self.assertRaises(ValueError):
                        launcher.set_template(vm, True)
            self.assertFalse(launcher.is_template(vm))


if __name__ == "__main__":
    unittest.main()
