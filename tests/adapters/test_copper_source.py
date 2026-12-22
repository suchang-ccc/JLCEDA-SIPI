"""Synthetic PCB journals only. Pins are set without reading a sidecar."""

from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
from math import copysign
from pathlib import Path

import pytest

from jlceda_sipi.adapters.jlceda import _copper, verify_copper_source
from jlceda_sipi.adapters.jlceda._project import documents
from jlceda_sipi.contracts import ContractError, RawBoard, copper, dumps, loads


_PCB_UUID = "invented-selected-pcb"
_SOURCE = b"""\
{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"other-pcb"}|
{"type":"META","id":"META"}||{"title":"Not selected"}|
{"type":"POUR","id":"boundary-a"}||{"netName":"OTHER","layerId":1}|
{"type":"POURED","id":"[\\"POURED\\",\\"boundary-a\\"]"}||{"pourFill":[{"id":"region-z","path":[[0,0,"R",1,1]],"fill":true,"strokeWidth":0}]}|
{"type":"LAYER_FILL","id":"[\\"LAYER_FILL\\",1]"}||{"fill":[]}|
{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"invented-selected-pcb"}|
{"type":"META","id":"META"}||{"title":"Selected synthetic PCB"}|
{"type":"POUR","id":"poured-b"}||{"netName":"REF","layerId":2}|
{"type":"POURED","id":"[\\"POURED\\",\\"poured-b\\"]"}||{"pourFill":[]}|
{"type":"POUR","id":"boundary-a"}||{"netName":"GND","layerId":2}|
{"type":"POURED","id":"[\\"POURED\\",\\"boundary-a\\"]"}||{"pourFill":[{"id":"obsolete"}]}|
{"type":"LAYER_FILL","id":"[\\"LAYER_FILL\\",2]"}||{"fill":[]}|
{"type":"LAYER_FILL","id":"[\\"LAYER_FILL\\",2]"}|||
{"type":"POURED","id":"[\\"POURED\\",\\"boundary-a\\"]"}||{"pourFill":[{"id":"region-z","fill":true,"strokeWidth":0,"path":[[-7,-4.0,"L",14,-4.0,14,7.5,-7,7.5,-7,-4.0],[2,0.0,"ARC",-90,1,-1.25,"L",-1.25,-1.25,"ARC",-90.0,-2,0.0]]},{"id":"region-a","fill":false,"strokeWidth":1.5,"path":[[-0.0,2,"L",9007199254740993,2.0]]}]}"""
_STROKE = b'"strokeWidth":1.5'
_LOSSY_STROKE = b'"strokeWidth":1.50000000000000001'


def _pins(source, raw):
    return dict(pcb_uuid=_PCB_UUID, pcb_sha256=sha256(source).hexdigest(),
                raw_sha256=sha256(dumps(raw, indent=None).encode("utf-8")).hexdigest())


def _revision(source, raw):
    docs = documents(BytesIO(source), "synthetic fixture source")
    revisions = {doc.uuid: doc.state_sha256 for doc in docs}
    return replace(raw, revision=revisions[_PCB_UUID])


@pytest.fixture
def raw():
    sample = Path(__file__).resolve().parents[2] / "examples/contracts/synthetic-copper-witness.raw-board.v1.json"
    record = loads(RawBoard, sample.read_bytes())
    return _revision(_SOURCE, replace(
        record, editor_version="4.1.128",
        layers=tuple(replace(layer, id="1" if layer.id == "L1" else "2") if layer.kind == "copper" else layer
                     for layer in record.layers),
        lines=tuple(replace(line, layer="1") for line in record.lines),
        pads=tuple(replace(pad, layers=("1",)) for pad in record.pads),
        pours=tuple(replace(pour, layer="2") for pour in record.pours),
    ))


