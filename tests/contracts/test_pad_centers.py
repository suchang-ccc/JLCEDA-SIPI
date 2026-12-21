from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from decimal import localcontext
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError
import pytest

from jlceda_sipi import contracts
from jlceda_sipi.contracts import ContractError, RawBoard, Stage, pad_centers
from jlceda_sipi.contracts.copper import raw_sha256


ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples" / "contracts"
WITNESS = EXAMPLES / "synthetic-pad-center-witness.v1.json"
RAW = EXAMPLES / "synthetic-pad-center-witness.raw-board.v1.json"
PCB = {
    "pcb_uuid": "synthetic-pad-center-pcb",
    "pcb_sha256": sha256(b"synthetic pad center PCB bytes\n").hexdigest(),
}
GOLDEN_RAW_SHA256 = "397e2f7ca9daba9876baf5c5588a65629465dc1ef7d05cec3373223bba4a6073"
FIRST = "part-txlocal-plus"


@pytest.fixture
def document():
    return json.loads(WITNESS.read_bytes())


@pytest.fixture
def witness():
    return pad_centers.loads(WITNESS.read_bytes())


@pytest.fixture
def raw():
    return contracts.loads(RawBoard, RAW.read_bytes())


@pytest.fixture
def candidates():
    # Invented D01 journal fixture values, deliberately not in endpoint order.
    return {
        "part-rxlocal-minus": (Fraction("44.96119999"), Fraction("-12.3656789")),
        "part-txlocal-minus": (Fraction("13.21345669"), Fraction("-12.3656789")),
        "part-rxlocal-plus": (Fraction("44.98354"), Fraction("-6.69544")),
        FIRST: (Fraction("13.2357967"), Fraction("-6.69544")),
    }


def rejects(fn, code, path, stage=Stage.BUSINESS):
    with pytest.raises(ContractError) as fault:
        fn()
    assert fault.value.diagnostics.blocking
    assert (code, path, stage) in {
        (item.code, item.path, item.stage) for item in fault.value.diagnostics.items
    }, fault.value


def test_public_schema_build_and_frozen_round_trip(document, witness, raw, candidates):
    schema = json.loads((ROOT / "schemas" / "pad-center-witness-v1.schema.json").read_bytes())
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    validator.validate(document)
    bad = deepcopy(document)
    bad["pads"][0], bad["pads"][1] = bad["pads"][1], bad["pads"][0]
    with pytest.raises(ValidationError):
        validator.validate(bad)

    proof = pad_centers.from_document(document)
    assert proof == witness == pad_centers.build(raw, **PCB, candidates_mil=candidates)
    assert (proof.status, proof.kind) == ("CANDIDATE_ONLY", "synthetic")
    assert [(row.role, row.endpoint) for row in proof.pads] == [
        ("p.from_pad", "TA.1"), ("p.to_pad", "RA.1"), ("n.from_pad", "TA.2"), ("n.to_pad", "RA.2"),
    ]
    assert [row.id for row in proof.pads] != [pad.id for pad in raw.pads]
    assert json.loads(pad_centers.dumps(proof, indent=None)) == document
    assert pad_centers.loads(pad_centers.dumps(proof).encode("utf-8")) == witness
    assert "焊盘" in pad_centers.dumps(proof)
    assert pad_centers.validate_binding(proof, raw, **PCB) is None
    document["pads"][0]["saved_center_mil"][0] = "0"
    assert proof.pads[0].saved_center_mil == ("13.2357967", "-6.69544")
    with pytest.raises(FrozenInstanceError):
        proof.kind = "jlceda-cli"
    with pytest.raises(FrozenInstanceError):
        proof.pads[0].endpoint = "other"


