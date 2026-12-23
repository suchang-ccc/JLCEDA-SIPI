"""Offline G01 evidence regressions; only named, temporary B protocol stand-ins."""

from contextlib import redirect_stderr, redirect_stdout
from copy import copy
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import warnings

from jlceda_sipi.contracts import ContractError, Diagnostic, Diagnostics, RawBoard, RawLayer, Stage, dumps, loads


SCRIPT = Path(__file__).with_name("check_g01_history.py")
MODULE = SimpleNamespace(**run_path(str(SCRIPT)))
FIXTURE = SimpleNamespace(**run_path(str(SCRIPT.with_name("test_capture_history.py"))))
CASES = ("B0", "Bwrong", "B1")
FIELDS = ("P_length_and_segment_count", "N_length_and_segment_count",
          "P_s1_width", "N_s1_width", "s1_gap", "P_s2_width", "N_s2_width",
          "s2_gap", "P_s3_width", "N_s3_width", "s3_gap")
TOLERANCES = (100_000, 100_000) + (10_000,) * 9
REAL_K04 = __name__ == "__main__" and "--k04" in sys.argv
SLOT_TEST_DOUBLE = Diagnostic(Stage.NORMALIZE, "PLANE_GAP", "/pours/0/fills", "private-slotted-copper")
COPPER_TEST_DOUBLE = "private-B02-NOT-A-BOARD-copper-test-double"


def g01_replay_test_double(raw, overrides):
    options = json.loads(overrides)
    if any(pour.fill_status == "unknown" for pour in raw.pours) and not options.get("confirmed_planes"):
        return Diagnostics((FIXTURE.BLOCKED,))
    if any(polygon.holes for pour in raw.pours for polygon in pour.fills):
        return Diagnostics((SLOT_TEST_DOUBLE,))
    case = next(case for case in CASES if raw.input_sha256 == FIXTURE.digest(f"projection-{case}"))
    return FIXTURE.snapshot_test_double(case, raw)


def pin(path):
    return sha256(path.read_bytes()).hexdigest()


class _G01HistoryFixture(FIXTURE._HistoryFixture):
    def setUp(self):
        self.replay = MODULE.history._load_replay() if REAL_K04 else g01_replay_test_double
        self.assertIsNotNone(self.replay, "--k04 requires the installed K04 replay")
        if not REAL_K04:
            self.enterContext(patch.object(MODULE.history, "_load_replay", return_value=self.replay))
        super().setUp()

    def snapshot_for(self, case, raw):
        result = self.replay(raw, FIXTURE.OVERRIDES)
        self.assertIsInstance(result, MODULE.history.Snapshot, case)
        return result

    def complete(self, case, raw, options):
        overrides = json.dumps(options).encode()
        result = self.replay(raw, overrides)
        self.assertIsInstance(result, MODULE.history.Snapshot, case)
        self.capture(case, raw=raw, snapshot=result, files={"inputs/overrides.json": overrides})

    def partial(self, case, raw=None, *, diagnostics=None, files=None, overrides=FIXTURE.OVERRIDES,
                marker_changes=None):
        raw = raw or FIXTURE.raw_capture_test_double(case, partial=True)
        if diagnostics is None:
            result = self.replay(raw, overrides)
            self.assertIsInstance(result, Diagnostics)
            diagnostics = Diagnostics(tuple(dict.fromkeys((*raw.diagnostics.items, *result.items))))
        self.capture(case, raw=raw, partial=True, diagnostics=diagnostics, marker_changes=marker_changes,
                     files={"inputs/overrides.json": overrides, **(files or {})})
        return diagnostics

    def args(self):
        args = ["--digest-scope", "pcb-bytes"]
        for role, case in zip(("b0", "wrong", "b1"), CASES, strict=True):
            table, capture = self.tables[case], self.captures[case]
            args.extend((f"--{role}", str(table), pin(table), str(capture), pin(capture / "manifest.json")))
        return args

    def check(self, *, show=True, argv=None, cli=False):
        args = [*(self.args() if argv is None else argv), *(("--show-g01-deltas-nm",) if show else ())]
        if cli:
            proc = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(SCRIPT), *args],
                                  capture_output=True, check=False, text=True, encoding="utf-8")
            code, out, err = proc.returncode, proc.stdout, proc.stderr
        else:
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                try:
                    code = MODULE.main(args)
                except SystemExit as exc:
                    code = exc.code
            out, err = out.getvalue(), err.getvalue()
        self.assert_redacted(out + err)
        self.assertNotIn("PAD_DELTA", out + err)
        for word in args:
            if len(word) == 64 or str(self.root) in word:
                self.assertNotIn(word, out + err)
        return code, out, err

    def deltas(self, out):
        lines = out.splitlines()
        self.assertEqual(len(lines), 33, out)
        result = {}
        for (case, field, limit), line in zip(
            ((case, field, limit) for case in CASES
             for field, limit in zip(FIELDS, TOLERANCES, strict=True)), lines, strict=True
        ):
            self.assertRegex(line, rf"^G01_DELTA_NM {case} {field} raw_minus_manual=[+-]\d+(?:\.\d+)?"
                                   rf" limit_nm={limit} (WITHIN_LIMIT|OVER_LIMIT)$")
            result[case, field] = line.split()[3:]
        return result

    def assert_delta(self, deltas, case, field, value, limit, status="WITHIN_LIMIT"):
        self.assertEqual(deltas[case, field], [f"raw_minus_manual={value}", f"limit_nm={limit}", status])

    def incomparable(self, *reasons, argv=None):
        code, out, err = self.check(argv=argv)
        self.assertEqual(code, 2, err)
        self.assertEqual(out, "")
        self.assertNotIn("G01_DELTA_NM ", err)
        for reason in (*reasons, "B-history - G01_DELTAS_UNAVAILABLE", MODULE.BLOCKED):
            self.assertIn(reason, err)
        return err


