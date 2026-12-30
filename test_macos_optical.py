import unittest
from unittest.mock import patch
from pathlib import Path
import sys


@unittest.skipUnless(sys.platform == "darwin", "native macOS")
class NativeTests(unittest.TestCase):
    def test_order_and_replacement(self):
        import tempfile
        import subprocess
        import solstice_media_manager as m
        with tempfile.TemporaryDirectory() as tmp:
            vm = Path(tmp).resolve()
            (vm / "chassis.toml").write_text('[optical]\ntype = "test"\n')
            paths = [str(vm / name) for name in ("Disc B.iso", "Disc A.udf")]
            for path in paths:
                Path(path).touch()
            self.assertEqual(m.adjacent_volume(paths, paths[0], 1), paths[1])
            self.assertIsNone(m.adjacent_volume(paths, paths[1], 1))
            self.assertIsNone(m.adjacent_volume(paths * 2, paths[0], 1))
            with patch.object(m, "machine_state", return_value="running"), patch.object(m.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "ok", "")) as run:
                for path in paths:
                    m.run_optical("/test", vm, "load", Path(path))
                    self.assertEqual(run.call_args.args[0][-2:], ["load", path])
                    status = m.parse_optical_status(f"in the drive: {path} (volume TEST, 4 blocks, since step 1)")
                    m.verify_optical_change(status, "load", path)
                with self.assertRaises(RuntimeError):
                    m.verify_optical_change(status, "load", paths[0])
                m.run_optical("/test", vm, "eject")
                m.verify_optical_change(m.parse_optical_status("in the drive: no media"), "eject")
