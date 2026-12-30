"""Bootstrap tests use fake OS commands; never invoke real sudo, apt or pip."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux desktop bootstrap")
class BootstrapTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "checkout with spaces"
        self.root.mkdir()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.log = self.base / "calls.jsonl"
        self.ready = self.base / "venv-ready"
        self.env = dict(os.environ, PATH=str(self.bin), BOOT_LOG=str(self.log),
                        BOOT_READY=str(self.ready), BOOT_BIN=str(self.bin),
                        BOOT_UID="1000", BOOT_OLD="0", BOOT_FAIL_APT="0")
        (self.root / "install.sh").write_bytes(Path(__file__).with_name("install.sh").read_bytes())
        (self.root / "install.sh").chmod(0o755)
        for filename in ("install-desktop.py", "launch.py", "requirements-gui.txt"):
            (self.root / filename).touch()
        (self.bin / "dirname").symlink_to(shutil.which("dirname"))
        self.fake("uname", "print('Linux')")
        self.fake("id", "print(os.environ['BOOT_UID'])")
        self.fake("apt-get", "raise SystemExit('real apt must never run')")
        self.fake("python3", '''
record("python3")
if sys.argv[1] == "-c":
    if "version_info" in sys.argv[2]:
        sys.exit(int(os.environ["BOOT_OLD"]))
    sys.exit(0 if Path(os.environ["BOOT_READY"]).exists() else 1)
''')
        self.fake("sudo", '''
record("sudo")
if sys.argv[1:] == ["apt-get", "update"]:
    sys.exit(int(os.environ["BOOT_FAIL_APT"]))
if sys.argv[1:3] == ["apt-get", "install"]:
    Path(os.environ["BOOT_READY"]).touch()
    path = Path(os.environ["BOOT_BIN"])
    if (path / "python3-template").exists():
        (path / "python3-template").rename(path / "python3")
else:
    sys.exit(1)
''')

    def fake(self, name, body):
        path = self.bin / name
        path.write_text(f"#!{sys.executable}\n"
                        "import os, sys, json\nfrom pathlib import Path\n"
                        "def record(name):\n"
                        "    with open(os.environ['BOOT_LOG'], 'a') as f:\n"
                        "        f.write(json.dumps([name, *sys.argv[1:]]) + '\\n')\n"
                        + body + "\n")
        path.chmod(0o755)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def run_installer(self, answer=None):
        command = [str(self.root / "install.sh")]
        if answer is None:
            return subprocess.run(command, cwd=self.base, env=self.env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=10)
        import pty
        master, slave = pty.openpty()
        try:
            os.write(master, (answer + "\n").encode())
            return subprocess.run(command, cwd=self.base, env=self.env, stdin=slave,
                                  capture_output=True, text=True, timeout=10)
        finally:
            os.close(master)
            os.close(slave)

    def assert_user_install(self):
        self.assertEqual(self.calls()[-1], ["python3", str(self.root / "install-desktop.py")])
        self.assertFalse(any(call[:2] == ["sudo", str(self.root / "install-desktop.py")] for call in self.calls()))

    def test_macos_ready_python_never_calls_sudo(self):
        self.fake("uname", "print('Darwin')")
        self.ready.touch()
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[0] == "sudo" for c in self.calls()))
        self.assert_user_install()

    def test_macos_missing_python_support_does_not_offer_apt(self):
        self.fake("uname", "print('Darwin')")
        result = self.run_installer("yes")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("python.org", result.stderr)
        self.assertFalse(any(c[0] == "sudo" for c in self.calls()))

    def test_macos_reuses_existing_python_even_without_system_python(self):
        self.fake("uname", "print('Darwin')")
        (self.bin / "python3").unlink()
        python = self.root / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        self.fake(python, 'record("existing-python")')
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls()[-1], ["existing-python", str(self.root / "install-desktop.py")])
        self.assertFalse(any(c[0] == "sudo" for c in self.calls()))

    def test_ready_python_never_calls_sudo(self):
        self.ready.touch()
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[0] == "sudo" for c in self.calls()))
        self.assert_user_install()

    def test_missing_venv_requires_interactive_consent(self):
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("python3-venv", result.stderr)
        self.assertFalse(any(c[0] == "sudo" for c in self.calls()))

    def test_decline_does_not_install(self):
        result = self.run_installer("n")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c[0] == "sudo" for c in self.calls()))
        self.assertIn("cancelled", result.stdout)

    def test_approve_missing_venv_installs_only_that_package(self):
        result = self.run_installer("y")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c for c in self.calls() if c[0] == "sudo"],
                         [["sudo", "apt-get", "update"],
                          ["sudo", "apt-get", "install", "--no-install-recommends", "python3-venv"]])
        self.assert_user_install()

    def test_missing_python_installs_both_packages_after_consent(self):
        (self.bin / "python3").rename(self.bin / "python3-template")
        result = self.run_installer("yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(["sudo", "apt-get", "install", "--no-install-recommends", "python3", "python3-venv"], self.calls())
        self.assert_user_install()

    def test_apt_failure_does_not_run_user_installer(self):
        self.env["BOOT_FAIL_APT"] = "1"
        result = self.run_installer("y")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls()[-1], ["sudo", "apt-get", "update"])

    def test_old_python_no_package_changes(self):
        self.env["BOOT_OLD"] = "1"
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Python 3.11", result.stderr)
        self.assertFalse(any(c[0] == "sudo" for c in self.calls()))

    def test_root_install_refused(self):
        self.env["BOOT_UID"] = "0"
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("normal user", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_non_apt_distro_provides_guidance(self):
        (self.bin / "apt-get").unlink()
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("distribution", result.stderr)
        self.assertFalse(any(c[0] == "sudo" for c in self.calls()))


if __name__ == "__main__":
    unittest.main()
