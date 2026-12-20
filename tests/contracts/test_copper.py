from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
import json
from math import copysign
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError
import pytest

from jlceda_sipi import contracts
from jlceda_sipi.contracts import ContractError, Polygon, RawBoard, Stage
from jlceda_sipi.contracts import copper


ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples" / "contracts"
WITNESS = EXAMPLES / "synthetic-copper-witness.v1.json"
RAW = EXAMPLES / "synthetic-copper-witness.raw-board.v1.json"
PCB = {
    "pcb_uuid": "synthetic-pcb-doc",
    "pcb_sha256": sha256(b"synthetic PCB fixture bytes\n").hexdigest(),
}
RAW_GOLDEN = "a8588982bd296ae517c8c04449c09d58fdafd70714e1917a314042db519819cb"


@pytest.fixture
def document():
    return json.loads(WITNESS.read_bytes())


@pytest.fixture
def witness():
    return copper.loads(WITNESS.read_bytes())


@pytest.fixture
def raw():
    return contracts.loads(RawBoard, RAW.read_bytes())


def rejects(fn, code, path, stage):
    with pytest.raises(ContractError) as fault:
        fn()
    assert fault.value.diagnostics.blocking
    assert (code, path, stage) in {
        (item.code, item.path, item.stage) for item in fault.value.diagnostics.items
    }, fault.value


def test_public_schema_and_roundtrip_preserve_order_and_native_token_types(document, raw):
    schema = json.loads((ROOT / "schemas" / "copper-witness-v1.schema.json").read_bytes())
    Draft202012Validator.check_schema(schema)
    checker = Draft202012Validator(schema)
    checker.validate(document)
    no_upgrade = document | {"coverage": "verified"}
    with pytest.raises(ValidationError):
        checker.validate(no_upgrade)

    proof = copper.from_document(document)
    native = proof.pours[0].regions
    assert [row.id for row in native] == ["region-z", "region-a"]
    assert [row.fill for row in native] == [True, False]
    assert (type(native[0].strokeWidth), type(native[1].strokeWidth)) == (int, float)
    assert [len(row.path) for row in native] == [2, 1]
    assert len(proof.pours[1].regions) == 0
    assert (proof.pours[0].id, proof.pours[0].parent_id) == ("poured-a", "boundary-a")
    assert proof.pours[1].id == proof.pours[1].parent_id
    assert native[0].path[1][2:] == ("ARC", -90, 1, -1.25, "L", -1.25, -1.25, "ARC", -90.0, -2, 0.0)
    assert type(native[0].path[1][3]) is int and type(native[0].path[1][10]) is float
    assert native[1].path[0][3] == 9007199254740993 and type(native[1].path[0][3]) is int
    assert copysign(1, native[1].path[0][0]) == -1
    encoded = copper.dumps(proof, indent=None).encode("utf-8")
    assert copper.loads(encoded) == proof
    # Dict equality alone would miss converting 14 to 14.0 or -0.0 to 0.0.
    assert json.dumps(json.loads(encoded), sort_keys=True) == json.dumps(document, sort_keys=True)
    document["pours"][0]["regions"][0]["path"][0][0] = 100
    assert native[0].path[0][0] == -7
    with pytest.raises(FrozenInstanceError):
        native[0].fill = False
    assert copper.validate_binding(proof, raw, **PCB) is None
    assert proof.coverage == "UNKNOWN"
    assert all(pour.fill_status == "unknown" and not pour.fills for pour in raw.pours)


def test_golden_raw_digest_matches_d04_recipe_not_the_raw_file_hash(witness, raw):
    assert raw.input_sha256 == sha256(b"synthetic RawBoard projection\n").hexdigest()
    assert RAW_GOLDEN == witness.raw_sha256 == copper.raw_sha256(raw)
    assert RAW_GOLDEN == sha256(contracts.dumps(raw, indent=None).encode("utf-8")).hexdigest()
    assert RAW_GOLDEN != sha256(RAW.read_bytes()).hexdigest()
    assert raw.input_sha256 != RAW_GOLDEN != witness.pcb_sha256


def test_v1_readers_and_registration_do_not_change():
    old = (EXAMPLES / "raw-board.v1.json").read_bytes()
    original = contracts.loads(RawBoard, old)
    assert original.pours[0].fill_status == "known" and original.pours[0].fills
    assert contracts.loads(RawBoard, contracts.dumps(original)) == original
    with pytest.raises(ContractError):
        contracts.loads(RawBoard, WITNESS.read_bytes())
    with pytest.raises(TypeError, match="Not a registered v1 document"):
        contracts.schema_for(copper.CopperWitness)
    rejects(lambda: copper.loads(old), "MISSING_FIELD", "/format", Stage.STRUCTURE)