@pytest.mark.parametrize("strict", [False, True])
def test_exact_source_extraction_preserves_native_tokens_and_unknown_raw(raw, strict):
    pins = _pins(_SOURCE, raw)
    mode = {"require_exact_numbers": True} if strict else {}
    source = verify_copper_source(_SOURCE, raw, **pins, **mode)
    assert source.kind == "synthetic" and source.units == "native" and source.coverage == "UNKNOWN"
    assert {source.scale, source.axes, source.polarity, source.freshness} == {"UNVERIFIED"}
    assert source.input_sha256 == raw.input_sha256 != source.raw_sha256
    assert (source.pours[0].id, source.pours[0].parent_id, source.pours[0].layer, source.pours[0].net) == (
        "poured-a", "boundary-a", "2", "GND",
    )
    solid, stroke = source.pours[0].regions
    assert (solid.id, stroke.id, solid.fill, stroke.fill, stroke.strokeWidth) == (
        "region-z", "region-a", True, False, 1.5,
    )
    outer, opening = solid.path
    assert outer[:5] == (-7, -4.0, "L", 14, -4.0) and type(outer[3]) is int
    assert opening[2:6] == ("ARC", -90, 1, -1.25)
    assert (type(opening[3]), type(opening[10])) == (int, float)
    assert copysign(1, stroke.path[0][0]) == -1 and type(stroke.path[0][0]) is float
    assert stroke.path[0][3] == 9007199254740993 and type(stroke.path[0][3]) is int
    assert source.pours[1].id == "poured-b" and not source.pours[1].regions
    assert all(pour.fill_status == "unknown" and not pour.fills for pour in raw.pours)

    recorded = copper.loads(copper.dumps(source))
    assert verify_copper_source(_SOURCE, raw, **pins, **mode, expected=recorded) is recorded


@pytest.mark.parametrize(("token", "value"), [
    (b"1.50", 1.5), (b"15e-1", 1.5), (b"0.10", 0.1), (b"5e-324", 5e-324),
])
def test_strict_numbers_use_decimal_roundtrip_not_binary_equality_or_literal_spelling(raw, token, value):
    source = _SOURCE.replace(_STROKE, b'"strokeWidth":' + token)
    current = _revision(source, raw)
    pins = _pins(source, current)
    expected = verify_copper_source(source, current, **pins)
    actual = verify_copper_source(source, current, **pins, expected=expected, require_exact_numbers=True)
    assert actual is expected and actual.pours[0].regions[1].strokeWidth == value


@pytest.mark.parametrize(("needle", "replacement"), [
    (_STROKE, _LOSSY_STROKE),
    (b",9007199254740993,2.0", b",9007199254740993,2.00000000000000001"),
    (b'"ARC",-90.0', b'"ARC",-90.000000000000001'),
])
def test_strict_numbers_reject_loss_even_with_same_decoded_revision_and_matching_sidecar(raw, needle, replacement):
    source = _SOURCE.replace(needle, replacement)
    pins = _pins(source, raw)
    expected = replace(verify_copper_source(_SOURCE, raw, **_pins(_SOURCE, raw)), pcb_sha256=pins["pcb_sha256"])
    assert _revision(source, raw) == raw
    assert verify_copper_source(source, raw, **pins, expected=expected) is expected
    assert verify_copper_source(source, raw, **pins, expected=expected, require_exact_numbers=False) is expected

    for claim in (None, expected):
        with pytest.raises(ContractError, match="COPPER_SOURCE_PRECISION_LOSS") as fault:
            verify_copper_source(source, raw, **pins, expected=claim, require_exact_numbers=True)
        issue, = fault.value.diagnostics.items
        assert (issue.path, issue.primitive_ids) == ("/pours", ())
        assert replacement.decode("ascii") not in dumps(fault.value.diagnostics)
        assert fault.value.__context__ is None and fault.value.__cause__ is None


def test_strict_numbers_review_only_final_selected_poured_payloads(raw):
    # Loss in another PCB, a superseded record, and the selected parent POUR.
    source = _SOURCE.replace(b'"strokeWidth":0}]}', _LOSSY_STROKE + b"}]}").replace(
        b'{"id":"obsolete"}',
        b'{"id":"obsolete","fill":true,"path":[[0,0,"L",1,1]],' + _LOSSY_STROKE + b"}",
    ).replace(b'"GND","layerId":2', b'"GND","layerId":2,"otherNumber":1.50000000000000001')
    # Set then delete a separate POURED record; a footprint with the same
    # UUID is not the chosen PCB and also must not supply its own POURED.
    header = rb'{"type":"POURED","id":"[\"POURED\",\"gone\"]"}||'
    lossy = b'{"pourFill":[{"id":"invented-stale","fill":true,"path":[[0,0,"L",1,1]],' + _LOSSY_STROKE + b"}]}"
    source += b"|\n" + header + lossy + b"|\n" + header + b"|\n"
    source += b'{"type":"DOCHEAD"}||{"docType":"FOOTPRINT","uuid":"invented-selected-pcb"}|\n' + header + lossy
    assert source.count(_LOSSY_STROKE) == 4
    current = _revision(source, raw)
    witnessed = verify_copper_source(source, current, **_pins(source, current), require_exact_numbers=True)
    assert witnessed.pours == verify_copper_source(_SOURCE, raw, **_pins(_SOURCE, raw)).pours


