import unittest
from unittest.mock import patch
from pathlib import Path
import sys


@unittest.skipUnless(sys.platform == "darwin", "native macOS")
class NativeTests(unittest.TestCase):
    def test_independent_copy_and_exclusion(self):
        import tempfile
        import solstice_launcher as core
        import solstice_rename as rename
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            a, b = root / "a", root / "b"
            a.write_bytes(b"source")
            core._mac_copy(a, b)
            b.write_bytes(b"changed")
            self.assertEqual(a.read_bytes(), b"source")
            with self.assertRaises(FileExistsError):
                rename._move(a, b)
            with patch.object(Path, "is_mount", return_value=True), self.assertRaises(ValueError):
                core._reject_vm_mounts(root)