def test_golden_raw_digest_and_no_changes_to_observation_or_copper(witness, raw, candidates):
    before = contracts.dumps(raw, indent=None)
    assert raw.input_sha256 == sha256(b"synthetic pad center projection\n").hexdigest()
    assert GOLDEN_RAW_SHA256 == witness.raw_sha256 == raw_sha256(raw)
    assert GOLDEN_RAW_SHA256 == sha256(before.encode("utf-8")).hexdigest()
    assert len({witness.input_sha256, witness.raw_sha256, witness.pcb_sha256,
                sha256(RAW.read_bytes()).hexdigest()}) == 4
    assert pad_centers.build(raw, **PCB, candidates_mil=candidates) == witness
    assert pad_centers.validate_binding(witness, raw, **PCB) is None
    assert contracts.dumps(raw, indent=None) == before
    assert raw.pads[0].center == (13.2, -6.7) and not raw.pads[0].copper
    assert raw.pours[0].fill_status == "unknown" and not raw.pours[0].fills
    assert raw.diagnostics.items[0].code == "UNKNOWN_PLANE"


def test_v1_readers_and_old_documents_do_not_migrate():
    old = (EXAMPLES / "raw-board.v1.json").read_bytes()
    old_raw = contracts.loads(RawBoard, old)
    assert contracts.loads(RawBoard, contracts.dumps(old_raw)) == old_raw
    with pytest.raises(TypeError, match="Not a registered v1 document"):
        contracts.schema_for(pad_centers.PadCenterWitness)
    with pytest.raises(ContractError):
        contracts.loads(RawBoard, WITNESS.read_bytes())
    rejects(lambda: pad_centers.loads(old), "MISSING_FIELD", "/format", Stage.STRUCTURE)


@pytest.mark.parametrize(("field", "value", "code"), [
    ("format", "pad-center-witness/2", "UNSUPPORTED_VERSION"),
    ("kind", "verified", "INVALID_FIELD"),
    ("status", "TRUSTED", "INVALID_FIELD"),
    ("editor_version", "4.1.129", "INVALID_FIELD"),
    ("units", "mm", "INVALID_FIELD"),
    ("x_positive", "left", "INVALID_FIELD"),
    ("y_positive", "down", "INVALID_FIELD"),
    ("pcb_uuid", " ", "INVALID_FIELD"),
    ("pcb_sha256", "a" * 63 + "\n", "INVALID_FIELD"),
    ("raw_sha256", "A" * 64, "INVALID_FIELD"),
    ("effective", True, "UNKNOWN_FIELD"),
])
def test_fixed_metadata_and_unknown_fields(document, field, value, code):
    rejects(lambda: pad_centers.from_document(document | {field: value}), code, "/" + field, Stage.STRUCTURE)


@pytest.mark.parametrize("field", [
    "format", "kind", "board_id", "revision", "editor_version", "input_sha256", "raw_sha256", "pcb_uuid",
    "pcb_sha256", "status", "units", "x_positive", "y_positive", "pads",
])
def test_all_top_level_fields_are_required(document, field):
    del document[field]
    rejects(lambda: pad_centers.from_document(document), "MISSING_FIELD", "/" + field, Stage.STRUCTURE)


def test_pad_shape_and_fixed_order(document):
    rows = document["pads"]
    rejects(lambda: pad_centers.from_document(document | {"pads": rows[:-1]}),
            "INVALID_FIELD", "/pads", Stage.STRUCTURE)
    rejects(lambda: pad_centers.from_document(document | {"pads": [*rows, rows[0]]}),
            "INVALID_FIELD", "/pads", Stage.STRUCTURE)
    rows[0], rows[1] = rows[1], rows[0]
    rejects(lambda: pad_centers.from_document(document), "INVALID_FIELD", "/pads/0/role", Stage.STRUCTURE)


@pytest.mark.parametrize(("field", "value", "code"), [
    ("role", "p.to_pad", "INVALID_FIELD"),
    ("layer", "2", "INVALID_FIELD"),
    ("layer", 1, "INVALID_FIELD"),
    ("api_center_mil", ["13.2"], "INVALID_FIELD"),
    ("saved_center_mil", ["13.2", "-6.7", "0"], "INVALID_FIELD"),
    ("unrecognized", True, "UNKNOWN_FIELD"),
])
def test_pad_fields_cannot_change_shape(document, field, value, code):
    document["pads"][0][field] = value
    rejects(lambda: pad_centers.from_document(document), code, f"/pads/0/{field}", Stage.STRUCTURE)