class G01HistoryTests(_G01HistoryFixture):
    def test_complete_has_no_default_stdout_and_exact_order_on_request(self):
        before = self.local_bytes()
        self.assertEqual(self.check(show=False, cli=REAL_K04), (0, "", MODULE.REVIEW + "\n"))
        code, out, err = self.check(cli=REAL_K04)
        self.assertEqual((code, err), (0, MODULE.REVIEW + "\n"))
        deltas = self.deltas(out)
        for case in CASES:
            for field, limit in zip(FIELDS, TOLERANCES, strict=True):
                expected = "-0.00024" if field in FIELDS[:2] else "+0"
                self.assert_delta(deltas, case, field, expected, limit)
        self.assertEqual(self.local_bytes(), before)

    def test_g01_width_closed_boundary_does_not_clear_frozen_conflict(self):
        for manual, delta, state in (("0.117", "+10000", "WITHIN_LIMIT"),
                                     ("0.11699999999999999999", "+10000.00000000000001", "OVER_LIMIT")):
            with self.subTest(manual=manual):
                self.table("B1", P_s2_width=(manual, "mm"), N_s2_width=("0.137", "mm"))
                code, out, err = self.check()
                self.assertEqual(code, 2, err)
                self.assertIn("P_s2_width FROZEN_VALUE_CONFLICT", err)
                self.assertIn("P_s2_width CAPTURE_WIDTH_MISMATCH", err)
                deltas = self.deltas(out)
                self.assert_delta(deltas, "B1", "P_s2_width", delta, 10_000, state)
                self.assert_delta(deltas, "B1", "N_s2_width", "-10000", 10_000)
                self.assertEqual("P_s2_width G01_DELTA_OVER_LIMIT" in err, state == "OVER_LIMIT")
                self.assertEqual(self.check(show=False), (code, "", err))

    def test_gap_uses_raw_centres_and_both_half_widths_then_signed_mil(self):
        for manual, delta, state in ((("6.4", "mil"), "-10160", "OVER_LIMIT"),
                                     (("0.1424", "mm"), "+10000", "WITHIN_LIMIT"),
                                     (("0.14239999999999999999", "mm"), "+10000.00000000000001", "OVER_LIMIT")):
            with self.subTest(manual=manual):
                self.table("Bwrong", s2_gap=manual)
                code, out, err = self.check()
                self.assertEqual(code, 2, err)
                self.assertIn("s2_gap FROZEN_VALUE_CONFLICT", err)
                self.assertEqual("s2_gap G01_DELTA_OVER_LIMIT" in err, state == "OVER_LIMIT")
                self.assert_delta(self.deltas(out), "Bwrong", "s2_gap", delta, 10_000, state)

    def test_length_uses_line_spans_in_raw_mm_and_mil(self):
        original = FIXTURE.raw_capture_test_double("B1")
        for raw in (original, FIXTURE.geometry_in_mm_test_double(original)):
            with self.subTest(raw_units=raw.coordinates_unit):
                self.capture("B1", raw=raw)
                # 59.99999999976 mm of actual LINE spans, not the design's 60 mm.
                self.table("B1", P_length_and_segment_count=("59.89999999976;3", "mm"),
                           N_length_and_segment_count=("59.899999999761;3", "mm"))
                code, out, err = self.check()
                self.assertEqual(code, 2, err)
                deltas = self.deltas(out)
                self.assert_delta(deltas, "B1", "P_length_and_segment_count", "+100000", 100_000)
                self.assert_delta(deltas, "B1", "N_length_and_segment_count", "+99999.999999", 100_000)
                self.table("B1", P_length_and_segment_count=("59.899999999759;3", "mm"))
                code, out, err = self.check()
                self.assertEqual(code, 2, err)
                self.assertIn("P_length_and_segment_count G01_DELTA_OVER_LIMIT", err)
                self.assert_delta(self.deltas(out), "B1", "P_length_and_segment_count",
                                  "+100000.000001", 100_000, "OVER_LIMIT")

    def test_blocked_partial_and_pad_center_conflict_can_still_diagnose_dimensions(self):
        raw = FIXTURE.raw_capture_test_double("B1", partial=True)
        center = (196.9, 201.9)
        raw = FIXTURE.change_test_double_pad(raw, FIXTURE.PAIR.p.from_pad, center=center,
                                             copper=FIXTURE.rectangular_copper_mil(center))
        self.partial("B1", raw)
        self.table("B1", L2_real_fill_ids_and_check_rectangle_coverage=("missing", "", "", "private-no-copper"))
        code, out, err = self.check()
        self.assertEqual(code, 2, err)
        self.assert_delta(self.deltas(out), "B1", "P_length_and_segment_count", "-0.00024", 100_000)
        for expected in ("B1 - CAPTURE_PARTIAL", "B1 - UNKNOWN_PLANE", "MANUAL_PLANE_OBSERVATION_MISSING",
                         "P_from_pad_center CAPTURE_PAD_CENTER_MISMATCH"):
            self.assertIn(expected, err)
        self.assertNotIn("G01_DELTAS_UNAVAILABLE", err)

    def test_partial_archives_need_actual_matching_replay_and_no_unchecked_attachment(self):
        self.partial("B1")
        with patch.object(MODULE.history, "_load_replay", return_value=None):
            self.incomparable("CAPTURE_NORMALIZATION_REPLAY_REQUIRED", "B1 - CAPTURE_PARTIAL")
        raw = FIXTURE.raw_capture_test_double("B1", partial=True)
        forged = Diagnostics((*raw.diagnostics.items, FIXTURE.BLOCKED))
        if not REAL_K04:
            issued = replace(FIXTURE.BLOCKED, message="private-forged-archive-detail")
            forged = Diagnostics((*raw.diagnostics.items, issued))
        self.partial("B1", raw, diagnostics=forged)
        self.incomparable("CAPTURE_DIAGNOSTICS_MISMATCH")
        self.partial("B1", raw, files={"copper-witness.json": b'{"source":"private-opaque-witness"}'})
        self.incomparable("CAPTURE_PARTIAL_WITNESS_UNSUPPORTED")
        self.partial("B1", FIXTURE.raw_capture_test_double("B1"), diagnostics=Diagnostics((FIXTURE.BLOCKED,)))
        self.incomparable("CAPTURE_PARTIAL_REPLAY_MISMATCH")

    def test_partial_four_rows_need_exact_physical_coat_without_a_second_override(self):
        options = json.loads(FIXTURE.OVERRIDES)
        del options["coat"]
        overrides = json.dumps(options).encode()
        coat = RawLayer("5", "dielectric", .8, er=3.4)
        for case in CASES:
            raw = FIXTURE.raw_capture_test_double(case, partial=True)
            raw = replace(raw, layers=(coat, *raw.layers))
            self.partial(case, raw, overrides=overrides)
        code, out, err = self.check()
        self.assertEqual(code, 2, err)
        self.deltas(out)
        for case in CASES:
            self.assertIn(f"{case} - UNKNOWN_PLANE", err)
        self.assertNotIn("G01_DELTAS_UNAVAILABLE", err)
        self.partial("B1", replace(raw, layers=(replace(coat, thickness=.9), *raw.layers[1:])),
                     overrides=overrides)
        self.incomparable("L1_coat_thickness_and_source CAPTURE_EFFECTIVE_STACK_MISMATCH")
        self.partial("B1", raw)
        self.incomparable("L1_coat_thickness_and_source CAPTURE_EFFECTIVE_STACK_MISMATCH")

    def test_reference_copper_requires_raw_thickness_even_when_replay_accepts_the_archive(self):
        for partial in (False, True):
            for value in (None, 0, 1.5):
                with self.subTest(partial=partial, thickness=value):
                    raw = FIXTURE.raw_capture_test_double("B1", partial=partial)
                    ref = replace(raw.layers[-1], thickness=value)
                    raw = replace(raw, layers=(*raw.layers[:-1], ref))
                    if partial:
                        self.partial("B1", raw)
                    else:
                        self.capture("B1", raw=raw)
                    reason = ("CAPTURE_REFERENCE_THICKNESS_REQUIRED" if not value
                              else "CAPTURE_THICKNESS_MISMATCH")
                    self.incomparable(f"L2_layer_identity_and_copper_thickness {reason}")

    def test_matching_extra_stack_rows_still_conflict_with_the_frozen_stack(self):
        for partial in (False, True):
            with self.subTest(partial=partial):
                for case in CASES:
                    raw = FIXTURE.raw_capture_test_double(case, partial=partial)
                    raw = replace(raw, layers=(*raw.layers, RawLayer("6", "dielectric", .8, er=3.4)))
                    if partial:
                        self.partial(case, raw)
                    else:
                        self.capture(case, raw=raw)
                self.incomparable("L1_layer_identity CAPTURE_LAYER_ORDER_MISMATCH")

    def test_complete_accepts_the_frozen_physical_coat_and_sourced_signal_and_dielectric(self):
        options = json.loads(FIXTURE.OVERRIDES)
        del options["coat"]
        options["layer_overrides"] = {
            "1": {"source": "private-synthetic-copper-source", "thickness_m": .00003556},
            "361": {"source": "private-synthetic-ceramic-source", "thickness_m": .0001016, "er": 3.4},
        }
        for case in CASES:
            raw = FIXTURE.raw_capture_test_double(case)
            signal, dielectric, ref = raw.layers
            raw = replace(raw, layers=(RawLayer("5", "dielectric", .8, er=3.4),
                                       replace(signal, thickness=None),
                                       replace(dielectric, thickness=None, er=None), ref))
            self.complete(case, raw, options)
        code, out, err = self.check()
        self.assertEqual((code, err), (0, MODULE.REVIEW + "\n"))
        self.deltas(out)

    def test_review_does_not_credit_textual_confirmation_of_candidate_copper(self):
        raw = FIXTURE.raw_capture_test_double("B1")
        pour, = raw.pours
        raw = replace(raw, pours=(replace(pour, fill_status="unknown"),))
        options = json.loads(FIXTURE.OVERRIDES)
        options["confirmed_planes"] = {"2": {
            "source": "private-unverified-copper-confirmation", "net": "GND",
            "board_id": raw.board_id, "revision": raw.revision, "input_sha256": raw.input_sha256,
            "raw_sha256": sha256(dumps(raw, indent=None).encode()).hexdigest(), "parent_ids": [pour.parent_id],
        }}
        self.complete("B1", raw, options)
        self.incomparable("inputs/overrides.json:confirmed_planes CAPTURE_PLANE_CONFIRMATION_UNVERIFIED")

    def test_replayed_plane_gap_is_not_a_diagnosable_unknown_plane(self):
        raw = FIXTURE.raw_capture_test_double("B1")
        pour = raw.pours[0]
        hole = ((1040, 120), (1060, 120), (1060, 270), (1040, 270))
        raw = replace(raw, pours=(replace(pour, fills=(replace(pour.fills[0], holes=(hole,)),)),))
        self.partial("B1", raw)
        self.incomparable("CAPTURE_NORMALIZATION_BLOCKED", "diagnostics.json PLANE_GAP")

    def test_snapshot_is_replayed_and_checked_at_exact_wire_precision(self):
        raw = FIXTURE.raw_capture_test_double("B1")
        snapshot = self.snapshot_for("B1", raw)
        forged = replace(snapshot, segments=tuple(
            replace(segment, width_m=.0001016, gap_m=.0001524) if segment.id == "s2" else segment
            for segment in snapshot.segments))
        self.capture("B1", raw=raw, snapshot=forged)
        self.incomparable("snapshot.json CAPTURE_NORMALIZATION_MISMATCH")
        payload = dumps(snapshot).replace('"width_mm": 0.127', '"width_mm": 0.12700000000000000001').encode()
        self.assertNotEqual(payload, dumps(snapshot).encode())
        self.capture("B1", raw=raw, snapshot=snapshot, files={"snapshot.json": payload})
        self.incomparable("snapshot.json CAPTURE_NORMALIZATION_MISMATCH")

    def test_missing_complete_replay_and_replay_exception_are_redacted(self):
        def failing_replay(raw, overrides):
            raise RuntimeError("private-replay-error")

        for replay, reason in ((None, "CAPTURE_NORMALIZATION_REPLAY_REQUIRED"),
                               (failing_replay, "CAPTURE_NORMALIZATION_REPLAY_FAILED")):
            with patch.object(MODULE.history, "_load_replay", return_value=replay):
                self.incomparable(reason)

    def test_capture_version_must_match_installed_k04_replay_version(self):
        self.capture("B1", program_version="private-unmatched-k04-version")
        self.incomparable("run.program_version CAPTURE_PROGRAM_VERSION_MISMATCH")

    def test_wrong_width_is_rejected_even_if_manual_matches_wrong_frozen_dimensions(self):
        self.capture("B1", raw=FIXTURE.raw_capture_test_double("B1", geometry="Bwrong"))
        self.table("B1", P_s2_width=("4", "mil"), N_s2_width=("4", "mil"), s2_gap=("6", "mil"))
        self.incomparable("P_s2_width FROZEN_VALUE_CONFLICT", "P_s2_width CAPTURE_FROZEN_WIDTH_CONFLICT",
                          "s2_gap CAPTURE_FROZEN_GAP_CONFLICT")

    def test_sub_nm_raw_gap_cannot_use_g01_window_instead_of_exact_frozen_widths(self):
        raw = FIXTURE.geometry_in_mm_test_double(FIXTURE.raw_capture_test_double("B1"))
        lines = tuple(replace(line, start=(line.start[0], 5.127000000001), end=(line.end[0], 5.127000000001))
                      if line.net == FIXTURE.PAIR.p.net else line for line in raw.lines)
        self.capture("B1", raw=replace(raw, lines=lines))
        self.incomparable("s2_gap CAPTURE_FROZEN_GAP_CONFLICT")

    def test_missing_primitive_and_wrong_lock_prevent_full_output(self):
        raw = FIXTURE.raw_capture_test_double("B1")
        saved = self.snapshot_for("B1", raw)
        self.capture("B1", raw=replace(raw, lines=raw.lines[:-1]), snapshot=saved)
        self.incomparable("CAPTURE_ROUTE_SHAPE_MISMATCH")
        changed = replace(raw.lines[0], locked=not raw.lines[0].locked)
        self.capture("B1", raw=replace(raw, lines=(changed, *raw.lines[1:])), snapshot=saved)
        self.incomparable("CAPTURE_LOCK_MISMATCH")

    def test_coordinate_preflight_is_not_g01_dimensional_tolerance(self):
        self.table("B1", P_from_pad_center=("5.0010000000001;5.127", "mm"))
        self.incomparable("P_from_pad_center FROZEN_VALUE_CONFLICT")

    def test_resealed_raw_line_and_replay_option_precision_cannot_be_lost(self):
        raw = FIXTURE.raw_capture_test_double("B1")
        payload = dumps(raw).replace('"width": 5', '"width": 5.00000000000000000001').encode()
        self.assertNotEqual(payload, dumps(raw).encode())
        self.capture("B1", raw=raw, files={"raw.json": payload, "inputs/raw.json": payload})
        self.incomparable("CAPTURE_RAW_GEOMETRY_PRECISION_LOSS")
        overrides = FIXTURE.OVERRIDES.replace(b"0.004", b"0.004000000000000000001")
        self.assertNotEqual(overrides, FIXTURE.OVERRIDES)
        self.capture("B1", raw=raw, files={"inputs/overrides.json": overrides})
        self.incomparable("inputs/overrides.json CAPTURE_REPLAY_INPUT_PRECISION_LOSS")

    def test_explicit_missing_duplicate_and_wrong_count_cannot_supply_measurement(self):
        for changes, reason in (
            ({"P_s2_width": ("missing", "", "", "private-no-measurement")}, "REQUIRED_OBSERVATION_MISSING"),
            ({"P_s2_width": ("observed", "0.127", "mm", "")}, "EVIDENCE_REQUIRED"),
            ({"P_s2_width": ("0", "mm")}, "G01_POSITIVE_READING_REQUIRED"),
            ({"P_length_and_segment_count": ("60;2", "mm")}, "G01_SEGMENT_COUNT_MISMATCH"),
        ):
            with self.subTest(reason=reason):
                self.table("B1", **changes)
                self.incomparable(reason)
        self.table("B1")
        table = self.tables["B1"]
        repeated = table.read_bytes().splitlines(keepends=True)[-2]
        with table.open("ab") as stream:
            stream.write(repeated)
        self.incomparable("DUPLICATE_ITEM")

    def test_form_bytes_and_manifest_bytes_use_external_pins(self):
        previous = self.args()
        table = self.tables["B1"]
        table.write_bytes(b"\xef\xbb\xbf" + table.read_bytes())
        self.incomparable("G01_FORM_PIN_MISMATCH", argv=previous)
        new_args = self.args()
        self.assertEqual(self.check(show=False, argv=new_args)[0], 0)
        self.capture("B1", id="private-resealed-new-id")
        self.incomparable("G01_MANIFEST_PIN_MISMATCH", argv=[*self.args()[:-1], new_args[-1]])

    def test_same_archive_or_reversed_selection_is_not_the_independent_b1(self):
        self.captures["B1"] = self.captures["Bwrong"]
        self.incomparable("CAPTURE_NOT_INDEPENDENT", "CAPTURE_PCB_BYTES_DIGEST_MISMATCH")
        raw = FIXTURE.raw_capture_test_double("B1")
        p = raw.selection.pair.p
        pair = replace(raw.selection.pair, p=replace(p, from_pad=p.to_pad, to_pad=p.from_pad))
        snapshot = replace(self.snapshot_for("B1", raw), pair=pair)
        self.capture("B1", raw=replace(raw, selection=replace(raw.selection, pair=pair)), snapshot=snapshot)
        self.incomparable("CAPTURE_PORTS_CONFLICT", "CAPTURE_PORT_MISMATCH")

    def test_bad_pin_and_repeated_or_unknown_arguments_do_not_echo_input(self):
        original = self.args()
        for bad in ([*original, "--show-g01-deltas-nm"], [*original, "--digest-scope", "pcb-bytes"],
                    [*original, *original[2:7]], [*original[:-1], "private-bad-pin"],
                    [*original, "--private-unknown", "private-value"]):
            code, out, err = self.check(argv=bad)
            self.assertEqual(code, 2, err)
            self.assertEqual(out, "")
            self.assertIn("INVALID_ARGUMENTS: see --help.", err)


