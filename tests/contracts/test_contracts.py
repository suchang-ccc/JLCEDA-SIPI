from copy import deepcopy
from dataclasses import FrozenInstanceError
from decimal import Inexact, localcontext
import json
from math import dist
from pathlib import Path

from jsonschema import Draft202012Validator
import pytest

from jlceda_sipi.contracts import (
    ContractError, Decision, Diagnostics, Diff, Limits, MeshPolicy, RawBoard, Response,
    Run, Section, SectionResult, Selection, Setup, Snapshot, Stage, dumps, from_document,
    loads, schema_for, to_document, validate_business, validate_normalization_dk, validate_structure,
)
from jlceda_sipi.contracts._schema import schema_bundle


ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples" / "contracts"
NECK = ROOT / "examples" / "design" / "neck.snapshot.json"
SAMPLES = [
    (Selection, "selection"), (RawBoard, "raw-board"), (Section, "section"),
    (MeshPolicy, "mesh-policy"), (SectionResult, "section-result.not-converged"),
    (Setup, "setup"), (Limits, "limits"), (Response, "response"),
    (Decision, "decision.insufficient"), (Diff, "diff.incomparable"),
    (Diagnostics, "diagnostics"), (Run, "run.failed"),
]


def example(name):
    return (EXAMPLES / f"{name}.v1.json").read_bytes()


def claim(diagnostics, stage, field, code):
    assert diagnostics.blocking
    assert (stage, field, code) in {
        (item.stage, item.path, item.code) for item in diagnostics.items
    }, diagnostics


def assign(document, path, replacement):
    *parents, key = path
    for part in parents:
        document = document[part]
    document[key] = replacement


def test_published_schemas_are_valid_and_match_models():
    published = json.loads((ROOT / "schemas" / "contracts-v1.schema.json").read_bytes())
    assert published == schema_bundle()
    Draft202012Validator.check_schema(published)
    for contract, _ in [*SAMPLES, (Snapshot, None)]:
        Draft202012Validator.check_schema(schema_for(contract))


@pytest.mark.parametrize(("contract", "name"), SAMPLES)
def test_public_samples_are_standalone_and_round_trip(contract, name):
    data = json.loads(example(name))
    Draft202012Validator(schema_for(contract)).validate(data)
    data_schema = json.loads((ROOT / "schemas" / "contracts-v1.schema.json").read_bytes())
    Draft202012Validator(data_schema).validate(data)
    assert not validate_structure(contract, data).blocking
    value = loads(contract, example(name))
    assert not validate_business(value).blocking
    assert loads(contract, dumps(value, indent=None)) == value


@pytest.mark.parametrize("original_unit", ["mm", "mil"])
def test_snapshot_keeps_v1_wire_and_uses_si_only_inside(original_unit):
    document = json.loads(NECK.read_bytes())
    document["source"]["original_unit"] = original_unit
    record = from_document(Snapshot, document)
    assert [s.id for s in record.segments] == ["in", "neck", "out"]
    assert (record.pair.p.from_pad, record.pair.n.from_pad) == ("J1.1", "J1.2")
    assert record.segments[1].p.ids == ("P2",)
    assert record.segments[1].n.ids == ("N2",)
    assert record.segments[1].gap_m == 0.000169
    assert record.stack.lower_m == 0.0001016
    assert sum(dist(s.p.start_m, s.p.end_m) for s in record.segments) == pytest.approx(0.06)
    assert json.loads(dumps(record)) == document
    document["segments"][1]["p"]["ids"].append("unrelated")
    assert record.segments[1].p.ids == ("P2",)
    with pytest.raises(FrozenInstanceError):
        record.stack.lower_m = 123


def test_snapshot_scale_is_independent_of_callers_decimal_context():
    text = NECK.read_bytes()
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.traps[Inexact] = True
        record = loads(Snapshot, text)
        assert record.stack.trace_m == 0.00003556
        assert to_document(record) == json.loads(text)


def test_stripline_and_one_to_many_primitive_identity():
    doc = json.loads(NECK.read_bytes())
    del doc["stack"]["coat_mm"]
    doc["stack"].update(kind="stripline", signal="L3", lower_plane="L4:GND",
                        upper_plane="L2:GND", upper_mm=0.1016)
    doc["segments"][1]["p"]["ids"] = doc["segments"][0]["p"]["ids"]
    record = from_document(Snapshot, doc)
    assert record.stack.upper_m == 0.0001016
    assert record.stack.coat_m is None
    assert record.segments[0].p.ids == record.segments[1].p.ids
    assert to_document(record) == doc


