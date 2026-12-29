import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import solstice_import as local
import solstice_launcher as core
import solstice_lineage as lineage
import solstice_remote_import as remote
from test_solstice_import import CHASSIS


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux remote source")
class RemoteImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "vms"
        self.root.mkdir()
        self.backups = self.base / "remote root"
        self.backups.mkdir()
        self.source = self.backups / "v2r1 source"
        self.source.mkdir()
        (self.source / "storage").mkdir()
        (self.source / "storage/disk.hda").write_bytes(b"original disk contents")
        (self.source / "chassis.toml").write_text(CHASSIS)
        self.parent = lineage.set_target_release(self.source, "V2R1M0")
        self.connection = remote.Connection("user@archive-server.example", 22)
        self.config = self.base / "config"
        self.settings = self.config / "solstice-launcher" / "settings.json"
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps({"archived_vms": {}}))
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.config)})
        env.start()
        self.addCleanup(env.stop)
        available = patch.object(core, "port_is_available", return_value=True)
        available.start()
        self.addCleanup(available.stop)

    def helper(self, mode, path, *args):
        return subprocess.run([sys.executable, "-c", remote.REMOTE, mode, str(path), *args],
                              capture_output=True, text=True, timeout=20)

    def snapshot(self):
        r = self.helper("inspect", self.source)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_browser_and_source_lock(self):
        import fcntl
        result = json.loads(self.helper("list", self.backups).stdout)
        self.assertEqual(result, {"rows": [[self.source.name, str(self.source), "stopped", False]], "warning": ""})
        snapshot = self.snapshot()
        plan = remote.make_plan(snapshot, self.root, "copied", 2400)
        self.assertEqual(plan.release, "V2R1M0")
        self.assertEqual(plan.ports[0].new, 2400)
        self.assertFalse((self.source / ".lock").exists())
        lock = self.source / ".lock"
        with lock.open("wb") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.helper("inspect", self.source)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("running", result.stderr)
            self.assertIn("running or unavailable", self.helper("list", self.backups).stdout)
        self.assertTrue(lock.exists())

    def test_remote_archive_metadata_uses_exact_paths_and_is_read_only(self):
        archived = self.backups / "archived"
        archived.mkdir()
        (archived / "chassis.toml").write_text(CHASSIS)
        self.settings.write_text(json.dumps({"archived_vms": {
            str(archived.resolve()): "2026-11-26",
            str(self.base / "different-root" / self.source.name): "2026-11-26",
        }}))
        before = self.settings.read_bytes()
        result = json.loads(self.helper("list", self.backups).stdout)
        self.assertEqual(result["warning"], "")
        self.assertEqual({row[0]: row[3] for row in result["rows"]},
                         {archived.name: True, self.source.name: False})
        self.assertEqual(self.settings.read_bytes(), before)

    def test_missing_or_corrupt_remote_archive_settings_warns(self):
        self.settings.unlink()
        result = json.loads(self.helper("list", self.backups).stdout)
        self.assertTrue(result["warning"])
        self.assertIsNone(result["rows"][0][3])
        self.settings.write_text("not JSON")
        result = json.loads(self.helper("list", self.backups).stdout)
        self.assertTrue(result["warning"])
        self.assertIsNone(result["rows"][0][3])

    def test_remote_path_and_command_safety(self):
        for invalid in ("-oProxyCommand=x", "user@host;bad", "user@host/path", "host name"):
            with self.assertRaises(ValueError):
                remote.Connection(invalid)
        snap = self.snapshot()
        command = remote.rsync_command(self.connection, snap, self.root / "staged")
        self.assertIn("--protect-args", command)
        self.assertIn("--partial", command)
        self.assertIn("--checksum", command)
        self.assertEqual(command[-2], "user@archive-server.example:" + str(self.source) + "/")
        self.assertIn("StrictHostKeyChecking=yes", self.connection.ssh())
        self.assertIn("BatchMode=yes", self.connection.ssh())
        (self.source / "external-link").symlink_to(self.base / "other")
        r = self.helper("inspect", self.source)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("External symbolic link", r.stderr)

    @unittest.skipUnless(shutil.which("rsync"), "requires rsync")
    def test_real_rsync_sender_over_local_ssh_harness(self):
        # Exercise the actual remote Python helper and real rsync wire protocol
        # using a local shell in place of SSH. No remote host or credentials.
        fakebin = self.base / "bin"
        fakebin.mkdir()
        ssh = fakebin / "ssh"
        ssh.write_text("#!" + sys.executable + "\n" + '''
import os, sys
args = sys.argv[1:]
while args and args[0].startswith("-"):
    if args[0] in ("-o", "-p", "-l"):
        args = args[2:]
    else:
        args = args[1:]
assert args and args[0] in ("user@archive-server.example", "archive-server.example"), args
os.execl("/bin/sh", "sh", "-c", " ".join(args[1:]))
''')
        ssh.chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(fakebin) + os.pathsep + os.environ["PATH"]}):
            snapshot = remote.inspect(self.connection, str(self.source))
            plan = remote.make_plan(snapshot, self.root, "copied", 2400)
            # Simulate an interrupted copy by making the first rsync invocation
            # fail. The second uses the same hidden staging directory.
            real_popen = subprocess.Popen
            def interrupted(args, *a, **kw):
                if args[0] == "rsync":
                    return real_popen([sys.executable, "-c", "print('interrupted'); raise SystemExit(1)"], *a, **kw)
                return real_popen(args, *a, **kw)
            with patch.object(remote.subprocess, "Popen", side_effect=interrupted):
                with self.assertRaisesRegex(RuntimeError, "Partial files retained"):
                    remote.import_remote(self.connection, snapshot, plan)
            staging = list(self.root.glob(".copied.ssh-import-*"))
            self.assertEqual(len(staging), 1)
            self.assertFalse(plan.target.exists())
            (staging[0] / "vm/storage").mkdir()
            (staging[0] / "vm/storage/disk.hda").write_bytes(b"partial")
            status = []
            target = remote.import_remote(self.connection, snapshot, plan, status.append)
            self.assertEqual(target, plan.target)
            self.assertEqual((target / "storage/disk.hda").read_bytes(), b"original disk contents")
            self.assertEqual((self.source / "storage/disk.hda").read_bytes(), b"original disk contents")
            self.assertEqual(lineage.read(target)["target_os400_release"], "V2R1M0")
            self.assertEqual(lineage.read(target)["imported_from"]["host"], "user@archive-server.example:22")
            self.assertNotEqual(lineage.read(target)["id"], self.parent["id"])
            self.assertFalse(staging[0].exists())
            self.assertTrue(status)
            self.assertEqual(remote.inspect(self.connection, str(self.source)), snapshot)


if __name__ == "__main__":
    unittest.main()
