import tempfile
import unittest
from pathlib import Path

import solstice_lineage as lineage


class LineageTests(unittest.TestCase):
    def test_clone_and_grandchild(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            a, b, c = (root / name for name in ("a", "b", "c"))
            for vm in (a, b, c):
                vm.mkdir()
            lineage.clone_record(a, b, b.name)
            lineage.clone_record(b, c, c.name)
            x, y, z = map(lineage.read, (a, b, c))
            self.assertEqual(len({x["id"], y["id"], z["id"]}), 3)
            self.assertEqual(x["confidence"], "unknown")
            self.assertEqual(y["parent_id"], x["id"])
            self.assertEqual(z["parent_id"], y["id"])
            self.assertIn("    c (clone, confirmed) [archived]", lineage.tree([a, b, c], [c]))

    def test_reconstruction_cycle_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            a, b = (Path(directory) / name for name in ("a", "b"))
            a.mkdir()
            b.mkdir()
            lineage.assign_parent(b, a, [a, b], "inferred", "old notes")
            with self.assertRaises(ValueError):
                lineage.assign_parent(a, b, [a, b], "confirmed", "test")
            self.assertIsNone(lineage.read(a)["parent_id"])

    def test_import_is_not_clone(self):
        with tempfile.TemporaryDirectory() as directory:
            vm = Path(directory)
            lineage.new_record(vm, "import", {"hardware_template": "/template",
                "disks": [{"origin": "import", "sha256": "example"}]})
            data = lineage.read(vm)
            self.assertEqual(data["method"], "imported disks")
            self.assertIsNone(data["parent_id"])
            self.assertEqual(data["disk_provenance"][0]["sha256"], "example")


if __name__ == "__main__":
    unittest.main()