def _journal_digest_test_double(obj):
    return sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()


def _copper_only_protocol_test_double(case, layer, net):
    """Satisfies the D01 POURED parser but contains no board, design, or editor project."""
    raw = FIXTURE.raw_capture_test_double(case, partial=True)
    region = {"id": f"{COPPER_TEST_DOUBLE}-stroke", "fill": False, "strokeWidth": 1.5,
              "path": [[-0.0, 2, "ARC", 90, 0, 3, "L", 2, 9_007_199_254_740_993]]}
    pour = replace(raw.pours[0], layer=layer, net=net)
    records = (
        ("META", "META", {"title": COPPER_TEST_DOUBLE}),
        ("POUR", pour.parent_id, {"layerId": int(layer), "netName": net}),
        ("POURED", json.dumps(["POURED", pour.parent_id]), {"pourFill": [region]}),
        ("B02_TEST_DOUBLE", COPPER_TEST_DOUBLE, {"fixture_revision": case}),
    )
    head = ("DOCHEAD", "DOCHEAD", {"docType": "PCB", "uuid": FIXTURE.PCB_UUID})
    source = "".join(json.dumps({"type": kind, "id": id_}) + "||" + json.dumps(fields) + "|\n"
                     for kind, id_, fields in (head, *records)).encode("utf-8")
    revision = _journal_digest_test_double(sorted(((kind, id_), _journal_digest_test_double(fields))
                                                  for kind, id_, fields in records))
    diagnostics = Diagnostics((
        Diagnostic(Stage.CAPTURE, "UNKNOWN_PLANE", "/pours", "No live LAYER_FILL evidence", False),
        Diagnostic(Stage.CAPTURE, "UNKNOWN_FRESHNESS", "/pours", COPPER_TEST_DOUBLE, False, (pour.id,)),
        Diagnostic(Stage.CAPTURE, "UNVERIFIED_FILL_GEOMETRY", "/pours", COPPER_TEST_DOUBLE, False, (region["id"],)),
    ))
    raw = replace(raw, revision=revision, pours=(pour,), diagnostics=diagnostics)
    raw = loads(RawBoard, dumps(raw))  # Pin the actual K02 v1 captured representation.
    pcb_pin = sha256(source).hexdigest()
    payload = json.dumps(dict(
        format="copper-witness/1", kind=raw.kind, board_id=raw.board_id, revision=raw.revision,
        editor_version=raw.editor_version, input_sha256=raw.input_sha256,
        raw_sha256=sha256(dumps(raw, indent=None).encode()).hexdigest(), pcb_uuid=FIXTURE.PCB_UUID,
        pcb_sha256=pcb_pin, units="native", scale="UNVERIFIED", axes="UNVERIFIED",
        polarity="UNVERIFIED", freshness="UNVERIFIED", coverage="UNKNOWN",
        pours=[dict(kind="POURED", id=pour.id, parent_id=pour.parent_id, layer=layer, net=net, regions=[region])],
    )).encode()
    marker = dict.fromkeys(("before", "after"), {"index_sha256": FIXTURE.digest("index"), "board_sha256": pcb_pin})
    return raw, source, payload, marker


