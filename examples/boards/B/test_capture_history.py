"""Test B02 correspondence with named synthetic K04 protocol stand-ins only."""

from contextlib import redirect_stderr, redirect_stdout
import csv
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jlceda_sipi.contracts import (
    Diagnostic, Diagnostics, Pair, Polygon, PortLeg, RawBoard, RawLayer, RawLine, RawPad, RawPour,
    Run, RunRef, RunStatus, Segment, Selection, Snapshot, SnapshotSource, Stack, Stage, Trace,
    dumps, to_document,
)
from jlceda_sipi.storage import RunWriter, comparison_key


SCRIPT = Path(__file__).with_name("check_capture_history.py")
MAIN = run_path(str(SCRIPT))["main"]
FORM_FIXTURE = run_path(str(SCRIPT.with_name("test_observations.py")))["board"]
CASES = ("B0", "Bwrong", "B1")
ROLES = ("b0", "wrong", "b1")
RELEASE_SHAPE = "4.1.128"  # Exercises version matching, not an editor invocation.
PCB_UUID = "deface0011223300"
PCB_FILE = "pcb/勿回显-private-PCB.epcb2"
PAIR = Pair(PortLeg("TX_P", "J1.1", "J2.1"), PortLeg("TX_N", "J1.2", "J2.2"))
WIDTHS_MIL = {"B0": 3, "Bwrong": 4, "B1": 5}
TEST_DOUBLE = "synthetic-b02-k04-capture-protocol-test-double"
OVERRIDES = json.dumps({
    "reference_net": "GND", "return_margin_m": .0005,
    "return_band_m": [.004, .004, .066, .006],
    "coat": {"source": TEST_DOUBLE, "thickness_m": .00002032},
}, indent=2).encode()
REAL_K04 = __name__ == "__main__" and "--k04" in sys.argv


def digest(tag):
    return sha256(f"{TEST_DOUBLE}:{tag}".encode()).hexdigest()


def identity(case, suffix):
    return f"private-{case}-{suffix}"


UNKNOWN = Diagnostic(Stage.CAPTURE, "UNKNOWN_PLANE", "/pours", "private-raw-warning", False)
BLOCKED = Diagnostic(Stage.NORMALIZE, "UNKNOWN_PLANE", "/pours/0/fills", "private-copper-absence")


def rectangular_copper_mil(center, width_mm=.500, height_mm=.150):
    """Named synthetic horizontal B pad, expressed in captured mil coordinates."""
    x, y = center
    w, h = width_mm / .0254 / 2, height_mm / .0254 / 2
    return Polygon(((x - w, y - h), (x + w, y - h), (x + w, y + h), (x - w, y + h)))


def change_test_double_pad(raw, endpoint, *, center=None, copper=None):
    return replace(raw, pads=tuple(
        replace(pad, center=center if center is not None else pad.center,
                copper=(copper,) if copper is not None else pad.copper)
        if pad.endpoint == endpoint else pad for pad in raw.pads
    ))


def raw_capture_test_double(case, *, geometry=None, partial=False):
    # Invented geometry independent of the production pairing function.
    x = (196.8503937, 984.2519685, 1377.9527559, 2559.0551181)
    p_y, n_y = 201.8503937, 191.8503937
    pads = []
    lines = []
    for side, y, port in (("P", p_y, PAIR.p), ("N", n_y, PAIR.n)):
        for end, pos, name in (("from", x[0], port.from_pad), ("to", x[-1], port.to_pad)):
            copper = rectangular_copper_mil((pos, y))
            pads.append(RawPad(identity(case, f"pad-{side}-{end}"), name, port.net, ("1",), (pos, y), (copper,)))
        for order, (start, stop) in enumerate(zip(x[:-1], x[1:], strict=True), 1):
            width = WIDTHS_MIL[geometry or case] if order == 2 else 5
            endpoints = ((start, y), (stop, y))
            if side == "N" or order == 2:
                endpoints = endpoints[::-1]
            lines.append(RawLine(identity(case, f"trace-{side}-s{order}"), port.net, "1", *endpoints, width, order != 2))
    fill = Polygon(((20, 20), (2700, 20), (2700, 380), (20, 380)))
    pour = RawPour(identity(case, "pour"), identity(case, "parent"), "2", "GND",
                   "unknown" if partial else "known", () if partial else (fill,))
    return RawBoard(
        kind="jlceda-cli", board_id=digest("board-identity"), revision=digest(f"logic-{case}"),
        coordinates_unit="mil", stack_unit="mil", x_positive="right", y_positive="up",
        selection=Selection(PAIR), layers=(RawLayer("1", "copper", 1.4), RawLayer("361", "dielectric", 4, er=3.4),
                                          RawLayer("2", "copper", 1.4)),
        pads=tuple(reversed(pads)), lines=tuple(reversed(lines)), arcs=(), vias=(), pours=(pour,),
        editor_version=RELEASE_SHAPE, input_sha256=digest(f"projection-{case}"),
        diagnostics=Diagnostics((UNKNOWN,)) if partial else Diagnostics(),
    )


def geometry_in_mm_test_double(raw):
    def mm(value):
        return float(Fraction(str(value)) * Fraction("0.0254"))

    def point_mm(point):
        return tuple(map(mm, point))

    def polygon_mm(poly):
        return replace(poly, outline=tuple(map(point_mm, poly.outline)),
                       holes=tuple(tuple(map(point_mm, ring)) for ring in poly.holes))

    return replace(raw, coordinates_unit="mm",
                   lines=tuple(replace(line, start=point_mm(line.start), end=point_mm(line.end), width=mm(line.width))
                               for line in raw.lines),
                   pads=tuple(replace(pad, center=point_mm(pad.center), copper=tuple(map(polygon_mm, pad.copper)))
                              for pad in raw.pads),
                   pours=tuple(replace(pour, fills=tuple(map(polygon_mm, pour.fills)),
                                       outline=tuple(map(point_mm, pour.outline))) for pour in raw.pours))


