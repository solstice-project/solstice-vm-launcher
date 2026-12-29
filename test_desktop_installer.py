import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("desktop_installer", Path(__file__).with_name("install-desktop.py"))
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class DesktopInstallerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = self.root / ".venv"
        self.python = self.env / "bin/python"
        (self.root / "requirements-gui.txt").write_text("PySide6>=6.6,<7\n")

    def make_env(self):
        self.python.parent.mkdir(parents=True, exist_ok=True)
        self.python.touch()
        (self.env / "pyvenv.cfg").touch()

    def runner(self, command, **kwargs):
        if command[1:3] == ["-m", "venv"]:
            self.make_env()
        stdout = str(self.env) + "\n" if command[1:3] == ["-c", "import sys; print(sys.prefix)"] else ""
        return subprocess.CompletedProcess(command, 0, stdout, "")

    def test_fresh_checkout_creates_env_and_installs_requirements(self):
        with patch.object(installer.subprocess, "run", side_effect=self.runner) as run:
            self.assertEqual(installer.ensure_environment(self.root), self.python)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands[0][1:3], ["-m", "venv"])
        self.assertIn([str(self.python), "-m", "pip", "--disable-pip-version-check", "install",
                       "--no-input", "-r", str(self.root / "requirements-gui.txt")], commands)

    def test_existing_env_is_reused_without_upgrade(self):
        self.make_env()
        with patch.object(installer.subprocess, "run", side_effect=self.runner) as run:
            installer.ensure_environment(self.root)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertFalse(any(cmd[1:3] == ["-m", "venv"] for cmd in commands))
        self.assertFalse(any("--upgrade" in cmd for cmd in commands))

    def test_wrong_prefix_blocks_pip(self):
        self.make_env()
        with patch.object(installer.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "/usr\n", "")) as run:
            with self.assertRaisesRegex(SystemExit, "Invalid virtual environment"):
                installer.ensure_environment(self.root)
        run.assert_called_once()

    def test_unrelated_directory_is_preserved(self):
        self.env.mkdir()
        important = self.env / "important.txt"
        important.write_text("keep")
        with patch.object(installer.subprocess, "run") as run:
            with self.assertRaisesRegex(SystemExit, "Not a recognized virtual environment"):
                installer.ensure_environment(self.root)
        run.assert_not_called()
        self.assertEqual(important.read_text(), "keep")

    def test_user_command_forwards_arguments_from_another_directory(self):
        root = self.root / "checkout with 'quotes'"
        root.mkdir()
        (root / "launch.py").write_text("import json, sys; print(json.dumps(sys.argv[1:]))")
        command = installer.install_command(root, sys.executable, self.root / "bin")
        result = subprocess.run([str(command), "--config", "file with spaces.json"],
                                cwd=self.root, capture_output=True, text=True, check=True)
        import json
        self.assertEqual(json.loads(result.stdout), ["--config", "file with spaces.json"])
        self.assertEqual(installer.install_command(root, sys.executable, command.parent), command)

    def test_unrelated_command_and_symlink_are_preserved(self):
        directory = self.root / "bin"
        directory.mkdir()
        command = directory / installer.APP_ID
        command.write_text("user script")
        self.assertIsNone(installer.install_command(self.root, sys.executable, directory))
        self.assertEqual(command.read_text(), "user script")
        command.unlink()
        target = self.root / "protected"
        target.write_text("keep")
        command.symlink_to(target)
        self.assertIsNone(installer.install_command(self.root, sys.executable, directory))
        self.assertTrue(command.is_symlink())
        self.assertEqual(target.read_text(), "keep")

    def test_desktop_entry_uses_shared_launch_script(self):
        (self.root / "solstice_gui.py").touch()
        (self.root / "launch.py").touch()
        (self.root / "solstice-manager.svg").write_text("<svg/>")
        data = self.root / "data"
        with patch.object(installer, "__file__", str(self.root / "install-desktop.py")), \
             patch.object(installer.Path, "home", return_value=self.root), \
             patch.object(installer, "ensure_environment", return_value=self.python), \
             patch.dict(installer.os.environ, {"XDG_DATA_HOME": str(data)}), \
             patch.object(installer.shutil, "which", return_value=None):
            installer.install()
        desktop = (data / "applications" / (installer.APP_ID + ".desktop")).read_text()
        self.assertIn("launch.py", desktop)
        self.assertNotIn(".venv/bin/python", desktop)
        self.assertTrue((self.root / ".local/bin" / installer.APP_ID).is_file())

    def test_missing_venv_support_reports_ubuntu_command(self):
        with patch.object(installer.subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["python", "-m", "venv"])):
            with self.assertRaisesRegex(SystemExit, "sudo apt install python3-venv"):
                installer.ensure_environment(self.root)


if __name__ == "__main__":
    unittest.main()