@pytest.mark.parametrize("failure", ["missing", "stale", "wrong_payload_type"])
def test_strict_numbers_reject_incomplete_or_incompatible_observation(raw, monkeypatch, failure):
    # A final update whose decoded content is identical to the previous one.
    # An equal-valued stale observation must not hide the lost digits.
    latest = _SOURCE.splitlines()[-1].replace(_STROKE, _LOSSY_STROKE)
    source = _SOURCE + b"|\n" + latest
    pins = _pins(source, raw)
    expected = verify_copper_source(source, raw, **pins)
    observing = []

    def documents_with_observer_fault(records, label, *, state_records, observe):
        observing.append(observe is not None)

        def forward(kind, header, data, payload):
            if _LOSSY_STROKE.decode("ascii") in payload:
                if failure == "stale":
                    return
                payload = payload.encode("utf-8")
            observe(kind, header, data, payload)

        return documents(records, label, state_records=state_records,
                         observe=forward if observe is not None and failure != "missing" else None)

    monkeypatch.setattr(_copper, "documents", documents_with_observer_fault)
    assert verify_copper_source(source, raw, **pins, expected=expected) is expected
    with pytest.raises(ContractError, match="COPPER_SOURCE_PRECISION_UNAVAILABLE") as fault:
        verify_copper_source(source, raw, **pins, expected=expected, require_exact_numbers=True)
    assert observing == [False, True]
    issue, = fault.value.diagnostics.items
    assert (issue.path, issue.message, issue.primitive_ids) == (
        "/pours", "Cannot verify the selected native POURED number tokens", (),
    )
    assert fault.value.__context__ is None and fault.value.__cause__ is None


@pytest.mark.parametrize("option", [None, 1, 0, "invented-private-option", [True]])
def test_strict_number_option_requires_a_real_bool(raw, option):
    with pytest.raises(ContractError, match="INVALID_OPTION") as fault:
        verify_copper_source(_SOURCE, raw, **_pins(_SOURCE, raw), require_exact_numbers=option)
    issue, = fault.value.diagnostics.items
    assert (issue.path, issue.message, issue.primitive_ids) == (
        "/require_exact_numbers", "require_exact_numbers must be a boolean", (),
    )
    assert fault.value.__context__ is None and fault.value.__cause__ is None


@pytest.mark.parametrize(("case", "code"), [
    ("uuid", "PCB_BINDING_MISMATCH"),
    ("revision", "SOURCE_CHANGED"),
    ("shape", "INVALID_FIELD"),
    ("raw_binding", "CONFLICTING_RAW_COPPER"),
    ("expected", "COPPER_WITNESS_MISMATCH"),
])
def test_strict_numbers_do_not_hide_existing_rejections(raw, case, code):
    source = _SOURCE.replace(_STROKE, _LOSSY_STROKE)
    expected = None
    if case == "revision":
        raw = replace(raw, revision="0" * 64)
    elif case == "shape":
        source = source.replace(b",14,7.5", b",true,7.5")
        raw = _revision(source, raw)
    elif case == "raw_binding":
        raw = replace(raw, pours=(replace(raw.pours[0], fill_status="known"), raw.pours[1]))
    elif case == "expected":
        expected = replace(verify_copper_source(source, raw, **_pins(source, raw)), pcb_sha256="0" * 64)
    pins = _pins(source, raw)
    if case == "uuid":
        pins["pcb_uuid"] = "invented-absent-pcb"
    with pytest.raises(ContractError, match=code):
        verify_copper_source(source, raw, **pins, expected=expected, require_exact_numbers=True)


