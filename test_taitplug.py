"""Regression tests using the original DBVer 0062 sample personalities.

Put the sample files under samples/ locally; intentionally not committed.
"""
from pathlib import Path
import csv
import unittest
import tomllib

from taitplug import Personality, ScanEditor

S = Path(__file__).with_name("samples")
ORIGINAL = "TM8200 - VHF WAERN"
EXPECTED = [110, 329, 139, 102, 141, 231, 206, 645, 238, 621, 294, 641,
            346, 354, 224, 355, 258, 356, 112, 357, 153, 358, 316, 359,
            121, 360, 173, 361, 229, 362, 144, 363, 138, 364, 161, 365,
            128, 369, 168, 375, 170, 644, 234, 613, 109, 646, 133, 260,
            142, 627]


def load(name=ORIGINAL):
    return ScanEditor(Personality((S / (name + ".m82p")).read_bytes()))


def config(editor, group_id, numbers):
    g = editor.groups[group_id]
    return {"scan_groups": [{"id": group_id, "name": g.name,
                            "members": [f"WAERN:{i}" for i in numbers]}]}


@unittest.skipUnless((S / (ORIGINAL + ".m82p")).is_file(),
                     "Private samples/ fixtures not installed")
class TestScanEditor(unittest.TestCase):
    def test_known_warsug(self):
        e = load()
        self.assertEqual([c.number for c in e.members(e.groups[5])], EXPECTED)

    def test_all_waern_channels(self):
        e = load()
        with (S / "Pasted text(20261218-082300).txt").open(
                encoding="utf-8-sig") as f:
            expected = [(int(r["Number"]), r["Label"]) for r in
                        csv.DictReader(f, delimiter="\t") if r["Number"]]
        actual = [(c.number, c.label) for c in e.channels if c.zone == 2]
        self.assertEqual(actual, expected)

    def test_no_op_all_samples(self):
        for path in S.glob("*.m82p"):
            with self.subTest(path=path):
                e = load(path.stem)
                self.assertEqual(e.build(tomllib.loads(e.export())),
                                 path.read_bytes())

    def test_ref_remove(self):
        e = load()
        out = e.build(config(e, 5, EXPECTED[:-1]))
        self.assertEqual(Personality(out).blocks,
                         load("scan").personality.blocks)

    def test_ref_reorder(self):
        e = load()
        out = e.build(config(e, 5, [329, 110] + EXPECTED[2:]))
        self.assertEqual(Personality(out).blocks,
                         load("scanorder").personality.blocks)

    def test_ref_replace(self):
        e = load()
        out = e.build(config(e, 5, EXPECTED[:-1] + [101]))
        self.assertEqual(Personality(out).blocks,
                         load("scanreplace").personality.blocks)

    def test_ref_combined_resaved(self):
        e = load("scannew")
        out = e.build(config(e, 5, [329, 110] + EXPECTED[2:-1] + [101]))
        self.assertEqual(Personality(out).blocks,
                         load("generated-scan-B resave").personality.blocks)

    def test_grow_and_shrink(self):
        e = load("scannew")
        c = config(e, 6, [110, 329, 139, 101, 102, 103, 104, 105])
        with self.assertRaises(ValueError):
            e.build(c)
        grown = ScanEditor(Personality(e.build(c, allow_growth=True)))
        self.assertEqual(len(grown.records), len(e.records) + 5)
        self.assertEqual([x.number for x in grown.members(grown.groups[6])],
                         [110, 329, 139, 101, 102, 103, 104, 105])
        smaller = ScanEditor(
            Personality(grown.build(config(grown, 6, [110, 329, 139]))))
        self.assertEqual(len(smaller.groups[6].unused), 5)
        self.assertEqual(smaller.build(c), grown.personality.data)

    def test_reject_bad_addresses_and_duplicates(self):
        e = load()
        for numbers in ([110, 110], [999], [110] * 51, []):
            with self.assertRaises(ValueError):
                e.build(config(e, 5, numbers))

    def test_cross_zone_and_zero_index(self):
        e = load()
        c = {"scan_groups": [{"id": 5, "name": "WARSUG",
                              "members": ["Amateur & RX:1", "Marine:1",
                                          "WAERN:110"]}]}
        result = ScanEditor(Personality(e.build(c)))
        self.assertEqual([result.address(x)
                          for x in result.members(result.groups[5])],
                         c["scan_groups"][0]["members"])

    def test_cps_resaved_growth_is_semantically_equivalent(self):
        """CPS changes internal scan-list packing while retaining memberships."""
        p = S / "generated-scan-D resaved.m82p"
        if not p.exists():
            self.skipTest("Optional CPS Test D resave not installed")
        e = load("scannew")
        c = config(e, 6, [110, 329, 139, 101, 102, 103, 104, 105])
        built = ScanEditor(Personality(e.build(c, allow_growth=True)))
        cps = ScanEditor(Personality(p.read_bytes()))
        for a, b in zip(built.groups, cps.groups):
            self.assertEqual([x.index for x in built.members(a)],
                             [x.index for x in cps.members(b)])
        self.assertEqual(len(built.records), len(cps.records))


if __name__ == "__main__":
    unittest.main()