@pytest.mark.parametrize(
    ("field", "invalid", "code"),
    [
        ("format", "copper-witness/2", "UNSUPPORTED_VERSION"),
        ("kind", "live-verified", "INVALID_FIELD"),
        ("units", "mil", "INVALID_FIELD"),
        ("coverage", "verified", "INVALID_FIELD"),
        ("scale", 0.254, "INVALID_FIELD"),
        ("axes", "raw", "INVALID_FIELD"),
        ("polarity", "positive", "INVALID_FIELD"),
        ("freshness", "verified", "INVALID_FIELD"),
        ("pcb_sha256", "A" * 64, "INVALID_FIELD"),
        ("verified", True, "UNKNOWN_FIELD"),
    ],
)
def test_unknown_versions_and_self_reported_upgrades_are_rejected(document, field, invalid, code):
    rejects(lambda: copper.from_document(document | {field: invalid}), code, "/" + field, Stage.STRUCTURE)


def test_missing_portable_source_identity_and_bad_in_memory_records_fail(document, witness):
    del document["pcb_uuid"]
    rejects(lambda: copper.from_document(document), "MISSING_FIELD", "/pcb_uuid", Stage.STRUCTURE)
    bad = replace(witness, pours=None)
    rejects(lambda: copper.dumps(bad), "INVALID_WITNESS", "", Stage.STRUCTURE)
    rejects(lambda: copper.dumps(replace(witness, freshness="trusted")), "INVALID_FIELD",
            "/freshness", Stage.STRUCTURE)


def test_invalid_utf8_and_duplicate_nested_members_are_not_normalized():
    text = WITNESS.read_text(encoding="utf-8")
    duplicate = text.replace('"fill": true,', '"fill": true, "fill": false,', 1)
    rejects(lambda: copper.loads(duplicate), "DUPLICATE_KEY", "/pours/0/regions/0/fill", Stage.STRUCTURE)
    rejects(lambda: copper.loads(text.encode("utf-16")), "INVALID_JSON", "", Stage.STRUCTURE)
    rejects(lambda: copper.loads(text.replace("覆铜", r"\ud800")), "INVALID_UTF8", "/board_id", Stage.STRUCTURE)


@pytest.mark.parametrize(("literal", "code"), [
    ("true", "INVALID_FIELD"), ("-1", "INVALID_FIELD"), ("NaN", "NON_FINITE"),
    ("Infinity", "NON_FINITE"), ("-1e999", "NON_FINITE"), ("1e-999", "UNREPRESENTABLE_NUMBER"),
])
def test_bad_native_number_literals(literal, code):
    text = WITNESS.read_text(encoding="utf-8").replace('"strokeWidth": 0,', f'"strokeWidth": {literal},', 1)
    rejects(lambda: copper.loads(text), code, "/pours/0/regions/0/strokeWidth", Stage.STRUCTURE)


@pytest.mark.parametrize(("tokens", "code", "index", "stage"), [
    ([0, 0, "R", 1, 2], "INVALID_FIELD", 2, Stage.STRUCTURE),
    ([0, 0, "L", 1, True], "INVALID_FIELD", 4, Stage.STRUCTURE),
    ([0, 0, "L", 1, 2, "MOVE", 3, 4], "INVALID_FIELD", 5, Stage.STRUCTURE),
    ([0, 0, "L", 1, 2, 3], "INVALID_NATIVE_PATH", 2, Stage.BUSINESS),
    ([0, 0, "ARC", 90, 3], "INVALID_NATIVE_PATH", 2, Stage.BUSINESS),
    ([0, 0, "ARC", 90, 3, 3, 90, 2, 1], "INVALID_NATIVE_PATH", 2, Stage.BUSINESS),
    ([0, 0, "L", 2, 3, "L"], "INVALID_NATIVE_PATH", 5, Stage.BUSINESS),
])
def test_path_encoding_grammar(tokens, code, index, stage, document):
    document["pours"][0]["regions"][0]["path"][0] = tokens
    rejects(lambda: copper.from_document(document), code, f"/pours/0/regions/0/path/0/{index}", stage)


@pytest.mark.parametrize("field", ["id", "parent_id"])
def test_duplicate_poured_boundaries_or_ids(document, field):
    first, second = document["pours"]
    second[field] = first[field]
    rejects(lambda: copper.from_document(document), "DUPLICATE_ID", f"/pours/1/{field}", Stage.BUSINESS)


