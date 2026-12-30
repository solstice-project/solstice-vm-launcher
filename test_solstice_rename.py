from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import solstice_launcher as core
import solstice_lineage as lineage
import solstice_rename as rename


@unittest.skipUnless(rename.supported(), "Linux rename lock protocol required")
class RenameTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name).resolve()
        self.settings = root / "settings.json"
        self.vm = root / "old"
        self.vm.mkdir()
        (self.vm / "chassis.toml").write_text("[machine]\nmodel = '820'\n")
        self.meta = lineage.ensure(self.vm)
        data = core.load_settings(self.settings)
        data.update(vm_root=str(root), media_root=str(root / "media"),
                    archived_vms={str(self.vm): "yesterday"},
                    boot={str(self.vm): {"ipl": "A"}},
                    vm_builds={str(self.vm): {"build": "Main"}},
                    sessions=[{"vm": str(self.vm), "log": str(self.vm / "launcher-logs/boot.log")}])
        core.save_settings(self.settings, data)

    def test_preserves_identity_and_settings(self):
        core.set_template(self.vm, True)
        new = rename.rename_vm(self.vm, "new", self.settings)
        self.assertFalse(self.vm.exists())
        self.assertTrue(core.is_template(new))
        self.assertEqual(lineage.read(new)["id"], self.meta["id"])
        self.assertEqual(lineage.read(new)["name"], "new")
        data = core.load_settings(self.settings)
        for field in ("archived_vms", "boot", "vm_builds"):
            self.assertIn(str(new), data[field])
            self.assertNotIn(str(self.vm), data[field])
        self.assertEqual(data["sessions"][0]["log"], str(new / "launcher-logs/boot.log"))

    def test_refuses_existing_target_and_running(self):
        (self.vm.parent / "new").mkdir()
        with self.assertRaises(ValueError):
            rename.rename_vm(self.vm, "new", self.settings)
        with patch.object(rename.media, "machine_state", return_value="running"):
            with self.assertRaises(ValueError):
                rename.rename_vm(self.vm, "other", self.settings)
        self.assertTrue(self.vm.exists())

    def test_actual_lock_refusal(self):
        import fcntl
        with (self.vm / ".lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(ValueError):
                rename.rename_vm(self.vm, "new", self.settings)
        self.assertTrue(self.vm.exists())

    def test_rolls_back_failed_settings(self):
        with patch.object(core, "save_settings", side_effect=OSError("test failure")):
            with self.assertRaises(OSError):
                rename.rename_vm(self.vm, "new", self.settings)
        self.assertEqual(lineage.read(self.vm), self.meta)
        self.assertFalse((self.vm.parent / "new").exists())


if __name__ == "__main__":
    unittest.main()
