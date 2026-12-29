import fcntl
import os
from pathlib import Path
import re
import stat
import tempfile
import tomllib
import unittest

from solstice_remote_media import REMOTE


class RemoteMediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vm = self.root / "vm"
        self.vm.mkdir()
        self.library = self.root / "media"
        self.library.mkdir()
        self.image = self.library / "volume 2.tap"
        self.image.write_bytes(b"test")
        self.old = self.library / "volume 1.tap"
        self.old.write_bytes(b"test")
        self.row = {"name": "vm", "protected": False}
        self.svc = {"executable": "/fake/solstice"}
        self.token = {"pid": 123, "start": "456", "session": "test"}
        self.scope = dict(Path=Path, os=os, re=re, stat=stat, fcntl=fcntl,
                          tomllib=tomllib, root=self.root)
        exec(REMOTE, self.scope)
        self.scope["media_identity"] = lambda row, svc: self.token.copy()
        self.scope["read_chassis"] = lambda vm: '[tape]\ntype = "6341"\n[optical]\ntype = "6321"\n'
        self.scope["media_check_sharing"] = lambda *args: None
        self.operations = []
        self.mounted = str(self.old)
        self.scope["checked"] = self.native

    def native(self, args, timeout):
        op = args[4]
        if op == "status":
            return ("in the tape unit: " + self.mounted + " (volume TEST)" if self.mounted
                    else "in the tape unit: no cartridge")
        self.operations.append(op)
        if op == "eject":
            self.mounted = None
        elif op == "load":
            self.mounted = args[5]
        else:
            raise AssertionError(op)
        return "OK"

    def payload(self):
        mounted = self.scope["media_status"](self.svc["executable"], self.vm, "tape")
        return {"kind": "tape", "operation": "load", "confirmed": True,
                "identity": self.token.copy(), "mounted": mounted,
                "directory": str(self.library), "path": str(self.image)}

    def change(self, payload):
        return self.scope["media_change"](self.row, self.svc, payload)

    def test_exchange_and_eject_are_verified(self):
        result = self.change(self.payload())
        self.assertEqual(self.operations, ["eject", "load"])
        self.assertEqual(result["path"], str(self.image))
        payload = self.payload()
        payload["operation"] = "eject"
        result = self.change(payload)
        self.assertIsNone(result["path"])

    def test_stale_session_or_mounted_status_refused(self):
        payload = self.payload()
        self.token["start"] = "new"
        with self.assertRaisesRegex(ValueError, "session changed"):
            self.change(payload)
        payload = self.payload()
        self.mounted = None
        with self.assertRaisesRegex(ValueError, "Mounted media changed"):
            self.change(payload)
        self.assertEqual(self.operations, [])

    def test_sharing_failure_does_not_eject(self):
        def refuse(*args):
            raise ValueError("Tape is already mounted")
        self.scope["media_check_sharing"] = refuse
        with self.assertRaisesRegex(ValueError, "already mounted"):
            self.change(self.payload())
        self.assertEqual(self.operations, [])
        self.assertEqual(self.mounted, str(self.old))

    def test_no_acknowledgement_without_confirmed_mount(self):
        native = self.native
        def bad_native(args, timeout):
            if args[4] == "load":
                return "OK"
            return native(args, timeout)
        self.scope["checked"] = bad_native
        with self.assertRaisesRegex(RuntimeError, "Load not confirmed"):
            self.change(self.payload())
        self.assertIsNone(self.mounted)

    def test_browse_and_reject_unsafe_tapes(self):
        link = self.library / "alias.tap"
        link.symlink_to(self.image)
        listing = self.scope["media_directory"](str(self.library), "tape")
        self.assertEqual({e["path"] for e in listing["entries"]}, {str(self.image), str(self.old)})
        candidate = self.scope["media_candidate"]
        with self.assertRaises(ValueError):
            candidate(str(self.library), str(link), "tape")
        link.unlink()
        os.link(self.image, link)
        with self.assertRaisesRegex(ValueError, "hard links"):
            candidate(str(self.library), str(self.image), "tape")
        with self.assertRaises(ValueError):
            candidate(str(self.root), str(self.image), "tape")

    def test_optical_status_uses_original_compressed_source(self):
        self.scope["checked"] = lambda *args: (
            "in the drive: /tmp/cache.iso (volume B2924, 100 blocks, since step 42)"
            "  decompressed from /media/disc.iso.gz")
        status = self.scope["media_status"]("/fake/solstice", self.vm, "optical")
        self.assertEqual(status["path"], "/media/disc.iso.gz")
        self.assertEqual(status["volume"], "B2924")

    def test_protection_and_explicit_confirmation(self):
        payload = self.payload()
        with self.assertRaises(ValueError):
            self.change({**payload, "confirmed": False})
        (self.vm / ".solstice-template").touch()
        with self.assertRaisesRegex(ValueError, "Protected"):
            self.change(payload)
        self.assertEqual(self.operations, [])


if __name__ == "__main__":
    unittest.main()
