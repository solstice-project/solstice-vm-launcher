import io
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import launch


class LaunchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = self.root / ".venv"
        self.python = self.env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    def fake_env(self):
        self.python.parent.mkdir(parents=True)
        self.python.touch()

    def test_text_and_help_require_no_gui_or_network(self):
        with patch.object(launch.subprocess, "run") as run, patch.object(launch.os, "execv") as execv:
            launch.main(["--text", "--config", "file with spaces"], self.root)
            execv.assert_called_once_with(sys.executable, [sys.executable, str(self.root / "solstice_launcher.py"),
                                                         "--config", "file with spaces"])
            execv.reset_mock()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(launch.main(["--help"], self.root), 0)
            execv.assert_not_called()
            run.assert_not_called()

    def test_missing_or_invalid_gui_gives_explicit_repair_command(self):
        with patch.object(launch.subprocess, "run") as run, patch.object(launch.os, "execv") as execv:
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(launch.main([], self.root), 1)
            self.assertIn("install-desktop.py", err.getvalue())
            run.assert_not_called()
            execv.assert_not_called()
            self.fake_env()
            run.return_value = subprocess.CompletedProcess([], 0, "/foreign\n", "")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(launch.main([], self.root), 1)
            execv.assert_not_called()
            run.assert_called_once()

    def test_gui_checks_local_python_and_passes_arguments(self):
        self.fake_env()
        with patch.object(launch.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, str(self.env) + "\n", "")) as run, \
             patch.object(launch.os, "execv") as execv:
            launch.main(["--setup", "--config", "my config"], self.root)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][:2], [str(self.python), "-c"])
            self.assertIn("from pyte import Screen, ByteStream", run.call_args.args[0][2])
            execv.assert_called_once_with(str(self.python), [str(self.python), str(self.root / "solstice_gui.py"), "--setup", "--config", "my config"])

    def test_repair_is_explicit_installer_invocation(self):
        with patch.object(launch.subprocess, "run") as run, patch.object(launch.os, "execv") as execv:
            launch.main(["--repair"], self.root)
            execv.assert_called_once_with(sys.executable, [sys.executable, str(self.root / "install-desktop.py")])
            run.assert_not_called()

    def test_qt_import_failure_reports_repair_without_pip(self):
        self.fake_env()
        with patch.object(launch.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, str(self.env) + "\n", "No module named PySide6")) as run, \
             patch.object(launch.os, "execv") as execv, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(launch.main([], self.root), 1)
            self.assertIn("install-desktop.py", err.getvalue())
            self.assertIn("No module named PySide6", err.getvalue())
            execv.assert_not_called()
            run.assert_called_once()

    def test_missing_pyte_reports_repair_without_pip(self):
        self.fake_env()
        with patch.object(launch.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, str(self.env) + "\n", "No module named pyte")) as run, \
             patch.object(launch.os, "execv") as execv, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(launch.main([], self.root), 1)
            self.assertIn("No module named pyte", err.getvalue())
            self.assertIn("install-desktop.py", err.getvalue())
            self.assertIn("from pyte import Screen, ByteStream", run.call_args.args[0][2])
            run.assert_called_once()
            execv.assert_not_called()


if __name__ == "__main__":
    unittest.main()
