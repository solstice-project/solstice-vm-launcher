import tomllib
import unittest

import solstice_hardware as hw


class B10ProfileTests(unittest.TestCase):
    def test_v1r1_recommended_configuration(self):
        p = hw.release_defaults("V1R1")
        self.assertEqual((p["model"], p["memory"], p["count"], p["disk"], p["tape"]),
                         ("B10", 16, 2, "6100-015", "6341-001"))
        cfg = tomllib.loads(hw.chassis(p["model"], p["memory"], [p["disk"]] * p["count"],
                                       p["tape"], "3179-2", 2325))
        self.assertEqual(cfg["machine"]["feature"], "2508")
        self.assertEqual(cfg["machine"]["image"], "cisc-v3r2-tape")
        self.assertEqual(cfg["machine"]["environment"], "hardware")
        self.assertEqual(cfg["iop"]["type"], "")
        self.assertEqual(cfg["disk_unit"]["1"]["type"], "6100-015")
        self.assertTrue(cfg["disk_unit"]["1"]["load_source"])
        self.assertEqual(cfg["tape"]["type"], "6341-001")
        self.assertNotIn("lan", cfg)

    def test_b10_disk_choices(self):
        for disk, sectors in (("6100-015", 616392), ("6105-020", 625356), ("9335-B01", 835812), ("6103-030", 782600)):
            self.assertEqual(hw.CISC_DISKS[disk], sectors)
            cfg = tomllib.loads(hw.chassis("B10", 16, [disk, disk], "6341-001", "3179-2", 2325))
            self.assertEqual(cfg["disk_unit"]["1"]["type"], disk)
            self.assertEqual(cfg["disk_unit"]["2"]["type"], disk)
            self.assertTrue(cfg["disk_unit"]["1"]["load_source"])

    def test_memory_and_lan(self):
        for size in (4, 8, 12, 16, 37, 255):
            cfg = tomllib.loads(hw.chassis("B10", size, ["6100-015"], "6341-001",
                                          "3179-2", 2325, lan=""))
            self.assertEqual(cfg["machine"]["main_store"], size)
            self.assertEqual(cfg["lan"], {"type": "2625-001", "tap": ""})
        for size in (2, 256):
            with self.assertRaises(ValueError):
                hw.chassis("B10", size, ["6100-015"], "6341-001", "3179-2", 2325)

    def test_other_model_lan_defaults(self):
        self.assertEqual(hw.lan_type("D02"), "2625-001")
        for model in ("F04", "F02", "A02"):
            self.assertEqual(hw.lan_type(model), "2617-001")
        self.assertEqual(hw.lan_type("150"), "2723-001")

    def test_v1r2_is_explicitly_experimental(self):
        profile = hw.release_defaults("V1R2")
        self.assertEqual(profile["model"], "B10")
        self.assertIn("not verified", profile["note"])


if __name__ == "__main__":
    unittest.main()
