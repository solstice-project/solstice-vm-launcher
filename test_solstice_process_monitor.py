import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from solstice_process_monitor import Monitor, Snapshot, delta, read_snapshot


class ProcessMonitorTests(unittest.TestCase):
    def snap(self, at=10, cpu=2, pid=123, start=50, read=100, write=200):
        return Snapshot(pid, start, at, cpu, 4096, read, write, 10)

    def test_cpu_one_core_and_multicore_and_io(self):
        result = delta(self.snap(), self.snap(at=12, cpu=5, read=300, write=600))
        self.assertEqual(result.cpu, 150)
        self.assertEqual(result.read_rate, 100)
        self.assertEqual(result.write_rate, 200)
        self.assertEqual(result.rss, 4096)

    def test_initial_reused_pid_and_counter_reset(self):
        for old, new in [(None, self.snap()),
                         (self.snap(), self.snap(at=12, start=51)),
                         (self.snap(), self.snap(at=12, pid=124)),
                         (self.snap(), self.snap(at=12, cpu=0, read=0, write=0)),
                         (self.snap(), self.snap())]:
            result = delta(old, new)
            self.assertIsNone(result.cpu)
            self.assertIsNone(result.read_rate)
            self.assertIsNone(result.write_rate)

    def test_missing_io_does_not_hide_cpu(self):
        result = delta(self.snap(), self.snap(at=12, cpu=3, read=None, write=None))
        self.assertEqual(result.cpu, 50)
        self.assertIsNone(result.read_rate)
        self.assertIsNone(result.write_rate)

    @unittest.skipUnless(os.path.isdir("/proc/self"), "Linux procfs required")
    def test_real_proc_snapshot(self):
        result = read_snapshot(os.getpid())
        self.assertEqual(result.pid, os.getpid())
        self.assertGreater(result.rss, 0)
        self.assertGreaterEqual(result.cpu_seconds, 0)

    def test_stat_comm_with_parentheses_and_permission_independent_io(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "123"
            proc.mkdir()
            fields = ["0"] * 22
            fields[0] = "S"
            fields[11:13] = ["20", "30"]
            fields[19] = "50"
            fields[21] = "2"
            (proc / "stat").write_text("123 (weird ) name) " + " ".join(fields))
            (root / "uptime").write_text("100.0 10.0")
            result = read_snapshot(123, root, now=1)
            self.assertEqual(result.start, 50)
            self.assertEqual(result.cpu_seconds, 50 / os.sysconf("SC_CLK_TCK"))
            self.assertEqual(result.rss, 2 * os.sysconf("SC_PAGE_SIZE"))
            self.assertIsNone(result.read_bytes)

    @unittest.skipUnless(os.path.isdir("/proc/self"), "Linux required")
    def test_lifecycle_history_and_average(self):
        monitor = Monitor()
        vm = Path("/example")
        with patch.object(monitor, "find", side_effect=[
                self.snap(), self.snap(at=12, cpu=4),
                self.snap(at=14, cpu=4), self.snap(at=16, start=51), None]):
            monitor.sample({}, [vm])
            self.assertIsNone(monitor.latest(vm).cpu)
            monitor.sample({}, [vm])
            monitor.sample({}, [vm])
            self.assertEqual(monitor.average(vm), 50)
            monitor.sample({}, [vm])
            self.assertEqual(len(monitor.history[vm]), 1)
            self.assertIsNone(monitor.latest(vm).cpu)
            monitor.sample({}, [vm])
            self.assertIsNone(monitor.latest(vm))
        monitor.sample({}, [])
        self.assertEqual(monitor.history, {})
