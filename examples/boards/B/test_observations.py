"""Exercise the observation preflight using only explicit temporary synthetic CSVs."""

from contextlib import redirect_stderr, redirect_stdout
import csv
from hashlib import sha256
from io import StringIO
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).with_name("check_observations.py")
BOARDS = SCRIPT.resolve().parent.parent
MAIN = runpy.run_path(str(SCRIPT))["main"]
NOTE = "测试替身、非实测，private-note-secret"


def digest(case):
    return sha256(f"synthetic-observation-{case}".encode()).hexdigest()


def board(case, geometry=None):
    raw = {
        "case_revision": f"{case};saved-{case}",
        "local_archive_identity": f"archive-{case}",
        "stable_project_and_pcb_identity": "project-test;pcb-test",
        "editor_version": "synthetic-version",
        "time_and_environment": "synthetic-only",
        "source_sha256_before_read": digest(case),
        "source_sha256_after_read": digest(case).upper(),
        "board_outline_and_axes": ("0;0;70;10;board-lower-left;right;up", "mm"),
        "pad_size_xy": ("0.5;0.15", "mm"),
        "L1_layer_identity": "L1;layer-1",
        "L1_copper_thickness": ("1.4", "mil"),
        "D1_thickness_and_end_surfaces": ("D1;layer-d1;L1-lower;L2-inner;4", "mil"),
        "D1_Dk_and_source": "D1;3.40",
        "L1_coat_thickness_and_source": ("0.02032", "mm"),
        "L2_layer_identity_and_copper_thickness": ("L2;layer-2;0.03556", "mm"),
        "L2_reference_net_and_ground_pad": ("GND;ground-pad-test;2;2", "mm"),
        "L2_real_fill_ids_and_check_rectangle_coverage": ("continuous;fill-test|fill-2;4;4;66;6", "mm"),
    }
    w, g = {"B0": ("3", "7"), "Bwrong": ("4", "6"), "B1": ("5", "5")}[geometry or case]
    for leg, y, pin in (("P", "5.127", 1), ("N", "4.873", 2)):
        raw[f"{leg}_net"] = f"TX_{leg}"
        for port, ref, x in (("from", "J1", 5), ("to", "J2", 65)):
            raw[f"{leg}_{port}_pad_id"] = f"{ref}.{pin};pad-test-{leg}-{port}"
            raw[f"{leg}_{port}_pad_center"] = (f"{x};{y}", "mm")
        for order, (start, end) in enumerate(((5, 25), (25, 35), (35, 65)), 1):
            key = f"{leg}_s{order}"
            raw[f"{key}_primitive_id_and_endpoints"] = (f"trace-test-{key};{start};{y};{end};{y}", "mm")
            raw[f"{key}_width"] = (w if order == 2 else "5", "mil")
            raw[f"{key}_lock"] = "unlocked" if order == 2 else "locked"
        raw[f"{leg}_length_and_segment_count"] = ("60;3", "mm")
    for order in (1, 2, 3):
        raw[f"s{order}_gap"] = (g if order == 2 else "5", "mil")
    return raw


