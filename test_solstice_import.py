import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import solstice_import as imp
import solstice_launcher as core
import solstice_lineage as lineage


CHASSIS = '''format = 2
[machine]
model = "D02"
main_store = 16
image = "cisc-v3r2-tape"
[station."0.0"]
device = "3179-2"
port = 2325
[station."1.0"]
device = "3179-2"
port = 2326
[listen]
addresses = ["127.0.0.1"]
control_port = 2327
[disk_unit.1]
type = "6103-030"
image = "storage/disk.hda"
load_source = true
'''


class ImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "vms"
        self.root.mkdir()
        self.source = self.base / "backup"
        self.source.mkdir()
        (self.source / "storage").mkdir()
        (self.source / "storage/disk.hda").write_bytes(b"private disk contents")
        (self.source / "chassis.toml").write_text(CHASSIS)
        self.parent = lineage.set_target_release(self.source, "V2R1M0")
        self.parent["notes"] = "Original preservation note"
        lineage.write(self.source, self.parent)
        (self.source / "launcher-logs").mkdir()
        (self.source / "launcher-logs/boot-old.log").write_text("historical log")
        self.available = patch.object(core, "port_is_available", return_value=True)
        self.available.start()
        self.addCleanup(self.available.stop)

    def plan(self, name="imported", port=None):
        return imp.plan_import(self.source, self.root, name, port)

    def test_import_preserves_source_and_reassigns_all_conflicts(self):
        existing = self.root / "existing"
        existing.mkdir()
        (existing / "chassis.toml").write_text(CHASSIS)
        (self.source / core.TEMPLATE_MARKER).touch()
        original = (self.source / lineage.FILENAME).read_bytes()
        plan = self.plan(port=2400)
        self.assertEqual([p.new for p in plan.ports], [2400, 2328, 2329])
        target = imp.import_vm(plan, prefer_reflink=False)
        self.assertEqual(target, self.root / "imported")
        self.assertEqual((target / "storage/disk.hda").read_bytes(), b"private disk contents")
        self.assertEqual((target / "launcher-logs/boot-old.log").read_text(), "historical log")
        self.assertEqual([p for _, _, p in imp.endpoints(core.read_chassis(target))], [2400, 2328, 2329])
        data = lineage.read(target)
        self.assertEqual(data["target_os400_release"], "V2R1M0")
        self.assertEqual(data["notes"], "Original preservation note")
        self.assertEqual(data["parent_id"], self.parent["id"])
        self.assertNotEqual(data["id"], self.parent["id"])
        self.assertTrue(core.is_template(target))
        self.assertEqual((self.source / lineage.FILENAME).read_bytes(), original)
        self.assertEqual((self.source / "chassis.toml").read_text(), CHASSIS)
        self.assertEqual((existing / "chassis.toml").read_text(), CHASSIS)
        self.assertFalse((self.source / ".lock").exists())
        self.assertFalse((target / ".lock").exists())
        self.assertFalse(list(self.root.glob(".*.import-*")))

    def test_system38_import_preserves_actuators_and_snapshot_companions(self):
        storage = self.source / "storage"
        (storage / "disk.hda").unlink()
        chassis = CHASSIS.split("[disk_unit.1]")[0].replace('model = "D02"', 'model = "S38"').replace('image = "cisc-v3r2-tape"', 'image = "s38"')
        (self.source / "chassis.toml").write_text(chassis)
        files = {"62PC1.img": b"load source", "3370-C0.img": b"model one",
                 "3370-2-C9.img": b"model two", "snapshots/example.tar": b"snapshot",
                 "snapshots/example.tar.dasd/3370-C0.img": b"saved actuator"}
        for name, data in files.items():
            path = storage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        target = imp.import_vm(self.plan(), prefer_reflink=False)
        for name, data in files.items():
            self.assertEqual((target / "storage" / name).read_bytes(), data)
        self.assertFalse((target / "storage/3370-C1.img").exists())
        self.assertFalse(core.snapshot_resume_available(target, core.read_chassis(target)))
        (target / "storage/3370-C0.img").write_bytes(b"changed copy")
        self.assertEqual((storage / "3370-C0.img").read_bytes(), files["3370-C0.img"])

    def test_reject_existing_target_external_disk_backing_and_running(self):
        target = self.root / "existing"
        target.mkdir()
        with self.assertRaises(FileExistsError):
            self.plan("existing")
        with self.assertRaises(ValueError):
            self.plan("../outside")
        chassis = self.source / "chassis.toml"
        chassis.write_text(CHASSIS.replace("storage/disk.hda", "/external.hda"))
        with self.assertRaisesRegex(ValueError, "absolute path"):
            self.plan()
        chassis.write_text(CHASSIS)
        with patch.object(imp.media, "machine_state", return_value="running"):
            with self.assertRaisesRegex(ValueError, "stopped"):
                self.plan()
        disk = self.source / "storage/disk.hda"
        disk.write_bytes(core.QCOW2_MAGIC + (3).to_bytes(4, "big") + (1024).to_bytes(8, "big") + b"\0" * 64)
        with self.assertRaisesRegex(ValueError, "backing files"):
            self.plan()

    def test_reject_external_symlink_and_changed_plan(self):
        plan = self.plan()
        external = self.base / "external.tap"
        external.write_bytes(b"external")
        link = self.source / "external.tap"
        link.symlink_to(external)
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            imp.import_vm(plan, prefer_reflink=False)
        link.unlink()
        (self.source / "chassis.toml").write_text(CHASSIS.replace("main_store = 16", "main_store = 8"))
        with self.assertRaisesRegex(ValueError, "changed"):
            imp.import_vm(plan, prefer_reflink=False)
        self.assertFalse(plan.target.exists())
        self.assertEqual(external.read_bytes(), b"external")

    def test_qa_cache_link_is_reset_only_in_local_copy(self):
        shared = self.base / "shared-cache"
        shared.mkdir()
        (shared / "media.iso").write_bytes(b"shared")
        cache = self.source / "cache"
        cache.symlink_to(shared, target_is_directory=True)
        for prefer_reflink in (False, True):
            with self.subTest(prefer_reflink=prefer_reflink):
                target = imp.import_vm(self.plan("qa-" + str(prefer_reflink).lower()),
                                       prefer_reflink=prefer_reflink)
                self.assertTrue((target / "cache").is_dir())
                self.assertFalse((target / "cache").is_symlink())
                self.assertEqual(list((target / "cache").iterdir()), [])
                self.assertEqual((target / "storage/disk.hda").read_bytes(),
                                 b"private disk contents")
                self.assertTrue(cache.is_symlink())
                self.assertEqual(cache.resolve(), shared)
                self.assertEqual((shared / "media.iso").read_bytes(), b"shared")
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            imp.check_tree(self.source)  # SSH/import staging checks remain strict.

    def test_cache_exception_does_not_allow_linked_disk(self):
        shared = self.base / "shared-cache"
        shared.mkdir()
        (shared / "disk.hda").write_bytes(b"external disk")
        (self.source / "cache").symlink_to(shared, target_is_directory=True)
        (self.source / "chassis.toml").write_text(
            CHASSIS.replace("storage/disk.hda", "cache/disk.hda"))
        with self.assertRaisesRegex(ValueError, "outside|linked"):
            self.plan()

    def test_local_cache_directory_is_preserved(self):
        cache = self.source / "cache"
        cache.mkdir()
        (cache / "media.iso").write_bytes(b"local")
        target = imp.import_vm(self.plan(), prefer_reflink=False)
        self.assertEqual((target / "cache/media.iso").read_bytes(), b"local")

    def test_copy_failure_keeps_source_and_never_publishes(self):
        plan = self.plan()
        with patch.object(imp.shutil, "copytree", side_effect=OSError("out of space")):
            with self.assertRaisesRegex(RuntimeError, "Import incomplete"):
                imp.import_vm(plan, prefer_reflink=False)
        self.assertFalse(plan.target.exists())
        self.assertEqual((self.source / "storage/disk.hda").read_bytes(), b"private disk contents")

    @unittest.skipIf(imp.media.fcntl is None, "requires flock")
    def test_stale_lock_is_not_copied_and_running_lock_blocks(self):
        lock = self.source / ".lock"
        lock.write_bytes(b"")
        plan = self.plan()
        with lock.open("rb+") as handle:
            imp.media.fcntl.flock(handle.fileno(), imp.media.fcntl.LOCK_EX | imp.media.fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, "stopped"):
                imp.import_vm(plan, prefer_reflink=False)
        target = imp.import_vm(plan, prefer_reflink=False)
        self.assertTrue(lock.exists())
        self.assertFalse((target / ".lock").exists())


if __name__ == "__main__":
    unittest.main()
