"""Safe, offline tests for live Solstice virtual-tape management."""

from pathlib import Path
import os
import subprocess
import sys
import time
import struct
import tempfile
import unittest
from unittest import mock

import solstice_media_manager as media


CHASSIS = '''format = 2
[machine]
model = "D02"
main_store = 16
[station."0.0"]
device = "3179-2"
port = 2328
[tape]
type = "6343-001"
'''


class MediaManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / "vms"
        self.root.mkdir()
        self.media = self.base / "media"
        self.media.mkdir()
        self.v2 = self.vm("v2r3")
        self.v3 = self.vm("v3r1")
        self.tape = self.media / "dist.tap"
        self.tape.write_bytes(b"")
        self.settings = {"vm_root": str(self.root), "media_root": str(self.media),
                         "solstice": "/opt/solstice"}

    def vm(self, name):
        vm = self.root / name
        vm.mkdir()
        (vm / "chassis.toml").write_text(CHASSIS, encoding="utf-8")
        return vm

    def state(self, path, mounted=None, status="running", issue=""):
        return media.VM(path, 2328, status, True, mounted, "VOL001" if mounted else "", issue)

    def test_create_blank_is_empty_and_never_overwrites(self):
        tape = media.create_blank(self.media, "5738CB1-V2R3.tap")
        self.assertEqual(tape.size, 0)
        self.assertEqual(tape.volume, "Blank")
        self.assertEqual(tape.path.read_bytes(), b"")
        tape.path.write_bytes(b"existing backup")
        with self.assertRaises(FileExistsError):
            media.create_blank(self.media, "5738CB1-V2R3.tap")
        self.assertEqual(tape.path.read_bytes(), b"existing backup")

    def test_blank_names_cannot_escape_media_directory(self):
        for name in ("../bad.tap", "sub/bad.tap", "bad.aws", ".hidden.tap", "", "file.tap/else"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                media.create_blank(self.media, name)
        self.assertFalse((self.base / "bad.tap").exists())

    def test_blank_creation_does_not_follow_dangling_symlinks(self):
        self.assertFalse((self.base / "absent.tap").exists())
        (self.media / "reserved.tap").symlink_to(self.base / "absent.tap")
        with self.assertRaises(FileExistsError):
            media.create_blank(self.media, "reserved.tap")
        self.assertFalse((self.base / "absent.tap").exists())

    def test_volume_label_from_simh_and_catalog(self):
        label = ("VOL1" + "CBL23 " + " " * 70).encode("cp037")
        self.assertEqual(len(label), 80)
        data = struct.pack("<I", 80) + label + struct.pack("<I", 80)
        self.tape.write_bytes(data)
        self.assertEqual(media.volume_label(self.tape), "CBL23")
        tapes = media.list_tapes(self.media)
        self.assertEqual([(t.path, t.volume) for t in tapes], [(self.tape, "CBL23")])

    def test_catalog_ignores_symlinks_outside_media(self):
        outside = self.base / "secret.tap"
        outside.write_bytes(b"secret")
        (self.media / "outside.tap").symlink_to(outside)
        self.assertEqual([t.path for t in media.list_tapes(self.media)], [self.tape])

    def test_parse_status_and_reject_missing_tape_line(self):
        mounted, volume = media.parse_tape_status(
            f"in the drive: no media\nin the tape unit: {self.tape} (volume CBL23)\n")
        self.assertEqual((mounted, volume), (self.tape, "CBL23"))
        self.assertEqual(media.parse_tape_status("in the tape unit: no cartridge"), (None, ""))
        with self.assertRaises(ValueError):
            media.parse_tape_status("in the drive: no media")

    def test_stopped_vm_does_not_use_stale_media_status(self):
        with mock.patch.object(media, "machine_state", return_value="stopped"), \
                mock.patch.object(media, "run_media") as command:
            status = media.inspect_vm(self.v2, "/opt/solstice")
        self.assertEqual(status.state, "stopped")
        self.assertIsNone(status.mounted)
        command.assert_not_called()

    def test_inspect_live_vm_uses_status_command(self):
        with mock.patch.object(media, "machine_state", return_value="running"), \
                mock.patch.object(media, "run_media", return_value=f"in the tape unit: {self.tape} (volume CBL23)"):
            status = media.inspect_vm(self.v2, "/opt/solstice")
        self.assertEqual(status.mounted, self.tape)
        self.assertEqual(status.volume, "CBL23")

    def test_machine_lock_discriminates_live_from_stale(self):
        if media.fcntl is None:
            self.skipTest("Unix flock required")
        lock = self.v2 / ".lock"
        self.assertEqual(media.machine_state(self.v2), "stopped")
        lock.write_text("pid 1234 since 2026-11-14\n")
        self.assertEqual(media.machine_state(self.v2), "stopped")
        with lock.open("rb+") as handle:
            media.fcntl.flock(handle.fileno(), media.fcntl.LOCK_EX | media.fcntl.LOCK_NB)
            self.assertEqual(media.machine_state(self.v2), "running")
        self.assertEqual(media.machine_state(self.v2), "stopped")

    def test_media_command_arguments_never_use_shell(self):
        result = mock.Mock(returncode=0, stdout="tape cartridge LOADED", stderr="")
        with mock.patch.object(media.subprocess, "run", return_value=result) as run:
            media.run_media("/opt/solstice", self.v2, "load", self.tape)
        self.assertEqual(run.call_args.args[0],
                         ["/opt/solstice", "media", str(self.v2), "--tape", "load", str(self.tape)])
        self.assertFalse(run.call_args.kwargs.get("shell", False))

    def test_media_command_reports_failure(self):
        bad = mock.Mock(returncode=1, stdout="", stderr="no machine running")
        with mock.patch.object(media.subprocess, "run", return_value=bad), \
                self.assertRaisesRegex(RuntimeError, "no machine running"):
            media.run_media("/opt/solstice", self.v2, "eject")

    def test_mount_rejects_stopped_vm_or_already_held_tape(self):
        stopped = self.state(self.v2, status="stopped")
        with self.assertRaisesRegex(ValueError, "not confirmed running"):
            media.mount_tape(stopped, self.tape, [stopped], self.media, "/opt/solstice")
        mounted = self.state(self.v2, self.tape)
        with mock.patch.object(media, "machine_state", return_value="running"), \
                self.assertRaisesRegex(ValueError, "eject it first"):
            media.mount_tape(mounted, self.tape, [mounted], self.media, "/opt/solstice")

    def test_mount_rejects_shared_writable_image(self):
        a = self.state(self.v2)
        b = self.state(self.v3, self.tape)
        def inspected(path, solstice):
            return a if path == self.v2 else b
        with mock.patch.object(media, "machine_state", return_value="running"), \
                mock.patch.object(media, "inspect_vm", side_effect=inspected), \
                mock.patch.object(media, "run_media") as command, \
                self.assertRaisesRegex(ValueError, "refusing shared use"):
            media.mount_tape(a, self.tape, [a, b], self.media, "/opt/solstice")
        command.assert_not_called()

    def test_mount_rejects_tape_outside_media_directory(self):
        outside = self.base / "outside.tap"
        outside.write_bytes(b"")
        with mock.patch.object(media, "machine_state", return_value="running"), \
                self.assertRaisesRegex(ValueError, "configured media directory"):
            media.mount_tape(self.state(self.v2), outside, [], self.media, "/opt/solstice")

    def test_mount_and_eject_require_post_action_confirmation(self):
        empty = self.state(self.v2)
        loaded = self.state(self.v2, self.tape)
        def inspected(path, solstice):
            if path == self.v3:
                return self.state(self.v3, status="stopped")
            return inspected.states.pop(0)
        inspected.states = [empty, loaded, loaded, empty]
        with mock.patch.object(media, "machine_state", return_value="running"), \
                mock.patch.object(media, "inspect_vm", side_effect=inspected), \
                mock.patch.object(media, "run_media", side_effect=["tape loaded", "tape ejected"]) as command:
            self.assertEqual(media.mount_tape(empty, self.tape, [empty], self.media, "/opt/solstice"), "tape loaded")
            self.assertEqual(media.eject_tape(loaded, "/opt/solstice"), "tape ejected")
        self.assertEqual(command.call_count, 2)

    def test_mount_does_not_override_changed_drive(self):
        empty = self.state(self.v2)
        loaded = self.state(self.v2, self.tape)
        with mock.patch.object(media, "machine_state", return_value="running"), \
                mock.patch.object(media, "inspect_vm", return_value=loaded), \
                mock.patch.object(media, "run_media") as command, \
                self.assertRaisesRegex(ValueError, "Tape state changed"):
            media.mount_tape(empty, self.tape, [empty], self.media, "/opt/solstice")
        command.assert_not_called()


class DarwinMediaVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.vm = self.base / "VM with spaces"
        self.vm.mkdir()
        self.exe = self.base / "custom build" / "solstice"
        self.exe.parent.mkdir()
        self.exe.touch()
        self.args = [os.fsencode(self.exe), b"boot", os.fsencode(self.vm), b"--ipl", b"A"]
        self.settings = {"solstice": "/other/solstice",
                         "builds": {"Custom": str(self.exe)},
                         "vm_builds": {str(self.vm): {"build": "Custom", "executable": str(self.exe)}}}

    def test_darwin_args_preserve_spaces_and_ignore_environment(self):
        raw = (struct.pack("=i", len(self.args)) + os.fsencode(self.exe) +
               b"\x00\x00\x00" + b"\x00".join(self.args) + b"\x00ENV=ignored\x00")
        self.assertEqual(media._darwin_argv(raw), self.args)
        for malformed in (b"", raw[:8], struct.pack("=i", 90000) + raw[4:],
                          struct.pack("=i", len(self.args)) + b"/exe\x00one\x00two"):
            self.assertEqual(media._darwin_argv(malformed), [])

    def test_darwin_exact_boot_identity(self):
        with mock.patch.object(media, "_darwin_process_path", return_value=self.exe), \
                mock.patch.object(media, "_darwin_process_argv", return_value=self.args):
            self.assertEqual(media.darwin_process_executable(42, self.vm, {self.exe}), str(self.exe))
            self.assertEqual(media.darwin_process_executable(42, self.vm, set()), "")
            self.assertEqual(media.darwin_process_executable(42, self.base, {self.exe}), "")

    def test_darwin_rejects_unverified_argv_and_changed_process(self):
        for args in ([], [b"solstice", b"media", os.fsencode(self.vm)],
                     [b"solstice", b"boot", b"VM with spaces"],
                     [b"solstice", b"boot", os.fsencode(self.vm / "wrong")]):
            with self.subTest(args=args), \
                    mock.patch.object(media, "_darwin_process_path", return_value=self.exe), \
                    mock.patch.object(media, "_darwin_process_argv", return_value=args):
                self.assertEqual(media.darwin_process_executable(42, self.vm, {self.exe}), "")
        with mock.patch.object(media, "_darwin_process_path", side_effect=[self.exe, None]), \
                mock.patch.object(media, "_darwin_process_argv", return_value=self.args):
            self.assertEqual(media.darwin_process_executable(42, self.vm, {self.exe}), "")

    def test_darwin_recorded_custom_build_and_stale_pid_fallback(self):
        self.settings["sessions"] = [{"vm": str(self.vm), "pid": 42, "executable": str(self.exe)}]
        with mock.patch.object(media.sys, "platform", "darwin"), \
                mock.patch.object(media, "machine_state", return_value="running"), \
                mock.patch.object(media, "darwin_process_executable", return_value=str(self.exe)) as verify, \
                mock.patch.object(media, "_darwin_pids") as scan:
            self.assertEqual(media.running_executable(self.settings, self.vm), str(self.exe))
            verify.assert_called_once_with(42, self.vm, {self.exe}, panel=False)
            scan.assert_not_called()
        with mock.patch.object(media.sys, "platform", "darwin"), \
                mock.patch.object(media, "machine_state", return_value="running"), \
                mock.patch.object(media, "darwin_process_executable", side_effect=["", str(self.exe)]), \
                mock.patch.object(media, "_darwin_pids", return_value=[43]):
            self.assertEqual(media.running_executable(self.settings, self.vm), str(self.exe))

    def test_darwin_unregistered_or_ambiguous_and_stopped_fail_closed(self):
        with mock.patch.object(media.sys, "platform", "darwin"), \
                mock.patch.object(media, "machine_state", return_value="running"), \
                mock.patch.object(media, "_darwin_pids", return_value=[42, 43]), \
                mock.patch.object(media, "darwin_process_executable", return_value=str(self.exe)):
            self.assertEqual(media.running_executable(self.settings, self.vm), "")
        with mock.patch.object(media.sys, "platform", "darwin"), \
                mock.patch.object(media, "machine_state", return_value="stopped"), \
                mock.patch.object(media, "_darwin_pids") as scan:
            self.assertEqual(media.running_executable(self.settings, self.vm), "")
            scan.assert_not_called()

    @unittest.skipUnless(sys.platform == "darwin", "requires native macOS process APIs")
    def test_native_darwin_process_probe(self):
        # Harmless stand-in for a boot process, with spaces in the VM name.
        # No Solstice executable, guest image, or VM lock is needed.
        (self.base / "boot").write_text("import time; time.sleep(20)\n")
        child = subprocess.Popen([sys.executable, "boot", str(self.vm)], cwd=self.base)
        try:
            deadline = time.monotonic() + 5
            match = ""
            while time.monotonic() < deadline and child.poll() is None:
                executable = media._darwin_process_path(child.pid)
                if executable:
                    match = media.darwin_process_executable(child.pid, self.vm, {executable})
                    if match:
                        break
                time.sleep(0.05)
            self.assertTrue(match, "Native process path/argv verification failed")
            self.assertEqual(media.darwin_process_executable(child.pid, self.base, {Path(match)}), "")
            self.assertIn(child.pid, media._darwin_pids())
        finally:
            child.terminate()
            child.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
