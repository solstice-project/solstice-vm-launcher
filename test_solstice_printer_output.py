import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import solstice_printer_output as p
from solstice_remote_hosts import HostProfile

class PrinterOutputTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vm = Path(tmp.name) / "vm"
        self.vm.mkdir()
        (self.vm / "chassis.toml").write_text('[printer."3.0"]\ndevice = "3812-1"\noutput = "printers/3.0"\n'
                                             '[printer."4.0"]\ndevice = "5225"\noutput = "printers/4.0"\n')
        self.folder = self.vm / "printers/3.0"

    def test_new_jobs_final_rewrite_and_history(self):
        self.assertEqual(p.snapshot(self.vm)["jobs"], [])
        self.folder.mkdir(parents=True)
        first = self.folder / "000001.txt"
        first.write_text("")
        data = p.snapshot(self.vm)
        self.assertEqual(data["job"], "000001")
        self.assertFalse(data["jobs"][0]["scs"])
        first.write_text("  COLUMN ONE\n\f")
        self.assertIn("PAGE BREAK", p.display_text(p.snapshot(self.vm)["preview"]["text"]))
        first.write_text("  FINAL COLUMN\n")
        first.with_suffix(".scs").write_bytes(b"\xff")
        self.assertEqual(p.snapshot(self.vm)["preview"]["text"], "  FINAL COLUMN\n")
        self.assertTrue(p.snapshot(self.vm)["jobs"][0]["scs"])
        (self.folder / "000002.txt").write_text("next job")
        (self.folder / "notes.txt").write_text("not a print job")
        self.assertEqual(p.snapshot(self.vm)["job"], "000002")
        old = p.snapshot(self.vm, "3.0", "000001", False)
        self.assertEqual(old["job"], "000001")
        self.assertEqual(len(old["jobs"]), 2)
        self.assertEqual(p.snapshot(self.vm, "4.0")["jobs"], [])

    def test_clear_preserves_files_and_future_or_unfinished_jobs(self):
        self.folder.mkdir(parents=True)
        old = self.folder / "000001.txt"
        old.write_text("OLD")
        old.with_suffix(".scs").write_bytes(b"raw")
        unfinished = self.folder / "000002.txt"
        unfinished.write_text("UNFINISHED")
        data = p.snapshot(self.vm)
        self.assertEqual(data["clearable_count"], 1)
        marker = {"3.0": {"folder": data["folder"], "before_ns": data["clear_before_ns"]}}
        visible = p.snapshot(self.vm, cleared=marker)
        self.assertEqual([j["id"] for j in visible["jobs"]], ["000002"])
        self.assertEqual(visible["cleared_count"], 1)
        self.assertTrue(old.exists())
        self.assertTrue(old.with_suffix(".scs").exists())
        all_jobs = p.snapshot(self.vm, cleared=marker, show_cleared=True)
        self.assertTrue(all_jobs["jobs"][1]["cleared"])
        # Once an unfinished report finalizes after the cutoff, it is not hidden.
        import time
        time.sleep(.02)
        unfinished.with_suffix(".scs").write_bytes(b"raw")
        (self.folder / "000003.txt").write_text("NEW")
        self.assertEqual([j["id"] for j in p.snapshot(self.vm, cleared=marker)["jobs"]], ["000003", "000002"])
        wrong_folder = {"3.0": {**marker["3.0"], "folder": "different"}}
        self.assertEqual(len(p.snapshot(self.vm, cleared=wrong_folder)["jobs"]), 3)

    def test_preview_bounded_and_skips_symlink(self):
        self.folder.mkdir(parents=True)
        job = self.folder / "000001.txt"
        job.write_bytes(b"x\n" * 600000)
        data = p.snapshot(self.vm)
        self.assertTrue(data["preview"]["truncated"])
        self.assertLessEqual(len(data["preview"]["text"]), 1024*1024)
        try:
            (self.folder / "000002.txt").symlink_to(job)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertEqual(p.snapshot(self.vm)["job"], "000001")

    @patch.object(p.subprocess, "run")
    def test_remote_reuses_scanner(self, run):
        run.return_value.returncode = 0
        run.return_value.stdout = "{}"
        self.assertEqual(p.remote_snapshot(HostProfile("Lab", "user@host"), "vm"), {})
        import shlex
        argv = run.call_args.args[0]
        self.assertIn("StrictHostKeyChecking=yes", argv)
        args = shlex.split(argv[-1])
        self.assertEqual(args[:2], ["python3", "-c"])
        self.assertEqual(json.loads(args[-1])["vm"], "vm")
        compile(args[2], "<remote printer scanner>", "exec")

if __name__ == "__main__":
    unittest.main()