def test_rotated_geometry_keeps_projection_and_order():
    doc = json.loads(NECK.read_bytes())
    for segment in doc["segments"]:
        for side in ("p", "n"):
            for at in ("start_mm", "end_mm"):
                x, y = segment[side][at]
                segment[side][at] = [-y, x]
    assert to_document(from_document(Snapshot, doc)) == doc


def test_raw_provenance_units_and_pour_holes_are_preserved():
    doc = json.loads(example("raw-board"))
    value = from_document(RawBoard, doc)
    assert (value.coordinates_unit, value.stack_unit, value.y_positive) == ("mil", "mm", "down")
    assert value.lines[0].width == 5
    assert value.layers[1].thickness == 0.1016
    assert value.pours[0].fills[0].holes[0][0] == (105.0, 10.0)
    assert value.pours[0].parent_id == "pour-1"
    assert value.pads[0].id != value.pads[0].endpoint
    doc["layers"][1]["thickness"] = 0
    assert from_document(RawBoard, doc).layers[1].thickness == 0


def test_raw_copper_zero_dk_round_trips_without_becoming_missing():
    record = loads(RawBoard, example("raw-board"))
    assert record.layers[0].er == 0
    assert to_document(record)["layers"][0]["er"] == 0
    assert record.layers[2].er is None
    assert loads(RawBoard, dumps(record)) == record
    assert not validate_normalization_dk(record, layer_indices=(0, 1, 2)).blocking


@pytest.mark.parametrize(
    ("reported", "expected_code"),
    [("absent", "MISSING_DK"), (None, "MISSING_DK"), (0, "MISSING_DK"),
     (0.5, "INVALID_DK"), (1, None)],
)
def test_raw_dielectric_er_is_only_required_when_selected_for_normalization(reported, expected_code):
    doc = json.loads(example("raw-board"))
    if reported == "absent":
        del doc["layers"][1]["er"]
    else:
        doc["layers"][1]["er"] = reported
    raw = from_document(RawBoard, doc)
    assert to_document(raw)["layers"][1]["er"] == doc["layers"][1].get("er")
    assert not validate_normalization_dk(raw, layer_indices=(0, 2)).blocking

    diagnostics = validate_normalization_dk(raw, layer_indices=(1,))
    if expected_code:
        claim(diagnostics, Stage.NORMALIZE, "/layers/1/er", expected_code)
        assert loads(Diagnostics, dumps(diagnostics)) == diagnostics
    else:
        assert not diagnostics.blocking


@pytest.mark.parametrize(("bad", "code"), [(-0.1, "INVALID_FIELD"), (float("nan"), "NON_FINITE")])
def test_raw_er_still_rejects_negative_or_nonfinite_values(bad, code):
    doc = json.loads(example("raw-board"))
    doc["layers"][1]["er"] = bad
    claim(validate_structure(RawBoard, doc), Stage.STRUCTURE, "/layers/1/er", code)


@pytest.mark.parametrize("er", [0, 0.5])
def test_normalized_sections_and_snapshots_still_require_er_at_least_one(er):
    section = json.loads(example("section"))
    section["er"] = er
    claim(validate_structure(Section, section), Stage.STRUCTURE, "/er", "INVALID_FIELD")

    snapshot = json.loads(NECK.read_bytes())
    snapshot["stack"]["er"] = er
    claim(validate_structure(Snapshot, snapshot), Stage.STRUCTURE, "/stack/er", "INVALID_FIELD")


