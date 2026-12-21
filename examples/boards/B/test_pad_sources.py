"""Synthetic B02 plumbing tests; no native PCB bytes or source verifier here."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jlceda_sipi.contracts import Diagnostic, Diagnostics, Stage


history = SimpleNamespace(**run_path(str(Path(__file__).with_name("test_capture_history.py"))))
SLOTS = ("P_from", "P_to", "N_from", "N_to")
API_FIXTURE = ((196.9, 201.9), (2559.1, 201.9), (196.9, 191.9), (2559.1, 191.9))
SAVED_FIXTURE = (("196.87", "201.87"), ("2559.08", "201.87"), ("196.87", "191.87"), ("2559.08", "191.87"))
FIXTURE_TAG = "private-noncontract-pad-source-test-double"


def grid_raw_test_double(case, *, partial=False):
    raw = history.raw_capture_test_double(case, partial=partial)
    centers = dict(zip(
        (history.PAIR.p.from_pad, history.PAIR.p.to_pad, history.PAIR.n.from_pad, history.PAIR.n.to_pad),
        API_FIXTURE, strict=True,
    ))
    return replace(raw, pads=tuple(replace(pad, center=centers[pad.endpoint]) for pad in raw.pads))


def pin(path):
    return sha256(path.read_bytes()).hexdigest()


class K04InspectionTestDoubleFailure(Exception):
    """Only a test double for K04's exception channel."""

    def __init__(self):
        self.diagnostics = Diagnostics((
            Diagnostic(Stage.CAPTURE, "INVALID_PAD_CENTER_SOURCE", "/private-path", FIXTURE_TAG,
                       primitive_ids=("private-component-id",)),
            Diagnostic(Stage.CAPTURE, "PRIVATE_DO_NOT_ECHO_CODE", "/private-other-path", FIXTURE_TAG),
        ))
        super().__init__(FIXTURE_TAG)


