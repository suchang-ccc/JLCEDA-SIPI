"""Offline G01 evidence regressions; only named, temporary B protocol stand-ins."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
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

from jlceda_sipi.contracts import Diagnostic, Diagnostics, RawLayer, Stage, dumps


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


class G01HistoryTests(FIXTURE._HistoryFixture):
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

    def partial(self, case, raw=None, *, diagnostics=None, files=None, overrides=FIXTURE.OVERRIDES):
        raw = raw or FIXTURE.raw_capture_test_double(case, partial=True)
        if diagnostics is None:
            result = self.replay(raw, overrides)
            self.assertIsInstance(result, Diagnostics)
            diagnostics = Diagnostics(tuple(dict.fromkeys((*raw.diagnostics.items, *result.items))))
        self.capture(case, raw=raw, partial=True, diagnostics=diagnostics,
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


if __name__ == "__main__":
    if REAL_K04:
        sys.argv.remove("--k04")
    unittest.main()
