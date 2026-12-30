import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import solstice_prerequisites as prereq


class BuildPrerequisiteTests(unittest.TestCase):
    def test_missing_tools_are_reported_without_installing(self):
        with patch.object(prereq, "_run", return_value=(False, "not found")), \
                patch.object(prereq, "rust_environment", return_value=(None, "no usable toolchain")), \
                patch.object(prereq, "_apt_supported", return_value=True), \
                patch.object(prereq, "PKEXEC") as polkit, \
                patch.object(prereq, "install") as install:
            polkit.is_file.return_value = True
            report = prereq.check()
        self.assertFalse(report.ready)
        self.assertEqual(report.missing, ("git", "build-essential", "rustc", "cargo"))
        self.assertTrue(report.can_install)
        self.assertIn("sudo apt-get install", report.command)
        install.assert_not_called()

    def test_ready_host_has_no_install_command(self):
        with patch.object(prereq, "_run", return_value=(True, "git version 2.43.0")), \
                patch.object(prereq, "rust_environment", return_value=({}, "Rust ready")), \
                patch.object(prereq, "_apt_supported", return_value=False):
            report = prereq.check()
        self.assertTrue(report.ready)
        self.assertEqual(report.command, "")
        self.assertFalse(report.can_install)

    def test_broken_rustup_shims_fall_back_to_working_distro_pair(self):
        def which(name, path):
            return ("/usr/bin/" if path.startswith("/usr/bin:") else "/fake/shims/") + name

        def run(argv, env, **kw):
            if argv[0].startswith("/fake"):
                return False, "rustup: no default toolchain configured"
            return True, Path(argv[0]).name + " 1.85.0"

        with patch.dict(os.environ, {"PATH": "/fake/shims:/usr/bin"}), \
                patch.object(prereq.shutil, "which", side_effect=which), \
                patch.object(prereq, "_run", side_effect=run):
            env, output = prereq.rust_environment()
        self.assertTrue(env["PATH"].startswith("/usr/bin:"))
        self.assertIn("rustc 1.85.0", output)

    def test_too_old_toolchain_is_rejected(self):
        with patch.object(prereq.shutil, "which", side_effect=lambda name, path: "/fake/" + name), \
                patch.object(prereq, "_run", side_effect=lambda args, env, **kw: (
                    True, Path(args[0]).name + " 1.65.0")):
            env, detail = prereq.rust_environment()
        self.assertIsNone(env)
        self.assertIn("1.65.0", detail)

    def test_install_rejects_non_allowlisted_package(self):
        with patch.object(prereq.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                prereq.install(("arbitrary-package",), Path("/unused"))
        run.assert_not_called()

    def test_install_uses_only_approved_packages_and_rechecks(self):
        report = prereq.Report((), ("Ready",), True, True)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "install.log"
            with patch.object(prereq, "_apt_supported", return_value=True), \
                    patch.object(prereq, "PKEXEC") as pkexec, \
                    patch.object(prereq.subprocess, "run") as run, \
                    patch.object(prereq, "check", return_value=report) as check:
                pkexec.is_file.return_value = True
                pkexec.__str__.return_value = "/usr/bin/pkexec"
                run.return_value.returncode = 0
                self.assertEqual(prereq.install(("git", "cargo"), path), report)
            self.assertEqual(run.call_args_list[0].args[0], ["/usr/bin/pkexec", "/usr/bin/apt-get", "update"])
            self.assertEqual(run.call_args_list[1].args[0], ["/usr/bin/pkexec", "/usr/bin/apt-get",
                             "install", "--yes", "--no-install-recommends", "git", "cargo"])
            check.assert_called_once()
            self.assertIn("apt-get install", path.read_text())

    def test_failed_install_does_not_continue_or_recheck(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(prereq, "_apt_supported", return_value=True), \
                patch.object(prereq, "PKEXEC") as pkexec, \
                patch.object(prereq.subprocess, "run") as run, \
                patch.object(prereq, "check") as check:
            pkexec.is_file.return_value = True
            run.return_value.returncode = 126
            with self.assertRaises(RuntimeError):
                prereq.install(("git",), Path(directory) / "install.log")
            run.assert_called_once()
            check.assert_not_called()


if __name__ == "__main__":
    unittest.main()
