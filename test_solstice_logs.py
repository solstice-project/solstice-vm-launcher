import tempfile
import unittest
from pathlib import Path

import solstice_logs as logs


class LogTests(unittest.TestCase):
    def test_discovery_and_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            vm = Path(tmp) / "vm"
            operator = vm / "launcher-logs" / "boot-1.log"
            operator.parent.mkdir(parents=True)
            operator.write_bytes(b"a" * 400000 + b"END")
            trace = vm / "sessions" / "one" / "trace.log"
            trace.parent.mkdir(parents=True)
            trace.write_text("trace")
            self.assertEqual(set(logs.discover_logs(vm)), {operator, trace})
            text, start, size = logs.read_tail(operator, 16)
            self.assertEqual((len(text), start, size), (16, 399987, 400003))
            self.assertTrue(text.endswith("END"))

    def test_exit_diagnostics_include_actual_build_and_bounded_log(self):
        with tempfile.TemporaryDirectory() as temp:
            vm = Path(temp)
            log = vm / "boot.log"
            log.write_text("x" * 5000 + "B10 rejected")
            session = {"vm": str(vm), "pid": 42, "log": str(log),
                       "build": "Default", "executable": "/old/solstice",
                       "command": ["/old/solstice", "boot", str(vm)]}
            report = logs.exit_diagnostic({"sessions": [session]}, vm, 42, log, 2, 0.3)
            self.assertIn("B10 rejected", report)
            self.assertIn("Executable: /old/solstice", report)
            self.assertIn("Command: /old/solstice boot", report)
            self.assertIn("Last 4096 bytes", report)
            self.assertNotIn("x" * 5000, report)
            log.unlink()
            self.assertIn("Cannot read operator log", logs.exit_diagnostic({}, vm, 42, log, 2, 0.3))

    def test_exit_matches_pid_vm_and_log(self):
        vm = Path("/test-vm")
        first = {"vm": str(vm), "pid": 123, "log": "older.log"}
        second = {"vm": str(vm), "pid": 123, "log": "newer.log"}
        settings = {"sessions": [first, second]}
        self.assertTrue(logs.record_exit(settings, vm, 123, "newer.log", 2, 0.5))
        self.assertNotIn("returncode", first)
        self.assertEqual(second["returncode"], 2)
        self.assertFalse(logs.record_exit(settings, vm, 123, "missing.log", 0, 1))


if __name__ == "__main__":
    unittest.main()