class PadSourceTests(history._HistoryFixture):
    def setUp(self):
        super().setUp()
        self.pcbs, self.witnesses, self.test_double_bytes = {}, {}, {}
        self.inspected, self.bound = [], []
        self.reject_binding = None
        self.k04_ignores_expected_test_double = False
        self.k04_fails_test_double = False
        for case in history.CASES:
            path = self.root / f"private-opaque-{case}.bin"
            # Same byte sequence as the old synthetic history's marker pin.
            # This is deliberately not an EPCB2 payload.
            path.write_bytes(f"{history.TEST_DOUBLE}:pcb-bytes-{case}".encode())
            self.pcbs[case] = path
            self.witnesses[case] = self.root / f"private-witness-{case}.json"
            self.seal_witness_test_double(case)

    def capture(self, case, *, raw=None, partial=False, **settings):
        super().capture(case, raw=raw or grid_raw_test_double(case, partial=partial), partial=partial, **settings)

    def seal_witness_test_double(self, case, *, saved=SAVED_FIXTURE, edit=None):
        raw = grid_raw_test_double(case)
        rows = []
        for slot, api, candidate in zip(SLOTS, API_FIXTURE, saved, strict=True):
            side, port = slot.lower().split("_")
            selected = getattr(raw.selection.pair, side)
            endpoint = getattr(selected, f"{port}_pad")
            pad = next(pad for pad in raw.pads if pad.endpoint == endpoint)
            rows.append(dict(role=f"{side}.{port}_pad", endpoint=endpoint, id=pad.id, net=pad.net, layer="1",
                             api_center_mil=tuple(map(str, api)), saved_center_mil=candidate))
        fixture = dict(test_double=FIXTURE_TAG, case=case, pads=rows)
        if edit is not None:
            edit(fixture)
        data = json.dumps(fixture, ensure_ascii=False).encode()
        self.test_double_bytes[case] = data
        self.witnesses[case].write_bytes(data)

    def inspect_k04_test_double(self, *, capture, manifest_sha256, pcb_input, expected):
        actual = (capture, manifest_sha256, pcb_input.read(), expected)
        self.inspected.append(actual)
        case = next(case for case in history.CASES if self.captures[case].resolve() == capture)
        self.assertEqual(actual, self.expected_k04_args(case))
        self.assertFalse(pcb_input.isatty())
        original = self.test_double_bytes[case]
        if self.k04_fails_test_double or (
            not self.k04_ignores_expected_test_double and expected.read_bytes() != original
        ):
            raise K04InspectionTestDoubleFailure()
        return original

    def expected_k04_args(self, case):
        capture = self.captures[case].resolve()
        return capture, pin(capture / "manifest.json"), self.pcbs[case].read_bytes(), self.witnesses[case].resolve()

    @staticmethod
    def loads_pad_fixture(data):
        return json.loads(data, object_hook=lambda document: SimpleNamespace(**document))

    def validate_binding_k02_test_double(self, witness, raw, *, pcb_uuid, pcb_sha256):
        self.bound.append((witness.case, raw.revision, pcb_uuid, pcb_sha256))
        if witness.case == self.reject_binding:
            raise ValueError(FIXTURE_TAG)

    def sources(self, **changes):
        return [
            item for role, case in zip(history.ROLES, history.CASES, strict=True)
            for item in (f"--{role}-pad-source", *changes.get(case, (
                pin(self.tables[case]), pin(self.captures[case] / "manifest.json"),
                str(self.pcbs[case]), str(self.witnesses[case]),
            )))
        ]

    def execute(self, source_args, *, show=True, available=True):
        stdout, stderr = StringIO(), StringIO()
        contract_test_double = SimpleNamespace(loads=self.loads_pad_fixture,
                                               validate_binding=self.validate_binding_k02_test_double)
        with (redirect_stdout(stdout), redirect_stderr(stderr),
              patch.dict(history.MAIN.__globals__, _load_replay=lambda: history.normalization_test_double,
                         _load_pad_inspection=lambda: (self.inspect_k04_test_double, contract_test_double)
                         if available else None)):
            try:
                code = history.MAIN([*self.args(), *source_args, *(["--show-pad-deltas-nm"] if show else [])])
            except SystemExit as exc:
                code = exc.code
        out, err = stdout.getvalue(), stderr.getvalue()
        self.assert_redacted(out + err)
        for case in history.CASES:
            self.assertNotIn(pin(self.tables[case]), out + err)
            self.assertNotIn(pin(self.captures[case] / "manifest.json"), out + err)
        for value in ("PRIVATE_DO_NOT_ECHO_CODE", "J1.1", "TX_P", "201.9", "196.87", str(self.root)):
            self.assertNotIn(value, out + err)
        self.assertEqual(code, 2, out + err)
        return out, err

    def reason(self, err, case, item, code):
        self.assertTrue(any(line.split(":", 1)[0] == case and line.endswith(f" {item} {code}")
                            for line in err.splitlines()), err)

    def test_all_three_pins_streams_bindings_and_no_default_numeric_output(self):
        before = self.local_bytes()
        out, err = self.execute(self.sources(), show=False)
        self.assertEqual(out, "")
        self.assertIn("CAPTURE_HISTORY_BLOCKED", err)
        self.assertEqual(self.inspected, [self.expected_k04_args(case) for case in history.CASES])
        self.assertEqual(self.bound, [(case, history.digest(f"logic-{case}"), history.PCB_UUID, pin(self.pcbs[case]))
                                     for case in history.CASES])
        self.assertEqual(self.local_bytes(), before)

    def test_unknown_plane_partial_and_existing_api_overlimit_survive_explicit_full_table(self):
        self.capture("B1", partial=True)
        self.table("B1", L2_real_fill_ids_and_check_rectangle_coverage=("missing", "", "", FIXTURE_TAG))
        before = self.local_bytes()
        out, err = self.execute(self.sources())
        self.assertEqual([line.split()[:3] for line in out.splitlines()],
                         [["PAD_DELTA_NM", case, slot] for case in history.CASES for slot in SLOTS])
        self.assertIn("PAD_DELTA_NM B1 P_from api_minus_manual=(+1260,+1260) "
                      "saved_minus_manual=(+498,+498) saved_minus_api=(-762,-762)", out)
        self.reason(err, "B1", "P_from_pad_center", "CAPTURE_PAD_CENTER_MISMATCH")
        self.assertIn("B1 - CAPTURE_PARTIAL", err)
        self.assertIn("B1 - UNKNOWN_PLANE", err)
        self.assertIn("MANUAL_PLANE_OBSERVATION_MISSING", err)
        self.assertNotIn("REVIEW_REQUIRED", out + err)
        self.assertNotIn("RAW_CORRESPONDENCE_ONLY", out + err)
        self.assertEqual(self.local_bytes(), before)

    def test_exact_signed_boundary_and_tiny_excess_in_candidate_minus_manual(self):
        for coordinate, delta, mismatch in (("4.999498", "+1000", False),
                                            ("4.9994979999999999", "+1000.0000000001", True)):
            with self.subTest(coordinate=coordinate):
                self.table("B1", P_from_pad_center=(coordinate + ";5.127", "mm"))
                out, err = self.execute(self.sources())
                self.assertIn(f"saved_minus_manual=({delta},+498)", out)
                self.assertEqual("P_from_pad_center CAPTURE_SAVED_PAD_CENTER_MISMATCH" in err, mismatch, err)
                self.reason(err, "B1", "P_from_pad_center", "CAPTURE_PAD_CENTER_MISMATCH")

        self.table("B1", P_from_pad_center=("5.000498;5.127498", "mm"))
        self.assertIn("saved_minus_manual=(+0,+0)", self.execute(self.sources())[0])

    def test_saved_candidate_compares_directly_with_frozen_design_and_api(self):
        # Manual and API can each be within 1 um of a candidate that is
        # itself outside the frozen design, and vice versa for the API.
        for x, manual, comparison in (("196.894", "5.0005", "saved_minus_manual=(+607.6,+498)"),
                                       ("196.851", "5", "saved_minus_api=(-1244.6,-762)")):
            with self.subTest(x=x):
                self.table("B1", P_from_pad_center=(manual + ";5.127", "mm"))
                self.seal_witness_test_double("B1", saved=((x, "201.87"), *SAVED_FIXTURE[1:]))
                out, err = self.execute(self.sources())
                self.assertIn(comparison, out)
                self.reason(err, "B1", "P_from_pad_center", "CAPTURE_SAVED_PAD_CENTER_MISMATCH")

    def test_pinned_manual_pad_geometry_failure_remains_visible_and_diagnosable(self):
        self.table("B1", P_from_pad_center=("5.0015;5.127", "mm"))
        out, err = self.execute(self.sources())
        self.assertIn("PAD_DELTA_NM B1 P_from api_minus_manual=(-240,+1260)", out)
        self.reason(err, "B1", "P_from_pad_center", "FROZEN_VALUE_CONFLICT")
        self.reason(err, "B1", "P_from_pad_center", "CAPTURE_SAVED_PAD_CENTER_MISMATCH")

    def test_same_table_values_with_different_bytes_need_a_new_independent_pin(self):
        arguments = self.sources()
        table = self.tables["B1"]
        table.write_bytes(b"\xef\xbb\xbf" + table.read_bytes())
        out, err = self.execute(arguments)
        self.assertEqual(out, "")
        self.assertIn("B1 - PAD_SOURCE_FORM_PIN_MISMATCH", err)
        self.assertEqual(self.inspected, [])
        # The BOM is legal and the actual pin is to those complete bytes.
        self.assertIn("PAD_DELTA_NM B1 ", self.execute(self.sources())[0])

    def test_resealed_manifest_needs_a_new_independent_pin(self):
        arguments = self.sources()
        self.capture("B1", files={"inputs/overrides.json": history.OVERRIDES + b"\n"})
        out, err = self.execute(arguments)
        self.assertEqual(out, "")
        self.assertIn("B1 - PAD_SOURCE_MANIFEST_PIN_MISMATCH", err)
        self.assertEqual(self.inspected, [])

    def test_swapped_capture_source_and_witness_inputs_fail_without_partial_table(self):
        self.captures["B1"], self.captures["Bwrong"] = self.captures["Bwrong"], self.captures["B1"]
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.assertIn("CAPTURE_PCB_BYTES_DIGEST_MISMATCH", err)
        self.assertEqual(self.inspected, [])
        self.captures["B1"], self.captures["Bwrong"] = self.captures["Bwrong"], self.captures["B1"]
        args = self.sources()
        for arg, reason in ((-2, "PAD_SOURCE_PCB_BYTES_MISMATCH"), (-1, "PAD_SOURCE_INSPECTION_FAILED")):
            with self.subTest(reason=reason):
                changed = args.copy()
                changed[arg] = str(self.pcbs["Bwrong"] if arg == -2 else self.witnesses["Bwrong"])
                out, err = self.execute(changed)
                self.assertEqual(out, "")
                self.assertIn(reason, err)

    def test_wrong_revision_width_or_reversed_direction_is_not_source_ready(self):
        self.capture("B1", raw=history.raw_capture_test_double("B1", geometry="Bwrong"))
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.assertIn("CAPTURE_WIDTH_MISMATCH", err)
        self.assertEqual(self.inspected, [])
        raw = grid_raw_test_double("B1")
        p = replace(raw.selection.pair.p, from_pad=raw.selection.pair.p.to_pad, to_pad=raw.selection.pair.p.from_pad)
        self.capture("B1", raw=replace(raw, selection=replace(raw.selection, pair=replace(raw.selection.pair, p=p))))
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.assertIn("CAPTURE_PORTS_CONFLICT", err)
        self.assertEqual(self.inspected, [])

    def test_incomplete_route_cannot_hide_wrong_revision_width_and_emit_deltas(self):
        raw = grid_raw_test_double("B1", partial=True)
        lines = tuple(replace(line, width=4) if line.id.endswith("-s2") else line for line in raw.lines
                      if line.id != history.identity("B1", "trace-P-s3"))
        self.assertEqual(len(lines), 5)
        self.capture("B1", raw=replace(raw, lines=lines), partial=True)
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.assertIn("B1 - CAPTURE_ROUTE_SHAPE_MISMATCH", err)
        self.assertIn("B1 - UNKNOWN_PLANE", err)
        self.assertEqual(self.inspected, [])

    def test_route_identity_cannot_be_assumed_when_geometry_reconstruction_fails(self):
        pair_routes = history.MAIN.__globals__["pair_routes"]

        def failed_b1_pairing_test_double(raw):
            if raw.revision == history.digest("logic-B1"):
                raise ValueError(FIXTURE_TAG)
            return pair_routes(raw)

        with patch.dict(history.MAIN.__globals__, pair_routes=failed_b1_pairing_test_double):
            out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.assertIn("B1 - CAPTURE_GEOMETRY_UNREADABLE", err)
        self.assertEqual(self.inspected, [])

    def test_missing_workflow_or_missing_sources_do_not_backfill(self):
        out, err = self.execute(self.sources(), available=False)
        self.assertEqual(out, "")
        self.assertIn("PAD_SOURCE_INSPECTION_REQUIRED", err)
        self.witnesses["B1"].unlink()
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.assertIn("B1 - PAD_SOURCE_WITNESS_FILE_INVALID", err)

    def test_pinned_table_with_missing_pad_center_does_not_show_partial_table(self):
        self.table("B1", P_from_pad_center=("missing", "", "", FIXTURE_TAG))
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.reason(err, "B1", "P_from_pad_center", "REQUIRED_OBSERVATION_MISSING")
        self.assertEqual(self.inspected, [])

    def test_missing_witness_has_no_raw_only_notice_in_source_mode_but_legacy_keeps_it(self):
        self.capture("B1", raw=history.raw_capture_test_double("B1", partial=True), partial=True)
        self.witnesses["B1"].unlink()
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.assertIn("B1 - PAD_SOURCE_WITNESS_FILE_INVALID", err)
        self.assertIn("B1 - UNKNOWN_PLANE", err)
        self.assertNotIn("RAW_CORRESPONDENCE_ONLY", out + err)

        out, err = self.execute([], show=False)
        self.assertEqual(out, "")
        self.assertIn("B1 - RAW_CORRESPONDENCE_ONLY", err)
        self.assertIn("B1 - UNKNOWN_PLANE", err)

    def test_k04_is_mandatory_and_replay_exceptions_are_redacted(self):
        self.k04_fails_test_double = True
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.assertIn("PAD_SOURCE_INSPECTION_FAILED", err)
        self.assertIn("INVALID_PAD_CENTER_SOURCE", err)
        self.assertEqual(self.bound, [])

    def test_k02_must_bind_same_raw_and_unchanged_expected_witness(self):
        self.reject_binding = "B1"
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.assertIn("B1 - PAD_SOURCE_INSPECTION_FAILED", err)
        self.reject_binding = None
        self.k04_ignores_expected_test_double = True
        changed = json.loads(self.witnesses["B1"].read_bytes())
        changed["pads"][0]["saved_center_mil"][0] = "196.8701"
        self.witnesses["B1"].write_bytes(json.dumps(changed).encode())
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.assertIn("B1 - PAD_SOURCE_INSPECTION_FAILED", err)

    def test_form_pad_identity_is_required_even_after_k04_and_k02_respond(self):
        self.seal_witness_test_double("B1", edit=lambda note: note["pads"][0].update(id="private-retargeted"))
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.reason(err, "B1", "P_from_pad_id", "CAPTURE_PORT_MISMATCH")

    def test_local_limits_and_hardlinks_stop_before_content_is_used(self):
        alias = self.root / "private-witness-alias.json"
        os.link(self.witnesses["B1"], alias)
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.assertIn("B1 - PAD_SOURCE_WITNESS_FILE_INVALID", err)
        alias.unlink()
        with self.witnesses["B1"].open("wb") as stream:
            stream.truncate(64 * 1024 + 1)
        out, err = self.execute(self.sources())
        self.assertEqual(out, "")
        self.assertIn("B1 - PAD_SOURCE_WITNESS_FILE_INVALID", err)
        args = self.sources()
        args[-2] = r"\\private-share\example\pcb.epcb2"
        out, err = self.execute(args)
        self.assertEqual(out, "")
        self.assertIn("B1 - PAD_SOURCE_PCB_FILE_INVALID", err)

    def test_arguments_must_be_complete_nonrepeated_and_not_echoed(self):
        args = self.sources()
        for supplied in ([], args[:-5], args[:-1], args + args[-5:],
                         args + ["--b1-form", str(self.tables["B1"])],
                         args + ["--b1-capture", str(self.captures["B1"])],
                         [args[0], FIXTURE_TAG, *args[2:]]):
            with self.subTest(argument_count=len(supplied)):
                out, err = self.execute(supplied)
                self.assertEqual(out, "")
                self.assertIn("INVALID_ARGUMENTS", err)
        self.assertEqual(self.inspected, [])


if __name__ == "__main__":
    unittest.main()