def test_complex_encoding_zero_return_loss_and_independent_timebase():
    doc = json.loads(example("response"))
    doc.update(
        timebase={"step_s": 0.5e-12, "fft_size": 65536},
        tdr={
            "time_s": [-1e-12, 0, 1e-12], "rho": [0, 0, 1],
            "impedance_ohm": [100, 100, None], "windows": [],
        },
        eye={
            "phase_s": [0, 1e-12, 2e-12], "traces_v": [[0, 0.4, 0.5], [0, -0.4, -0.5]],
            "threshold_v": 0.25, "height_v": 0.8, "width_s": 1e-12, "phase_reference_s": 1e-11,
        },
    )
    record = from_document(Response, doc)
    assert record.frequency.sdd21 == (1 + 0j, -1j)
    assert record.frequency.return_loss_db == (None, None)
    assert record.tdr.impedance_ohm[-1] is None
    assert record.eye.traces_v[1][-1] == -0.5
    assert len(record.frequency.frequency_hz) != len(record.tdr.time_s)
    wire = dumps(record)
    assert "Infinity" not in wire and "NaN" not in wire
    assert json.loads(wire)["frequency"]["sdd21"] == doc["frequency"]["sdd21"]


@pytest.mark.parametrize(
    ("path", "value", "expected", "code"),
    [
        (("segments", 1, "gap_mm"), float("nan"), "/segments/1/gap_mm", "NON_FINITE"),
        (("segments", 0, "width_mm"), float("-inf"), "/segments/0/width_mm", "NON_FINITE"),
        (("segments", 0, "p", "start_mm"), [1], "/segments/0/p/start_mm", "INVALID_FIELD"),
        (("segments", 0, "locked"), 1, "/segments/0/locked", "INVALID_FIELD"),
        (("segments", 0, "p", "ids"), ["P1", "P1"], "/segments/0/p/ids/1", "DUPLICATE_ID"),
        (("stack", "upper_mm"), 0.1, "/stack/upper_mm", "ILLEGAL_FIELD"),
        (("stack", "kind"), "stripline", "/stack/upper_plane", "MISSING_FIELD"),
        (("stack", "~/bad"), "mil", "/stack/~0~1bad", "UNKNOWN_FIELD"),
        (("version",), "2.0", "/version", "UNSUPPORTED_VERSION"),
    ],
)
def test_structure_failures_have_precise_paths(path, value, expected, code):
    document = json.loads(NECK.read_bytes())
    assign(document, path, value)
    claim(validate_structure(Snapshot, document), Stage.STRUCTURE, expected, code)
    with pytest.raises(ContractError) as caught:
        from_document(Snapshot, document, check_business=False)
    claim(caught.value.diagnostics, Stage.STRUCTURE, expected, code)


@pytest.mark.parametrize(
    ("path", "value", "expected", "code"),
    [
        (("segments", 1, "id"), "in", "/segments/1/id", "DUPLICATE_ID"),
        (("pair", "n", "net"), "TX_P", "/pair/n/net", "SAME_NET"),
        (("pair", "n", "to_pad"), "J1.1", "/pair/n/to_pad", "SHARED_ENDPOINT"),
        (("stack", "lower_plane"), "L1:GND", "/stack/lower_plane", "ILLEGAL_LAYER"),
        (("segments", 1, "p", "start_mm"), [19, 0.127], "/segments/1/p/start_mm", "DISCONTINUITY"),
        (("segments", 1, "n", "end_mm"), [15, -0.127], "/segments/1/n/end_mm", "LEG_DIRECTION"),
        (("segments", 1, "n", "ids"), ["P2"], "/segments/1/n/ids/0", "SHARED_PRIMITIVE"),
        (("segments", 1, "gap_mm"), 0.12, "/segments/1/gap_mm", "GAP_MISMATCH"),
        (("segments", 1, "plane"), "unknown", "/segments/1/plane", "REFERENCE_NOT_CONTINUOUS"),
        (("segments", 1, "plane"), "gap", "/segments/1/plane", "REFERENCE_NOT_CONTINUOUS"),
        (("issues",), [{"code": "BRANCH", "primitive_ids": ["P2"], "message": "branch"}],
         "/issues/0/code", "INCOMPLETE_COVERAGE"),
    ],
)
def test_structure_does_not_mask_business_errors(path, value, expected, code):
    document = json.loads(NECK.read_bytes())
    assign(document, path, value)
    assert not validate_structure(Snapshot, document).blocking
    evidence = from_document(Snapshot, document, check_business=False)
    assert to_document(evidence) == document
    claim(validate_business(evidence), Stage.BUSINESS, expected, code)
    with pytest.raises(ContractError) as caught:
        from_document(Snapshot, document)
    claim(caught.value.diagnostics, Stage.BUSINESS, expected, code)


