import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import solstice_builds as builds


class BuildTests(unittest.TestCase):
    def test_parse_stamp(self):
        data = builds.parse_version("solstice 0.5.0 c89715b7d12c+dirty (main) release, built 2026-11-20T10:00Z, rustc 1.80")
        self.assertEqual(data["commit"], "c89715b7d12c")
        self.assertTrue(data["dirty"])
        self.assertEqual(data["built_utc"], "2026-11-20T10:00Z")
        self.assertNotIn("commit", builds.parse_version("solstice 0.1"))

    def test_cache_and_fingerprint(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "solstice"
            path.write_bytes(b"one")
            path.chmod(0o700)
            with patch.object(builds, "_run", return_value="solstice 0.1") as run:
                first = builds.inspect(path, True)
                self.assertEqual(first, builds.inspect(path, True))
                self.assertEqual(run.call_count, 1)
                path.write_bytes(b"two two")
                self.assertNotEqual(first["sha256"], builds.inspect(path, True)["sha256"])
                self.assertEqual(run.call_count, 2)

    def test_hardware_panel_uses_only_matching_sibling_and_as400(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build = root / "current"
            build.mkdir()
            old = root / "old"
            old.mkdir()
            executable = build / "solstice"
            foreign = old / "solstice-as400-panel"
            panel = build / "solstice-as400-panel"
            for binary in (executable, foreign):
                binary.touch()
                binary.chmod(0o755)
            with patch.dict(os.environ, {"PATH": str(old)}):
                self.assertIsNone(builds.as400_panel_executable(executable))
                with self.assertRaisesRegex(ValueError, "no solstice-as400-panel"):
                    builds.as400_panel_command(executable, root, {"machine": {"model": "B10"}})
                panel.touch()
                panel.chmod(0o755)
                self.assertEqual(builds.as400_panel_executable(executable), str(panel))
                for model in ("B10", "150", "820"):
                    self.assertEqual(builds.as400_panel_command(executable, root, {"machine": {"model": model}}),
                                     [str(panel), str(root)])
                for cfg in ({"machine": {"model": "S38"}}, {"machine": {"model": "custom", "image": "s38"}}, {}):
                    with self.assertRaisesRegex(ValueError, "does not support"):
                        builds.as400_panel_command(executable, root, cfg)

    def test_missing(self):
        self.assertIn("version_error", builds.inspect("/not/a/real/solstice"))


if __name__ == "__main__":
    unittest.main()