class CopperContractTestDouble:
    """Only the K02 API handoff used here; --k04 exercises the real contract."""

    @staticmethod
    def raw_sha256(raw):
        return sha256(dumps(raw, indent=None).encode()).hexdigest()

    @staticmethod
    def loads(data):
        def pairs(items):
            if len(dict(items)) != len(items):
                raise ValueError(COPPER_TEST_DOUBLE)
            return dict(items)

        def invalid_constant(value):
            raise ValueError(COPPER_TEST_DOUBLE)

        doc = json.loads(data, object_pairs_hook=pairs, parse_constant=invalid_constant)
        return SimpleNamespace(**(doc | {"pours": tuple(SimpleNamespace(**p) for p in doc["pours"])}))

    @classmethod
    def validate_binding(cls, witness, raw, *, pcb_uuid, pcb_sha256):
        if (witness.raw_sha256, witness.pcb_uuid, witness.pcb_sha256) != (cls.raw_sha256(raw), pcb_uuid, pcb_sha256):
            raise ValueError(COPPER_TEST_DOUBLE)
        captured, = raw.pours
        attached, = witness.pours
        if (attached.id, attached.parent_id, attached.layer, attached.net) != (
                captured.id, captured.parent_id, captured.layer, captured.net):
            raise ValueError(COPPER_TEST_DOUBLE)


