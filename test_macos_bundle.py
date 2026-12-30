import unittest
from unittest.mock import patch
from pathlib import Path
import sys


@unittest.skipUnless(sys.platform == "darwin", "native macOS")
class NativeTests(unittest.TestCase):
    def test_install_and_repair(self):
        import tempfile
        import plistlib
        import subprocess
        from test_desktop_installer import installer
        with tempfile.TemporaryDirectory(prefix="Mac Apps ") as tmp:
            apps = Path(tmp)
            root = Path(__file__).resolve().parent
            for _ in range(2):
                app = installer.install_bundle(root, Path(sys.executable), apps)
                contents = app / "Contents"
                info = plistlib.loads((contents / "Info.plist").read_bytes())
                self.assertEqual((contents / "Resources/Solstice.icns").read_bytes()[:4], b"icns")
                exe = contents / "MacOS" / info["CFBundleExecutable"]
                self.assertIn("Usage:", subprocess.check_output([exe, "--help"], text=True))
            (contents / ".solstice-managed").unlink()
            self.assertIsNone(installer.install_bundle(root, Path(sys.executable), apps))