def test_snapshot_blocks_a_retrace_even_when_both_legs_remain_aligned():
    doc = json.loads(NECK.read_bytes())
    first = doc["segments"][0]
    back = deepcopy(first)
    back["id"] = "back"
    for leg in ("p", "n"):
        back[leg]["start_mm"], back[leg]["end_mm"] = back[leg]["end_mm"], back[leg]["start_mm"]
    doc["segments"] = [first, back]
    assert not validate_structure(Snapshot, doc).blocking
    with pytest.raises(ContractError) as caught:
        from_document(Snapshot, doc)
    claim(caught.value.diagnostics, Stage.BUSINESS, "/segments/1/n/end_mm", "PAIR_SIDE_REVERSAL")


def test_without_required_dk_reports_the_missing_key():
    with pytest.raises(ContractError) as caught:
        loads(Snapshot, example("snapshot.missing-dk.invalid"))
    claim(caught.value.diagnostics, Stage.STRUCTURE, "/stack/er", "MISSING_FIELD")


def test_strict_json_reports_duplicate_keys_and_exponent_overflow():
    with pytest.raises(ContractError) as duplicated:
        loads(Selection, b'{"version":"1.0","pair":{"n":{"net":"A","net":"B"}}}')
    claim(duplicated.value.diagnostics, Stage.STRUCTURE, "/pair/n/net", "DUPLICATE_KEY")
    text = example("section").replace(b"0.000127", b"1e500", 1)
    with pytest.raises(ContractError) as overflow:
        loads(Section, text)
    claim(overflow.value.diagnostics, Stage.STRUCTURE, "/width_m", "NON_FINITE")


@pytest.mark.parametrize("literal", [b"1e-999", b"-1e-999"])
def test_strict_json_does_not_round_nonzero_lengths_to_a_legal_zero(literal):
    text = NECK.read_bytes().replace(b"0.02032", literal)
    with pytest.raises(ContractError) as caught:
        loads(Snapshot, text, check_business=False)
    claim(caught.value.diagnostics, Stage.STRUCTURE, "/stack/coat_mm", "UNREPRESENTABLE_NUMBER")


def test_unpaired_surrogate_is_rejected_at_the_utf8_field_boundary():
    text = example("selection").replace(b"TX_P", br"\ud800")
    with pytest.raises(ContractError) as caught:
        loads(Selection, text)
    claim(caught.value.diagnostics, Stage.STRUCTURE, "/pair/p/net", "INVALID_UTF8")


def test_strict_json_reports_si_underflow_in_wire_units():
    doc = json.loads(NECK.read_bytes())
    doc["stack"]["trace_mm"] = 5e-324
    with pytest.raises(ContractError) as caught:
        from_document(Snapshot, doc, check_business=False)
    claim(caught.value.diagnostics, Stage.STRUCTURE, "/stack/trace_mm", "UNREPRESENTABLE_UNIT")


@pytest.mark.parametrize(
    ("contract", "name", "path", "value", "expected", "code"),
    [
        (RawBoard, "raw-board", ("lines", 0, "id"), "pad-1p", "/lines/0/id", "DUPLICATE_ID"),
        (RawBoard, "raw-board", ("lines", 0, "layer"), "D1", "/lines/0/layer", "ILLEGAL_LAYER"),
        (Section, "section", ("upper_m",), 0.0001, "/upper_m", "ILLEGAL_FIELD"),
        (SectionResult, "section-result.not-converged", ("status",), "CONVERGED", "/status", "BLOCKED_SUCCESS"),
        (Setup, "setup", ("frequency", "stop_hz"), 1, "/frequency/stop_hz", "REVERSED_BAND"),
        (Limits, "limits", ("width_nm",), [85000, 85000], "/width_nm/1", "DUPLICATE_VALUE"),
        (Response, "response", ("frequency", "sdd21"), [[1, 0]], "/frequency/sdd21", "SHAPE_MISMATCH"),
        (Response, "response", ("frequency", "return_loss_db"), [20, None],
         "/frequency/infinite_return_loss/0", "RETURN_LOSS_ENCODING"),
        (Decision, "decision.insufficient", ("status",), "INFEASIBLE", "/status", "UNPROVEN_INFEASIBLE"),
        (Diff, "diff.incomparable", ("status",), "COMPARABLE", "/after/comparison_key", "INCOMPARABLE"),
        (Diff, "diff.incomparable", ("actual_improvement_frac",), 0.3,
         "/actual_improvement_frac", "UNDEFINED_IMPROVEMENT"),
        (Run, "run.failed", ("artifacts", 0, "path"), "../cached/sdd.csv", "/artifacts/0/path", "UNSAFE_PATH"),
        (Run, "run.failed", ("artifacts", 0, "path"), "out/.. /sdd.csv", "/artifacts/0/path", "UNSAFE_PATH"),
        (Run, "run.failed", ("status",), "COMPLETE", "/status", "BLOCKED_SUCCESS"),
    ],
)
def test_document_specific_business_invariants(contract, name, path, value, expected, code):
    document = json.loads(example(name))
    assign(document, path, value)
    record = from_document(contract, document, check_business=False)
    claim(validate_business(record), Stage.BUSINESS, expected, code)


