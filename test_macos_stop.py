import unittest
from unittest.mock import patch
from pathlib import Path
import sys


@unittest.skipUnless(sys.platform == "darwin", "native macOS")
class NativeTests(unittest.TestCase):
    def test_no_signal_even_with_recorded_pid(self):
        import solstice_media_manager as m
        import os
        self.assertFalse(m.emergency_stop_supported())
        with patch.object(os, "kill") as kill:
            with self.assertRaisesRegex(ValueError, "reused"):
                m.emergency_stop_target({"sessions": [{"pid": os.getpid()}]}, Path.cwd())
            with self.assertRaisesRegex(ValueError, "reused"):
                m.emergency_stop({}, Path.cwd(), object())
            kill.assert_not_called()