def snapshot_test_double(case, raw):
    points = (.005, .025, .035, .065)
    segments = []
    for order, (start, stop) in enumerate(zip(points[:-1], points[1:], strict=True), 1):
        width = WIDTHS_MIL[case] if order == 2 else 5
        p = Trace((identity(case, f"trace-P-s{order}"),), (start, .005127), (stop, .005127))
        n = Trace((identity(case, f"trace-N-s{order}"),), (start, .004873), (stop, .004873))
        segments.append(Segment(f"s{order}", p, n, width * 25.4e-6, (10 - width) * 25.4e-6,
                                order != 2, "verified", "synthetic-test-only"))
    source = SnapshotSource(raw.kind, raw.board_id, raw.revision, raw.coordinates_unit,
                            raw.editor_version, raw.input_sha256)
    stack = Stack("microstrip", "1", "2:GND", .0001016, .00003556, 3.4, "synthetic-test-only",
                  coat_m=.00002032)
    return Snapshot(source, raw.selection.pair, stack, tuple(segments), ())


def normalization_test_double(raw, overrides):
    """Contract test double: callers must pass the original override bytes unchanged."""
    if overrides != OVERRIDES:
        raise AssertionError("not the original fixture input bytes")
    case = next(case for case in CASES if raw.input_sha256 == digest(f"projection-{case}"))
    return snapshot_test_double(case, raw)


class _HistoryFixture(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="synthetic-b02-capture-history-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.captures, self.tables = {}, {}
        self.sequence = 0
        for case in CASES:
            self.capture(case)
            self.table(case)

    def table(self, case, **changes):
        values = FORM_FIXTURE(case)
        values.update(
            source_sha256_before_read=digest(f"pcb-bytes-{case}"),
            source_sha256_after_read=digest(f"pcb-bytes-{case}").upper(),
            editor_version=RELEASE_SHAPE, L1_layer_identity="L1;1",
            L2_layer_identity_and_copper_thickness=("L2;2;0.03556", "mm"),
            D1_thickness_and_end_surfaces=("D1;361;L1-lower;L2-inner;4", "mil"),
        )
        for side in ("P", "N"):
            for end in ("from", "to"):
                key = f"{side}_{end}_pad_id"
                values[key] = values[key].split(";")[0] + ";" + identity(case, f"pad-{side}-{end}")
            for slot in ("s1", "s2", "s3"):
                key = f"{side}_{slot}_primitive_id_and_endpoints"
                raw, unit = values[key]
                values[key] = (identity(case, f"trace-{side}-{slot}") + ";" + raw.split(";", 1)[1], unit)
        values.update(changes)
        path = self.root / f"private-observations-{case}.csv"
        with SCRIPT.with_name("manual-observation.v1.csv").open(encoding="utf-8", newline="") as stream:
            header, *rows = csv.reader(stream)
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(header)
            for key, *_ in rows:
                value = values[key]
                fields = value if isinstance(value, tuple) else (value, "")
                if len(fields) != 4:
                    fields = ("observed", *fields, "private-synthetic-observation")
                writer.writerow((key, *fields))
        self.tables[case] = path

    def snapshot_for(self, case, raw):
        return snapshot_test_double(case, raw)

    def capture(self, case, *, raw=None, snapshot=None, partial=False, marker_changes=None, files=None, **metadata):
        """Seal a K03 run from fixture data only; no genuine PCB bytes even exist."""
        raw = raw if raw is not None else raw_capture_test_double(case, partial=partial)
        marker = {
            "version": "1.0", "mode": "live", "board_uuid": PCB_UUID, "board_file": PCB_FILE,
            **{key: getattr(raw, key) for key in ("board_id", "revision", "editor_version", "input_sha256")},
            **{when: {"index_sha256": digest("index"), "board_sha256": digest(f"pcb-bytes-{case}")}
               for when in ("before", "after")},
        }
        marker.update(marker_changes or {})
        content = {
            "capture.json": marker, "raw.json": raw, "inputs/raw.json": raw,
            "inputs/selection.json": raw.selection, "inputs/overrides.json": OVERRIDES,
        }
        key = None
        if not partial:
            snapshot = self.snapshot_for(case, raw) if snapshot is None else snapshot
            content["snapshot.json"] = snapshot
            key = comparison_key({
                "scope": "selected-path-capture-v1", "capture": marker, "snapshot": to_document(snapshot),
            })
        content.update(files or {})
        self.sequence += 1
        path = self.root / f"private-cap-{case}-{self.sequence}"
        writer = RunWriter(path)
        for label, data in content.items():
            if data is not None:
                if isinstance(data, bytes):
                    writer.write_bytes(label, data)
                else:
                    writer.write_json(label, data)
        settings = {
            "id": f"private-run-{case}",
            "status": RunStatus.PARTIAL if partial else RunStatus.COMPLETE,
            "scope": "selected-path", "program_version": "0.1.0", "adapter_version": "d01-read-v1",
            "artifacts": (), "comparison_key": key, "selection": raw.selection,
            "diagnostics": Diagnostics(raw.diagnostics.items + ((BLOCKED,) if partial else ())),
        }
        settings.update(metadata)
        writer.finish(Run(**settings))
        self.captures[case] = path

    def args(self):
        return ["--digest-scope", "pcb-bytes"] + [
            argument for role, case in zip(ROLES, CASES, strict=True)
            for argument in (f"--{role}-form", str(self.tables[case]), f"--{role}-capture", str(self.captures[case]))
        ]

    def run_check(self, *extra):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = MAIN([*self.args(), *extra])
        output = stdout.getvalue() + stderr.getvalue()
        self.assert_redacted(output)
        return code, output

    def assert_redacted(self, output):
        for protected in ("private-", PCB_UUID, digest("pcb-bytes-B0"), RELEASE_SHAPE, "Traceback"):
            self.assertNotIn(protected, output)

    def assert_blocked(self, *codes):
        code, output = self.run_check()
        self.assertEqual(code, 2, output)
        self.assertIn("CAPTURE_HISTORY_BLOCKED:", output)
        self.assertNotIn("REVIEW_REQUIRED:", output)
        for reason in codes:
            self.assertIn(reason, output)
        return output

    def local_bytes(self):
        return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}


