import hashlib
import json
from pathlib import Path
import tempfile
import os
import pwd
import grp
import shutil
import subprocess
import sys
from uuid import uuid4
import unittest
from unittest.mock import patch

import solstice_publish as publish
import solstice_remote_hosts as hosts


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vm = Path(self.temp.name) / "local"
        self.vm.mkdir()
        (self.vm / "disk.img").write_bytes(b"disk")
        (self.vm / "chassis.toml").write_text(
            '[machine]\nmodel = "820"\n[station."0.0"]\nport = 9513\n[station."1.0"]\nport = 9514\n'
            '[disk_unit.1]\nimage = "disk.img"\n[lan]\ntype = "2723-001"\ntap = "oldtap"\n')
        self.profile = hosts.HostProfile("Lab", "host", bridge="br-as400")
        self.report = {"configured_profile": self.profile.record(), "vm_inventory_complete": True,
                       "listening_tcp_ports": [9501], "configured_or_listening_ports": [9501],
                       "vm_root": {"path": "/home/user/solstice-vms", "writable": True},
                       "emulator": {"path": "/home/user/.local/bin/solstice", "available": True,
                                    "sha256": "a" * 64, "version": {"ok": True, "output": "solstice 0.5.0"}},
                       "tools": {"rsync": "/usr/bin/rsync", "systemctl": "/usr/bin/systemctl", "ip": "/usr/sbin/ip", "ss": "/usr/bin/ss"},
                       "username": "user", "group": "user", "uid": 1000, "home": "/home/user",
                       "vms": [], "interfaces": [{"name": "br-as400", "kind": "bridge", "up": True}],
                       "services": {"system": {"unit_files": {"ok": True, "output": "solstice-v3r2.service enabled"}}}}

    def plan(self, name="v4r5", tap="sol45", port=9500):
        return publish.make_plan(self.vm, self.profile, self.report, name, port, tap, False)

    def test_plan_and_units(self):
        plan = self.plan()
        self.assertEqual([p.new for p in plan.ports], [9500, 9502])
        cfg = publish.tomllib.loads(publish.chassis_text(plan))
        self.assertEqual(cfg["lan"]["tap"], "sol45")
        self.assertEqual(cfg["listen"]["addresses"], ["127.0.0.1"])
        units = publish.units(plan)
        self.assertIn("Restart=no", units[plan.service])
        self.assertIn("Requires=solstice-tap-v4r5.service", units[plan.service])
        self.assertIn("master br-as400", units[plan.tap_service])
        self.assertNotIn("flush", units[plan.tap_service])
        self.assertNotIn("solstice-v3r2.service", units)
        self.assertIn("--sparse", publish.rsync_command(plan, "/tmp/stage"))

    def test_collision_and_invalid_name(self):
        for kwargs in ({"name": "v3r2"}, {"name": "../bad"}, {"port": 9501}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.plan(**kwargs)
        self.report["interfaces"].append({"name": "sol45", "kind": "tap", "up": True})
        with self.assertRaises(ValueError):
            self.plan()

    def test_manifest_excludes_runtime_and_hashes(self):
        (self.vm / "sessions").mkdir()
        (self.vm / "sessions" / "trace.log").write_bytes(b"log")
        rows = publish.manifest(self.vm, publish.EXCLUDED)
        self.assertEqual(rows["disk.img"]["sha256"], hashlib.sha256(b"disk").hexdigest())
        self.assertNotIn("sessions", rows)
        (self.vm / "disk.img").write_bytes(b"changed")
        self.assertNotEqual(rows, publish.manifest(self.vm, publish.EXCLUDED))

    def test_disconnected_plan(self):
        plan = self.plan(tap="")
        self.assertEqual(len(publish.units(plan)), 1)
        self.assertEqual(publish.tomllib.loads(publish.chassis_text(plan))["lan"]["tap"], "")

    def test_remote_source_compiles(self):
        compile(publish.REMOTE, "<remote>", "exec")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux no-replace publication")
    def test_remote_prepare_finalize_and_collision(self):
        root = Path(self.temp.name) / "remote"
        root.mkdir()
        bin_dir = Path(self.temp.name) / "bin"
        bin_dir.mkdir()
        for name, body in (("ss", "exit 0"), ("systemctl", "printf 'not-found\\n'"), ("solstice", "exit 0")):
            path = bin_dir / name
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o700)
        self.report["vm_root"]["path"] = str(root)
        self.report["emulator"].update(path=str(bin_dir / "solstice"), sha256=publish.sha256(bin_dir / "solstice"))
        self.report.update(username=pwd.getpwuid(os.getuid()).pw_name, group=grp.getgrgid(os.getgid()).gr_name,
                           uid=os.getuid(), home=str(root))
        plan = self.plan(tap="")
        rows = publish.manifest(self.vm, publish.EXCLUDED)
        data = {"root": str(root), "name": plan.name, "token": uuid4().hex,
                "uid": os.getuid(), "username": plan.username, "executable": plan.executable,
                "remote_sha256": plan.remote_sha256, "ports": [p.new for p in plan.ports],
                "tap": "", "bridge": "", "units": publish.units(plan), "chassis": publish.chassis_text(plan),
                "manifest": rows, "logical_bytes": sum(x.get("size", 0) for x in rows.values()),
                "lineage": {"schema": 1, "id": "test-id", "name": plan.name}}
        def run(mode):
            return subprocess.run([sys.executable, "-c", publish.REMOTE, mode], input=json.dumps(data),
                                  text=True, capture_output=True, env={**os.environ, "PATH": str(bin_dir) + ":" + os.environ["PATH"]},
                                  timeout=30)
        prepared = run("prepare")
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        stage = Path(json.loads(prepared.stdout)["stage"])
        for name in rows:
            shutil.copy2(self.vm / name, stage / name)
        (stage / "disk.img").write_bytes(b"corrupt")
        failed = run("finalize")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("manifest differs", failed.stderr)
        self.assertFalse((root / plan.name).exists())
        shutil.copy2(self.vm / "disk.img", stage / "disk.img")
        target = root / plan.name
        target.mkdir()
        failed = run("finalize")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("destination already exists", failed.stderr)
        target.rmdir()
        completed = run("finalize")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(target.is_dir())
        self.assertEqual((target / "disk.img").read_bytes(), b"disk")
        self.assertFalse(json.loads(completed.stdout)["installed"])
        self.assertTrue((target / ".launcher-deployment" / plan.service).is_file())
        self.assertFalse(stage.exists())


if __name__ == "__main__":
    unittest.main()
