"""Exercise process identity and actual lock ownership without guest images."""
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace

import solstice_media_manager as media


@unittest.skipUnless(media.emergency_stop_supported(), "Linux pidfd required")
class EmergencyStopTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.vm = Path(temp.name).resolve()
        self.settings = {"solstice": sys.executable}
        self.child = self.spawn(True)
        self.other = self.spawn(False)

    def spawn(self, hold_lock):
        code = ("import fcntl, sys, time\n"
                "from pathlib import Path\n"
                "if sys.argv[2] == 'lock':\n"
                "    handle = (Path(sys.argv[1]) / '.lock').open('a+b')\n"
                "    fcntl.flock(handle, fcntl.LOCK_EX)\n"
                "print('ready', flush=True)\n"
                "time.sleep(120)\n")
        # Give the fixture the real boot process's argv shape:
        # executable, boot, VM directory, ... . A Python -c invocation
        # puts "-c" and the script before "boot", which must be refused.
        (self.vm / "boot").write_text(code)
        child = subprocess.Popen([sys.executable, "boot", str(self.vm),
                                  "lock" if hold_lock else "no-lock"],
                                 cwd=self.vm, stdout=subprocess.PIPE, text=True)
        def cleanup():
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
            child.stdout.close()
        self.addCleanup(cleanup)
        ready, _, _ = select.select([child.stdout], [], [], 10)
        self.assertTrue(ready, "fixture did not start")
        self.assertEqual(child.stdout.readline().strip(), "ready")
        return child

    def test_stop_only_actual_lock_owner(self):
        target = media.emergency_stop_target(self.settings, self.vm)
        self.assertEqual(target.pid, self.child.pid)
        with self.assertRaises(ValueError):
            media.emergency_stop(self.settings, self.vm,
                                 replace(target, start_ticks="wrong"))
        self.assertIsNone(self.child.poll())
        result = media.emergency_stop(self.settings, self.vm, target)
        self.assertIn("lock released", result)
        self.assertEqual(self.child.wait(timeout=10), -9)
        self.assertIsNone(self.other.poll())
        self.assertEqual(media.machine_state(self.vm), "stopped")
        with self.assertRaises(ValueError):
            media.emergency_stop_target(self.settings, self.vm)

    def test_unregistered_executable_refused(self):
        with self.assertRaises(ValueError):
            media.emergency_stop_target({"solstice": "/nonexistent"}, self.vm)
        self.assertIsNone(self.child.poll())
        self.assertIsNone(self.other.poll())


if __name__ == "__main__":
    unittest.main()