def _copper_error_test_double(code):
    return ContractError(Diagnostics((Diagnostic(Stage.CAPTURE, code, "/private-pours", COPPER_TEST_DOUBLE),)))


def _verify_copper_source_test_double(data, raw, *, pcb_uuid, pcb_sha256, raw_sha256, expected,
                                      require_exact_numbers=False):
    """Check the public handoff against our small journal fixture, not a PCB."""
    if require_exact_numbers is not True:
        raise ValueError(COPPER_TEST_DOUBLE)
    CopperContractTestDouble.validate_binding(expected, raw, pcb_uuid=pcb_uuid, pcb_sha256=pcb_sha256)
    if sha256(data).hexdigest() != pcb_sha256 or CopperContractTestDouble.raw_sha256(raw) != raw_sha256:
        raise ValueError(COPPER_TEST_DOUBLE)
    active, selected, found = {}, False, False
    for line in data.splitlines():
        header, _, payload = line.partition(b"||")
        header, payload = json.loads(header), payload.removesuffix(b"|")
        kind = header["type"]
        if kind == "DOCHEAD":
            row = json.loads(payload)
            selected = (row.get("docType"), row.get("uuid")) == ("PCB", pcb_uuid)
            if selected and found:
                raise ValueError(COPPER_TEST_DOUBLE)
            found |= selected
        elif selected:
            identity = kind, header["id"]
            if payload:
                active[identity] = payload
            else:
                active.pop(identity, None)
    revision = _journal_digest_test_double(sorted(
        (identity, _journal_digest_test_double(json.loads(payload))) for identity, payload in active.items()))
    attached, = expected.pours
    payload, = (value for (kind, _), value in active.items() if kind == "POURED")
    if revision != raw.revision or json.dumps(attached.regions) != json.dumps(json.loads(payload)["pourFill"]):
        raise ValueError(COPPER_TEST_DOUBLE)

    def exact_float(token):
        value = float(token)
        if Decimal(token) != Decimal(str(value)):
            raise _copper_error_test_double("COPPER_SOURCE_PRECISION_LOSS")
        return value

    json.loads(payload, parse_float=exact_float)
    return expected