@pytest.mark.parametrize(("first_field", "second_field"), [("id", "parent_id"), ("parent_id", "id")])
def test_poured_id_and_parent_share_one_namespace_even_if_raw_matches(witness, raw, first_field, second_field):
    value = getattr(raw.pours[0], first_field)
    changed = replace(raw, pours=(raw.pours[0], replace(raw.pours[1], **{second_field: value})))
    if second_field == "id":
        items = tuple(replace(item, primitive_ids=(value,)) if item.primitive_ids == (raw.pours[1].id,)
                      else item for item in raw.diagnostics.items)
        changed = replace(changed, diagnostics=replace(raw.diagnostics, items=items))
    # v1 still accepts this record; rebinding a matching sidecar must not hide
    # that a native ID now refers to different cache rows.
    assert contracts.loads(RawBoard, contracts.dumps(changed)) == changed
    bad = replace(witness, raw_sha256=copper.raw_sha256(changed),
                  pours=(witness.pours[0], replace(witness.pours[1], **{second_field: value})))
    rejects(lambda: copper.validate_binding(bad, changed, **PCB), "DUPLICATE_ID",
            f"/pours/1/{second_field}", Stage.BUSINESS)


def test_duplicate_region_across_pours_fails(document):
    document["pours"][1]["regions"].append(deepcopy(document["pours"][0]["regions"][0]))
    rejects(lambda: copper.from_document(document), "DUPLICATE_ID", "/pours/1/regions/0/id", Stage.BUSINESS)


@pytest.mark.parametrize(("region_row", "owner_row"), [(0, 0), (0, 1), (1, 0)])
@pytest.mark.parametrize("field", ["id", "parent_id"])
def test_region_id_cannot_match_any_poured_id_or_parent(document, region_row, owner_row, field):
    pours = document["pours"]
    pours[1]["parent_id"] = "boundary-b"
    region = deepcopy(pours[0]["regions"][0])
    region["id"] = pours[owner_row][field]
    pours[region_row]["regions"] = [region]
    rejects(lambda: copper.from_document(document), "DUPLICATE_ID",
            f"/pours/{region_row}/regions/0/id", Stage.BUSINESS)


def test_named_inner_layer_encoding_is_not_supported(document):
    document["pours"][0]["kind"] = "LAYER_FILL"
    rejects(lambda: copper.from_document(document), "INVALID_FIELD", "/pours/0/kind", Stage.STRUCTURE)


@pytest.mark.parametrize("field", ["kind", "board_id", "revision", "editor_version", "input_sha256"])
def test_cross_capture_binding_checks_identity_even_with_matching_raw_digest(witness, raw, field):
    bad = replace(witness, **{field: {
        "kind": "jlceda-cli", "input_sha256": "b" * 64,
    }.get(field, "other")})
    rejects(lambda: copper.validate_binding(bad, raw, **PCB), "RAW_BINDING_MISMATCH",
            "/" + field, Stage.BUSINESS)


def test_unchanged_capture_digest_cannot_bind_modified_raw(witness, raw):
    changed = replace(raw, lines=(replace(raw.lines[0], width=3.2), raw.lines[1]))
    assert changed.input_sha256 == raw.input_sha256
    rejects(lambda: copper.validate_binding(witness, changed, **PCB), "RAW_BINDING_MISMATCH",
            "/raw_sha256", Stage.BUSINESS)


@pytest.mark.parametrize(("key", "wrong"), [("pcb_uuid", "other"), ("pcb_sha256", "a" * 64)])
def test_require_independent_pcb_metadata(witness, raw, key, wrong):
    rejects(lambda: copper.validate_binding(witness, raw, **(PCB | {key: wrong})),
            "PCB_BINDING_MISMATCH", "/" + key, Stage.BUSINESS)


@pytest.mark.parametrize("field", ["id", "parent_id", "layer", "net"])
def test_poured_identity_layer_and_net_are_not_swappable(witness, raw, field):
    bad = replace(witness, pours=(replace(witness.pours[0], **{field: "different"}), witness.pours[1]))
    rejects(lambda: copper.validate_binding(bad, raw, **PCB), "POUR_BINDING_MISMATCH",
            "/pours/0/" + field, Stage.BUSINESS)


