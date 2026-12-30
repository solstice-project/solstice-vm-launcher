import unittest
from unittest.mock import patch
from pathlib import Path
import sys


@unittest.skipUnless(sys.platform == "darwin", "native macOS")
class NativeTests(unittest.TestCase):
    def test_native_counters(self):
        import os
        import solstice_process_monitor as m
        a = m.mac_usage(os.getpid(), True)
        b = m.mac_usage(os.getpid(), False)
        self.assertGreater(a.rss, 0)
        self.assertGreater(a.uptime, 0)
        self.assertEqual(a.start, b.start)
        self.assertGreaterEqual(b.cpu_seconds, a.cpu_seconds)
        self.assertIsNone(m.delta(a, b).read_rate)
        with patch.object(m.media, "darwin_process_executable", return_value="/bin/test"), patch.object(m, "mac_usage", side_effect=[a, None]) as usage:
            from dataclasses import replace
            usage.side_effect = [a, replace(b, start=a.start + 1)]
            self.assertIsNone(m.mac_snapshot(a.pid, Path("/vm"), set(), True))