@pytest.mark.parametrize("change", ["type", "signed-zero", "arc", "path-order", "region-order", "stroke", "owner"])
def test_sidecar_content_must_independently_match_source_not_merely_ids(raw, change):
    pins = _pins(_SOURCE, raw)
    baseline = verify_copper_source(_SOURCE, raw, **pins)
    forged = json.loads(copper.dumps(baseline))
    regions = forged["pours"][0]["regions"]
    paths = regions[0]["path"]
    if change == "type":
        paths[0][3] = 14.0
    elif change == "signed-zero":
        regions[1]["path"][0][0] = 0.0
    elif change == "arc":
        paths[1][3] = -89
    elif change == "path-order":
        paths.reverse()
    elif change == "region-order":
        regions.reverse()
    elif change == "stroke":
        regions[1]["strokeWidth"] = 2
    elif change == "owner":
        forged["pours"][1]["regions"].append(regions.pop())
    changed = copper.from_document(forged)
    if change in ("type", "signed-zero"):
        assert changed == baseline  # deliberately too permissive for native evidence
    assert copper.validate_binding(changed, raw, pcb_uuid=pins["pcb_uuid"], pcb_sha256=pins["pcb_sha256"]) is None
    with pytest.raises(ContractError, match="COPPER_WITNESS_MISMATCH"):
        verify_copper_source(_SOURCE, raw, **pins, expected=changed)


def test_invalid_expected_witness_does_not_expose_contract_error(raw):
    pins = _pins(_SOURCE, raw)
    witness = verify_copper_source(_SOURCE, raw, **pins)
    invalid = replace(witness, coverage="invented-private-coverage")
    with pytest.raises(ContractError, match="INVALID_FIELD") as fault:
        verify_copper_source(_SOURCE, raw, **pins, expected=invalid)
    assert "invented-private-coverage" not in dumps(fault.value.diagnostics)
    assert fault.value.__context__ is None and fault.value.__cause__ is None
    assert verify_copper_source(_SOURCE, raw, **pins, expected=witness) is witness


def test_independent_pcb_uuid_and_exact_byte_pins_are_required(raw):
    pins = _pins(_SOURCE, raw)
    for uuid, error in (("missing", "PCB_BINDING_MISMATCH"), ("other-pcb", "SOURCE_CHANGED")):
        with pytest.raises(ContractError, match=error):
            verify_copper_source(_SOURCE, raw, **(pins | {"pcb_uuid": uuid}))
    with pytest.raises(ContractError, match="PCB_BINDING_MISMATCH"):
        verify_copper_source(_SOURCE + b"|", raw, **pins)  # same state, different bytes

    old = _SOURCE.replace(b",14,7.5", b",13,7.5")
    with pytest.raises(ContractError, match="SOURCE_CHANGED"):
        verify_copper_source(old, raw, **_pins(old, raw))
    modified_raw = replace(raw, lines=(replace(raw.lines[0], width=4), raw.lines[1]))
    assert modified_raw.input_sha256 == raw.input_sha256
    with pytest.raises(ContractError, match="RAW_BINDING_MISMATCH"):
        verify_copper_source(_SOURCE, modified_raw, **pins)


@pytest.mark.parametrize(("change", "error"), [
    (lambda pours: (replace(pours[0], fill_status="known"), pours[1]), "CONFLICTING_RAW_COPPER"),
    (lambda pours: (pours[0],), "POUR_BINDING_MISMATCH"),
    (lambda pours: (pours[0], replace(pours[1], parent_id=pours[0].parent_id)), "DUPLICATE_ID"),
])
def test_locked_raw_cannot_already_claim_coverage_or_bind_a_partial_parent_set(raw, change, error):
    modified = replace(raw, pours=change(raw.pours))
    with pytest.raises(ContractError, match=error):
        verify_copper_source(_SOURCE, modified, **_pins(_SOURCE, modified))


