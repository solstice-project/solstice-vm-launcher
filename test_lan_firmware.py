"""Native 2617 selection, staged firmware and extraction; synthetic data only."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import solstice_hardware as hw
import solstice_lan_firmware as lan
import solstice_launcher as core
import test_b10_firmware_sdlc as b10
B10Fixture = b10.B10Fixture
gui = b10.gui

ROM = bytes([0x42]) * 65536
WRAPPED_ROM = bytes([0x77]) * 64 + ROM


class LanTests(B10Fixture):
    def test_extraction_uses_disposable_native_init(self):
        tape = self.root / "v3r2.tap"
        tape.write_bytes(b"synthetic")
        def native(argv, **kwargs):
            self.assertEqual(argv[1], "init")
            self.assertEqual(argv[3:], ["--model", "A02", "--ethernet", "sol3",
                                        "--lan-code-from", str(tape)])
            root = Path(argv[2])
            self.assertNotEqual(root, self.vm)
            (root / "storage").mkdir(parents=True)
            (root / "storage/lan-2617.rom").write_bytes(self.extracted)
            self.scratch = root
            return subprocess.CompletedProcess(argv, 0, "", "")
        for self.extracted in (ROM, WRAPPED_ROM):
            with self.subTest(size=len(self.extracted)), patch.object(lan.subprocess, "run", side_effect=native):
                self.assertEqual(lan.extract_rom(sys.executable, tape), self.extracted)
                self.assertFalse(self.scratch.exists())
        self.assertEqual(tape.read_bytes(), b"synthetic")

    def test_stage_save_existing_and_stand_in(self):
        self.edit.set("lan", "type", "2617-001")
        before = self.chassis.read_bytes()
        with self.assertRaisesRegex(ValueError, "ROM"):
            self.edit.configure_lan_code("own")
        self.edit.configure_lan_code("own", data=ROM)
        target = self.storage / "lan-2617.rom"
        self.assertFalse(target.exists())
        self.assertEqual(self.chassis.read_bytes(), before)
        self.assertIn("Staged", self.edit.firmware_status("lan", True))
        self.edit.commit(skip_native=True)
        self.assertEqual(target.read_bytes(), ROM)
        self.assertIn("Installed", self.edit.firmware_status("lan", True))
        self.edit.configure_lan_code("own")
        self.assertFalse(self.edit.has_changes())
        self.edit.configure_lan_code("stand-in")
        self.edit.commit(skip_native=True)
        self.assertEqual(target.read_bytes(), ROM)

    def test_2625_refused_and_invalid_rom(self):
        self.edit.set("lan", "type", "2625-001")
        with self.assertRaisesRegex(ValueError, "2617"):
            self.edit.configure_lan_code("own", data=ROM)
        self.edit.set("lan", "type", "2617-001")
        with self.assertRaisesRegex(ValueError, "65,536"):
            self.edit.configure_lan_code("own", data=b"bad")
        self.assertNotIn("code", self.edit.config["lan"])

    def test_replacement_and_rollback(self):
        self.edit.set("lan", "type", "2617-001")
        target = self.storage / "lan-2617.rom"
        target.write_bytes(ROM)
        with self.assertRaises(FileExistsError):
            self.edit.configure_lan_code("own", data=bytes(65536))
        self.edit.configure_lan_code("own", data=bytes(65536), replace=True)
        self.assertEqual(target.read_bytes(), ROM)
        original = self.chassis.read_bytes()
        with patch("solstice_editor.subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "rejected")):
            with self.assertRaisesRegex(ValueError, "rejected"):
                self.edit.commit()
        self.assertEqual(target.read_bytes(), ROM)
        self.assertEqual(self.chassis.read_bytes(), original)

    def test_wrapped_rom_preserves_header_through_stage_commit_reopen_and_replace(self):
        self.edit.set("lan", "type", "2617-001")
        source = self.root / "wrapped.rom"
        source.write_bytes(WRAPPED_ROM)
        self.assertEqual(hw.read_firmware("lan", source), WRAPPED_ROM)
        self.edit.configure_lan_code("own", data=hw.read_firmware("lan", source))
        self.assertIn("64-byte media header", self.edit.firmware_status("lan", True))
        self.edit.commit(skip_native=True)
        target = self.storage / "lan-2617.rom"
        self.assertEqual(target.read_bytes(), WRAPPED_ROM)
        self.assertIn("64-byte media header", self.edit.firmware_status("lan", True))
        self.edit.configure_lan_code("own")
        self.assertFalse(self.edit.has_changes())
        self.edit.configure_lan_code("own", data=ROM, replace=True)
        self.edit.commit(skip_native=True)
        self.assertEqual(target.read_bytes(), ROM)
        self.assertTrue(any(p.read_bytes() == WRAPPED_ROM for p in self.storage.glob("lan-2617.rom.*")))

    def test_unexpected_sizes_rejected_without_weakening_b10_checks(self):
        source = self.root / "invalid.rom"
        for size in (0, 65535, 65537, 65599, 65601):
            with self.subTest(size=size):
                source.write_bytes(bytes(size))
                with self.assertRaisesRegex(ValueError, "65,536 or 65,600"):
                    hw.read_firmware("lan", source)
        source.write_bytes(WRAPPED_ROM)
        with self.assertRaisesRegex(ValueError, "65,536"):
            hw.read_firmware("rom", source)

    def test_creation_adapter_explicit(self):
        import tomllib
        def cfg(**kw):
            return tomllib.loads(hw.chassis("B10", 16, ["6100-015"], "6341-001",
                                          "3179-2", 2325, lan="", **kw))
        self.assertEqual(cfg()["lan"]["type"], "2625-001")
        self.assertEqual(cfg(lan_adapter="2617-001")["lan"]["type"], "2617-001")

    def test_risc_adapter_choices_by_environment(self):
        import tomllib
        def cfg(environment, adapter=None):
            return tomllib.loads(hw.chassis("150", 128, ["6607-050"], "6380-001",
                                          "3179-2", 2325, lan="", environment=environment,
                                          lan_adapter=adapter))
        for environment in ("hardware", "simulator"):
            self.assertEqual(cfg(environment)["lan"]["type"], "2723-001")
            with self.assertRaisesRegex(ValueError, "Invalid Ethernet adapter"):
                cfg(environment, "2625-001")
        self.assertEqual(cfg("hardware", "2617-001")["lan"], {"type": "2617-001", "tap": ""})
        with self.assertRaisesRegex(ValueError, "Invalid Ethernet adapter"):
            cfg("simulator", "2617-001")

    def test_creation_native_rom(self):
        tape = self.root / "v3r2.tap"
        tape.write_bytes(b"synthetic")
        def native(argv, **kw):
            if argv[1] == "init":
                root = Path(argv[2])
                (root / "storage").mkdir(parents=True)
                (root / "chassis.toml").write_bytes(Path(argv[4]).read_bytes())
            return subprocess.CompletedProcess(argv, 0, "", "")
        with patch.object(lan, "extract_rom", return_value=WRAPPED_ROM), \
                patch.object(core.subprocess, "run", side_effect=native), \
                patch.object(core, "port_is_available", return_value=True):
            vm = core.create_native_vm({"vm_root": str(self.root)}, self.root / "settings.json",
                "new", "B10", 16, ["6100-015"], "6341-001", "3179-2", 2326, False, "",
                "Default", sys.executable, lan_adapter="2617-001", lan_rom_tape=str(tape))
        self.assertEqual(core.read_chassis(vm)["lan"]["code"], "own")
        self.assertEqual((vm / "storage/lan-2617.rom").read_bytes(), WRAPPED_ROM)


if gui is not None:
    class LanDialogTests(B10Fixture):
        @classmethod
        def setUpClass(cls):
            cls.app = gui.QApplication.instance() or gui.QApplication([])

        def test_wizard_fields(self):
            settings = {"vm_root": str(self.root), "media_root": str(self.root)}
            with patch.object(core, "suggest_port", return_value=2327):
                d = gui.NativeDialog(None, settings, ("Default", sys.executable))
            self.addCleanup(d.deleteLater)
            d.model.setCurrentText("B10")
            d.lan.setChecked(True)
            d.lan_adapter.setCurrentText("2617-001")
            d.lan_code.setCurrentText("own")
            with self.assertRaisesRegex(ValueError, "ROM source tape"):
                d.values()
            d.lan_rom_tape.setText("/example/v3r2.tap")
            self.assertEqual(d.values()["lan_rom_tape"], "/example/v3r2.tap")
            d.lan_adapter.setCurrentText("2625-001")
            self.assertEqual(d.values()["lan_rom_tape"], "")

        def test_risc_wizard_hides_own_code_and_updates_adapter_choices(self):
            settings = {"vm_root": str(self.root), "media_root": str(self.root)}
            with patch.object(core, "suggest_port", return_value=2327):
                d = gui.NativeDialog(None, settings, ("Default", sys.executable))
            self.addCleanup(d.deleteLater)
            d.model.setCurrentText("B10")
            d.lan.setChecked(True)
            d.lan_adapter.setCurrentText("2617-001")
            d.lan_code.setCurrentText("own")
            d.model.setCurrentText("150")
            d.environment.setCurrentText("hardware")
            self.assertEqual(d.lan_adapter.currentText(), "2723-001")
            d.lan_adapter.setCurrentText("2617-001")
            self.assertEqual(d.values()["lan_adapter"], "2617-001")
            self.assertEqual(d.values()["lan_rom_tape"], "")
            d.environment.setCurrentText("simulator")
            self.assertEqual(d.lan_adapter.findText("2617-001"), -1)
            self.assertEqual(d.values()["lan_adapter"], "2723-001")
            d.environment.setCurrentText("hardware")
            self.assertGreaterEqual(d.lan_adapter.findText("2617-001"), 0)

        def test_risc_editor_offers_2617_only_for_hardware(self):
            from solstice_editor import HardwareEdit
            for environment in ("hardware", "simulator"):
                self.chassis.write_text(hw.chassis("150", 128, ["6607-050"], "6380-001",
                    "3179-2", 2325, environment=environment))
                edit = HardwareEdit(self.vm, sys.executable, self.root)
                dialog = gui.HardwareDialog(None, self.vm, sys.executable, self.root, editor=edit)
                self.addCleanup(dialog.deleteLater)
                def choose(form):
                    adapter = b10.DialogTests.field(form, "Adapter type")
                    self.assertEqual(adapter.currentText(), "2723-001")
                    self.assertEqual(adapter.findText("2617-001") >= 0, environment == "hardware")
                    adapter.setCurrentText("2617-001")
                    return b10.DialogTests.press_ok(form)
                with patch.object(gui.Form, "run", choose), patch.object(gui, "error") as error:
                    dialog.configure_lan()
                    if environment == "hardware":
                        error.assert_not_called()
                        self.assertEqual(edit.config["lan"], {"type": "2617-001", "tap": ""})
                    else:
                        error.assert_called_once()
                        self.assertNotIn("lan", edit.config)

        def test_edit_import_and_reopen(self):
            dialog = gui.HardwareDialog(None, self.vm, sys.executable, self.root, editor=self.edit)
            self.addCleanup(dialog.deleteLater)
            source = self.root / "rom.bin"
            source.write_bytes(ROM)
            f = b10.DialogTests.field
            def add(form):
                f(form, "Adapter type").setCurrentText("2617-001")
                f(form, "2617 code").setCurrentText("own")
                f(form, "ROM source type").setCurrentIndex(1)
                f(form, "Import ROM or V3R2 tape").findChild(gui.QLineEdit).setText(str(source))
                return b10.DialogTests.press_ok(form)
            with patch.object(gui.Form, "run", add), patch.object(gui, "yes", return_value=True), \
                    patch.object(gui, "error") as error:
                dialog.configure_lan()
                error.assert_not_called()
            self.assertEqual(self.edit.config["lan"]["code"], "own")
            self.assertIn("Staged", self.edit.firmware_status("lan", True))
            def reopen(form):
                self.assertEqual(f(form, "2617 code").currentText(), "own")
                self.assertIn("Staged", f(form, "Stored ROM").text())
                return b10.DialogTests.press_ok(form)
            with patch.object(gui.Form, "run", reopen), patch.object(gui, "error") as error:
                dialog.configure_lan()
                error.assert_not_called()