def test_nested_nullable_fields_report_the_actual_child_path():
    doc = json.loads(example("response"))
    doc["eye"] = {"traces_v": [[1]]}
    claim(validate_structure(Response, doc), Stage.STRUCTURE, "/eye/phase_s", "MISSING_FIELD")


def test_matrices_are_fixed_size_and_prbs_seed_is_nonzero():
    doc = json.loads(example("section-result.not-converged"))
    doc["values"] = {
        "c_f_per_m": [[1, 0], [0]], "c0_f_per_m": [[1, 0], [0, 1]],
        "l_h_per_m": [[1, 0], [0, 1]], "zdiff_ohm": 100, "delay_s_per_m": 6e-9,
    }
    claim(validate_structure(SectionResult, doc), Stage.STRUCTURE, "/values/c_f_per_m/1", "INVALID_FIELD")
    setup = json.loads(example("setup"))
    setup["stimulus"]["seed"] = 0
    claim(validate_structure(Setup, setup), Stage.STRUCTURE, "/stimulus/seed", "INVALID_FIELD")


@pytest.fixture
def converged_document():
    doc = json.loads(example("section-result.not-converged"))
    # Synthetic values for testing representation only.
    doc.update(
        status="CONVERGED", diagnostics={"version": "1.0"},
        values={
            "c_f_per_m": [[1e-10, -1e-11], [-1e-11, 1e-10]],
            "c0_f_per_m": [[5e-11, -1e-11], [-1e-11, 5e-11]],
            "l_h_per_m": [[3e-7, 0], [0, 3e-7]],
            "zdiff_ohm": 100, "delay_s_per_m": 6e-9,
        },
        levels=[
            {"level": 0, "boundary": "base", "min_step_m": 2e-6, "dof": 16,
             "iterations": 1, "elapsed_s": 0, "residual": 0, "zdiff_ohm": 100.4,
             "delay_s_per_m": 6.01e-9},
            {"level": 1, "boundary": "base", "min_step_m": 1e-6, "dof": 32,
             "iterations": 1, "elapsed_s": 0, "residual": 0, "zdiff_ohm": 100,
             "delay_s_per_m": 6e-9},
        ],
    )
    return doc


def test_converged_result_shape_does_not_run_a_solver(converged_document):
    record = from_document(SectionResult, converged_document)
    assert record.values.c_f_per_m[0][1] == -1e-11
    assert loads(SectionResult, dumps(record)) == record


@pytest.mark.parametrize(("name", "changed"), [("zdiff_ohm", 200), ("delay_s_per_m", 4e-9)])
def test_converged_final_values_cannot_disagree_with_finest_base(converged_document, name, changed):
    converged_document["values"][name] = changed
    assert not validate_structure(SectionResult, converged_document).blocking
    with pytest.raises(ContractError) as caught:
        from_document(SectionResult, converged_document)
    claim(caught.value.diagnostics, Stage.BUSINESS, f"/values/{name}", "FINAL_VALUE_MISMATCH")


def test_finest_base_is_selected_by_level_not_wire_order_or_expanded_boundary(converged_document):
    coarse, fine = converged_document["levels"]
    same_level_expanded = dict(fine, boundary="expanded", zdiff_ohm=100.2, delay_s_per_m=6.01e-9)
    higher_expanded = dict(same_level_expanded, level=2)
    converged_document["levels"] = [fine, same_level_expanded, higher_expanded, coarse]
    record = from_document(SectionResult, converged_document)
    assert record.values.zdiff_ohm == fine["zdiff_ohm"]
    assert record.values.delay_s_per_m == fine["delay_s_per_m"]
    assert [row.level for row in record.levels] == [1, 1, 2, 0]


