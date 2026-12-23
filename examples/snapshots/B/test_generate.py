"""Check the B02 fixtures as geometry and inputs, without any solver or editor."""

from collections import Counter
from copy import deepcopy
import csv
from decimal import Decimal
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jlceda_sipi.contracts import Limits, RawBoard, Selection, loads


SCRIPT = Path(__file__).with_name("generate.py")
ROOT = SCRIPT.resolve().parents[3]
GENERATE = runpy.run_path(str(SCRIPT))["generate"]
INDEX = "fixture-inputs.json"
CASES = ("B0", "Bwrong", "B1", "C-no-room", "C-missing-thickness", "C-t-branch", "C-plane-slot")
FROZEN = ("examples/boards/B/design.v1.json", "examples/boards/C/design.v1.json")
MIDDLE_IDS = {"B-P-S2", "B-N-S2"}


def _nm(mm):
    return Decimal(str(mm)) * 1_000_000


def _survivors(limits):
    """Independent integer-nm screen; not O01/O02 or an electrical oracle."""
    return {
        (w, g) for w, g in product(limits.width_nm, limits.gap_nm)
        if limits.min_width_nm <= w <= limits.max_width_nm
        and limits.min_gap_nm <= g <= limits.max_gap_nm
        and w + g == 10 * 25_400
        and 2 * w + g <= limits.max_total_width_nm
    }


def _edited_middle_widths(base, edited):
    """Fixture invariant: same designed geometry except revision and middle widths.

    This deliberately checks fixed synthetic IDs; it is not R01, which must
    also handle arbitrary real primitive ID changes and split/merge alignment.
    """
    edited = deepcopy(edited)
    if edited["revision"] == base["revision"]:
        raise ValueError("expected an independent revision")
    edited["revision"] = base["revision"]
    if edited["selection"] != base["selection"]:
        raise ValueError("directed P/N selection changed")
    widths = {}
    base_by_id = {line["id"]: line for line in base["lines"]}
    for line in edited["lines"]:
        name = line["id"]
        if name in MIDDLE_IDS:
            widths[name] = _nm(line["width"])
            line["width"] = base_by_id[name]["width"]
    if edited != base or widths.keys() != MIDDLE_IDS:
        raise ValueError("locked segment or other protected fixture evidence changed")
    return widths


class FixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory(prefix="sipi-b02-")
        cls.addClassCleanup(temporary.cleanup)
        cls.parent = Path(temporary.name)
        cls.inputs = cls.parent / "first"
        GENERATE(cls.inputs)

    def read(self, case, filename):
        return (self.inputs / case / filename).read_bytes()

    def raw(self, case):
        return json.loads(self.read(case, "raw.json"))

    def test_portable_byte_identity_and_hash_index(self):
        fresh = self.parent / "second"
        GENERATE(fresh)
        index = json.loads((self.inputs / INDEX).read_bytes())
        self.assertEqual(index["kind"], "synthetic")
        self.assertEqual(index["freeze_commit"], "15ea7169f3e7c0121966b89a9b44fb018a3e98a8")
        self.assertEqual(index["design_sha256"], {
            path: sha256((ROOT / path).read_bytes()).hexdigest() for path in FROZEN
        })
        expected = {"overrides.json"} | {
            f"{case}/{filename}" for case in CASES for filename in ("limits.json", "raw.json", "selection.json")
        }
        self.assertEqual(set(index["file_sha256"]), expected)
        self.assertEqual({
            path.relative_to(self.inputs).as_posix()
            for path in self.inputs.rglob("*") if path.is_file()
        }, expected | {INDEX})
        for filename in expected | {INDEX}:
            with self.subTest(filename=filename):
                data = (self.inputs / filename).read_bytes()
                self.assertEqual(data, (fresh / filename).read_bytes())
                if filename != INDEX:
                    self.assertEqual(index["file_sha256"][filename], sha256(data).hexdigest())

    def test_all_inputs_are_v1_and_synthetic_only(self):
        for case in CASES:
            with self.subTest(case=case):
                raw = loads(RawBoard, self.read(case, "raw.json"))
                self.assertEqual(raw.kind, "synthetic")
                self.assertEqual(raw.board_id, "synthetic:B02-board-B")
                self.assertEqual(raw.revision, "B0" if case == "C-no-room" else case)
                self.assertIsNone(raw.editor_version)
                self.assertIsNone(raw.input_sha256)
                self.assertNotIn("editor_version", self.raw(case))
                self.assertNotIn("input_sha256", self.raw(case))
                self.assertFalse(raw.diagnostics.items)
                self.assertEqual(raw.selection, loads(Selection, self.read(case, "selection.json")))
                self.assertEqual(loads(Limits, self.read(case, "limits.json")).segment_ids, ("s2",))

    def test_geometry_for_all_three_revisions(self):
        for case, width, gap in (("B0", 3, 7), ("Bwrong", 4, 6), ("B1", 5, 5)):
            with self.subTest(case=case):
                raw = loads(RawBoard, self.read(case, "raw.json"))
                self.assertEqual((raw.coordinates_unit, raw.stack_unit), ("mm", "mm"))
                self.assertEqual((raw.x_positive, raw.y_positive), ("right", "up"))
                self.assertEqual(
                    [(layer.id, layer.kind, layer.thickness, layer.er) for layer in raw.layers],
                    [("L1", "copper", 0.03556, None), ("D1", "dielectric", 0.1016, 3.4),
                     ("L2", "copper", 0.03556, None)],
                )
                by_id = {line.id: line for line in raw.lines}
                self.assertEqual(len(by_id), 6)
                by_pad = {pad.endpoint: pad for pad in raw.pads}
                for side, y, pin in (("P", 5.127, 1), ("N", 4.873, 2)):
                    leg = getattr(raw.selection.pair, side.lower())
                    self.assertEqual((leg.net, leg.from_pad, leg.to_pad), (f"TX_{side}", f"J1.{pin}", f"J2.{pin}"))
                    for endpoint, x in ((leg.from_pad, 5), (leg.to_pad, 65)):
                        pad = by_pad[endpoint]
                        self.assertEqual((pad.net, pad.layers, pad.center), (leg.net, ("L1",), (x, y)))
                        copper, = pad.copper
                        for axis, expected_size in ((0, 500_000), (1, 150_000)):
                            coords = [_nm(point[axis]) for point in copper.outline]
                            self.assertEqual(max(coords) - min(coords), expected_size)
                    length = 0
                    for i, (x1, x2, w) in enumerate(((5, 25, 5), (25, 35, width), (35, 65, 5)), 1):
                        line = by_id[f"B-{side}-S{i}"]
                        self.assertEqual((line.net, line.layer), (leg.net, "L1"))
                        self.assertEqual((line.start, line.end), ((x1, y), (x2, y)))
                        self.assertEqual(_nm(line.width), w * 25_400)
                        self.assertEqual(line.locked, (i != 2))
                        length += _nm(line.end[0]) - _nm(line.start[0])
                    self.assertEqual(length, 60_000_000)
                for i, gap_mil in enumerate((5, gap, 5), 1):
                    p, n = by_id[f"B-P-S{i}"], by_id[f"B-N-S{i}"]
                    pitch = _nm(p.start[1]) - _nm(n.start[1])
                    self.assertEqual(pitch, 10 * 25_400)
                    self.assertEqual(pitch - (_nm(p.width) + _nm(n.width)) / 2, gap_mil * 25_400)
                pour, = raw.pours
                self.assertEqual((pour.layer, pour.net, pour.fill_status), ("L2", "GND", "known"))
                fill, = pour.fills
                self.assertEqual(fill.outline, ((0.5, 0.5), (69.5, 0.5), (69.5, 9.5), (0.5, 9.5)))
                self.assertFalse(fill.holes)
                self.assertEqual(by_pad["G1.1"].center, (2, 2))
        self.assertEqual(json.loads((self.inputs / "overrides.json").read_bytes()), {
            "reference_net": "GND", "return_margin_m": 0,
            "return_band_m": [0.004, 0.004, 0.066, 0.006],
            "coat": {"thickness_m": 0.00002032, "source": "B02 frozen synthetic design"},
        })

    def test_unique_geometric_repair_and_no_room(self):
        limits = loads(Limits, self.read("B0", "limits.json"))
        self.assertEqual(limits.width_nm, (76_200, 101_600, 127_000))
        self.assertEqual(limits.gap_nm, (127_000, 152_400, 177_800))
        self.assertEqual((limits.min_width_nm, limits.max_width_nm), (127_000, 152_400))
        self.assertEqual((limits.min_gap_nm, limits.max_gap_nm), (127_000, 177_800))
        self.assertEqual(limits.max_total_width_nm, 381_000)
        self.assertEqual(limits.max_candidates, 9)
        self.assertFalse(limits.move_centerlines)
        self.assertEqual((limits.target_ohm, limits.max_impedance_rel_error), (100, 0.1))
        self.assertEqual(_survivors(limits), {(127_000, 127_000)})
        self.assertEqual(self.read("B0", "raw.json"), self.read("C-no-room", "raw.json"))
        self.assertEqual(self.read("B0", "selection.json"), self.read("C-no-room", "selection.json"))
        no_room = loads(Limits, self.read("C-no-room", "limits.json"))
        smaller = json.loads(self.read("C-no-room", "limits.json"))
        self.assertEqual(smaller.pop("max_total_width_nm"), 290_000)
        same = json.loads(self.read("B0", "limits.json"))
        same.pop("max_total_width_nm")
        self.assertEqual(smaller, same)
        self.assertGreater(2 * no_room.min_width_nm + no_room.min_gap_nm, no_room.max_total_width_nm)
        self.assertEqual(_survivors(no_room), set())

    def test_correct_and_deliberately_wrong_revision_only_change_s2(self):
        base = self.raw("B0")
        right = _edited_middle_widths(base, self.raw("B1"))
        wrong = _edited_middle_widths(base, self.raw("Bwrong"))
        self.assertEqual(right, {"B-P-S2": 127_000, "B-N-S2": 127_000})
        self.assertEqual(wrong, {"B-P-S2": 101_600, "B-N-S2": 101_600})
        limits = loads(Limits, self.read("Bwrong", "limits.json"))
        self.assertTrue(all(width < limits.min_width_nm for width in wrong.values()))
        for case in ("B1", "Bwrong"):
            self.assertEqual(self.read(case, "limits.json"), self.read("B0", "limits.json"))

    def test_reversed_port_is_not_the_same_revision_condition(self):
        reversed_p = self.raw("B1")
        leg = reversed_p["selection"]["pair"]["p"]
        leg["from_pad"], leg["to_pad"] = leg["to_pad"], leg["from_pad"]
        loads(RawBoard, json.dumps(reversed_p))  # Schema-valid is not aligned.
        with self.assertRaisesRegex(ValueError, "directed P/N selection"):
            _edited_middle_widths(self.raw("B0"), reversed_p)

    def test_locked_segment_changes_are_not_allowed(self):
        for change in ({"locked": False}, {"width": 0.1016}):
            with self.subTest(change=change):
                edited = self.raw("B1")
                (first,) = [line for line in edited["lines"] if line["id"] == "B-P-S1"]
                first.update(change)
                loads(RawBoard, json.dumps(edited))
                with self.assertRaisesRegex(ValueError, "locked segment"):
                    _edited_middle_widths(self.raw("B0"), edited)

    def test_c_has_one_controlled_raw_change_per_variant(self):
        base = self.raw("B0")
        missing = self.raw("C-missing-thickness")
        self.assertEqual(missing["layers"][1], {"id": "D1", "kind": "dielectric", "er": 3.4})
        missing["layers"][1]["thickness"] = 0.1016
        branch = self.raw("C-t-branch")
        added = branch["lines"].pop()
        self.assertEqual(added, {
            "id": "C-P-T1", "net": "TX_P", "layer": "L1",
            "start": [25, 5.127], "end": [25, 6.5], "width": 0.127, "locked": True,
        })
        degree = Counter(
            tuple(line[endpoint]) for line in (*branch["lines"], added)
            if line["net"] == "TX_P" for endpoint in ("start", "end")
        )
        self.assertEqual(degree[(25, 5.127)], 3)
        slot = self.raw("C-plane-slot")
        copper, = slot["pours"][0]["fills"]
        hole, = copper["holes"]
        self.assertEqual(hole, [[29.9, 3.75], [30.1, 3.75], [30.1, 6.25], [29.9, 6.25]])
        self.assertEqual(slot["pours"][0]["fill_status"], "known")
        self.assertLess(hole[0][1], 4)
        self.assertGreater(hole[2][1], 6)
        copper["holes"].clear()
        for variant in (missing, branch, slot):
            self.assertEqual(self.read(variant["revision"], "limits.json"), self.read("B0", "limits.json"))
            variant["revision"] = "B0"
            self.assertEqual(variant, base)

    def test_tampered_frozen_design_cannot_generate(self):
        shadow = self.parent / "shadow"
        for filename in FROZEN:
            path = shadow / filename
            path.parent.mkdir(parents=True)
            path.write_bytes((ROOT / filename).read_bytes() + (b"\n" if "/C/" in filename else b""))
        out = self.parent / "not-created"
        with patch.dict(GENERATE.__globals__, ROOT=shadow), self.assertRaisesRegex(ValueError, "SHA-256"):
            GENERATE(out)
        self.assertFalse(out.exists())

    def test_cli_refuses_existing_output_without_writing(self):
        existing_file = self.parent / "already-a-file"
        existing_file.write_bytes(b"keep")
        before = {path: path.read_bytes() for path in self.inputs.rglob("*") if path.is_file()}
        for output in (existing_file, self.inputs):
            with self.subTest(output_type="file" if output.is_file() else "directory"):
                attempt = subprocess.run(
                    [sys.executable, "-I", "-B", "-X", "utf8", str(SCRIPT), str(output)],
                    capture_output=True, check=False,
                )
                self.assertEqual(attempt.returncode, 2)
                self.assertIn(b"generation failed", attempt.stderr)
                self.assertNotIn(b"Generated", attempt.stdout)
        self.assertEqual(existing_file.read_bytes(), b"keep")
        self.assertEqual({path: path.read_bytes() for path in self.inputs.rglob("*") if path.is_file()}, before)

    def test_measurement_templates_have_no_prefilled_observations(self):
        for case in ("B", "C"):
            with (ROOT / "examples" / "boards" / case / "manual-observation.v1.csv").open(
                newline="", encoding="utf-8"
            ) as stream:
                rows = list(csv.DictReader(stream))
            self.assertGreater(len(rows), 1)
            self.assertEqual(len({row["item"] for row in rows}), len(rows))
            for row in rows:
                self.assertTrue(row.pop("item"))
                self.assertEqual(list(row.values()), ["", "", "", ""])


if __name__ == "__main__":
    unittest.main()
