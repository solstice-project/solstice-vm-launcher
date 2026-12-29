import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

import solstice_remote_ipl as ipl


class OneTimeIPLTests(unittest.TestCase):
    def setUp(self):
        self.args = ["/usr/bin/solstice", "boot", "/home/user/vm", "--ipl", "A",
                     "--keyswitch", "N", "--lan-trace", "quiet"]

    def test_mode_changes_only_the_two_selected_arguments(self):
        result = ipl.override_args(self.args, "B", "M")
        self.assertEqual(result, ["/usr/bin/solstice", "boot", "/home/user/vm", "--ipl", "B",
                                  "--keyswitch", "M", "--lan-trace", "quiet"])
        self.assertEqual(self.args[4:7], ["A", "--keyswitch", "N"])
        for source, key in (("D", "N"), ("A", "S"), ("A", "M;id")):
            with self.assertRaises(ValueError):
                ipl.override_args(self.args, source, key)

    def test_effective_systemd_command_parsing(self):
        raw = "{ path=/usr/bin/solstice ; argv[]=" + " ".join(self.args) + " ; ignore_errors=no ; pid=0 ; }"
        self.assertEqual(ipl.boot_args(raw), self.args)
        for bad in (raw.replace("--ipl A", "--ipl D"), raw.replace("--ipl A", "--ipl A --tape /tmp/a"),
                    raw.replace("/home/user/vm", "/home/user/../vm"),
                    raw.replace("/home/user/vm", "/home/user/%n")):
            with self.assertRaises(ValueError):
                ipl.boot_args(bad)

    @unittest.skipUnless(os.name == "posix", "systemd shell command requires POSIX")
    def test_token_consumed_before_launch_and_fallback_is_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            exe = root / "solstice"
            exe.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            exe.chmod(0o700)
            vm = root / "vm"
            vm.mkdir()
            args = [str(exe), "boot", str(vm), *self.args[3:]]
            token = "a" * 32
            marker = vm / (".launcher-ipl-once-" + token)
            marker.touch()
            text = ipl.override_text(args, "B", "M", token)
            self.assertTrue(text.startswith("[Service]\nExecStart=\n"))
            command = shlex.split(text.splitlines()[2].removeprefix("ExecStart=:"))
            first = subprocess.run(command, capture_output=True, text=True, check=True)
            self.assertFalse(marker.exists())
            self.assertEqual(first.stdout.splitlines(), ["boot", str(vm), "--ipl", "B", "--keyswitch", "M", "--lan-trace", "quiet"])
            second = subprocess.run(command, capture_output=True, text=True, check=True)
            self.assertEqual(second.stdout.splitlines(), ["boot", str(vm), "--ipl", "A", "--keyswitch", "N", "--lan-trace", "quiet"])

    def test_helper_compiles_and_rejects_invalid_token(self):
        compile(ipl.HELPER, "<runtime helper>", "exec")
        with self.assertRaises(ValueError):
            ipl.override_text(self.args, "A", "M", "../wrong")


if __name__ == "__main__":
    unittest.main()
