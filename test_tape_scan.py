"""Synthetic tape fixtures, no proprietary media."""
import struct
import tempfile
import unittest
from pathlib import Path
from solstice_tape_scan import scan_tape, format_report, ERR, EOM


def record(data, flagged=False):
    marker = struct.pack("<I", len(data) | (ERR if flagged else 0))
    return marker + data + (b"\0" if len(data) % 2 else b"") + marker


def label(kind, ident, seq, count=0):
    text = (kind + ident.ljust(17) + "VOL001" + "0001" + f"{seq:04d}").ljust(54)
    return (text + f"{count:06d}").ljust(80).encode("cp037")


MARK = bytes(4)


def logical_file(ident, seq, payload=b"abc", *, flagged=False, trailer="EOF1"):
    return (record(label("HDR1", ident, seq)) + MARK
            + record(payload, flagged) + MARK
            + record(label(trailer, ident, seq, 1)) + MARK)


class TapeScanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.tap"

    def scan(self, data):
        self.path.write_bytes(data)
        result = scan_tape(self.path)
        self.assertEqual(self.path.read_bytes(), data)
        return result

    def test_product_association_and_file_boundaries(self):
        volume = record("VOL1VOL001".ljust(80).encode("cp037"))
        data = (volume + logical_file("QV2R1M0.L2924", 1)
                + logical_file("Q5738TC1.A00", 2)
                + logical_file("QTC1.L2924.A01", 3, flagged=True, trailer="EOV1")
                + struct.pack("<I", EOM))
        result = self.scan(data)
        self.assertEqual(result["volumes"], ["VOL001"])
        self.assertEqual(result["releases"], ["V2R1M0"])
        self.assertEqual(result["languages"], ["2924"])
        self.assertEqual(len(result["files"]), 3)
        self.assertEqual(result["filemarks"], 9)
        self.assertEqual(result["suspect_records"], 1)
        product, = result["products"]
        self.assertEqual(product["id"], "5738TC1")
        self.assertEqual(len(product["files"]), 2)
        self.assertIn("suffix association", product["files"][1]["evidence"])
        self.assertIn("continues on another volume", result["files"][2]["issues"])
        self.assertIn("Flagged records: 1", format_report(result))

    def test_historical_product_names_use_full_ids(self):
        labels = ["Q5738ST1230M.0001", "Q5763ST1310M.0001",
                  "Q5738RG1230M.0001", "Q5763RG1310M.0001",
                  "Q5738PS1230M.0001", "Q5738PC1230M.0001",
                  "Q5738CX1230M.0001", "Q5738CX2230M.0001",
                  "Q5738PW1230M.0001", "Q5799ST1310M.0001",
                  "QST1.L2924.A01", "QTC1.L2924.A01"]
        result = self.scan(b"".join(logical_file(name, i)
                                   for i, name in enumerate(labels, 1)))
        names = {p["id"]: p["description"] for p in result["products"]}
        self.assertEqual(names["5738ST1"], "SAA Structured Query Language/400")
        self.assertEqual(names["5763ST1"], "DB2/400 Query Manager and SQL Development Kit")
        self.assertEqual(names["5738RG1"], "RPG/400")
        self.assertEqual(names["5763RG1"], "ILE RPG/400")
        self.assertEqual(names["5738PS1"], "AS/400 Pascal")
        self.assertEqual(names["5738PC1"], "PC Support/400")
        self.assertEqual(names["5738CX1"], "SAA C/400")
        self.assertEqual(names["5738CX2"], "Integrated Language Environment C/400")
        self.assertEqual(names["5738PW1"], "Application Development Tools/400")
        for unknown in ("5799ST1", "ST1", "TC1"):
            self.assertEqual(names[unknown], "")

    def test_v2r3_distribution_label_family(self):
        # Synthetic payloads with the label shapes and component counts
        # observed in a V2R3M0 distribution tape inventory.
        groups = {
            "SS1": {"00": (2, 3), "01": (5, 5), "02": (2, 2),
                    "03": (2, 2), "04": (2, 2), "05": (12, 7),
                    "06": (2, 2), "07": (2, 2), "08": (2, 0),
                    "09": (2, 2), "11": (2, 2)},
            "CX1": {"00": (2, 2)}, "CX2": {"00": (2, 2)},
            "PC1": {"00": (2, 2), "03": (3, 3), "05": (3, 3), "07": (3, 0)},
            "PS1": {"00": (2, 2)}, "PW1": {"00": (2, 2), "01": (2, 2)},
            "QU1": {"00": (2, 2)}, "RG1": {"00": (2, 2), "01": (2, 2)},
            "ST1": {"00": (2, 2)},
        }
        labels = ["QFILEIML", "QFILEMCD", "QV2R3M0.L2924", "QFILEIPL",
                  "QFILEIN", "QFILEUPR", "QFILEIOC", "QGPL.230.24", "QUSRSYS.230.24"]
        for code, options in groups.items():
            for option, counts in options.items():
                for kind, count in zip(("M.", "24"), counts):
                    labels.extend(f"Q5738{code}230{kind}{option}{n:02d}"
                                  for n in range(1, count + 1))
        self.assertEqual(len(labels), 128)
        data = b"".join(logical_file(name, i) for i, name in enumerate(labels, 1))
        result = self.scan(data)
        self.assertEqual(len(result["files"]), 128)
        self.assertEqual(result["releases"], ["V2R3M0"])
        self.assertEqual(result["languages"], ["2924"])
        products = {p["id"]: p for p in result["products"]}
        self.assertEqual(set(products), {"5738" + code for code in groups})
        self.assertEqual(sum(len(p["files"]) for p in products.values()), 119)
        self.assertTrue(all(p["description"] for p in products.values()))
        for code, options in groups.items():
            product = products["5738" + code]
            self.assertEqual(product["option_codes"], sorted(options))
            self.assertEqual(product["release_codes"], ["230"])
            self.assertEqual(product["component_type_codes"], ["24", "M."])
        rpg = products["5738RG1"]
        entry = next(x for x in rpg["files"] if x["identifier"] == "Q5738RG1230240102")
        self.assertEqual(entry["component_type_code"], "24")
        self.assertEqual(entry["option_code"], "01")
        self.assertEqual(entry["component_sequence"], "02")
        self.assertIn("Apparent option code(s): 00, 01", format_report(result))

    def test_ambiguous_suffix_and_payload_header(self):
        # A data record that looks like a header is not inventory evidence.
        data = (logical_file("Q5728CB1.A00", 1, label("HDR1", "Q5738TC1.A00", 9))
                + logical_file("Q5738CB1.A00", 2)
                + logical_file("QCB1.L2924.A01", 3))
        result = self.scan(data)
        self.assertEqual([p["id"] for p in result["products"]], ["5728CB1", "5738CB1", "CB1"])
        self.assertFalse(result["products"][-1]["explicit_id"])
        self.assertEqual(len(result["files"]), 3)

    def test_blank_and_truncated_images(self):
        self.assertEqual(self.scan(b"")["products"], [])
        data = logical_file("Q5738RG1.A00", 1) + b"\x08\x00"
        result = self.scan(data)
        self.assertEqual(len(result["products"]), 1)
        self.assertIn("Truncated marker", result["warnings"][0])

    def test_trailer_mismatch_and_flagged_header(self):
        data = record(label("HDR1", "Q5738RG1.A00", 1), True) + MARK
        self.assertEqual(self.scan(data)["products"], [])
        data = (record(label("HDR1", "Q5738RG1.A00", 1)) + MARK + record(b"x")
                + MARK + record(label("EOF1", "Q5738RG1.A01", 1, 2)) + MARK)
        result = self.scan(data)
        self.assertEqual(len(result["files"][0]["issues"]), 2)


if __name__ == "__main__":
    unittest.main()
