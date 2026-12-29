"""Managed updates: isolated local fixtures, never contact GitHub or Cargo."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import solstice_updater as updater
import solstice_launcher as core

A = "a" * 40
B = "b" * 40


@unittest.skipUnless(updater.supported(), "managed builds are Linux-only")
class ManagedBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / "settings.json"
        self.root = updater.root_for(self.config)
        self.root.mkdir()

    def install(self, sha):
        revision = sha + "-0123456789ab"
        path = self.root / "revisions" / revision / "crates/target/release/solstice"
        path.parent.mkdir(parents=True)
        for name in ("solstice", "solstice-qa"):
            candidate = path.with_name(name)
            candidate.write_text("#!/bin/sh\nexit 0\n")
            candidate.chmod(0o755)
        return revision, path

    def test_follow_managed_default_preserves_custom(self):
        first, path = self.install(A)
        updater._publish(self.root, {"current": first})
        settings = {"solstice": "/custom", "vm_builds": {
            str(self.root.resolve()): {"build": "Default", "executable": "/old"},
            str(self.config.resolve()): {"build": "Experimental", "executable": "/custom"}}}
        core.save_settings(self.config, settings)
        loaded = core.load_settings(self.config)
        self.assertEqual(loaded["solstice"], str(path))
        self.assertIsNone(core.remembered_vm_build(loaded, self.root))
        self.assertEqual(core.remembered_vm_build(loaded, self.config), ("Experimental", "/custom"))
        settings["follow_upstream"] = False
        core.save_settings(self.config, settings)
        self.assertEqual(core.load_settings(self.config)["solstice"], "/custom")

    def test_canonical_repository_migration_preserves_cached_builds(self):
        first, path = self.install(A)
        updater._publish(self.root, {"current": first})
        (self.root / "repository" / ".git").mkdir(parents=True)
        expected_url = "https://github.com/solstice-project/solstice.git"
        def command(args, log, **kw):
            if "ls-remote" in args:
                self.assertIn(expected_url, args)
                return B
            if "fetch" in args:
                self.assertIn(expected_url, args)
                self.assertIn("+refs/heads/main:refs/remotes/origin/main", args)
                # An unrelated history is fetched by explicit ref, not merged.
                raise RuntimeError("upstream unavailable")
            self.fail(f"Unexpected command: {args}")
        with patch.object(updater, "_command", side_effect=command), \
             patch.object(updater, "_valid", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "Existing build retained"):
                updater.update(self.config)
        self.assertEqual(updater.active_executable(self.config), path)
        self.assertTrue(path.is_file())

    def test_up_to_date_does_not_build(self):
        first, path = self.install(A)
        updater._publish(self.root, {"current": first})
        with patch.object(updater, "_command", return_value=A + "\trefs/heads/main") as cmd, \
             patch.object(updater, "_valid", return_value=True):
            self.assertIn("Up to date", updater.update(self.config))
            self.assertEqual(cmd.call_count, 1)
        self.assertEqual(updater.active_executable(self.config), path)

    def test_offline_preserves_active(self):
        first, path = self.install(A)
        updater._publish(self.root, {"current": first})
        with patch.object(updater, "_command", side_effect=RuntimeError("offline")):
            with self.assertRaisesRegex(RuntimeError, "Existing build retained"):
                updater.update(self.config)
        self.assertEqual(updater.active_executable(self.config), path)

    def test_build_failure_preserves_active(self):
        first, path = self.install(A)
        updater._publish(self.root, {"current": first})
        (self.root / "repository" / ".git").mkdir(parents=True)
        def command(args, log, **kw):
            if "ls-remote" in args or "rev-parse" in args:
                return B
            if "worktree" in args:
                workspace = Path(args[-2]) / "crates"
                workspace.mkdir(parents=True)
                (workspace / "Cargo.toml").touch()
            if args[0] == "cargo":
                raise RuntimeError("compile failed")
            return ""
        with patch.object(updater, "_command", side_effect=command), \
             patch.object(updater, "_valid", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "compile failed"):
                updater.update(self.config)
        self.assertEqual(updater.active_executable(self.config), path)

    def test_rollback_holds_current_tip(self):
        first, path = self.install(A)
        second, _ = self.install(B)
        updater._publish(self.root, {"current": second, "previous": first, "upstream": B})
        with patch.object(updater, "_valid", side_effect=lambda exe, sha: exe == path and sha == A):
            updater.rollback(self.config)
            with patch.object(updater, "_command", return_value=B) as cmd:
                self.assertIn("Rollback active", updater.update(self.config))
                self.assertEqual(cmd.call_count, 1)
        self.assertEqual(updater.active_executable(self.config), path)

    def test_successful_build_publishes_both_binaries_and_preserves_old(self):
        first, path = self.install(A)
        updater._publish(self.root, {"current": first})
        old_bytes = path.read_bytes()
        (self.root / "repository" / ".git").mkdir(parents=True)
        def command(args, log, **kw):
            if "ls-remote" in args or "rev-parse" in args:
                return B
            if "worktree" in args:
                workspace = Path(args[-2]) / "crates"
                workspace.mkdir(parents=True)
                (workspace / "Cargo.toml").touch()
            if args[0] == "cargo":
                cache = Path(kw["env"]["CARGO_TARGET_DIR"]) / "release"
                cache.mkdir(parents=True)
                for name in ("solstice", "solstice-qa"):
                    binary = cache / name
                    binary.write_text("#!/bin/sh\nprintf 'usage: solstice-qa run PACK --solstice BIN --results DIR\\n       solstice-qa check PACK\\n'\nexit 2\n")
                    binary.chmod(0o755)
            return ""
        with patch.object(updater, "_command", side_effect=command), \
             patch.object(updater.build_info, "inspect", side_effect=lambda p: {
                 "commit": B[:12] if B in p else A[:12],
                 "dirty": False, "profile": "release",
                 "qa_runner": str(Path(p).with_name("solstice-qa"))}):
            self.assertIn("Updated", updater.update(self.config))
        current = updater.active_executable(self.config)
        self.assertIn(B, str(current))
        self.assertTrue(current.with_name("solstice-qa").is_file())
        self.assertEqual(updater.state(self.root)["previous"], first)
        self.assertEqual(path.read_bytes(), old_bytes)
        self.assertNotEqual(current, path)

    def test_optional_panel_built_with_current_revision_or_omitted_on_failure(self):
        for succeeds in (True, False):
            with self.subTest(succeeds=succeeds), tempfile.TemporaryDirectory() as location:
                config = Path(location) / "settings.json"
                root = updater.root_for(config)
                (root / "repository" / ".git").mkdir(parents=True)
                calls = []
                def command(args, log, **kw):
                    if "ls-remote" in args or "rev-parse" in args:
                        return B
                    if "worktree" in args:
                        workspace = Path(args[-2]) / "crates"
                        (workspace / "solstice-as400-panel").mkdir(parents=True)
                        (workspace / "Cargo.toml").touch()
                        (workspace / "solstice-as400-panel" / "Cargo.toml").touch()
                    if args[0] == "cargo":
                        calls.append(args)
                        cache = Path(kw["env"]["CARGO_TARGET_DIR"]) / "release"
                        cache.mkdir(parents=True, exist_ok=True)
                        names = ("solstice-as400-panel",) if "solstice-as400-panel" in args else ("solstice", "solstice-qa")
                        for name in names:
                            binary = cache / name
                            binary.write_text("fixture")
                            binary.chmod(0o755)
                        if "solstice-as400-panel" in args and not succeeds:
                            raise RuntimeError("optional compile failed")
                    return ""
                with patch.object(updater, "_command", side_effect=command), \
                     patch.object(updater, "_valid", side_effect=lambda path, sha: path is not None), \
                     patch.object(updater, "_validate_qa"):
                    self.assertIn("Updated", updater.update(config))
                active = updater.active_executable(config)
                self.assertTrue(active.is_file())
                self.assertTrue(active.with_name("solstice-qa").is_file())
                self.assertEqual(active.with_name("solstice-as400-panel").is_file(), succeeds)
                self.assertEqual(len(calls), 2)

    def test_qa_help_status_two_is_valid_but_unrelated_output_is_not(self):
        _, path = self.install(A)
        runner = path.with_name("solstice-qa")
        for status, usage, valid in (
                (2, "usage: solstice-qa run PACK --solstice BIN --results DIR\nsolstice-qa check PACK", True),
                (0, "usage: solstice-qa run PACK --solstice BIN --results DIR\nsolstice-qa check PACK", True),
                (2, "unexpected failure", False),
                (2, "solstice-qa run PACK", False),
                (1, "solstice-qa run PACK --solstice BIN --results DIR\nsolstice-qa check PACK", False)):
            with self.subTest(status=status, usage=usage):
                from io import StringIO
                with patch("solstice_qa.capture", return_value=(status, usage)):
                    if valid:
                        updater._validate_qa(path, StringIO())
                    else:
                        with self.assertRaisesRegex(RuntimeError, "expected run/check"):
                            updater._validate_qa(path, StringIO())

    def test_reuse_previously_compiled_pair_and_skip_next_startup(self):
        revision, path = self.install(A)
        checkout = self.root / "revisions" / revision
        (checkout / ".git").touch()
        (self.root / "repository" / ".git").mkdir(parents=True)
        def command(args, log, **kw):
            if "ls-remote" in args or "rev-parse" in args:
                return A
            if args[0] == "cargo" or "worktree" in args:
                self.fail("A completed candidate must not be rebuilt")
            return ""
        metadata = {"commit": A[:12], "dirty": False, "profile": "release",
                    "qa_runner": str(path.with_name("solstice-qa"))}
        usage = "solstice-qa run PACK --solstice BIN --results DIR\nsolstice-qa check PACK"
        with patch.object(updater, "_command", side_effect=command) as cmd, \
             patch.object(updater.build_info, "inspect", return_value=metadata), \
             patch("solstice_qa.capture", return_value=(2, usage)):
            self.assertIn("reused existing build", updater.update(self.config))
            self.assertEqual(updater.active_executable(self.config), path)
            cmd.reset_mock()
            self.assertIn("Up to date", updater.update(self.config))
            self.assertEqual(cmd.call_count, 1)

    def test_lock_rejects_concurrent_update(self):
        with updater._lock(self.root):
            with self.assertRaisesRegex(RuntimeError, "already running"):
                updater.update(self.config)

    def test_log_path_reported_and_terminal_outcome_written(self):
        first, _ = self.install(A)
        updater._publish(self.root, {"current": first})
        paths = []
        with patch.object(updater, "_command", return_value=A), \
             patch.object(updater, "_valid", return_value=True):
            updater.update(self.config, log_opened=paths.append)
        self.assertEqual(len(paths), 1)
        self.assertEqual(updater.latest_log(self.config), paths[0])
        self.assertIn("Up to date", paths[0].read_text())
        self.assertIn("elapsed", paths[0].read_text())

    def test_log_tail_is_bounded_and_decodes_partial_output(self):
        path = self.root / "test.log"
        path.write_bytes(b"first line\n" + b"x" * 1000 + b"\xff\rFinished\n")
        tail = updater.log_tail(path, limit=40)
        self.assertIn("Earlier output omitted", tail)
        self.assertIn("Finished", tail)
        self.assertNotIn("first line", tail)
        self.assertIn("\ufffd", tail)

    def test_bad_manifest_cannot_escape_root(self):
        (self.root / "active.json").write_text(json.dumps({"current": "../../bin"}))
        self.assertIsNone(updater.active_executable(self.config))


if __name__ == "__main__":
    unittest.main()