@pytest.mark.parametrize("value", [
    13.2, True, None, "+13.2", "013.2", "13.20", "1.32e1", "13.", ".2", "-0", "-0.0",
    "13.2\n", "13.2\r", "13.2 ", "１３.２", "0." + "0" * 32 + "1", "1" * 310,
])
def test_saved_decimal_is_canonical_ascii_and_bounded(document, value):
    document["pads"][0]["saved_center_mil"][0] = value
    rejects(lambda: pad_centers.from_document(document), "INVALID_FIELD", "/pads/0/saved_center_mil/0",
            Stage.STRUCTURE)


def test_api_decimal_must_be_on_grid_even_if_near_candidate(document):
    document["pads"][0]["api_center_mil"][0] = "13.21"
    rejects(lambda: pad_centers.from_document(document), "INVALID_FIELD", "/pads/0/api_center_mil/0",
            Stage.STRUCTURE)


def test_strict_utf8_duplicate_members_and_bad_memory_shapes(witness):
    text = WITNESS.read_text(encoding="utf-8")
    rejects(lambda: pad_centers.loads(text.encode("utf-16")), "INVALID_JSON", "", Stage.STRUCTURE)
    rejected_text = text.replace("焊盘", r"\udfff")
    rejects(lambda: pad_centers.loads(rejected_text), "INVALID_UTF8", "/board_id", Stage.STRUCTURE)
    duplicate = text.replace('"layer": "1",', '"layer": "1", "layer": "2",', 1)
    rejects(lambda: pad_centers.loads(duplicate), "DUPLICATE_KEY", "/pads/0/layer", Stage.STRUCTURE)
    rejects(lambda: pad_centers.loads(text.encode("utf-8").replace(b"synthetic-witness", b"\xff")),
            "INVALID_JSON", "", Stage.STRUCTURE)
    mutable_pad = replace(witness.pads[0], saved_center_mil=list(witness.pads[0].saved_center_mil))
    bad = replace(witness, pads=(mutable_pad, *witness.pads[1:]))
    rejects(lambda: pad_centers.dumps(bad), "INVALID_WITNESS", "", Stage.STRUCTURE)


@pytest.mark.parametrize("field", ["id", "endpoint"])
def test_different_roles_cannot_repeat_an_instance_or_endpoint(document, field):
    document["pads"][2][field] = document["pads"][0][field]
    rejects(lambda: pad_centers.from_document(document), "DUPLICATE_ID", f"/pads/2/{field}")


def test_same_leg_must_share_a_net_and_different_legs_cannot(document):
    rows = document["pads"]
    rows[1]["net"] = rows[3]["net"]
    rejects(lambda: pad_centers.from_document(document), "PAD_BINDING_MISMATCH", "/pads/1/net")
    for row in rows:
        row["net"] = "P"
    rejects(lambda: pad_centers.from_document(document), "SAME_NET", "/pads/2/net")


@pytest.mark.parametrize("sign", ["", "-"])
def test_exact_decimals_distinguish_32_places_from_half_grid_tie(sign, raw, candidates):
    first = replace(raw.pads[0], center=(float(sign + "13.2"), -6.7))
    raw = replace(raw, pads=(first, *raw.pads[1:]))
    almost = sign + "13.24" + "9" * 30
    y = candidates[FIRST][1]
    with localcontext() as context:
        context.prec = 3
        candidates[FIRST] = Fraction(almost), y
        proof = pad_centers.build(raw, **PCB, candidates_mil=candidates)
        assert proof.pads[0].saved_center_mil[0] == almost
        assert pad_centers.loads(pad_centers.dumps(proof)) == proof
        candidates[FIRST] = Fraction(sign + "13.25"), y
        rejects(lambda: pad_centers.build(raw, **PCB, candidates_mil=candidates),
                "AMBIGUOUS_PAD_GRID", "/pads/0/saved_center_mil/0")
        candidates[FIRST] = Fraction(sign + "13.26"), y
        rejects(lambda: pad_centers.build(raw, **PCB, candidates_mil=candidates),
                "PAD_PROJECTION_MISMATCH", "/pads/0/saved_center_mil/0")


