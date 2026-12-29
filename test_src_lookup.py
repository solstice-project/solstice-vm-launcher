import unittest
import tempfile
from pathlib import Path

import solstice_src as src


class SrcLookupTests(unittest.TestCase):
    def test_log_codes_and_normalization(self):
        line = "[2026-11-23T04:37:13    4.7s     3.97M] SRC LIC  C6004003  [front panel]"
        self.assertEqual([line[a:b] for a, b, _ in src.log_codes(line)], ["C6004003"])
        self.assertEqual(src.log_codes("a600 5001"), [(0, 9, "A6005001")])
        self.assertEqual(src.log_codes("step 12345678: IAR 80000000 ABCD1234"), [])
        self.assertEqual(src.normalize(" a600 5001 "), "A6005001")
        with self.assertRaises(ValueError):
            src.normalize("A600xyz1")

    def test_exact_and_family_and_unknown(self):
        self.assertIn("workstation controller", src.format_lookup("A6005001"))
        self.assertIn("model-specific", src.format_lookup("A6016051"))
        self.assertIn("family match", src.format_lookup("A6016051"))
        self.assertIn("No exact or family description", src.format_lookup("BEEF1234"))

    def test_bundled_catalog_has_source_and_historical_coverage(self):
        self.assertGreaterEqual(src.GUIDE.count, 400)
        self.assertTrue(all(entry.source and entry.meaning for entry in src.BUILTIN))
        context = src.Context("V1R1", "B10", "9404", "CISC")
        entries = src.ranked(src.GUIDE.lookup("A6005001"), context)
        self.assertEqual(entries[0].machine_types, ("9404",))
        self.assertIn("workstation controller", entries[0].meaning)
        self.assertTrue(any(entry.platforms == ("POWER6",) for entry in entries))
        self.assertIn("Different documented platform", src.format_lookup("A6005001", context=context))
        self.assertTrue(any(entry.kind == "category" for entry in src.GUIDE.lookup("B6000103")))
        self.assertFalse(src.GUIDE.lookup("E6000103"))  # grouped A/B/C/D classes only
        self.assertFalse(src.log_codes("IAR B6000103"))  # category not arbitrary hex

    def test_release_ranking_and_fallback(self):
        context = src.Context("V2R1M0", "D02", "9402", "CISC")
        rows = src.ranked(src.GUIDE.lookup("A6016001"), context)
        self.assertEqual(rows[0].releases, ("V2R1M0", "V2R1M1"))
        report = src.format_lookup("A6016001", context=context)
        self.assertIn("Matches selected release", report)
        self.assertIn("SC41-9878-00", report)
        self.assertIn("Different documented machine type", report)
        report = src.format_lookup("26430001", context=src.Context("V3R2"))
        self.assertIn("Different documented release", report)
        self.assertIn("alternate-IPL tape drive", report)
        self.assertIn("Documented scope; selected context insufficient",
                      src.format_lookup("26430001"))
        self.assertTrue(src.release_matches("V2R1", "V2R1M1"))
        self.assertFalse(src.release_matches("V2R1M0", "V2R1M1"))

    def test_documented_ipl_sequence(self):
        report = src.format_lookup("C9002960", context=src.Context("V2R2M0", "D02", "9402", "CISC"))
        self.assertIn("OS/400 logon processing", report)
        self.assertIn("SY44-0007-01", report)
        self.assertIn("6-57", report)
        earlier = src.format_lookup("C9002960", context=src.Context("V1R1", "B10", "9404", "CISC"))
        self.assertIn("Different documented release", earlier)
        self.assertIn("OS/400 logon processing", earlier)
        self.assertIn("Database recovery phase", src.format_lookup("C6004027"))
        self.assertIn("Bus manager IPLs", src.format_lookup("C6004100"))

    def test_reference_library(self):
        with tempfile.TemporaryDirectory() as folder:
            a = Path(folder) / "SY31-9062.pdf"
            b = Path(folder) / "SY44-0007.pdf"
            a.touch()
            b.touch()
            library = src.ReferenceLibrary(src.document_paths([str(a)], str(a)))
            library.add([str(b), str(a)])
            self.assertEqual(library.paths, [str(a), str(b)])
            library.indexes[str(a)] = src.DocumentIndex(a, "C9002960 appears here\fC900 2960 and C9002960")
            library.indexes[str(b)] = src.DocumentIndex(b, "Other text\fC9002960")
            self.assertEqual(library.page_matches("C9002960"), [(str(a), [1, 2]), (str(b), [2])])
            self.assertEqual(library.lookup("C9002960"), [])
            report = src.format_lookup("C9002960", library)
            self.assertIn("literal code mentions, not verified meanings", report)
            self.assertIn("SY31-9062.pdf", report)
            library.remove(str(a))
            self.assertTrue(a.exists())
            self.assertEqual(library.page_matches("C9002960"), [(str(b), [2])])
            b.unlink()
            self.assertEqual(library.page_matches("C9002960"), [])

    def test_almanac_layout_with_wrapped_rows_and_family(self):
        def line(*cells):
            widths = (12, 54, 44, 9, 9, 19, 24)
            return "".join(f"{cell:<{width}}" for cell, width in zip(cells, widths)) + cells[-1]
        header = line("SRC", "Meaning", "Action", "First", "Last", "Seen in", "Posted by", "Src")
        data = "\n".join([
            header,
            line("A6005001", "Console-controller response absent.", "Check controller.", "V3R2", "V3R2", "V3R2", "", "S1"),
            line("", "Continuation of meaning.", "Check configuration.", "", "", "", "", ""),
            line("A6xx5001", "Related family.", "", "", "", "", "", ""),
            " " * 50 + "430",
        ])
        index = src.parse_almanac("Introduction\f" + data, "private.pdf")
        self.assertEqual(index.count, 2)
        exact, family = index.lookup("A6005001")
        self.assertEqual(exact.meaning, "Console-controller response absent. Continuation of meaning.")
        self.assertEqual(exact.action, "Check controller. Check configuration.")
        self.assertEqual(exact.source, "private.pdf, PDF page 2")
        self.assertEqual(family.code, "A6XX5001")
        self.assertEqual(index.lookup("A6FF5001"), [family])
        with self.assertRaisesRegex(ValueError, "No SRC table rows"):
            src.parse_almanac("ordinary unrelated PDF", "unrelated.pdf")


if __name__ == "__main__":
    unittest.main()