@pytest.mark.parametrize("boundary", ["base", "expanded"])
@pytest.mark.parametrize("reverse", [False, True])
def test_duplicate_mesh_level_cannot_hide_failed_evidence(converged_document, boundary, reverse):
    levels = converged_document["levels"]
    good = dict(levels[1], boundary=boundary)
    levels.insert(1, dict(good, zdiff_ohm=220))
    if boundary == "expanded":
        levels.append(good)
    if reverse:
        levels.reverse()

    assert not validate_structure(SectionResult, converged_document).blocking
    with pytest.raises(ContractError) as caught:
        from_document(SectionResult, converged_document)
    paths = {f"/levels/{i}/level" for i, row in enumerate(levels)
             if (row["boundary"], row["level"]) == (boundary, 1)}
    assert len(paths) == 2
    for path in paths:
        claim(caught.value.diagnostics, Stage.BUSINESS, path, "DUPLICATE_MESH_LEVEL")


@pytest.mark.parametrize("field", ["min_step_m", "dof"])
@pytest.mark.parametrize("reverse", [False, True])
def test_duplicate_resolution_is_not_mesh_refinement(converged_document, field, reverse):
    coarse, fine = converged_document["levels"]
    fine[field] = coarse[field]
    if reverse:
        converged_document["levels"].reverse()

    with pytest.raises(ContractError) as caught:
        from_document(SectionResult, converged_document)
    index = 0 if reverse else 1
    claim(caught.value.diagnostics, Stage.BUSINESS, f"/levels/{index}/{field}", "MESH_NOT_REFINED")


@pytest.mark.parametrize("reverse", [False, True])
def test_converged_dof_budget_does_not_depend_on_record_order(converged_document, reverse):
    converged_document["mesh"]["max_dof"] = 20
    if reverse:
        converged_document["levels"].reverse()

    assert not validate_structure(SectionResult, converged_document).blocking
    with pytest.raises(ContractError) as caught:
        from_document(SectionResult, converged_document)
    index = 0 if reverse else 1
    claim(caught.value.diagnostics, Stage.BUSINESS, f"/levels/{index}/dof", "DOF_BUDGET_EXCEEDED")


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 0, 1), (2, 1, 0)])
def test_converged_base_level_budget_does_not_depend_on_record_order(converged_document, order):
    coarse, fine = converged_document["levels"]
    rows = [dict(coarse, min_step_m=4e-6, dof=8), dict(coarse, level=1), dict(fine, level=2)]
    converged_document["mesh"]["max_levels"] = 2
    converged_document["levels"] = [rows[i] for i in order]

    assert not validate_structure(SectionResult, converged_document).blocking
    with pytest.raises(ContractError) as caught:
        from_document(SectionResult, converged_document)
    claim(caught.value.diagnostics, Stage.BUSINESS, "/levels", "LEVEL_BUDGET_EXCEEDED")


@pytest.mark.parametrize("boundary", ["base", "expanded"])
def test_converged_dof_budget_checks_even_records_outside_last_two_base_levels(converged_document, boundary):
    coarse, fine = converged_document["levels"]
    oversized = dict(coarse, level=0, boundary=boundary, dof=64)
    converged_document["mesh"]["max_dof"] = 32
    converged_document["levels"] = [oversized, dict(coarse, level=1), dict(fine, level=2)]

    with pytest.raises(ContractError) as caught:
        from_document(SectionResult, converged_document)
    claim(caught.value.diagnostics, Stage.BUSINESS, "/levels/0/dof", "DOF_BUDGET_EXCEEDED")


def test_converged_accepts_exact_budgets_and_separate_expanded_record(converged_document):
    coarse, fine = converged_document["levels"]
    converged_document["mesh"].update(max_dof=32, max_levels=2)
    converged_document["levels"] = [dict(fine, boundary="expanded"), fine, coarse]
    assert from_document(SectionResult, converged_document).status == "CONVERGED"


def test_unconverged_result_may_keep_over_budget_records_as_evidence(converged_document):
    converged_document.update(
        status="NOT_CONVERGED",
        diagnostics=json.loads(example("section-result.not-converged"))["diagnostics"],
    )
    del converged_document["values"]
    converged_document["mesh"]["max_dof"] = 20
    record = from_document(SectionResult, converged_document)
    assert record.diagnostics.blocking
    assert record.values is None
    assert record.levels[1].dof == 32