def test_pours_and_diagnostic_region_set_must_be_complete(witness, raw):
    missing_pour = replace(witness, pours=(witness.pours[0],))
    rejects(lambda: copper.validate_binding(missing_pour, raw, **PCB),
            "POUR_BINDING_MISMATCH", "/pours", Stage.BUSINESS)
    first, second = witness.pours
    missing = replace(witness, pours=(replace(first, regions=first.regions[1:]), second))
    rejects(lambda: copper.validate_binding(missing, raw, **PCB),
            "CONFLICTING_CAPTURE", "/raw/diagnostics/items/0", Stage.BUSINESS)
    extra = replace(witness, pours=(first, replace(second, regions=(replace(first.regions[0], id="extra"),))))
    rejects(lambda: copper.validate_binding(extra, raw, **PCB),
            "MISSING_CAPTURE_EVIDENCE", "/pours/1/regions/0/id", Stage.BUSINESS)


@pytest.mark.parametrize(("field", "value"), [
    ("fill_status", "known"),
    ("fills", (Polygon(((0.0, 0.0), (1.0, 0.0), (0.0, 1.0))),)),
])
def test_cannot_bind_to_raw_already_asserting_effective_copper(witness, raw, field, value):
    changed = replace(raw, pours=(replace(raw.pours[0], **{field: value}), raw.pours[1]))
    updated = replace(witness, raw_sha256=copper.raw_sha256(changed))
    rejects(lambda: copper.validate_binding(updated, changed, **PCB),
            "CONFLICTING_RAW_COPPER", "/raw/pours/0/" + field, Stage.BUSINESS)


@pytest.mark.parametrize("key", ['["LAYER_FILL", "L2"]', ' ["LAYER_FILL"'])
def test_reject_tagged_lfill_even_in_incomplete_or_disguised_witness(witness, raw, key):
    bad_document = replace(witness, pours=(replace(witness.pours[0], parent_id=key), witness.pours[1]))
    rejects(lambda: copper.dumps(bad_document), "UNSUPPORTED_LAYER_FILL", "/pours/0/parent_id", Stage.BUSINESS)
    mixed = replace(raw, pours=(*raw.pours, replace(raw.pours[0], id="inner", parent_id=key)))
    updated = replace(witness, raw_sha256=copper.raw_sha256(mixed))
    rejects(lambda: copper.validate_binding(updated, mixed, **PCB),
            "UNSUPPORTED_LAYER_FILL", "/raw/pours/2/parent_id", Stage.BUSINESS)


def test_layer_fill_without_a_v1_row_is_still_detected_from_capture(witness, raw):
    items = raw.diagnostics.items
    marker = replace(items[-1], message="Inner layer polarity and freshness unverified",
                     primitive_ids=('["LAYER_FILL",2]',))
    changed = replace(raw, diagnostics=replace(raw.diagnostics, items=(*items[:-1], marker)))
    updated = replace(witness, raw_sha256=copper.raw_sha256(changed))
    rejects(lambda: copper.validate_binding(updated, changed, **PCB),
            "UNSUPPORTED_LAYER_FILL", "/raw/diagnostics/items/4", Stage.BUSINESS)


def test_no_live_inner_layer_marker_is_optional_and_other_warnings_are_preserved(witness, raw):
    items = raw.diagnostics.items
    unrelated = replace(items[-1], path="/pads", code="UNKNOWN_PAD_COPPER",
                        message="No exact v1 copper outline", primitive_ids=(raw.pads[0].id,))
    changed = replace(raw, diagnostics=replace(raw.diagnostics, items=(*items[:-1], unrelated)))
    updated = replace(witness, raw_sha256=copper.raw_sha256(changed))
    assert copper.validate_binding(updated, changed, **PCB) is None
    assert changed.diagnostics.items[-1] == unrelated


@pytest.mark.parametrize(("code", "path", "mutation"), [
    ("MISSING_CAPTURE_EVIDENCE", "/pours/0/id", lambda items: items[:2] + items[3:]),
    ("CONFLICTING_CAPTURE", "/raw/diagnostics/items/5", lambda items: (*items, items[0])),
    ("CONFLICTING_CAPTURE", "/raw/diagnostics/items/0",
     lambda items: (replace(items[0], path="/pads"), *items[1:])),
    ("CONFLICTING_CAPTURE", "/raw/diagnostics/items/0",
     lambda items: (replace(items[0], code="VERIFIED_COPPER"), *items[1:])),
])
def test_witness_cannot_supersede_inconsistent_raw_capture_evidence(witness, raw, code, path, mutation):
    changed = replace(raw, diagnostics=replace(raw.diagnostics, items=mutation(raw.diagnostics.items)))
    updated = replace(witness, raw_sha256=copper.raw_sha256(changed))
    rejects(lambda: copper.validate_binding(updated, changed, **PCB), code, path, Stage.BUSINESS)
