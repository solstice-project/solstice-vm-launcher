import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import solstice_media_manager as media


class LiveTapeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vm = self.root / "vm"
        self.vm.mkdir()
        self.tape = self.root / "test.tap"
        self.tape.touch()

    def test_proc_cmdline_real_nul_delimiters(self):
        proc_root = self.root / "proc"
        proc = proc_root / "123"
        proc.mkdir(parents=True)
        exe = self.root / "solstice"
        exe.touch()
        (proc / "cwd").symlink_to(self.vm, target_is_directory=True)
        (proc / "exe").symlink_to(exe)
        (proc / "cmdline").write_bytes(b"\x00".join([
            os.fsencode(exe), b"boot", os.fsencode(self.vm), b"--ipl", b"B", b""]))
        self.assertEqual(media.process_executable(123, self.vm, {exe}, proc_root), str(exe))
        self.assertEqual(media.process_executable(123, self.root / "other", {exe}, proc_root), "")
        self.assertEqual(media.process_executable(123, self.vm, set(), proc_root), "")
        (proc / "cmdline").write_bytes(b"\x00".join([os.fsencode(exe), b"pluginpanel", b"--boot", os.fsencode(self.vm)]))
        self.assertEqual(media.process_executable(123, self.vm, {exe}, proc_root, panel=True), str(exe))
        self.assertEqual(media.process_executable(123, self.vm, {exe}, proc_root), "")
        (proc / "cmdline").write_bytes(b"\x00".join([os.fsencode(exe), b"panel", os.fsencode(self.vm), b"boot"]))
        self.assertEqual(media.process_executable(123, self.vm, {exe}, proc_root, panel=True), "")
        (proc / "cmdline").write_bytes(b"\x00".join([os.fsencode(exe), b"media", os.fsencode(self.vm)]))
        self.assertEqual(media.process_executable(123, self.vm, {exe}, proc_root), "")

    def test_running_inspect_reports_unverified_executable(self):
        with patch("solstice_launcher.read_chassis", return_value={"tape": {"type": "6341-001"}}), \
             patch("solstice_media_manager.machine_state", return_value="running"):
            result = media.inspect_vm(self.vm, "")
        self.assertEqual(result.state, "running")
        self.assertTrue(result.issue)

    def test_mount_checks_other_vm_with_its_own_build(self):
        other = self.root / "other"
        other.mkdir()
        target = media.VM(self.vm, 2323, "running", True)
        occupied = media.VM(other, 2324, "running", True, self.tape, "TEST")
        with patch("solstice_media_manager.machine_state", return_value="running"), \
             patch("solstice_media_manager.inspect_vm", side_effect=[target, occupied]) as inspect, \
             patch("solstice_media_manager.run_media") as command:
            with self.assertRaisesRegex(ValueError, "refusing shared use"):
                media.mount_tape(target, self.tape, [target, occupied], self.root, "/build-a",
                                 executable_for=lambda p: "/build-b")
            inspect.assert_any_call(other, "/build-b")
            command.assert_not_called()

    def test_mount_requires_confirmed_status(self):
        target = media.VM(self.vm, 2323, "running", True)
        mounted = media.VM(self.vm, 2323, "running", True, self.tape, "TEST")
        with patch("solstice_media_manager.machine_state", return_value="running"), \
             patch("solstice_media_manager.inspect_vm", side_effect=[target, mounted]), \
             patch("solstice_media_manager.run_media", return_value="loaded") as command:
            self.assertEqual(media.mount_tape(target, self.tape, [target], self.root, "/build"), "loaded")
            command.assert_called_once_with("/build", self.vm, "load", self.tape)
        with patch("solstice_media_manager.machine_state", return_value="running"), \
             patch("solstice_media_manager.inspect_vm", side_effect=[target, target]), \
             patch("solstice_media_manager.run_media", return_value="loaded"):
            with self.assertRaisesRegex(RuntimeError, "status has not confirmed"):
                media.mount_tape(target, self.tape, [target], self.root, "/build")

    def test_eject_cannot_succeed_if_emulator_stopped(self):
        target = media.VM(self.vm, 2323, "running", True, self.tape, "TEST")
        stopped = media.VM(self.vm, 2323, "stopped", True)
        with patch("solstice_media_manager.machine_state", return_value="running"), \
             patch("solstice_media_manager.inspect_vm", side_effect=[target, stopped]), \
             patch("solstice_media_manager.run_media", return_value="ejected"):
            with self.assertRaisesRegex(RuntimeError, "not yet confirmed"):
                media.eject_tape(target, "/build")


class OpticalAndVolumeTests(unittest.TestCase):
    def test_optical_status_uses_original_compressed_name(self):
        import solstice_media_manager as m
        status = m.parse_optical_status("in the drive: /cache/d.iso (volume B2924, 123 blocks, since step 42)  decompressed from /media/B2924.iso.gz\nin the tape unit: no cartridge")
        self.assertEqual(status.path, "/media/B2924.iso.gz")
        self.assertEqual(status.volume, "B2924")
        self.assertIsNone(m.parse_optical_status("in the drive: no media").path)
        with self.assertRaises(ValueError):
            m.parse_optical_status("in the drive: unknown")

    def test_adjacent_volume_never_guesses_or_wraps(self):
        import solstice_media_manager as m
        ordered = ["z.iso", "a.iso", "b.iso"]
        self.assertEqual(m.adjacent_volume(ordered, "z.iso", 1), "a.iso")
        self.assertEqual(m.adjacent_volume(ordered, "b.iso", -1), "a.iso")
        self.assertIsNone(m.adjacent_volume(ordered, "b.iso", 1))
        self.assertIsNone(m.adjacent_volume(ordered, "other.iso", 1))


    def test_optical_change_requires_reported_state(self):
        status = media.OpticalStatus("/media/disc.iso.gz")
        media.verify_optical_change(status, "load", "/media/disc.iso.gz")
        media.verify_optical_change(media.OpticalStatus(None), "eject")
        for current in (None, media.OpticalStatus(None), media.OpticalStatus("/other.iso")):
            with self.assertRaises(RuntimeError):
                media.verify_optical_change(current, "load", "/media/disc.iso.gz")
        with self.assertRaises(RuntimeError):
            media.verify_optical_change(status, "eject")

    def test_eject_refuses_changed_cartridge(self):
        vm = Path("/vm")
        target = media.VM(vm, 2323, "running", True, Path("/old.tap"))
        fresh = media.VM(vm, 2323, "running", True, Path("/new.tap"))
        with patch.object(media, "machine_state", return_value="running"), \
             patch.object(media, "inspect_vm", return_value=fresh), \
             patch.object(media, "run_media") as run:
            with self.assertRaisesRegex(ValueError, "changed"):
                media.eject_tape(target, "/solstice")
            run.assert_not_called()


class StartupMediaTests(unittest.TestCase):
    def test_stage_refuses_running_or_unknown(self):
        for state in ("running", "unknown"):
            with patch.object(media.launcher, "require_mutable"), \
                 patch.object(media, "machine_state", return_value=state), \
                 patch.object(media.launcher, "save_settings") as save:
                with self.assertRaisesRegex(ValueError, "confirmed stopped"):
                    media.stage_startup_media(Path("/config"), Path("/vm"), "Optical", "eject")
                save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
