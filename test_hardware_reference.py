import unittest
import solstice_hardware_reference as ref


class HardwareReferenceTests(unittest.TestCase):
    def test_catalog(self):
        data = ref.load_reference()
        cpu, models, b_series = data["tables"]
        self.assertEqual(ref.filter_rows(b_series["rows"], "B10")[0][1], "2508")
        self.assertTrue(any("docs/cisc-b-models.md" in url for _, url in data["links"]))
        self.assertEqual(len(cpu["rows"]), 20)
        self.assertEqual(len(models["rows"]), 47)
        self.assertEqual(len(ref.filter_rows(models["rows"], "570 2007")), 1)
        self.assertEqual(len(ref.filter_rows(models["rows"], "B10")), 1)
        self.assertEqual(len(ref.filter_rows(cpu["rows"], "power11")), 1)
        self.assertEqual(ref.filter_rows(cpu["rows"], "no such processor"), [])
        self.assertLess(ref.sort_key("2.9 – 20", True), ref.sort_key("100 – 200", True))
        self.assertLess(ref.sort_key("1998", True), ref.sort_key("since 2009", True))


if __name__ == "__main__":
    unittest.main()