def test_exact_fractional_leading_zeros_and_raw_signed_zero(raw, candidates):
    first = replace(raw.pads[0], center=(-0.0, -6.7))
    raw = replace(raw, pads=(first, *raw.pads[1:]))
    candidates[FIRST] = Fraction(-1, 10**32), candidates[FIRST][1]
    proof = pad_centers.build(raw, **PCB, candidates_mil=candidates)
    assert proof.pads[0].api_center_mil[0] == "0"
    assert proof.pads[0].saved_center_mil[0] == "-0." + "0" * 31 + "1"
    assert raw.pads[0].center[0].hex().startswith("-")


@pytest.mark.parametrize(("bad", "code", "path"), [
    ((13.2, Fraction("-6.7")), "INVALID_CANDIDATES", "/pads/0/saved_center_mil"),
    ((Fraction("13.2"),), "INVALID_CANDIDATES", "/pads/0/saved_center_mil"),
    ([Fraction("13.2"), Fraction("-6.7")], "INVALID_CANDIDATES", "/pads/0/saved_center_mil"),
    ((Fraction(1, 3), Fraction(0)), "UNREPRESENTABLE_PAD_CENTER", "/pads/0/saved_center_mil/0"),
    ((Fraction(1, 10**33), Fraction(0)), "UNREPRESENTABLE_PAD_CENTER", "/pads/0/saved_center_mil/0"),
    ((Fraction(10**309), Fraction(0)), "UNREPRESENTABLE_PAD_CENTER", "/pads/0/saved_center_mil/0"),
])
def test_build_will_not_guess_or_round_unrepresentable_candidates(raw, candidates, bad, code, path):
    candidates[FIRST] = bad
    rejects(lambda: pad_centers.build(raw, **PCB, candidates_mil=candidates), code, path)


def test_build_requires_an_exhaustive_mapping_by_instance_not_endpoint(raw, candidates):
    pair = candidates.pop(FIRST)
    for other in (candidates, candidates | {"TA.1": pair}, candidates | {FIRST: pair, "extra-pad": pair}):
        rejects(lambda: pad_centers.build(raw, **PCB, candidates_mil=other), "PAD_BINDING_MISMATCH", "/pads")


@pytest.mark.parametrize(("field", "value", "code"), [
    ("editor_version", "4.1.129", "UNSUPPORTED_SERIALIZER"),
    ("coordinates_unit", "mm", "UNKNOWN_UNITS"),
    ("x_positive", "left", "UNKNOWN_UNITS"),
    ("y_positive", "down", "UNKNOWN_UNITS"),
    ("input_sha256", None, "MISSING_PROVENANCE"),
])
def test_build_rejects_out_of_scope_raw_metadata(raw, candidates, field, value, code):
    raw = replace(raw, **{field: value})
    rejects(lambda: pad_centers.build(raw, **PCB, candidates_mil=candidates), code, "/raw/" + field)


def test_build_rejects_missing_extra_off_grid_or_mixed_layer_raw_pads(raw, candidates):
    basic = raw.pads[0]
    rejects(lambda: pad_centers.build(replace(raw, pads=raw.pads[:-1]), **PCB, candidates_mil=candidates),
            "INVALID_ENDPOINT", "/raw/selection/pair/p/to_pad")
    extra = replace(basic, id="extra", endpoint="J3.3")
    rejects(lambda: pad_centers.build(replace(raw, pads=(*raw.pads, extra)), **PCB, candidates_mil=candidates),
            "PAD_BINDING_MISMATCH", "/raw/pads")
    for changes, code, path in [
        ({"layers": ("1", "2")}, "PAD_BINDING_MISMATCH", "/raw/pads/0/layers"),
        ({"center": (13.21, -6.7)}, "PAD_PROJECTION_MISMATCH", "/raw/pads/0/center/0"),
    ]:
        changed = replace(raw, pads=(replace(basic, **changes), *raw.pads[1:]))
        rejects(lambda: pad_centers.build(changed, **PCB, candidates_mil=candidates), code, path)