def control(case, medium=None):
    details = {
        "case_variant": case,
        "base_revision_and_source_digest": f"B0;{digest('B0')}",
        "whole_path_model_blocked_or_supported": "blocked",
    }
    common = board(case, "B0")
    if case == "C-no-room":
        common = board("B0")
        details.update(
            changed_input_and_provenance="width-cap-only;limits-only",
            width_cap_for_no_room=("0.290", "mm"),
            diagnostic_code_and_field_path="INFEASIBLE;TOTAL_WIDTH_EXCEEDED;/max_total_width_nm",
            whole_path_model_blocked_or_supported="supported",
        )
    elif case == "C-missing-thickness":
        medium = medium or "native"
        if medium == "independent-input":
            common = board("B0")
        else:
            common["D1_thickness_and_end_surfaces"] = ("missing", "", "", NOTE)
        details.update(
            changed_input_and_provenance=f"remove-layer-thickness;{medium}",
            dielectric_thickness_field_and_source="D1;/layers/1/thickness;absent",
            diagnostic_code_and_field_path="INSUFFICIENT;MISSING_THICKNESS;/layers/1/thickness",
        )
    elif case == "C-t-branch":
        details.update(
            changed_input_and_provenance="add-t-branch;native",
            branch_primitive_id_net_layer_and_ends=("stub-test;TX_P;L1;25;5.127;25;6.5;0.127", "mm"),
            branch_junction_coordinates=("25;5.127", "mm"),
            diagnostic_code_and_field_path="INSUFFICIENT;BRANCH;/lines/0",
        )
    else:
        common["L2_real_fill_ids_and_check_rectangle_coverage"] = ("interrupted;fill-test;4;4;66;6", "mm")
        details.update(
            changed_input_and_provenance="add-hole-to-known-fill;native",
            slot_parent_fill_id_and_net="fill-test;GND",
            slot_hole_bounds_and_check_rectangle=("29.9;3.75;30.1;6.25;4;4;66;6", "mm"),
            diagnostic_code_and_field_path="INSUFFICIENT;PLANE_GAP;/pours/0/fills",
        )
    return common, details


class PreflightTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="synthetic-b02-observations-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def path(self, name):
        return self.directory / f"{name} private-path-secret.csv"

    def write(self, name, values, template="B"):
        path = self.path(name)
        with (BOARDS / template / "manual-observation.v1.csv").open(encoding="utf-8", newline="") as stream:
            head, *rows = csv.reader(stream)
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(head)
            for item, *blank in rows:
                value = values.get(item)
                if value is None:
                    cells = blank
                elif isinstance(value, tuple) and len(value) == 4:
                    cells = value
                else:
                    raw, unit = value if isinstance(value, tuple) else (value, "")
                    cells = ("observed", raw, unit, NOTE)
                writer.writerow((item, *cells))
        return path

    def invoke(self, *argv):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = MAIN(list(map(str, argv)))
        result = stdout.getvalue() + stderr.getvalue()
        self.assertNotIn("private-", result)
        self.assertNotIn("project-test", result)
        self.assertNotIn("archive-B", result)
        self.assertNotIn(digest("B0"), result)
        return code, result

    def run_b(self):
        return self.invoke("b", "--b0", self.path("B0"), "--wrong", self.path("Bwrong"), "--b1", self.path("B1"))

    def write_b(self, **revisions):
        for case in ("B0", "Bwrong", "B1"):
            self.write(case, revisions.get(case, board(case)))

    def run_c(self, case, common, detail):
        self.write("B0", board("B0"))
        self.write("detail", detail, "C")
        extra = ("--common", self.write("common", common)) if common is not None else ()
        return self.invoke("c", case, "--b0", self.path("B0"), "--detail", self.path("detail"), *extra)

    def assert_review(self, result):
        self.assertEqual(result[0], 0, result[1])
        self.assertTrue(result[1].startswith("REVIEW_REQUIRED:"), result[1])

    def assert_blocked(self, result, *issues):
        self.assertEqual(result[0], 2, result[1])
        self.assertIn("PRECHECK_BLOCKED:", result[1])
        self.assertNotIn("REVIEW_REQUIRED:", result[1])
        for issue in issues:
            self.assertIn(issue, result[1])

    def test_b_three_independent_revisions_are_only_ready_for_review(self):
        self.write_b()
        before = {path: path.read_bytes() for path in self.directory.iterdir()}
        self.assert_review(self.run_b())
        self.assertEqual({path: path.read_bytes() for path in self.directory.iterdir()}, before)

    def test_swapping_the_middle_widths_or_gap_does_not_pass_as_a_repair(self):
        self.write_b(B1=board("B1", "Bwrong"), Bwrong=board("Bwrong", "B1"))
        result = self.run_b()
        self.assert_blocked(result)
        for case in ("Bwrong", "B1"):
            for item in ("P_s2_width", "N_s2_width", "s2_gap"):
                self.assertRegex(result[1], rf"(?m)^{case}:\d+ {item} FROZEN_VALUE_CONFLICT$")

    def test_directed_ports_legs_count_and_locks(self):
        b1 = board("B1")
        b1["P_from_pad_id"], b1["P_to_pad_id"] = b1["P_to_pad_id"], b1["P_from_pad_id"]
        b1["N_net"] = "TX_P"
        b1["N_s1_lock"] = "unlocked"
        b1["P_s3_width"] = ("4", "mil")
        b1["N_length_and_segment_count"] = ("60;4", "mm")
        self.write_b(B1=b1)
        self.assert_blocked(self.run_b(), "P_from_pad_id FROZEN_VALUE_CONFLICT", "N_net FROZEN_VALUE_CONFLICT",
                            "N_s1_lock FROZEN_VALUE_CONFLICT", "P_s3_width FROZEN_VALUE_CONFLICT",
                            "N_length_and_segment_count FROZEN_VALUE_CONFLICT")

    def test_exact_lengths_and_nonfinite_or_bad_units(self):
        for invalid in (("NaN", "mm"), ("Infinity", "mil"), ("1e-1", "mm"), ("0.127", "cm"), ("5", ""),
                        ("5", "mm"), ("0.1270000000000000000000001", "mm")):
            with self.subTest(value=invalid):
                b1 = board("B1")
                b1["P_s2_width"] = invalid
                self.write_b(B1=b1)
                self.assert_blocked(self.run_b(), "P_s2_width ")

    def test_coordinate_and_length_tolerance_boundaries_and_mil(self):
        b1 = board("B1")
        b1["P_from_pad_center"] = ("5.001;5.127", "mm")
        b1["N_from_pad_center"] = ("196.8504;191.8504", "mil")
        b1["P_length_and_segment_count"] = ("60.100;3", "mm")
        self.write_b(B1=b1)
        self.assert_review(self.run_b())
        b1["P_from_pad_center"] = ("5.0010001;5.127", "mm")
        b1["P_length_and_segment_count"] = ("60.1000001;3", "mm")
        self.write_b(B1=b1)
        self.assert_blocked(self.run_b(), "P_from_pad_center FROZEN_VALUE_CONFLICT",
                            "P_length_and_segment_count FROZEN_VALUE_CONFLICT")

    def test_hash_changes_reuses_and_a_different_board_are_all_reported(self):
        b1 = board("B1")
        b1.update(case_revision="B1;saved-Bwrong", local_archive_identity="archive-Bwrong",
                  stable_project_and_pcb_identity="project-test;different-pcb",
                  source_sha256_before_read=digest("Bwrong"))
        self.write_b(B1=b1)
        self.assert_blocked(self.run_b(), "case_revision INDEPENDENT_REVISION_REQUIRED",
                            "local_archive_identity INDEPENDENT_REVISION_REQUIRED",
                            "source_sha256_before_read INDEPENDENT_REVISION_REQUIRED",
                            "source_sha256_after_read SOURCE_CHANGED_DURING_READ",
                            "stable_project_and_pcb_identity BOARD_IDENTITY_CONFLICT")

    def test_b_three_revisions_must_use_the_same_editor_version(self):
        self.write_b(B1={**board("B1"), "editor_version": "unrelated-version"})
        self.assert_blocked(self.run_b(), "editor_version EDITOR_VERSION_CONFLICT")

    def test_unfilled_and_deliberately_missing_records_are_not_accepted(self):
        b1 = board("B1")
        b1.update(P_net=None, N_net=("missing", "", "", NOTE), s1_gap=("missing", "1", "mil", ""))
        self.write_b(B1=b1)
        self.assert_blocked(self.run_b(), "P_net UNFILLED", "N_net REQUIRED_OBSERVATION_MISSING",
                            "s1_gap MISSING_REASON_REQUIRED", "s1_gap MISSING_WITH_VALUE")

    def test_malformed_duplicated_extra_and_missing_csv_entries_are_redacted(self):
        self.write_b()
        path = self.path("B1")
        rows = path.read_text(encoding="utf-8-sig").splitlines()
        removed = next(i for i, row in enumerate(rows) if row.startswith("P_net,"))
        del rows[removed]
        rows += [rows[1], "private-unknown-item,observed,x,,x", 'invalid"bare,observed,x,,x',
                 '"truncated,private-note', "N_net,observed,TX_N", ""]
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        self.assert_blocked(self.run_b(), "case_revision DUPLICATE_ITEM", "- UNEXPECTED_ITEM",
                            f"B1:{len(rows) - 3} - MALFORMED_CSV", "N_net COLUMN_COUNT", "P_net ITEM_MISSING")

    def test_bad_header_invalid_utf8_file_and_private_cli_argument(self):
        self.write_b()
        self.path("B0").write_text("item,extra,raw_value,raw_unit,evidence_or_missing_reason\n", encoding="utf-8")
        self.path("B1").write_bytes(b"\xff\xfe")
        self.assert_blocked(self.run_b(), "B0:1 - HEADER_MISMATCH", "B1 - UNREADABLE_UTF8_FILE")
        observation = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT), "b", "--b0", str(self.path("B0")),
             "--wrong", str(self.path("Bwrong")), "--b1", str(self.path("B1")), "--private-extra"],
            capture_output=True, check=False,
        )
        self.assertEqual(observation.returncode, 2)
        self.assertIn(b"INVALID_ARGUMENTS", observation.stderr)
        self.assertNotIn(b"private-", observation.stdout + observation.stderr)

    def test_c_all_four_variants_plus_explicit_missing_thickness_fallback(self):
        for case, medium in (
            ("C-no-room", None), ("C-missing-thickness", "native"), ("C-missing-thickness", "independent-input"),
            ("C-t-branch", None), ("C-plane-slot", None),
        ):
            with self.subTest(case=case, medium=medium):
                self.assert_review(self.run_c(case, *control(case, medium)))

    def test_c_same_source_reuses_b0_instead_of_accepting_remapped_identities(self):
        for case, medium in (("C-no-room", None), ("C-missing-thickness", "independent-input")):
            common, details = control(case, medium)
            with self.subTest(case=case):
                self.assert_review(self.run_c(case, None, details))
            for key, edited in (
                ("L1_layer_identity", "L1;replaced-layer"),
                ("P_from_pad_id", "J1.1;replaced-pad"),
                ("P_s1_primitive_id_and_endpoints", ("replaced-line;5;5.127;25;5.127", "mm")),
                ("L2_real_fill_ids_and_check_rectangle_coverage", ("continuous;replaced-fill;4;4;66;6", "mm")),
            ):
                with self.subTest(case=case, key=key):
                    self.assert_blocked(self.run_c(case, {**common, key: edited}, details),
                                        "C-common - B0_TABLE_BYTES_REQUIRED")

    def test_c_native_distinct_revision_requires_its_own_table_but_may_rebuild_ids(self):
        case = "C-plane-slot"
        common, details = control(case)
        self.assert_blocked(self.run_c(case, None, details), "C-common - NATIVE_COMMON_TABLE_REQUIRED")
        common.update(
            L1_layer_identity="L1;new-layer",
            P_from_pad_id="J1.1;new-pad",
            P_s1_primitive_id_and_endpoints=("new-line;5;5.127;25;5.127", "mm"),
            L2_real_fill_ids_and_check_rectangle_coverage=("interrupted;new-fill;4;4;66;6", "mm"),
        )
        details["slot_parent_fill_id_and_net"] = "new-fill;GND"
        self.assert_review(self.run_c(case, common, details))

    def test_c_no_room_must_not_pretend_to_be_a_blocked_path_or_other_board(self):
        case = "C-no-room"
        common, details = control(case)
        common["source_sha256_before_read"] = common["source_sha256_after_read"] = digest("wrong-source")
        details.update(width_cap_for_no_room=("0.381", "mm"),
                       whole_path_model_blocked_or_supported="blocked",
                       diagnostic_code_and_field_path="INSUFFICIENT;MISSING_THICKNESS;/layers/1/thickness",
                       branch_junction_coordinates=("25;5.127", "mm"))
        self.assert_blocked(self.run_c(case, common, details), "C-common - B0_TABLE_BYTES_REQUIRED",
                            "width_cap_for_no_room NO_ROOM_NOT_PROVEN",
                            "whole_path_model_blocked_or_supported FROZEN_VALUE_CONFLICT",
                            "diagnostic_code_and_field_path DIAGNOSTIC_PATH_CONFLICT",
                            "branch_junction_coordinates NOT_APPLICABLE_MUST_BE_BLANK")

    def test_c_no_room_requires_exact_millimeters_not_a_rounded_mil_equivalent(self):
        case = "C-no-room"
        _, details = control(case)
        details["width_cap_for_no_room"] = ("11.4173228346456693", "mil")
        self.assert_blocked(self.run_c(case, None, details), "width_cap_for_no_room VALUE_OR_UNIT_FORMAT")
        details["width_cap_for_no_room"] = ("0.2900000000000001", "mm")
        self.assert_blocked(self.run_c(case, None, details), "width_cap_for_no_room FROZEN_VALUE_CONFLICT")

    def test_c_missing_cannot_be_satisfied_with_zero_or_an_unrelated_field(self):
        case = "C-missing-thickness"
        common, details = control(case)
        common["D1_thickness_and_end_surfaces"] = ("D1;layer-d1;L1-lower;L2-inner;0", "mm")
        details["dielectric_thickness_field_and_source"] = "D1;/layers/0/thickness;absent"
        self.assert_blocked(self.run_c(case, common, details), "D1_thickness_and_end_surfaces EXPECTED_MISSING",
                            "dielectric_thickness_field_and_source THICKNESS_PATH_CONFLICT")

    def test_c_t_stub_cannot_reuse_through_trace_or_miss_its_joint(self):
        case = "C-t-branch"
        common, details = control(case)
        details["branch_primitive_id_net_layer_and_ends"] = ("trace-test-P_s1;TX_P;L1;25;5.125;25;6.5;0.127", "mm")
        self.assert_blocked(self.run_c(case, common, details), "branch_primitive_id_net_layer_and_ends REUSED_ID",
                            "branch_junction_coordinates BRANCH_JUNCTION_CONFLICT")

    def test_c_slot_requires_known_fill_and_crosses_the_declared_band(self):
        case = "C-plane-slot"
        common, details = control(case)
        common["L2_real_fill_ids_and_check_rectangle_coverage"] = ("unknown;fill-2;4;4;66;6", "mm")
        details["slot_hole_bounds_and_check_rectangle"] = ("29.9;4.001;30.1;5.999;4;4;66;6", "mm")
        details["diagnostic_code_and_field_path"] = "INSUFFICIENT;UNKNOWN_PLANE;/pours/0/fills"
        self.assert_blocked(self.run_c(case, common, details),
                            "L2_real_fill_ids_and_check_rectangle_coverage FROZEN_VALUE_CONFLICT",
                            "slot_parent_fill_id_and_net SLOT_FILL_ID_CONFLICT",
                            "slot_hole_bounds_and_check_rectangle SLOT_CHECK_RECT_CONFLICT",
                            "diagnostic_code_and_field_path FROZEN_VALUE_CONFLICT")

    def test_tampered_frozen_design_or_template_blocks_preflight(self):
        self.write_b()
        filenames = ("design.v1.json", "manual-observation.v1.csv")
        for board_label in ("B", "C"):
            (self.directory / board_label).mkdir()
            for filename in filenames:
                target = self.directory / board_label / filename
                target.write_bytes((BOARDS / board_label / filename).read_bytes())
        with patch.dict(MAIN.__globals__, BOARDS=self.directory):
            self.assert_review(self.run_b())
            for filename in filenames:
                with self.subTest(filename=filename):
                    target = self.directory / "B" / filename
                    data = target.read_bytes()
                    target.write_bytes(data + b"\n")
                    self.assert_blocked(self.run_b(), "unreadable or changed bundled design/template")
                    target.write_bytes(data)


if __name__ == "__main__":
    unittest.main()