@pytest.mark.parametrize(("old", "new", "error"), [
    (b'"GND","layerId":2', b'"WRONG","layerId":2', "POUR_BINDING_MISMATCH"),
    (b'"GND","layerId":2', b'"GND","layerId":1', "POUR_BINDING_MISMATCH"),
    (b'"GND","layerId":2', b'"GND","layerId":true', "INVALID_PARENT"),
    (b'"POUR","id":"boundary-a"}||{"netName":"GND"', b'"POUR","id":"wrong"}||{"netName":"GND"', "INVALID_PARENT"),
    (b'"pourFill":[]}', b'"differentFill":[]}', "UNSUPPORTED_POURED"),
    (b'"strokeWidth":1.5', b'"strokeWidth":true', "INVALID_FIELD"),
    (b',14,7.5', b',true,7.5', "INVALID_FIELD"),
    (b',-90,1,-1.25', b',-90,1', "INVALID_NATIVE_PATH"),
    (b'"ARC",-90,1', b'"R",-90,1', "INVALID_FIELD"),
    (b'"strokeWidth":1.5', b'"strokeWidth":1.5,"C:/invented/private-file":true', "UNKNOWN_FIELD"),
    (b'"id":"region-a"', b'"id":"region-z"', "DUPLICATE_ID"),
])
def test_reject_unsupported_or_unbound_active_native_records(raw, old, new, error):
    assert old in _SOURCE
    changed = _SOURCE.replace(old, new)
    matching_revision = _revision(changed, raw)
    with pytest.raises(ContractError, match=error) as fault:
        verify_copper_source(changed, matching_revision, **_pins(changed, matching_revision))
    assert "C:/invented/private-file" not in dumps(fault.value.diagnostics)
    assert fault.value.__context__ is None and fault.value.__cause__ is None


@pytest.mark.parametrize(("needle", "bad"), [
    (b'"strokeWidth":1.5', b'"strokeWidth":1e-900'),
    (b',-90,1,-1.25', b',-90,1,-1e-900'),
    (b'"strokeWidth":1.5', b'"strokeWidth":NaN'),
    (b'"strokeWidth":1.5', b'"strokeWidth":' + str(10**400).encode("ascii")),
    (b'"strokeWidth":1.5', rb'"\ud800":1'),
    (b'"strokeWidth":1.5', rb'"strokeWidth":"\udfff"'),
    (b'"strokeWidth":1.5', b'"strokeWidth":1.5,"strokeWidth":1.5'),
    (b'"strokeWidth":1.5', b'"invented-private-fragment":'),
    (b'"strokeWidth":1.5', b'"invented-private-fragment":"\xff"'),
])
def test_native_decoder_rejects_bad_records_without_exposing_parser_error(raw, needle, bad):
    altered = _SOURCE.replace(needle, bad)
    assert altered != _SOURCE
    with pytest.raises(ContractError, match="BAD_RECORD") as fault:
        verify_copper_source(altered, raw, **_pins(altered, raw))
    diagnostic, = fault.value.diagnostics.items
    line = _SOURCE.count(b"\n") + 1
    assert diagnostic.message == f"PCB source:{line}: malformed record"
    assert fault.value.__context__ is None and fault.value.__cause__ is None


def test_nested_native_key_rejects_unpaired_escape_without_exposing_parent(raw):
    source = _SOURCE.replace(rb'[\"POURED\",\"boundary-a\"]', rb'[\"POURED\",\"sealed-\\ud800\"]')
    assert source != _SOURCE
    current = _revision(source, raw)
    with pytest.raises(ContractError) as fault:
        verify_copper_source(source, current, **_pins(source, current))
    issue, = fault.value.diagnostics.items
    assert (issue.code, issue.path, issue.message) == (
        "INVALID_PARENT", "/pours", "Expected a native POURED key with one parent ID",
    )
    assert fault.value.__context__ is None and fault.value.__cause__ is None


def test_layer_fill_is_rejected_even_if_not_represented_in_raw(raw):
    source = _SOURCE + b'|\n{"type":"LAYER_FILL","id":"inner"}||{"fill":[]}'
    current = _revision(source, raw)
    assert all("LAYER_FILL" not in pour.parent_id for pour in current.pours)
    with pytest.raises(ContractError, match="UNSUPPORTED_LAYER_FILL"):
        verify_copper_source(source, current, **_pins(source, current))


def test_duplicate_live_parent_key_cannot_be_a_second_witness_row(raw):
    source = _SOURCE + b'|\n{"type":"POURED","id":"[\\\"POURED\\\", \\\"boundary-a\\\"]"}||{"pourFill":[]}'
    current = _revision(source, raw)
    with pytest.raises(ContractError, match="DUPLICATE_ID"):
        verify_copper_source(source, current, **_pins(source, current))


def test_repeated_document_uuid_is_ambiguous_even_with_matching_old_revision(raw):
    source = _SOURCE + b"|\n" + _SOURCE
    with pytest.raises(ContractError, match="AMBIGUOUS_BOARD"):
        verify_copper_source(source, raw, **_pins(source, raw))