class CaptureHistoryTests(_HistoryFixture):
    def run(self, result=None):
        with patch.dict(MAIN.__globals__, _load_replay=lambda: normalization_test_double):
            return super().run(result)

    def test_three_captures_with_rebuilt_ids_and_reversed_line_storage_only_go_to_review(self):
        before = self.local_bytes()
        code, output = self.run_check()
        self.assertEqual(code, 0, output)
        self.assertTrue(output.startswith("REVIEW_REQUIRED:"), output)
        self.assertEqual(self.local_bytes(), before)

    def test_complete_without_installed_replay_offers_only_raw_correspondence(self):
        with patch.dict(MAIN.__globals__, _load_replay=lambda: None):
            self.assert_blocked("CAPTURE_NORMALIZATION_REPLAY_REQUIRED", "B1 - RAW_CORRESPONDENCE_ONLY")

    def test_replay_error_is_blocking_and_redacted(self):
        def failed_replay_test_double(raw, overrides):
            raise ValueError("private-local-stack-details")

        with patch.dict(MAIN.__globals__, _load_replay=lambda: failed_replay_test_double):
            self.assert_blocked("CAPTURE_NORMALIZATION_REPLAY_FAILED")

    def test_snapshot_resealed_with_wrong_dimensions_differs_from_replay(self):
        raw = raw_capture_test_double("B1")
        good = snapshot_test_double("B1", raw)
        wrong = replace(good.segments[1], width_m=.0001016, gap_m=.0001524)
        self.capture("B1", raw=raw, snapshot=replace(good, segments=(good.segments[0], wrong, good.segments[2])))
        self.assert_blocked("CAPTURE_NORMALIZATION_MISMATCH")

    def test_wrong_and_repair_roles_must_bind_their_own_source_bytes(self):
        self.captures["Bwrong"], self.captures["B1"] = self.captures["B1"], self.captures["Bwrong"]
        self.assert_blocked("source_sha256_before_read CAPTURE_PCB_BYTES_DIGEST_MISMATCH")

    def test_resealed_role_with_wrong_control_width_locates_each_mismatching_field(self):
        self.capture("B1", raw=raw_capture_test_double("B1", geometry="Bwrong"))
        self.assert_blocked("P_s2_width CAPTURE_WIDTH_MISMATCH", "N_s2_width CAPTURE_WIDTH_MISMATCH",
                            "s2_gap CAPTURE_GAP_MISMATCH")

    def test_near_but_under_process_minimum_is_not_the_frozen_repair(self):
        raw = raw_capture_test_double("B1")
        lines = tuple(replace(line, width=4.999) if "-s2" in line.id else line for line in raw.lines)
        self.capture("B1", raw=replace(raw, lines=lines))
        self.assert_blocked("P_s2_width CAPTURE_WIDTH_MISMATCH")

    def test_partial_with_matching_raw_and_optional_witness_still_blocks(self):
        self.capture("B1", partial=True, files={"copper-witness.json": b"private-opaque-not-granted-authority"})
        self.table("B1", L2_real_fill_ids_and_check_rectangle_coverage=("missing", "", "", "private-reason"))
        before = self.local_bytes()
        self.assert_blocked("B1 - CAPTURE_PARTIAL", "B1 - UNKNOWN_PLANE", "B1 - RAW_CORRESPONDENCE_ONLY",
                            "L2_real_fill_ids_and_check_rectangle_coverage MANUAL_PLANE_OBSERVATION_MISSING")
        self.assertEqual(self.local_bytes(), before)

    def test_partial_raw_conflict_has_no_match_notice(self):
        raw = raw_capture_test_double("B1", geometry="Bwrong", partial=True)
        self.capture("B1", raw=raw, partial=True)
        output = self.assert_blocked("B1 - UNKNOWN_PLANE", "P_s2_width CAPTURE_WIDTH_MISMATCH")
        self.assertNotIn("B1 - RAW_CORRESPONDENCE_ONLY", output)

    def test_capture_board_tuple_and_editor_are_bound_across_roles(self):
        raw = replace(raw_capture_test_double("B1"), board_id=digest("other-project"), editor_version="4.1.127")
        self.capture("B1", raw=raw, marker_changes={"board_uuid": "other-doc", "board_file": "pcb/other.epcb2"})
        self.assert_blocked(*(f"capture.{field} CAPTURE_BOARD_IDENTITY_CONFLICT" for field in
                              ("board_id", "board_uuid", "board_file", "editor_version")),
                            "editor_version CAPTURE_EDITOR_VERSION_MISMATCH")

    def test_resealed_runs_must_still_have_independent_revision_source_and_projection(self):
        raw = replace(raw_capture_test_double("B1"), revision=digest("logic-Bwrong"),
                      input_sha256=digest("projection-Bwrong"))
        hashes = {"index_sha256": digest("index"), "board_sha256": digest("pcb-bytes-Bwrong")}
        self.capture("B1", raw=raw, id="private-run-Bwrong", marker_changes={"before": hashes, "after": hashes})
        self.assert_blocked(*(f"{field} CAPTURE_NOT_INDEPENDENT" for field in
                              ("run.id", "capture.revision", "capture.board_sha256", "capture.input_sha256")))

    def test_copied_parent_role_is_not_an_independent_capture(self):
        self.captures["B1"] = self.captures["Bwrong"]
        self.assert_blocked(*(f"{field} CAPTURE_NOT_INDEPENDENT" for field in
                              ("run.id", "manifest.sha256", "raw.sha256")))

    def test_directed_selection_and_original_inputs_cannot_disagree(self):
        reversed_p = PortLeg(PAIR.p.net, PAIR.p.to_pad, PAIR.p.from_pad)
        reversed_selection = Selection(replace(PAIR, p=reversed_p))
        self.capture("B1", files={"inputs/selection.json": reversed_selection})
        self.assert_blocked("CAPTURE_INPUT_BINDING_MISMATCH")
        self.capture("B1", raw=replace(raw_capture_test_double("B1"), selection=reversed_selection))
        self.assert_blocked("inputs.selection CAPTURE_PORTS_CONFLICT", "P_from_pad_id CAPTURE_PORT_MISMATCH")
        self.capture("B1", files={"raw.json": (dumps(raw_capture_test_double("B1")) + "\n\n").encode()})
        self.assert_blocked("CAPTURE_RAW_BYTES_MISMATCH")

    def test_raw_primitive_net_layer_lock_and_pad_identity_are_checked(self):
        normal = raw_capture_test_double("B1")
        for change, reason in (
            ({"id": "private-rebuilt-without-the-table"}, "CAPTURE_PRIMITIVE_MISMATCH"),
            ({"net": PAIR.n.net}, "CAPTURE_NET_MISMATCH"),
            ({"layer": "2"}, "CAPTURE_LAYER_MISMATCH"),
            ({"start": (2559.5, 201.8503937)}, "CAPTURE_ENDPOINTS_MISMATCH"),
            ({"locked": False}, "CAPTURE_LOCK_MISMATCH"),
        ):
            with self.subTest(reason=reason):
                lines = tuple(replace(line, **change) if line.id.endswith("trace-P-s1") else line for line in normal.lines)
                self.capture("B1", raw=replace(normal, lines=lines))
                self.assert_blocked(reason)
        for change, reason in (({"id": "private-other-pad"}, "CAPTURE_PORT_MISMATCH"),
                               ({"layers": ("1", "2")}, "CAPTURE_LAYER_MISMATCH")):
            with self.subTest(reason=reason):
                pads = tuple(replace(pad, **change) if pad.endpoint == PAIR.p.from_pad else pad for pad in normal.pads)
                self.capture("B1", raw=replace(normal, pads=pads))
                self.assert_blocked(f"P_from_pad_id {reason}")

    def test_raw_d1_physical_fields_and_pad_centers_cannot_contradict_the_table(self):
        raw = raw_capture_test_double("B1")
        for index, change, reason in (
            (1, {"id": "999"}, "D1_thickness_and_end_surfaces CAPTURE_LAYER_ORDER_MISMATCH"),
            (1, {"thickness": 4.2}, "D1_thickness_and_end_surfaces CAPTURE_THICKNESS_MISMATCH"),
            (1, {"er": 3.5}, "D1_Dk_and_source CAPTURE_DK_MISMATCH"),
            (0, {"thickness": 1.3}, "L1_copper_thickness CAPTURE_THICKNESS_MISMATCH"),
        ):
            with self.subTest(reason=reason):
                layers = tuple(replace(layer, **change) if i == index else layer
                               for i, layer in enumerate(raw.layers))
                self.capture("B1", raw=replace(raw, layers=layers))
                self.assert_blocked(reason)
        # Move both the actual landing and its center; the wide test pad still touches TX.
        dx = .125 / .0254
        pads = tuple(
            replace(pad, center=(pad.center[0] + dx, pad.center[1]), copper=tuple(
                replace(polygon, outline=tuple((x + dx, y) for x, y in polygon.outline))
                for polygon in pad.copper
            )) if pad.endpoint == PAIR.p.from_pad else pad for pad in raw.pads
        )
        self.capture("B1", raw=replace(raw, pads=pads))
        result = self.assert_blocked("P_from_pad_center CAPTURE_PAD_CENTER_MISMATCH")
        self.assertNotIn("CAPTURE_ROUTE_SHAPE_MISMATCH", result)

    def test_four_pad_centers_on_a_tenth_mil_grid_do_not_change_the_unchanged_line_endpoints(self):
        raw = raw_capture_test_double("B1")
        pads = []
        for pad in raw.pads:
            center = tuple(round(value, 1) for value in pad.center)
            pads.append(replace(pad, center=center, copper=(rectangular_copper_mil(center),)))
        self.capture("B1", raw=replace(raw, pads=tuple(pads)))
        output = self.assert_blocked(*(f"{side}_{end}_pad_center CAPTURE_PAD_CENTER_MISMATCH"
                                       for side in ("P", "N") for end in ("from", "to")))
        self.assertNotIn("CAPTURE_ENDPOINTS_MISMATCH", output)
        self.assertNotIn("CAPTURE_ROUTE_SHAPE_MISMATCH", output)

    def test_manual_center_cannot_bridge_out_of_tolerance_capture_sources(self):
        # API at 196.9/201.9 mil is +1.26 um on each axis. Both independent
        # readings are separately within 1 um of the intermediate table value.
        near_manual = (196.87, 201.87)
        grid_center = (196.9, 201.9)
        self.table("B1", P_from_pad_center=("5.0005;5.1275", "mm"))
        for center, copper_center in (
            (grid_center, near_manual),
            (near_manual, grid_center),
            (grid_center, grid_center),
        ):
            with self.subTest(center=center, copper_center=copper_center):
                raw = change_test_double_pad(raw_capture_test_double("B1"), PAIR.p.from_pad,
                                             center=center, copper=rectangular_copper_mil(copper_center))
                self.capture("B1", raw=raw)
                output = self.assert_blocked("P_from_pad_center CAPTURE_PAD_CENTER_MISMATCH")
                self.assertNotIn("CAPTURE_ROUTE_SHAPE_MISMATCH", output)

    def test_copper_center_must_also_agree_directly_with_manual_and_api_readings(self):
        raw = raw_capture_test_double("B1")
        # Opposite signed offsets each below 1 um of the frozen center.
        left, right = 196.82, 196.88
        y = 201.8503937
        for api_x, manual_x in ((196.8503937, left), (left, 196.8503937)):
            with self.subTest(api_x=api_x, manual_x=manual_x):
                self.table("B1", P_from_pad_center=(f"{manual_x};{y}", "mil"))
                self.capture("B1", raw=change_test_double_pad(
                    raw, PAIR.p.from_pad, center=(api_x, y), copper=rectangular_copper_mil((right, y)),
                ))
                self.assert_blocked("P_from_pad_center CAPTURE_PAD_CENTER_MISMATCH")

    def test_center_error_with_unknown_copper_never_gets_raw_correspondence(self):
        center = (196.9, 201.9)
        raw = change_test_double_pad(raw_capture_test_double("B1", partial=True), PAIR.p.from_pad,
                                     center=center, copper=rectangular_copper_mil(center))
        self.capture("B1", raw=raw, partial=True)
        self.table("B1", P_from_pad_center=("5.0005;5.1275", "mm"),
                   L2_real_fill_ids_and_check_rectangle_coverage=("missing", "", "", "private-reason"))
        output = self.assert_blocked("P_from_pad_center CAPTURE_PAD_CENTER_MISMATCH", "B1 - UNKNOWN_PLANE",
                                     "L2_real_fill_ids_and_check_rectangle_coverage MANUAL_PLANE_OBSERVATION_MISSING")
        self.assertNotIn("B1 - RAW_CORRESPONDENCE_ONLY", output)

    def test_manual_line_endpoints_cannot_bridge_an_out_of_tolerance_capture(self):
        raw = raw_capture_test_double("B1")

        def displaced(point):
            x, y = point
            return (984.302, y) if x == 984.2519685 else point

        lines = tuple(replace(line, start=displaced(line.start), end=displaced(line.end)) for line in raw.lines)
        self.capture("B1", raw=replace(raw, lines=lines))
        self.table("B1", **{
            f"{side}_{slot}_primitive_id_and_endpoints":
            (f"{identity('B1', f'trace-{side}-{slot}')};{a};{y};{b};{y}", "mm")
            for side, y in (("P", "5.127"), ("N", "4.873"))
            for slot, a, b in (("s1", "5", "25.0005"), ("s2", "25.0005", "35"))
        })
        output = self.assert_blocked(*(f"{side}_{slot}_primitive_id_and_endpoints CAPTURE_ENDPOINTS_MISMATCH"
                                       for side in ("P", "N") for slot in ("s1", "s2")))
        self.assertNotIn("CAPTURE_ROUTE_SHAPE_MISMATCH", output)

    def test_pad_rectangular_copper_size_and_shape_are_not_inferred_from_contact_or_bounds(self):
        raw = raw_capture_test_double("B1")
        pad = next(pad for pad in raw.pads if pad.endpoint == PAIR.p.from_pad)
        a, b, c, d = pad.copper[0].outline
        x, y = pad.center
        diamond = Polygon(((a[0], y), (x, b[1]), (c[0], y), (x, d[1])))
        for copper, reason in (
            ((rectangular_copper_mil(pad.center, .4064, .1016),), "CAPTURE_PAD_SIZE_MISMATCH"),
            ((diamond,), "CAPTURE_PAD_RECTANGLE_UNVERIFIED"),
            ((), "CAPTURE_PAD_RECTANGLE_UNVERIFIED"),
        ):
            with self.subTest(reason=reason):
                self.capture("B1", raw=replace(raw, pads=tuple(
                    replace(pad, copper=copper) if item is pad else item for item in raw.pads
                )))
                self.assert_blocked(f"P_from_pad_id {reason}")
        # Winding and an explicit closing vertex do not change the rectangle.
        reversed_closed = Polygon((a, d, c, b, a))
        self.capture("B1", raw=replace(raw, pads=tuple(
            replace(pad, copper=(reversed_closed,)) if item is pad else item for item in raw.pads
        )))
        self.assertEqual(self.run_check()[0], 0)

    def test_length_boundary_is_closed_for_raw_mil_and_mm(self):
        raw = raw_capture_test_double("B1")
        # 60.00000002516 mm minus 59.90000002516 mm is exactly 0.10 mm.
        def mil(point):
            return (196.8503927, point[1]) if point[0] == 196.8503937 else point

        lines = tuple(replace(line, start=mil(line.start), end=mil(line.end)) for line in raw.lines)
        self.capture("B1", raw=replace(raw, lines=lines))
        self.table("B1", P_length_and_segment_count=("59.90000002516;3", "mm"))
        self.assertEqual(self.run_check()[0], 0)
        self.table("B1", P_length_and_segment_count=("59.90000002515;3", "mm"))
        self.assert_blocked("P_length_and_segment_count CAPTURE_LENGTH_OR_COUNT_MISMATCH")

        x_mm = {196.8503937: 4.999999, 984.2519685: 25.000001,
                1377.9527559: 34.999999, 2559.0551181: 64.999999}

        def mm(point):
            x, y = point
            convert = lambda value: float(Fraction(str(value)) * Fraction("0.0254"))
            return x_mm.get(x, convert(x)), convert(y)

        lines = tuple(replace(line, start=mm(line.start), end=mm(line.end), width=.127) for line in raw.lines)
        pads = tuple(replace(pad, center=mm(pad.center), copper=tuple(
            replace(poly, outline=tuple(map(mm, poly.outline))) for poly in pad.copper
        )) for pad in raw.pads)
        self.capture("B1", raw=replace(raw, coordinates_unit="mm", pads=pads, lines=lines))
        self.table("B1", P_length_and_segment_count=("60.1;3", "mm"), N_length_and_segment_count=("59.9;3", "mm"))
        self.assertEqual(self.run_check()[0], 0)

    def test_mm_pad_coordinate_boundary_includes_one_micrometre_but_not_more(self):
        raw_mm = geometry_in_mm_test_double(raw_capture_test_double("B1"))
        for offset in (1000, -1000, 1001, -1001):
            with self.subTest(offset_nm=offset):
                x, y = 5_000_000 + offset, 5_127_000 + offset

                def coord(x, y):
                    return x / 1_000_000, y / 1_000_000

                copper = Polygon(tuple(coord(x + dx, y + dy) for dx, dy in (
                    (-250_000, -75_000), (250_000, -75_000), (250_000, 75_000), (-250_000, 75_000),
                )))
                changed = change_test_double_pad(raw_mm, PAIR.p.from_pad, center=coord(x, y), copper=copper)
                self.capture("B1", raw=changed)
                if abs(offset) == 1000:
                    self.assertEqual(self.run_check()[0], 0)
                else:
                    self.assert_blocked("P_from_pad_center CAPTURE_PAD_CENTER_MISMATCH")

    def test_mil_to_mm_center_comparison_includes_exactly_one_micrometre(self):
        raw = raw_capture_test_double("B1")
        # 196.88/201.88 mil are 5.000752/5.127752 mm. Their exact midpoint
        # rectangle and API center are both within the frozen bounds.
        copper = Polygon(((187.04, 198.93), (206.72, 198.93), (206.72, 204.83), (187.04, 204.83)))
        self.capture("B1", raw=change_test_double_pad(raw, PAIR.p.from_pad, center=(196.88, 201.88), copper=copper))
        self.table("B1", P_from_pad_center=("4.999752;5.126752", "mm"))
        self.assertEqual(self.run_check()[0], 0)
        self.table("B1", P_from_pad_center=("4.999751;5.126752", "mm"))
        self.assert_blocked("P_from_pad_center CAPTURE_PAD_CENTER_MISMATCH")

    def test_resealed_raw_geometry_cannot_hide_extra_precision_at_float64_boundary(self):
        raw = geometry_in_mm_test_double(raw_capture_test_double("B1"))
        copper = Polygon(((4.751, 5.052), (5.251, 5.052), (5.251, 5.202), (4.751, 5.202)))
        raw = change_test_double_pad(raw, PAIR.p.from_pad, center=(5.001, 5.127), copper=copper)
        p = next(i for i, pad in enumerate(raw.pads) if pad.endpoint == PAIR.p.from_pad)
        # Line endpoints at -1 um still contact the pad centered at +1 um.
        # Both are within the frozen bounds; no additional coincidence test.
        lines = tuple(replace(line, start=(4.999, line.start[1])) if line.id.endswith("trace-P-s1") else
                      replace(line, end=(4.999, line.end[1])) if line.id.endswith("trace-N-s1") else line
                      for line in raw.lines)
        raw = replace(raw, lines=lines)
        line_i = next(i for i, line in enumerate(raw.lines) if line.id.endswith("trace-P-s1"))

        def reseal(paths, token):
            document = to_document(raw)
            for path in paths:
                owner = document
                for key in path[:-1]:
                    owner = owner[key]
                owner[path[-1]] = "synthetic-number-literal"
            payload = json.dumps(document, sort_keys=True).replace('"synthetic-number-literal"', token).encode()
            self.capture("B1", raw=raw, files={"raw.json": payload, "inputs/raw.json": payload})

        center = ("pads", p, "center", 0)
        for equal_token in ("5.0010", "5001e-3"):
            with self.subTest(equivalent=equal_token):
                reseal((center,), equal_token)
                code, output = self.run_check()
                self.assertEqual(code, 0, output)
                self.assertTrue(output.startswith("REVIEW_REQUIRED:"))
        for field, paths, token in (
            ("center", (center,), "5.0010000000000001"),
            ("outline", tuple(("pads", p, "copper", 0, "outline", i, 0) for i in (0, 3)), "4.7510000000000001"),
            ("line endpoint", (("lines", line_i, "start", 0),), "4.9989999999999999"),
            ("line width", (("lines", line_i, "width"),), "0.127000000000000001"),
        ):
            with self.subTest(wire_field=field):
                reseal(paths, token)
                output = self.assert_blocked("B1 - CAPTURE_RAW_GEOMETRY_PRECISION_LOSS")
                self.assertNotIn(token, output)
                self.assertNotIn("B1 - RAW_CORRESPONDENCE_ONLY", output)

    def test_known_synthetic_and_explicit_d01_test_double_are_blocked(self):
        normal = raw_capture_test_double("B1")
        for raw in (
            replace(normal, kind="synthetic"),
            replace(normal, editor_version="V03-G05-D01-IN-MEMORY-TEST-DOUBLE"),
        ):
            with self.subTest(kind=raw.kind):
                self.capture("B1", raw=raw)
                self.assert_blocked("SYNTHETIC_CAPTURE_NOT_ALLOWED")
        self.capture("B1", program_version="V03-G05-D01-IN-MEMORY-TEST-DOUBLE")
        self.assert_blocked("SYNTHETIC_CAPTURE_NOT_ALLOWED")

    def test_frozen_design_id_cannot_be_used_as_a_site_primitive_id(self):
        raw = raw_capture_test_double("B1")
        lines = tuple(replace(line, id="B-P-S1") if line.id.endswith("trace-P-s1") else line for line in raw.lines)
        self.capture("B1", raw=replace(raw, lines=lines))
        self.table("B1", P_s1_primitive_id_and_endpoints=("B-P-S1;5;5.127;25;5.127", "mm"))
        self.assert_blocked("P_s1_primitive_id_and_endpoints CAPTURE_DESIGN_ID_NOT_ALLOWED")

    def test_missing_changed_manifest_or_unlisted_file_is_not_evidence(self):
        for name, data in (("manifest.json", b"private-invalid"), ("inputs/selection.json", None),
                           ("private-unlisted.json", b"unexpected")):
            with self.subTest(file=name):
                self.capture("B1")
                path = self.captures["B1"] / name
                if data is None:
                    path.unlink()
                else:
                    path.write_bytes(data)
                self.assert_blocked("B1 - INVALID_CAPTURE_MANIFEST")

    def test_other_run_roles_and_sealed_extra_artifacts_do_not_qualify(self):
        self.capture("B1", parents=(RunRef("private-parent", digest("manifest"), digest("key")),))
        self.assert_blocked("K04_CAPTURE_PROFILE_REQUIRED")
        for file, partial in (("analysis.json", False), ("copper-witness.json", False), ("other.json", True)):
            with self.subTest(file=file):
                self.capture("B1", partial=partial, files={file: b"private-not-a-capture-artifact"})
                self.assert_blocked("K04_CAPTURE_PROFILE_REQUIRED")

    def test_original_overrides_marker_and_snapshot_bindings_are_checked(self):
        self.capture("B1", marker_changes={"after": {"index_sha256": digest("index"), "board_sha256": digest("other")}})
        self.assert_blocked("CAPTURE_SOURCE_UNSTABLE")
        self.capture("B1", marker_changes={"revision": digest("different-logical-state")})
        self.assert_blocked("CAPTURE_INPUT_BINDING_MISMATCH")
        self.capture("B1", marker_changes={"mode": "analyze"})
        self.assert_blocked("K04_CAPTURE_MARKER_REQUIRED")
        self.capture("B1", files={"capture.json": b'{"version":"1.0","version":"1.0"}'})
        self.assert_blocked("INVALID_CAPTURE_ARTIFACT")
        self.capture("B1", files={"inputs/overrides.json": b'{"return_margin_m":1e-9000}'})
        self.assert_blocked("INVALID_CAPTURE_ARTIFACT")
        self.capture("B1", comparison_key=digest("unrelated-conditions"))
        self.assert_blocked("CAPTURE_SNAPSHOT_BINDING_MISMATCH")

    def test_argument_errors_do_not_echo_path_or_raw_option(self):
        result = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *self.args(), "--private-unexpected"],
                                capture_output=True, check=False, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("INVALID_ARGUMENTS", result.stderr)
        self.assert_redacted(result.stdout + result.stderr)