@pytest.mark.parametrize(("field", "value"), [
    ("kind", "jlceda-cli"), ("board_id", "other"), ("revision", "other"), ("input_sha256", "a" * 64),
])
def test_cross_capture_metadata_does_not_bind_even_with_same_raw_hash(witness, raw, field, value):
    bad = replace(witness, **{field: value})
    rejects(lambda: pad_centers.validate_binding(bad, raw, **PCB), "RAW_BINDING_MISMATCH", "/" + field)


def test_raw_digest_pins_other_fields_without_using_route_as_center(witness, raw, candidates):
    geometry = replace(raw.lines[0], start=(0.0, 0.0), end=(1.0, 0.0))
    changed = replace(raw, lines=(geometry,))
    assert changed.input_sha256 == witness.input_sha256
    rejects(lambda: pad_centers.validate_binding(witness, changed, **PCB), "RAW_BINDING_MISMATCH", "/raw_sha256")
    repinned = pad_centers.build(changed, **PCB, candidates_mil=candidates)
    assert repinned.pads == witness.pads


@pytest.mark.parametrize(("field", "value"), [("pcb_uuid", "other"), ("pcb_sha256", "a" * 64)])
def test_independently_supplied_pcb_identity_must_match(witness, raw, field, value):
    rejects(lambda: pad_centers.validate_binding(witness, raw, **(PCB | {field: value})),
            "PCB_BINDING_MISMATCH", "/" + field)


@pytest.mark.parametrize(("field", "first", "second"), [
    ("id", 0, 2), ("endpoint", 0, 2), ("endpoint", 0, 1),
])
def test_binding_checks_pad_identity_against_directed_selection(witness, raw, field, first, second):
    rows = list(witness.pads)
    a, b = rows[first], rows[second]
    rows[first] = replace(a, **{field: getattr(b, field)})
    rows[second] = replace(b, **{field: getattr(a, field)})
    bad = replace(witness, pads=tuple(rows))
    assert pad_centers.loads(pad_centers.dumps(bad)) == bad  # Format alone has no selected RawBoard.
    rejects(lambda: pad_centers.validate_binding(bad, raw, **PCB), "PAD_BINDING_MISMATCH", f"/pads/0/{field}")


def test_forging_both_coordinates_to_consistent_different_cell_does_not_bind(witness, raw):
    row = replace(witness.pads[0], api_center_mil=("13.3", "-6.7"), saved_center_mil=("13.31", "-6.69544"))
    bad = replace(witness, pads=(row, *witness.pads[1:]))
    assert pad_centers.loads(pad_centers.dumps(bad)) == bad
    rejects(lambda: pad_centers.validate_binding(bad, raw, **PCB),
            "PAD_PROJECTION_MISMATCH", "/pads/0/api_center_mil/0")


def test_binding_cannot_detect_same_cell_forgery_and_never_upgrades_it(witness, raw, candidates):
    row = replace(witness.pads[0], saved_center_mil=("13.2257967", "-6.69544"))
    forged = replace(witness, pads=(row, *witness.pads[1:]))
    assert pad_centers.validate_binding(forged, raw, **PCB) is None
    assert forged.status == witness.status == "CANDIDATE_ONLY"
    # D01 can distinguish it by rebuilding from full, independently pinned
    # original bytes. Here the exact D01 output is only a synthetic fixture.
    assert pad_centers.build(raw, **PCB, candidates_mil=candidates) != forged
