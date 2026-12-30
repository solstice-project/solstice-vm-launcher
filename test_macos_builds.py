import unittest
from unittest.mock import patch
from pathlib import Path
import sys


@unittest.skipUnless(sys.platform == "darwin", "native macOS")
class NativeTests(unittest.TestCase):
    def test_missing_sdk(self):
        import solstice_prerequisites as p
        import solstice_updater as u
        self.assertTrue(u.supported())
        with patch.object(p, "_run", return_value=(False, "missing")), patch.object(p, "rust_environment", return_value=(None, "missing")):
            report = p.check()
            self.assertIn("Apple SDK", report.missing)
            self.assertFalse(report.can_install)