@unittest.skipUnless(REAL_K04, "Run explicitly with --k04 in an installed K04 environment")
class K04ReplayTests(_HistoryFixture):
    def setUp(self):
        self.replay = MAIN.__globals__["_load_replay"]()
        self.assertIsNotNone(self.replay, "--k04 requires the installed K04 offline normalization entry")
        super().setUp()

    def snapshot_for(self, case, raw):
        produced = self.replay(raw, OVERRIDES)
        self.assertIsInstance(produced, Snapshot, "K04 must normalize the known-copper test double")
        return produced

    def publish_with_options(self, raw, options):
        encoded = (json.dumps(options, indent=2) + "\n").encode()
        normalized = self.replay(raw, encoded)
        self.assertIsInstance(normalized, Snapshot, "K04 must replay these internally consistent controls")
        self.capture("B1", raw=raw, snapshot=normalized, files={"inputs/overrides.json": encoded})

    def test_k04_positive_offline_review_and_no_writes_via_cli(self):
        before = self.local_bytes()
        result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(SCRIPT), *self.args()],
                                capture_output=True, check=False, text=True, encoding="utf-8")
        self.assert_redacted(result.stdout + result.stderr)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("REVIEW_REQUIRED:"), result.stdout)
        self.assertEqual(self.local_bytes(), before)

    def test_k04_refuses_resealed_wrong_dimensions_primitive_lock_and_signal_layer(self):
        raw = raw_capture_test_double("B1")
        saved = self.snapshot_for("B1", raw)
        first, middle, last = saved.segments
        altered_width = replace(middle, width_m=.0001016, gap_m=.0001524)
        altered_p = replace(first, p=replace(first.p, ids=("private-stale-line",)), locked=False)
        for edited in (
            replace(saved, segments=(first, altered_width, last)),
            replace(saved, segments=(altered_p, middle, last)),
            replace(saved, stack=replace(saved.stack, signal="private-unbound-layer")),
        ):
            self.capture("B1", raw=raw, snapshot=edited)
            self.assert_blocked("CAPTURE_NORMALIZATION_MISMATCH")

    def test_k04_refuses_forged_verified_snapshot_for_unknown_or_slotted_copper(self):
        raw = raw_capture_test_double("B1")
        solid = raw.pours[0]
        saved = self.snapshot_for("B1", raw)
        slot = ((1040, 120), (1060, 120), (1060, 270), (1040, 270))
        for changed, diagnostic in (
            (replace(raw, pours=(replace(solid, fill_status="unknown", fills=()),),
                     diagnostics=Diagnostics((UNKNOWN,))), "UNKNOWN_PLANE"),
            (replace(raw, pours=(replace(solid, fills=(replace(solid.fills[0], holes=(slot,)),)),)), "PLANE_GAP"),
        ):
            with self.subTest(diagnostic=diagnostic):
                self.capture("B1", raw=changed, snapshot=saved)
                self.assert_blocked("CAPTURE_NORMALIZATION_BLOCKED", diagnostic)

    def test_k04_sourced_effective_model_must_match_the_frozen_materials(self):
        raw = raw_capture_test_double("B1")
        for index, field, supplement, item in (
            (1, "er", {"er": 4.0}, "D1_Dk_and_source"),
            (1, "thickness", {"thickness_m": .000127}, "D1_thickness_and_end_surfaces"),
            (0, "thickness", {"thickness_m": .0000508}, "L1_copper_thickness"),
        ):
            with self.subTest(item=item):
                layer = raw.layers[index]
                layers = tuple(replace(row, **{field: None}) if row is layer else row for row in raw.layers)
                options = json.loads(OVERRIDES)
                options["layer_overrides"] = {layer.id: {"source": TEST_DOUBLE, **supplement}}
                self.publish_with_options(replace(raw, layers=layers), options)
                self.assert_blocked(f"{item} CAPTURE_EFFECTIVE_STACK_MISMATCH")
        options = json.loads(OVERRIDES)
        options["layer_overrides"] = {
            "1": {"source": TEST_DOUBLE, "thickness_m": .00003556},
            "361": {"source": TEST_DOUBLE, "er": 3.4, "thickness_m": .0001016},
        }
        layers = (replace(raw.layers[0], thickness=None),
                  replace(raw.layers[1], er=None, thickness=None), raw.layers[2])
        self.publish_with_options(replace(raw, layers=layers), options)
        self.assertEqual(self.run_check()[0], 0)

    def test_k04_coating_and_reference_net_must_match_even_when_replay_succeeds(self):
        raw = raw_capture_test_double("B1")
        for height in (0, .00004064):
            with self.subTest(coat=height):
                options = json.loads(OVERRIDES)
                options["coat"]["thickness_m"] = height
                self.publish_with_options(raw, options)
                self.assert_blocked("L1_coat_thickness_and_source CAPTURE_EFFECTIVE_STACK_MISMATCH")
        options = json.loads(OVERRIDES)
        options["reference_net"] = "private-other-reference"
        raw = replace(raw, pours=tuple(replace(pour, net=options["reference_net"]) for pour in raw.pours))
        self.publish_with_options(raw, options)
        self.assert_blocked("L2_reference_net_and_ground_pad CAPTURE_EFFECTIVE_STACK_MISMATCH")

    def test_k04_declared_return_band_must_cover_frozen_rectangle(self):
        raw = raw_capture_test_double("B1")
        options = json.loads(OVERRIDES)
        del options["return_band_m"]
        narrow = Polygon(((190, 169), (2570, 169), (2570, 225), (190, 225)))
        self.publish_with_options(replace(raw, pours=(replace(raw.pours[0], fills=(narrow,)),)), options)
        self.assert_blocked("return_band_m CAPTURE_RETURN_BAND_REQUIRED")
        options["return_band_m"] = [.004000001, .004, .066, .006]
        self.publish_with_options(raw, options)
        self.assert_blocked("return_band_m CAPTURE_RETURN_BAND_TOO_SMALL")
        options["return_band_m"] = [.003, .003, .067, .007]
        self.publish_with_options(raw, options)
        self.assertEqual(self.run_check()[0], 0)

    def test_k04_pad_contact_does_not_prove_the_frozen_pad_size(self):
        raw = raw_capture_test_double("B1")
        pads = tuple(replace(pad, copper=(rectangular_copper_mil(pad.center, .4064, .1016),))
                     for pad in raw.pads)
        self.publish_with_options(replace(raw, pads=pads), json.loads(OVERRIDES))
        self.assert_blocked("P_from_pad_id CAPTURE_PAD_SIZE_MISMATCH", "N_to_pad_id CAPTURE_PAD_SIZE_MISMATCH")

    def test_k04_completed_normalization_does_not_prove_the_frozen_pad_center(self):
        center = (196.9, 201.9)
        raw = change_test_double_pad(raw_capture_test_double("B1"), PAIR.p.from_pad,
                                     center=center, copper=rectangular_copper_mil(center))
        self.publish_with_options(raw, json.loads(OVERRIDES))
        self.table("B1", P_from_pad_center=("5.0005;5.1275", "mm"))
        self.assert_blocked("P_from_pad_center CAPTURE_PAD_CENTER_MISMATCH")


if __name__ == "__main__":
    if REAL_K04:
        sys.argv.remove("--k04")
    unittest.main(defaultTest="K04ReplayTests" if REAL_K04 else "CaptureHistoryTests")