class CopperHistoryTests(_G01HistoryFixture):
    def setUp(self):
        super().setUp()
        self.complete_archives = self.captures.copy()
        self.evidence, self.pcbs = {}, {}
        if REAL_K04:
            self.assertIsNotNone(MODULE._load_copper_verification(), "--k04 requires installed K02 and D01")
        else:
            self.enterContext(patch.dict(MODULE.main.__globals__, {
                "_load_copper_verification": lambda: (CopperContractTestDouble, _verify_copper_source_test_double),
            }))
        for case in CASES:
            self.copper_fixture(case)

    def copper_fixture(self, case, *, layer="2", net="GND", edit_source=lambda data: data):
        raw, data, payload, marker = _copper_only_protocol_test_double(case, layer, net)
        data = edit_source(data)
        pcb_pin = sha256(data).hexdigest()
        marker = {when: {**info, "board_sha256": pcb_pin} for when, info in marker.items()}
        attachment = json.loads(payload)
        attachment["pcb_sha256"] = pcb_pin
        self.evidence[case] = raw, data, json.dumps(attachment).encode(), marker
        path = self.root / f"{COPPER_TEST_DOUBLE}-{case}.fixture.bin"
        path.write_bytes(data)
        self.pcbs[case] = path
        self.table(case, source_sha256_before_read=pcb_pin, source_sha256_after_read=pcb_pin,
                   L2_real_fill_ids_and_check_rectangle_coverage=("missing", "", "", COPPER_TEST_DOUBLE))
        self.copper_archive(case)

    def copper_archive(self, case, edit=lambda value: value, *, attached=True, diagnostics=None):
        raw, _, payload, marker = self.evidence[case]
        self.partial(case, raw, marker_changes=marker, diagnostics=diagnostics,
                     files={MODULE.COPPER_WITNESS: edit(payload)} if attached else None)

    def copper_args(self):
        return self.args() + [
            item for role, case in zip(("b0", "wrong", "b1"), CASES, strict=True)
            for item in (f"--{role}-copper-pcb", str(self.pcbs[case]))
        ]

    def watch_original_reads(self):
        reader = MODULE.history._read_local_file
        reads = []

        def recorded(path, limit):
            if path.suffix == ".bin":
                reads.append(path)
            return reader(path, limit)

        self.enterContext(patch.object(MODULE.history, "_read_local_file", side_effect=recorded))
        return reads

    def test_three_copper_attachments_keep_unknowns_and_default_redaction(self):
        before = self.local_bytes()
        self.incomparable("CAPTURE_PARTIAL_WITNESS_UNSUPPORTED")
        code, out, err = self.check(argv=self.copper_args(), cli=REAL_K04)
        self.assertEqual(code, 2, err)
        for case in CASES:
            self.assertIn(f"{case} - CAPTURE_PARTIAL", err)
            self.assertIn(f"{case} - UNKNOWN_PLANE", err)
        self.assertEqual(err.count("MANUAL_PLANE_OBSERVATION_MISSING"), 3)
        self.assertNotIn("G01_DELTAS_UNAVAILABLE", err)
        self.deltas(out)
        self.assertEqual(self.check(show=False, argv=self.copper_args(), cli=REAL_K04), (2, "", err))
        self.assertEqual(self.local_bytes(), before)

    def test_missing_arguments_or_dependencies_fail_before_original_reads(self):
        reads = self.watch_original_reads()
        args = self.copper_args()
        for invalid in (args[:-2], args + args[-2:], args[:-1] + ["--private-copper-path"]):
            code, out, err = self.check(argv=invalid)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("INVALID_ARGUMENTS", err)
        with patch.dict(MODULE.main.__globals__, {"_load_copper_verification": lambda: None}):
            self.incomparable("G01_COPPER_VERIFICATION_REQUIRED", argv=args)
        self.assertEqual(reads, [])

    def test_public_verifier_must_expose_the_keyword_only_strict_option_before_any_original_read(self):
        reads = self.watch_original_reads()
        contract, _ = MODULE.main.__globals__["_load_copper_verification"]()

        def old_verifier(data, raw, *, pcb_uuid, pcb_sha256, raw_sha256, expected=None):
            self.fail("legacy verifier must not be called")

        def permissive_verifier(*args, **kwargs):
            self.fail("**kwargs does not advertise strict verification")

        def named_kwargs(*args, **require_exact_numbers):
            self.fail("named **kwargs does not advertise strict verification")

        def positional_verifier(data, raw, require_exact_numbers=False, **kwargs):
            self.fail("positional parameter is not the public keyword-only API")

        for wrong in (old_verifier, permissive_verifier, named_kwargs, positional_verifier):
            with patch.dict(MODULE.main.__globals__, {"_load_copper_verification": lambda: (contract, wrong)}):
                self.incomparable("G01_COPPER_VERIFICATION_REQUIRED", argv=self.copper_args())
        self.assertEqual(reads, [])

    def test_group_cannot_mix_attached_partial_with_other_archives(self):
        reads = self.watch_original_reads()
        self.copper_archive("B1", attached=False)
        self.incomparable("CAPTURE_PARTIAL_COPPER_WITNESS_REQUIRED", argv=self.copper_args())
        self.captures["B1"] = self.complete_archives["B1"]
        self.table("B1")
        self.incomparable("CAPTURE_PARTIAL_COPPER_WITNESS_REQUIRED", argv=self.copper_args())
        self.assertEqual(reads, [])

    def test_corrupted_or_forged_attachment_is_rejected_before_reading_originals(self):
        reads = self.watch_original_reads()
        for old, new, reason in (
            (b'"format":', b'"private-dup": 1, "private-dup": 2, "format":', "G01_COPPER_WITNESS_INVALID"),
            (b'"strokeWidth": 1.5', b'"strokeWidth": NaN', "G01_COPPER_WITNESS_INVALID"),
            (b'"strokeWidth": 1.5', b'"strokeWidth": 1.50000000000000001', "G01_COPPER_WITNESS_PRECISION_LOSS"),
            (json.loads(self.evidence["B1"][2])["raw_sha256"].encode(), b"0" * 64,
             "G01_COPPER_WITNESS_BINDING_MISMATCH"),
        ):
            with self.subTest(reason=reason):
                def edit(data):
                    changed = data.replace(old, new, 1)
                    self.assertNotEqual(changed, data)
                    return changed

                self.copper_archive("B1", edit)
                self.incomparable(f"copper-witness.json {reason}", argv=self.copper_args())
        self.assertEqual(reads, [])

    def test_ordinary_poured_must_belong_to_the_frozen_reference_layer_and_net(self):
        reads = self.watch_original_reads()
        for layer, net in (("1", "GND"), ("2", "private-other-net")):
            with self.subTest(layer=layer, net=net):
                self.copper_fixture("B1", layer=layer, net=net)
                self.incomparable("G01_COPPER_REFERENCE_POUR_REQUIRED", argv=self.copper_args())
        self.assertEqual(reads, [])

    def test_original_files_are_bounded_regular_private_files_and_bound_to_the_role(self):
        original = self.pcbs["B1"]
        missing = self.root / "private-nonexistent.fixture.bin"
        empty = self.root / "private-empty.fixture.bin"
        empty.touch()
        oversized = self.root / "private-oversized.fixture.bin"
        with oversized.open("wb") as handle:
            handle.truncate(MODULE.history._SOURCE_PCB_MAX + 1)
        for path in (missing, empty, oversized, self.captures["B1"] / MODULE.COPPER_WITNESS):
            self.pcbs["B1"] = path
            self.incomparable("B1 - G01_COPPER_PCB_FILE_INVALID", argv=self.copper_args())
        self.pcbs["B1"] = self.pcbs["Bwrong"]
        self.incomparable("B1 - G01_COPPER_PCB_DIGEST_MISMATCH", argv=self.copper_args())
        # A local hard link is not an independently scoped original input.
        linked = self.root / "private-hardlink.fixture.bin"
        linked.hardlink_to(original)
        self.pcbs["B1"] = linked
        self.incomparable("B1 - G01_COPPER_PCB_FILE_INVALID", argv=self.copper_args())

    def test_exact_tokens_reach_d01_without_discarding_native_integer_type_or_signed_zero(self):
        for old, new in ((b"1.5", b"1.50"), (b"-0.0", b"-0.00")):
            self.copper_archive("B1", lambda data: data.replace(old, new, 1))
            self.deltas(self.check(argv=self.copper_args())[1])
        for old, new in ((b"1.5", b"1.625"), (b"-0.0", b"0.0"), (b", 2,", b", 2.0,")):
            with self.subTest(old=old, new=new):
                self.copper_archive("B1", lambda data: data.replace(old, new, 1))
                self.incomparable("G01_COPPER_SOURCE_MISMATCH", argv=self.copper_args())

    def test_verifier_must_return_the_checked_witness_and_never_echo_a_warning(self):
        contract, _ = MODULE.main.__globals__["_load_copper_verification"]()

        class IncompatibleVerifierTestDouble(Exception):
            pass

        def error(*args, require_exact_numbers, **pins):
            self.assertIs(require_exact_numbers, True)
            raise IncompatibleVerifierTestDouble(COPPER_TEST_DOUBLE)

        def bad_function(data, raw, *, require_exact_numbers, **pins):
            self.assertIs(require_exact_numbers, True)
            warnings.warn(COPPER_TEST_DOUBLE, RuntimeWarning, stacklevel=1)
            return pins["expected"]

        for wrong in (lambda *args, require_exact_numbers, **pins: None,
                      lambda *args, require_exact_numbers, expected, **pins: copy(expected),
                      bad_function, error):
            with patch.dict(MODULE.main.__globals__, {"_load_copper_verification": lambda: (contract, wrong)}):
                self.incomparable("G01_COPPER_SOURCE_MISMATCH", argv=self.copper_args())

    def test_exact_source_controls_only_for_selected_live_poured(self):
        old_token = b'"strokeWidth": 1.5'
        lossy_token = b'"strokeWidth": 1.50000000000000001'

        def obsolete_rows(data):
            rows = data.splitlines(keepends=True)
            index = next(i for i, row in enumerate(rows) if old_token in row)
            active = rows[index]
            stale = active.replace(old_token, lossy_token)
            stale_parent = b"private-stale-test-double-parent"
            parent = FIXTURE.identity("B1", "parent").encode()
            deleted = stale.replace(parent, stale_parent)
            deletion = deleted.partition(b"||")[0] + b"||\n"
            sibling = b"".join(rows).replace(FIXTURE.PCB_UUID.encode(), b"private-other-PCB-test-double")
            sibling = sibling.replace(old_token, lossy_token).replace(b"-B1-parent", b"-sibling-parent")
            return b"".join((*rows[:index], stale, deleted, deletion, *rows[index:])) + sibling

        for test, edit in (
            ("equivalent tokens", lambda data: data.replace(old_token, b'"strokeWidth": 1.50')
             .replace(b"-0.0", b"-0.00")),
            ("overwritten, deleted, another PCB", obsolete_rows),
        ):
            with self.subTest(test=test):
                self.copper_fixture("B1", edit_source=edit)
                code, out, err = self.check(argv=self.copper_args())
                self.assertEqual(code, 2, err)
                self.assertNotIn("G01_DELTAS_UNAVAILABLE", err)
                self.deltas(out)
        self.copper_fixture("B1", edit_source=lambda data: data.replace(old_token, lossy_token))
        self.incomparable("B1 copper-witness.json G01_COPPER_SOURCE_PRECISION_LOSS", argv=self.copper_args())
        # The normal D01 witness mismatch still takes priority over precision.
        self.copper_archive("B1", lambda data: data.replace(old_token, b'"strokeWidth": 1.625'))
        err = self.incomparable("B1 copper-witness.json G01_COPPER_SOURCE_MISMATCH", argv=self.copper_args())
        self.assertNotIn("G01_COPPER_SOURCE_PRECISION_LOSS", err)

    def test_only_the_public_precision_error_gets_its_own_redacted_diagnostic(self):
        contract, _ = MODULE.main.__globals__["_load_copper_verification"]()
        for code, reported in (
            ("COPPER_SOURCE_PRECISION_LOSS", "G01_COPPER_SOURCE_PRECISION_LOSS"),
            ("COPPER_SOURCE_PRECISION_UNAVAILABLE", "G01_COPPER_SOURCE_MISMATCH"),
            ("private-other-precision-code", "G01_COPPER_SOURCE_MISMATCH"),
        ):
            with self.subTest(code=code):
                def fail(*args, require_exact_numbers, **pins):
                    self.assertIs(require_exact_numbers, True)
                    raise _copper_error_test_double(code)

                with patch.dict(MODULE.main.__globals__, {"_load_copper_verification": lambda: (contract, fail)}):
                    err = self.incomparable(f"copper-witness.json {reported}", argv=self.copper_args())
                    self.assertNotIn(f" {code}\n", err)

    def test_raw_path_and_replay_binding_cannot_be_bypassed_by_an_attachment(self):
        reads = self.watch_original_reads()
        args = self.copper_args()
        wrong_pin = args.copy()
        wrong_pin[wrong_pin.index("--b1") + 4] = "7" * 64
        self.incomparable("G01_MANIFEST_PIN_MISMATCH", argv=wrong_pin)
        raw, _, _, _ = self.evidence["B1"]
        reproduced = self.replay(raw, FIXTURE.OVERRIDES)
        edited = Diagnostics((*raw.diagnostics.items, *reproduced.items[:-1],
                              replace(reproduced.items[-1], message=COPPER_TEST_DOUBLE + "-forged")))
        self.copper_archive("B1", diagnostics=edited)
        self.incomparable("CAPTURE_DIAGNOSTICS_MISMATCH", argv=self.copper_args())
        self.assertEqual(reads, [])


if __name__ == "__main__":
    if REAL_K04:
        sys.argv.remove("--k04")
    unittest.main()