@pytest.mark.parametrize(
    ("name", "value", "code"),
    [
        ("residual", None, "MISSING_FIELD"),
        ("zdiff_ohm", None, "MISSING_FIELD"),
        ("delay_s_per_m", None, "MISSING_FIELD"),
        ("residual", 1e-8, "RESIDUAL_OUT_OF_POLICY"),
        ("zdiff_ohm", 80, "REFINEMENT_OUT_OF_POLICY"),
        ("delay_s_per_m", 5e-9, "REFINEMENT_OUT_OF_POLICY"),
    ],
)
def test_converged_requires_recorded_evidence_consistent_with_policy(converged_document, name, value, code):
    converged_document["levels"][1][name] = value
    assert not validate_structure(SectionResult, converged_document).blocking
    with pytest.raises(ContractError) as caught:
        from_document(SectionResult, converged_document)
    claim(caught.value.diagnostics, Stage.BUSINESS, f"/levels/1/{name}", code)


def test_can_recommend_a_feasible_candidate_but_not_an_unknown_one():
    doc = json.loads(example("decision.insufficient"))
    doc.update(status="CHANGE", preferred_index=1, diagnostics={"version": "1.0"})
    doc["candidates"].append({
        "width_nm": 100000, "gap_nm": 154000, "status": "feasible", "reasons": [],
        "score": {"worst_impedance_rel_error": 0.08, "worst_sdd11_abs": 0.02,
                  "changed_segments": 1, "total_delta_nm": 30000},
    })
    assert from_document(Decision, doc).preferred_index == 1
    doc["preferred_index"] = 0
    value = from_document(Decision, doc, check_business=False)
    claim(validate_business(value), Stage.BUSINESS, "/preferred_index", "INVALID_RECOMMENDATION")


def test_comparable_zero_baseline_requires_a_reason_not_an_improvement():
    doc = json.loads(example("diff.incomparable"))
    doc["after"]["comparison_key"] = doc["before"]["comparison_key"]
    doc.update(
        status="PLAN_MISMATCH", matches=[{"before_ids": ["neck"], "after_ids": ["neck-a", "neck-b"]}],
        baseline_worst_rel_error=0, predicted_worst_rel_error=0, actual_worst_rel_error=0.12,
        diagnostics={"version": "1.0"}, improvement_unavailable_reason="zero baseline",
    )
    assert from_document(Diff, doc).actual_improvement_frac is None
    doc["actual_improvement_frac"] = 0.3
    value = from_document(Diff, doc, check_business=False)
    claim(validate_business(value), Stage.BUSINESS, "/actual_improvement_frac", "UNDEFINED_IMPROVEMENT")


def test_comparable_worse_redesign_cannot_report_positive_improvement():
    doc = json.loads(example("diff.incomparable"))
    doc["after"]["comparison_key"] = doc["before"]["comparison_key"]
    doc.update(
        status="PLAN_MISMATCH", matches=[{"before_ids": ["neck"], "after_ids": ["neck-b"]}],
        baseline_worst_rel_error=0.1, predicted_worst_rel_error=0.05, actual_worst_rel_error=0.15,
        predicted_improvement_frac=0.5, actual_improvement_frac=-0.5, diagnostics={"version": "1.0"},
    )
    assert from_document(Diff, doc).actual_improvement_frac == -0.5
    doc["actual_improvement_frac"] = 0.5
    with pytest.raises(ContractError) as caught:
        from_document(Diff, doc)
    claim(caught.value.diagnostics, Stage.BUSINESS, "/actual_improvement_frac", "IMPROVEMENT_MISMATCH")


def test_complete_local_run_can_record_a_decision_without_a_globally_qualified_status():
    doc = json.loads(example("run.failed"))
    doc.update(
        status="COMPLETE", scope="local-segment", comparison_key="1" * 64,
        selection=json.loads(example("selection")), diagnostics={"version": "1.0"},
        decision={"version": "1.0", "status": "KEEP", "candidates": [], "complete": False},
    )
    value = from_document(Run, doc)
    assert value.scope == "local-segment"
    assert value.decision.status == "KEEP"
