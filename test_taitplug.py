# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 taitplug contributors
# Original MIT copyright and permission notice: see LICENSE-MIT.
"""Regression tests using the original DBVer 0062 sample personalities.

Put the sample files under samples/ locally; intentionally not committed.
"""
from pathlib import Path
import csv
import unittest
import tomllib

from taitplug import Personality, ScanEditor, bits, set_bits, pack_labels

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

    def test_create_matches_cps(self):
        template, reference = load(), load("scannew")
        group = reference.groups[-1]
        definition = reference.defs[group.id]
        entry = {"name": group.name, "zone": bits(definition, 219, 11),
                 "number": bits(definition, 208, 11),
                 "members": [reference.address(c) for c in reference.members(group)]}
        built = template.build({"new_scan_groups": [entry]})
        self.assertEqual(Personality(built).blocks, reference.personality.blocks)

    def test_create_other_zone_matches_cps(self):
        if not (S / "scannew2.m82p").exists():
            self.skipTest("Optional CPS second-zone creation fixture not installed")
        template, ref = load("scannew"), load("scannew2")
        old_names = {g.name for g in template.groups}
        group = next(g for g in ref.groups if g.name not in old_names)
        definition = ref.defs[group.id]
        entry = {"name": group.name, "zone": bits(definition, 219, 11),
                 "number": bits(definition, 208, 11),
                 "members": [c.number for c in ref.members(group)]}
        built = ScanEditor(Personality(template.build({"new_scan_groups": [entry]})))
        self.assertEqual(built.channels, ref.channels)
        for a, b in zip(built.groups, ref.groups):
            self.assertEqual(a.name, b.name)
            self.assertEqual(built.members(a), ref.members(b))
            self.assertEqual(set_bits(set_bits(built.defs[a.id], 174, 12, 0), 241, 12, 0),
                             set_bits(set_bits(ref.defs[b.id], 174, 12, 0), 241, 12, 0))
        for key in ref.personality.blocks:
            if key not in {(1, 16), (1, 18)}:
                self.assertEqual(built.personality.blocks[key], ref.personality.blocks[key])

    def test_bulk_create_and_edit(self):
        template = load("scannew")
        entries = [{"name": "TEST_A", "zone": "Amateur & RX", "number": 46,
                    "members": [1, 25, 50]},
                   {"name": "TEST_B", "zone": "WAERN", "number": 3,
                    "members": [110, "Amateur & RX:1", 139]}]
        change = config(template, 5, [110, 329, 139])
        change["new_scan_groups"] = entries
        built = ScanEditor(Personality(template.build(change)))
        self.assertEqual(built.channels, template.channels)
        groups = {g.name: g for g in built.groups}
        self.assertEqual(len(groups), len(template.groups) + 2)
        self.assertEqual([c.number for c in built.members(groups["TEST_A"])], [1, 25, 50])
        self.assertEqual([built.address(c) for c in built.members(groups["TEST_B"])],
                         ["WAERN:110", "Amateur & RX:1", "WAERN:139"])
        self.assertEqual([c.number for c in built.members(groups[template.groups[5].name])],
                         [110, 329, 139])
        self.assertEqual(built.personality.block(5), template.personality.block(5))

    def test_reject_invalid_new_group(self):
        e = load("scannew")
        entry = {"name": "TEST", "zone": "WAERN", "number": 3, "members": [110]}
        for patch in ({"number": 1}, {"number": 110}, {"number": True},
                      {"zone": "missing"}, {"members": []}, {"members": [110, 110]},
                      {"members": [9999]}, {"name": ""}, {"name": "x" * 15}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                e.build({"new_scan_groups": [entry | patch]})
        with self.assertRaises(ValueError):
            e.build({"new_scan_groups": [entry, entry]})

    def test_rename_matches_cps(self):
        if not (S / "scanrename.m82p").exists():
            self.skipTest("Optional CPS rename fixture not installed")
        e, ref = load("scannew"), load("scanrename")
        old, new = next((a, b) for a, b in zip(e.groups, ref.groups) if a.name != b.name)
        change = {"scan_groups": [{"id": old.id, "name": old.name,
                   "new_name": new.name, "members": [e.address(c) for c in e.members(old)]}]}
        self.assertEqual(Personality(e.build(change)).blocks, ref.personality.blocks)

    def test_label_roundtrip(self):
        e = load()
        self.assertEqual(pack_labels(e.labels, e.label_meta), e.personality.block(73))


class TestPrimitives(unittest.TestCase):
    def test_set_bits_preserves_other_fields(self):
        self.assertEqual(set_bits(0xFF, 2, 3, 0), 0xE3)
        with self.assertRaises(ValueError):
            set_bits(0, 2, 3, 8)

    def test_label_packing(self):
        self.assertEqual(pack_labels(["A"], [0]), bytes.fromhex("014100000000000000"))


if __name__ == "__main__":
    unittest.main()
