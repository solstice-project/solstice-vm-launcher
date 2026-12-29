from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import solstice_builds as builds
import solstice_hardware as hw
import solstice_launcher as core


class ControlPanelPreferencesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.vm = self.root / "vm"
        self.vm.mkdir()
        self.settings_path = self.root / "settings.json"

    def test_settings_defaults_and_persistence(self):
        expected = {"launch_graphical": False, "auto_attach": True, "switch_after_ipl": True}
        self.assertEqual(core.load_settings(self.settings_path)["control_panel"], expected)
        core.save_settings(self.settings_path, {"control_panel": {"auto_attach": False, "launch_graphical": "false"}})
        self.assertEqual(core.load_settings(self.settings_path)["control_panel"], {**expected, "auto_attach": False})
        toggled = {key: not value for key, value in expected.items()}
        core.save_settings(self.settings_path, {"control_panel": toggled})
        self.assertEqual(core.load_settings(self.settings_path)["control_panel"], toggled)

    def test_native_usage_capability_is_per_mode(self):
        normal = "       solstice boot DIR --ipl A|B|D --keyswitch M|N \\\n[--no-panel]\n"
        resume = "       solstice boot DIR --resume [--no-panel]\n"
        unrelated = "       solstice plugin DIR [--no-panel]\n"
        for usage, modes in ((normal + resume, {"ipl", "resume"}),
                             (normal + unrelated, {"ipl"}), (resume, {"resume"}),
                             (unrelated + "       solstice boot DIR --resume\n", set())):
            with self.subTest(usage=usage):
                builds._boot_panel_flags.cache_clear()
                result = subprocess.CompletedProcess([], 2, "", usage)
                with patch.object(builds.subprocess, "run", return_value=result) as probe:
                    self.assertEqual(builds.boot_panel_flags(sys.executable), modes)
                    self.assertEqual(probe.call_args.args[0][1:], ["boot", "--help"])
                builds._boot_panel_flags.cache_clear()

    def test_construct_normal_and_resume_commands_with_preference_and_legacy(self):
        start = [sys.executable, "boot", str(self.vm)]
        ipl = start + ["--ipl", "B", "--keyswitch", "N"]
        resume = start + ["--resume"]
        with patch.object(builds, "boot_panel_flags", return_value={"ipl", "resume"}) as probe:
            self.assertEqual(core.configured_boot_command({}, sys.executable, self.vm, "B", "N"),
                             ipl + ["--no-panel"])
            self.assertEqual(core.configured_boot_command({}, sys.executable, self.vm, resume=True),
                             resume + ["--no-panel"])
            probe.reset_mock()
            settings = {"control_panel": {"launch_graphical": True}}
            self.assertEqual(core.configured_boot_command(settings, sys.executable, self.vm, "B", "N"), ipl)
            self.assertEqual(core.configured_boot_command(settings, sys.executable, self.vm, resume=True), resume)
            probe.assert_not_called()
        with patch.object(builds, "boot_panel_flags", return_value={"ipl"}):
            self.assertEqual(core.configured_boot_command({}, sys.executable, self.vm, resume=True), resume)
        with patch.object(builds, "boot_panel_flags", return_value=set()):
            self.assertEqual(core.configured_boot_command({}, sys.executable, self.vm, "B", "N"), ipl)
        with self.assertRaises(ValueError):
            core.boot_command(sys.executable, self.vm, "B", "N", resume=True)

    def test_background_records_resume_flags_and_preserves_normal_ipl_defaults(self):
        self.vm.joinpath("chassis.toml").write_text(
            hw.chassis("D02", 8, ["6103-030"], "6341-001", "3179-2", 2325))
        storage = self.vm / "storage"
        storage.mkdir()
        for name in ("resume.json", "resume.state"):
            (storage / name).touch()
        boot_defaults = {"ipl": "A", "keyswitch": "M", "tape": ""}
        settings = {"boot": {str(self.vm): boot_defaults.copy()}}
        with patch.object(builds, "boot_panel_flags", return_value={"resume"}), \
             patch.object(builds, "provenance", return_value={}), \
             patch.object(core, "port_is_available", return_value=True), \
             patch.object(core.subprocess, "Popen", return_value=Mock(pid=123)) as launch:
            core.boot_background(self.vm, settings, self.settings_path, "Default", sys.executable, resume=True)
        recorded = core.load_settings(self.settings_path)
        self.assertEqual(recorded["sessions"][0]["command"], launch.call_args.args[0])
        self.assertEqual(launch.call_args.args[0][1:], ["boot", str(self.vm), "--resume", "--no-panel"])
        self.assertEqual(recorded["boot"][str(self.vm)], boot_defaults)
        self.vm.joinpath("chassis.toml").write_text(
            hw.chassis("B10", 16, ["6100-015"], "6341-001", "3179-2", 2325, own_code=True))
        with self.assertRaisesRegex(ValueError, "compatible machine"):
            core.boot_background(self.vm, settings, self.settings_path, "Default", sys.executable, resume=True)
