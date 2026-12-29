"""Creation and B10 import tests. All disk files are synthetic temporary images."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import solstice_launcher as launcher


SAMPLE = '''format = 2

[machine]
model = "D02"
feature = "2584"
main_store = 16  # MB
environment = "hardware"
image = "cisc-v3r2-tape"

[station."0.0"]
device = "3179-2"
port = 2325

[listen]
addresses = ["127.0.0.1"]

[disk_unit.1]
type = "6104-030"
image = "storage/dasd0.qcow2"
load_source = true

[tape]
type = "6343-001"
'''


class CreationTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.template = self.root / "working-d02"
        self.template.mkdir()
        (self.template / "chassis.toml").write_text(SAMPLE)
        (self.template / "storage").mkdir()
        (self.template / "storage" / "dasd0.qcow2").write_bytes(b"not-a-real-qcow2")

    def test_fresh_vm_creates_exact_sized_blank_disks(self):
        target = self.root / "new-v2r3-install"
        specs = [
            {"unit": "1", "type": "6104-030", "load_source": True, "sectors": 616_392},
            {"unit": "2", "type": "6105-030", "load_source": False, "sectors": 616_392},
        ]
        launcher.create_vm_from_template(self.template, target, 2326, specs, memory_mb=32)
        cfg = launcher.read_chassis(target)
        self.assertEqual(launcher.console_port(cfg), 2326)
        self.assertEqual(cfg["machine"]["main_store"], 32)
        self.assertEqual(cfg["tape"]["type"], "6343-001")
        self.assertEqual(set(cfg["disk_unit"]), {"1", "2"})
        self.assertTrue(cfg["disk_unit"]["1"]["load_source"])
        self.assertFalse(cfg["disk_unit"]["2"]["load_source"])
        disk = target / cfg["disk_unit"]["1"]["image"]
        self.assertEqual(disk.stat().st_size, 616_392 * 520)
        with disk.open("rb") as image:
            self.assertEqual(image.read(520), bytes(520))
        manifest = json.loads((target / "disk-import-manifest.json").read_text())
        self.assertEqual([entry["origin"] for entry in manifest["disks"]], ["blank", "blank"])
        self.assertEqual((self.template / "chassis.toml").read_text(), SAMPLE)
        self.assertEqual((self.template / "storage" / "dasd0.qcow2").read_bytes(),
                         b"not-a-real-qcow2")

    def test_import_preserves_source_and_520_byte_tags_and_checksums(self):
        first = self.root / "HD60_520.hda"
        second = self.root / "HD50_520.hda"
        first_data = bytes(range(256)) * 4 + b"ABCD" * 4
        second_data = bytes(reversed(range(256))) * 2 + b"WXYZ" * 2
        self.assertEqual(len(first_data), 1040)
        self.assertEqual(len(second_data), 520)
        first.write_bytes(first_data)
        second.write_bytes(second_data)
        target = self.root / "imported-b10"
        launcher.create_vm_from_template(self.template, target, 2326, [
            {"unit": 1, "type": "6104-030", "load_source": True, "source": first},
            {"unit": 2, "type": "6105-030", "load_source": False, "source": second},
        ])
        cfg = launcher.read_chassis(target)
        self.assertEqual((target / cfg["disk_unit"]["1"]["image"]).read_bytes(), first_data)
        self.assertEqual((target / cfg["disk_unit"]["2"]["image"]).read_bytes(), second_data)
        self.assertEqual(first.read_bytes(), first_data)
        self.assertEqual(second.read_bytes(), second_data)
        manifest = json.loads((target / "disk-import-manifest.json").read_text())
        self.assertEqual(manifest["disks"][0]["sha256"], hashlib.sha256(first_data).hexdigest())
        self.assertEqual(manifest["disks"][0]["source_file_bytes"], len(first_data))
        self.assertEqual(manifest["disks"][0]["sectors"], 2)
        self.assertEqual(manifest["disks"][1]["sectors"], 1)

    def test_new_vm_preserves_other_per_disk_hardware_settings(self):
        chassis = self.template / "chassis.toml"
        chassis.write_text(SAMPLE.replace("load_source = true",
                                          'load_source = true\ncontroller_hint = "keep-me"'))
        target = self.root / "from-hardware-template"
        launcher.create_vm_from_template(self.template, target, 2326, [
            {"unit": 1, "type": "6104-030", "load_source": True, "sectors": 4}
        ])
        self.assertEqual(launcher.read_chassis(target)["disk_unit"]["1"]["controller_hint"], "keep-me")

    def test_reject_invalid_sector_count_and_do_not_touch_source(self):
        target = self.root / "not-created"
        source = self.root / "bad-sector.hda"
        source.write_bytes(b"x" * 519)
        with self.assertRaisesRegex(ValueError, "not a multiple"):
            launcher.create_vm_from_template(self.template, target, 2326, [
                {"unit": 1, "type": "6104-030", "load_source": True, "source": source}])
        self.assertFalse(target.exists())
        self.assertEqual(source.stat().st_size, 519)
        with self.assertRaisesRegex(ValueError, "Exactly one"):
            launcher.create_vm_from_template(self.template, target, 2326, [
                {"unit": 1, "type": "6104-030", "load_source": False, "sectors": 10}])
        self.assertFalse(target.exists())

    def test_reject_existing_target_or_allocated_port(self):
        with self.assertRaises(FileExistsError):
            launcher.create_vm_from_template(self.template, self.template, 2326, [
                {"unit": 1, "type": "6104-030", "load_source": True, "sectors": 10}])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            launcher.create_vm_from_template(self.template, self.root / "bad-port", 2325, [
                {"unit": 1, "type": "6104-030", "load_source": True, "sectors": 10}])

    def test_inspect_image_readonly_and_reject_misaligned_qcow2(self):
        raw = self.root / "real-b10.HDA"
        raw.write_bytes(b"Z" * (520 * 3))
        self.assertEqual(launcher.inspect_cisc_disk(raw)["sectors"], 3)
        qcow2 = self.root / "misaligned.qcow2"
        qcow2.write_bytes(launcher.QCOW2_MAGIC + bytes(64))
        with mock.patch.object(launcher.shutil, "which", return_value="/usr/bin/qemu-img"):
            with mock.patch.object(launcher.subprocess, "run", return_value=mock.Mock(
                    stdout='{"format":"qcow2","virtual-size":519}')):
                with self.assertRaisesRegex(ValueError, "not a multiple"):
                    launcher.inspect_cisc_disk(qcow2)

    def test_media_discovery_in_flat_and_nested_folders(self):
        media = self.root / "media"
        (media / "tapes" / "v3").mkdir(parents=True)
        (media / "disks").mkdir()
        (media / "install.tap").write_bytes(b"tape")
        (media / "tapes" / "v3" / "V3R1.TAP").write_bytes(b"tape")
        (media / "disks" / "HD60_520.HDA").write_bytes(b"disk")
        self.assertEqual(len(launcher.discover_media(media, "tapes")), 2)
        self.assertEqual(len(launcher.discover_media(media, "disks")), 1)

    def test_cisc_catalog_uses_solstice_model_geometry_not_template_file_size(self):
        self.assertEqual(launcher.CISC_DISK_SECTORS, {
            "6103-030": 782_600,
            "6104-030": 1_931_265,
            "6602-030": 2_015_232,
            "6606-030": 3_842_048,
            "6607-030": 8_192_000,
            "6100-015": 616_392,
            "6105-020": 625_356,
            "9335-B01": 835_812,
        })
        self.assertEqual(launcher.suggested_disk_sectors(self.template, "1", "6104-030"),
                         1_931_265)
        import solstice_hardware as hw
        self.assertEqual(launcher.CISC_DISK_SECTORS, hw.CISC_DISKS)
        for disk, sectors in (("6100-015", 616_392), ("6105-020", 625_356), ("9335-B01", 835_812)):
            self.assertEqual(launcher.suggested_disk_sectors(self.template, "1", disk), sectors)

    def test_choose_blank_disks_supports_quantities_and_mixed_models(self):
        config = launcher.read_chassis(self.template)
        # Select two 6104-030 disks and one 6602-030, then finish.
        models = list(launcher.CISC_DISK_SECTORS)
        responses = iter([str(models.index("6104-030") + 1), "2", "y",
                          str(models.index("6602-030") + 1), "1", "n"])
        with mock.patch.object(launcher, "ask", side_effect=lambda *args, **kwargs: next(responses)):
            specs = launcher.choose_blank_disks(config)
        self.assertEqual([s["unit"] for s in specs], ["1", "2", "3"])
        self.assertEqual([s["type"] for s in specs], ["6104-030", "6104-030", "6602-030"])
        self.assertEqual([s["sectors"] for s in specs], [1_931_265, 1_931_265, 2_015_232])
        self.assertEqual([s["load_source"] for s in specs], [True, False, False])

    def test_choose_blank_disks_supports_new_b10_models(self):
        config = {"machine": {"model": "B10"}}
        models = list(launcher.CISC_DISK_SECTORS)
        responses = iter([str(models.index("6100-015") + 1), "2", "y",
                          str(models.index("9335-B01") + 1), "1", "n"])
        with mock.patch.object(launcher, "ask", side_effect=lambda *args, **kwargs: next(responses)) as ask:
            specs = launcher.choose_blank_disks(config)
        self.assertEqual(ask.call_args_list[0].args[1], str(models.index("6100-015") + 1))
        self.assertEqual([s["type"] for s in specs], ["6100-015", "6100-015", "9335-B01"])
        self.assertEqual([s["sectors"] for s in specs], [616_392, 616_392, 835_812])
        self.assertEqual([s["load_source"] for s in specs], [True, False, False])

    def test_choose_blank_disks_rejects_unsupported_models_and_too_many_units(self):
        config = launcher.read_chassis(self.template)
        with mock.patch.object(launcher, "ask", return_value="9999-999"):
            with self.assertRaisesRegex(ValueError, "disk model number"):
                launcher.choose_blank_disks(config)
        responses = iter(["1", "16", "1"])
        with mock.patch.object(launcher, "ask", side_effect=lambda *args, **kwargs: next(responses)):
            self.assertEqual(len(launcher.choose_blank_disks(config)), 16)
        responses = iter(["1", "17"])
        with mock.patch.object(launcher, "ask", side_effect=lambda *args, **kwargs: next(responses)):
            with self.assertRaisesRegex(ValueError, "between 1 and 16"):
                launcher.choose_blank_disks(config)

    def test_creation_wizard_presets_manual_d_ipl_and_selected_tape(self):
        media = self.root / "media"
        media.mkdir()
        tape = media / "v3r1-dist.tap"
        tape.write_bytes(b"tape")
        settings_path = self.root / "settings.json"
        settings = {"vm_root": str(self.root), "media_root": str(media),
                    "solstice": "solstice", "boot": {}, "sessions": []}
        # Select existing-template workflow, fresh creation, template 1.
        disk_choice = str(list(launcher.CISC_DISK_SECTORS).index("6104-030") + 1)
        responses = iter(["2", "1", "1", "fresh-test", "2326", "16",
                          disk_choice, "1", "N", str(tape), "YES"])
        with mock.patch.object(launcher, "ask", side_effect=lambda *args, **kwargs: next(responses)):
            launcher.new_vm_menu(settings, settings_path)
        target = self.root / "fresh-test"
        self.assertTrue(target.is_dir())
        cfg = launcher.read_chassis(target)
        self.assertEqual(cfg["disk_unit"]["1"]["type"], "6104-030")
        self.assertEqual((target / "storage" / "dasd1.hda").stat().st_size,
                         1_931_265 * 520)
        self.assertEqual(settings["boot"][str(target.resolve())], {
            "ipl": "D", "keyswitch": "M", "tape": str(tape)})

    def test_import_wizard_uses_shared_media_without_touching_b10_sources(self):
        media = self.root / "media"
        (media / "disks").mkdir(parents=True)
        (media / "tapes").mkdir()
        first = media / "disks" / "HD60_520.hda"
        second = media / "disks" / "HD50_520.hda"
        first.write_bytes(b"A" * 1040)
        second.write_bytes(b"B" * 520)
        tape = media / "tapes" / "v3r1-dist.tap"
        tape.write_bytes(b"tape")
        path = self.root / "settings.json"
        settings = {"vm_root": str(self.root), "media_root": str(media),
                    "solstice": "solstice", "boot": {}, "sessions": []}
        # Select existing-template workflow, disk import, template 1.
        responses = iter(["2", "2", "1", "b10-test", "2326", "16", "2",
                          "6104-030", str(first), "6105-030", str(second),
                          str(tape), "YES"])
        with mock.patch.object(launcher, "ask", side_effect=lambda *args, **kwargs: next(responses)):
            launcher.new_vm_menu(settings, path)
        target = self.root / "b10-test"
        self.assertEqual((target / "storage" / "dasd1.hda").read_bytes(), b"A" * 1040)
        self.assertEqual((target / "storage" / "dasd2.hda").read_bytes(), b"B" * 520)
        self.assertEqual(first.read_bytes(), b"A" * 1040)
        self.assertEqual(second.read_bytes(), b"B" * 520)
        self.assertEqual(settings["boot"][str(target.resolve())]["tape"], str(tape))


if __name__ == "__main__":
    unittest.main()
