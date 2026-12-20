"""Invented native journals and a CLI-shaped test double; no Git or editor needed."""

from dataclasses import replace
from decimal import localcontext
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
from sys import float_info

import pytest

from jlceda_sipi.adapters.jlceda import saved_pad_center_candidates_mil
from jlceda_sipi.adapters.jlceda._project import documents
from jlceda_sipi.contracts import ContractError, RawBoard, dumps, from_document


_PCB, _DEVICE, _FOOTPRINT = "invented-pcb", "invented-device", "invented-footprint"
_TX, _RX = "part-tx", "part-rx"
_PLUS, _MINUS = "local-plus", "local-minus"
_NAME = "Invented test device"


def _json(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _land(pin, dx, dy):
    return dict(groupId=0, layerId=1, locked=False, zIndex=-1, netName="", num=pin,
                centerX=dx, centerY=dy, padAngle=0, hole=None, plated=False, padType="TEST",
                defaultPad=dict(padType="RECT", width=12.71342, height=4.321, radius=0),
                specialPad=[], padOffsetX=0, padOffsetY=0, relativeAngle=0,
                topSolderExpansion=None, bottomSolderExpansion=None, topPasteExpansion=None,
                bottomPasteExpansion=None, connectMode=None, spokeSpace=None, spokeWidth=None,
                spokeAngle=None, padLen=0, propagationDelay=0)


def _forms(*, source_name="mm"):
    return {
        ("CANVAS", "CANVAS"): dict(unit=source_name, originX=0, originY=0),
        ("LAYER", '["LAYER",1]'): dict(layerId=1, layerType="TOP", use=True),
    }


def _bundle():
    footprint = {**_forms(), ("META", "META"): dict(title="Invented lands", source=""),
                 ("PAD", _PLUS): _land("1", 0.01234, 3.32456),
                 ("PAD", _MINUS): _land("2", -0.01000001, -2.3456789)}
    device = {("META", "META"): dict(title=_NAME, source="", attributes={
        "Designator": "J?", "Footprint": _FOOTPRINT, "Add into BOM": "no", "Convert to PCB": "yes",
    })}
    pcb = {**_forms(), ("META", "META"): dict(title="Invented board"),
           ("NET", '["NET","P"]'): {}, ("NET", '["NET","N"]'): {},
           ("LINE", "unrelated-route"): dict(netName="P", startX=-101, startY=99,
                                             endX=-102, endY=99, layerId=1),
           ("PAD", "free-ground-pad"): dict(netName="GND", layerId=2)}
    for owner, ref, x in ((_TX, "TA", 13.2234567), (_RX, "RA", 44.9712)):
        pcb["COMPONENT", owner] = dict(
            x=x, y=-10.02, angle=0, layerId=1, groupId=0, locked=False, zIndex=-1,
            footprintPrimitives=True, attrs={"DeviceName": _json(dict(name=_NAME, source="", uuid=_DEVICE))},
        )
        for name, value in (("Designator", ref), ("Device", _DEVICE), ("Footprint", _FOOTPRINT)):
            pcb["ATTR", owner + name] = dict(parentId=owner, key=name, value=value, mirror=False)
        for pin, local, net in (("1", _PLUS, "P"), ("2", _MINUS, "N")):
            pcb["PAD_NET", _json(["PAD_NET", owner, pin, local])] = dict(
                padNet=net, padLen=0, propagationDelay=0,
            )
    return {_FOOTPRINT: ("FOOTPRINT", "1", footprint), _DEVICE: ("DEVICE", "1", device),
            _PCB: ("PCB", "1", pcb)}


def _source(bundle):
    def line(kind, key, body):
        header = _json(dict(type=kind) if key is None else dict(type=kind, id=key))
        payload = "" if body is None else _json(body)
        return f"{header}||{payload}|"

    lines = []
    for uuid, (kind, version, rows) in bundle.items():
        lines.append(line("DOCHEAD", None, dict(docType=kind, uuid=uuid, version=version)))
        lines.extend(line(kind, key, body) for (kind, key), body in rows.items())
    return "\n".join(lines).removesuffix("|").encode("utf-8")


def _raw_revision(source):
    return next(doc.state_sha256 for doc in documents(BytesIO(source), "invented fixture") if doc.uuid == _PCB)


def _projected_pad(owner, local, endpoint, net, center):
    x, y = center
    w, h = 12.7 / 2, 4.3 / 2
    return dict(id=owner + local, endpoint=endpoint, net=net, layers=["1"], center=[x, y],
                copper=[dict(outline=[[x-w, y-h], [x+w, y-h], [x+w, y+h], [x-w, y+h]])])


def _cli_projection_test_double(source):
    return from_document(RawBoard, dict(
        version="1.0", kind="jlceda-cli", board_id="invented-board-hash", revision=_raw_revision(source),
        editor_version="4.1.128", input_sha256="1" * 64, coordinates_unit="mil", stack_unit="mil",
        x_positive="right", y_positive="up", layers=[dict(id="1", kind="copper", thickness=1.4)],
        selection=dict(version="1.0", pair=dict(p=dict(net="P", from_pad="TA.1", to_pad="RA.1"),
                                                 n=dict(net="N", from_pad="TA.2", to_pad="RA.2"))),
        pads=[_projected_pad(_TX, _PLUS, "TA.1", "P", (13.2, -6.7)),
              _projected_pad(_RX, _MINUS, "RA.2", "N", (45.0, -12.4)),
              _projected_pad(_TX, _MINUS, "TA.2", "N", (13.2, -12.4)),
              _projected_pad(_RX, _PLUS, "RA.1", "P", (45.0, -6.7))],
        lines=[dict(id="unrelated-route", layer="1", net="P", start=[-101, 99], end=[-102, 99],
                    width=9, locked=False)],
        arcs=[], vias=[], pours=[],
    ))


def _pins(source, raw):
    return dict(pcb_uuid=_PCB, pcb_sha256=sha256(source).hexdigest(),
                raw_sha256=sha256(dumps(raw, indent=None).encode("utf-8")).hexdigest())


def _query(source, raw):
    return saved_pad_center_candidates_mil(source, raw, **_pins(source, raw))


def _fractions(x, y):
    return Fraction(x), Fraction(y)


@pytest.fixture
def pair():
    source = _source(_bundle())
    return source, _cli_projection_test_double(source)


def test_exact_centers_use_saved_placement_and_local_land_only(pair):
    source, raw = pair
    before = dumps(raw)
    with localcontext() as context:
        context.prec = 3  # An ambient Decimal rounding mode cannot affect the native sums.
        found = _query(source, raw)
    assert found == {
        _TX + _PLUS: _fractions("13.2357967", "-6.69544"),
        _TX + _MINUS: _fractions("13.21345669", "-12.3656789"),
        _RX + _PLUS: _fractions("44.98354", "-6.69544"),
        _RX + _MINUS: _fractions("44.96119999", "-12.3656789"),
    }
    assert all(type(number) is Fraction for pair in found.values() for number in pair)
    assert dumps(raw) == before

    # Shift a route (in both independently repinned inputs) and decorate the
    # designator text. Neither supplies a component transform or a center.
    bundle = _bundle()
    board = bundle[_PCB][2]
    board["LINE", "unrelated-route"].update(startX=300, endX=400, startY=0, endY=0)
    board["ATTR", _TX + "Designator"].update(x=999, y=500, angle=90, mirror=True, reverse=True)
    changed = _source(bundle)
    aligned = replace(raw, revision=_raw_revision(changed), lines=(
        replace(raw.lines[0], start=(300, 0), end=(400, 0)),
    ))
    assert _query(changed, aligned) == found


def test_full_byte_pin_detects_library_only_edit_with_same_pcb_revision(pair):
    source, raw = pair
    changed = source.replace(b'"centerX":0.01234', b'"centerX":0.00234')
    assert source != changed and _raw_revision(changed) == raw.revision
    with pytest.raises(ContractError, match="PCB_BINDING_MISMATCH"):
        saved_pad_center_candidates_mil(changed, raw, **_pins(source, raw))
    # Repinning this synthetic original is a different association. Its changed
    # native center is still in the same observed grid cell, with identical route data.
    assert _query(changed, raw)[_TX + _PLUS] == _fractions("13.2257967", "-6.69544")


def test_exact_decimals_distinguish_near_half_grid_from_a_tie():
    bundle = _bundle()
    bundle[_PCB][2]["COMPONENT", _TX]["x"] = 13.2
    source = _source(bundle).replace(b'"centerX":0.01234', b'"centerX":0.04999999999999999999')
    raw = _cli_projection_test_double(source)
    assert _query(source, raw)[_TX + _PLUS][0] == Fraction("13.24999999999999999999")


@pytest.mark.parametrize("x", [13.25, -13.25])
def test_real_half_grid_boundary_is_not_rounded_in_either_direction(x):
    bundle = _bundle()
    bundle[_PCB][2]["COMPONENT", _TX]["x"] = x
    bundle[_FOOTPRINT][2]["PAD", _PLUS]["centerX"] = 0
    source = _source(bundle)
    with pytest.raises(ContractError, match="AMBIGUOUS_PAD_GRID"):
        _query(source, _cli_projection_test_double(source))


@pytest.mark.parametrize(("patches", "code"), [
    (dict(raw_sha256="0" * 64), "RAW_BINDING_MISMATCH"),
    (dict(pcb_sha256="0" * 64), "PCB_BINDING_MISMATCH"),
    (dict(pcb_uuid=_FOOTPRINT), "PCB_BINDING_MISMATCH"),
    (dict(pcb_uuid="invented/private/board"), "PCB_BINDING_MISMATCH"),
])
def test_wrong_pins_fail_without_exposing_the_source(pair, patches, code):
    source, raw = pair
    with pytest.raises(ContractError, match=code) as exc:
        saved_pad_center_candidates_mil(source, raw, **(_pins(source, raw) | patches))
    assert "invented/private/board" not in dumps(exc.value.diagnostics)
    assert exc.value.__context__ is None and exc.value.__cause__ is None


@pytest.mark.parametrize(("patches", "code"), [
    (dict(editor_version="4.1.129"), "UNSUPPORTED_SERIALIZER"),
    (dict(revision="invented-private-other-revision"), "SOURCE_CHANGED"),
    (dict(coordinates_unit="mm"), "UNKNOWN_UNITS"),
    (dict(y_positive="down"), "UNKNOWN_UNITS"),
    (dict(x_positive="left"), "UNKNOWN_UNITS"),
    (dict(kind="synthetic"), "INVALID_RAW_BOARD"),
    (dict(input_sha256=None), "INVALID_RAW_BOARD"),
    (dict(board_id="private-\udfff"), "INVALID_RAW_BOARD"),
])
def test_raw_must_have_matching_capture_version_revision_and_coordinates(pair, patches, code):
    source, raw = pair
    corrupt = replace(raw, **patches)
    pins = _pins(source, raw) if "board_id" in patches else _pins(source, corrupt)
    with pytest.raises(ContractError, match=code) as exc:
        saved_pad_center_candidates_mil(source, corrupt, **pins)
    assert "invented-private-other-revision" not in dumps(exc.value.diagnostics)
    assert exc.value.__context__ is None and exc.value.__cause__ is None


@pytest.mark.parametrize(("patches", "code"), [
    (dict(center=(13.3, -6.7)), "PAD_PROJECTION_MISMATCH"),
    (dict(center=(13.21, -6.7)), "PAD_PROJECTION_MISMATCH"),  # Within the cell, but not its grid value.
    (dict(id="wrong-private-instance-id"), "PAD_BINDING_MISMATCH"),
    (dict(layers=("2",)), "INVALID_RAW_BOARD"),
    (dict(net="N"), "INVALID_RAW_BOARD"),
    (dict(copper=()), "UNSUPPORTED_PAD_SOURCE"),
])
def test_raw_endpoint_binding_and_observed_cell_are_checked(pair, patches, code):
    source, raw = pair
    changed = replace(raw, pads=(replace(raw.pads[0], **patches), *raw.pads[1:]))
    with pytest.raises(ContractError, match=code) as exc:
        _query(source, changed)
    assert all(not item.primitive_ids for item in exc.value.diagnostics.items)
    assert "wrong-private-instance-id" not in dumps(exc.value.diagnostics)


@pytest.mark.parametrize(("section", "kind", "key", "patches"), [
    (_PCB, "COMPONENT", _TX, dict(angle=90)),
    (_PCB, "COMPONENT", _TX, dict(angle=False)),
    (_PCB, "COMPONENT", _TX, dict(layerId=2)),
    (_PCB, "COMPONENT", _TX, dict(footprintPrimitives=False)),
    (_PCB, "COMPONENT", _TX, dict(mirror=False)),
    (_PCB, "COMPONENT", _TX, dict(groupId=1)),
    (_PCB, "CANVAS", "CANVAS", dict(originX=5)),
    (_PCB, "CANVAS", "CANVAS", dict(transform=[-1, 0, 0, 1])),
    (_PCB, "CANVAS", "CANVAS", dict(unit="mil")),
    (_PCB, "PAD_NET", _json(["PAD_NET", _TX, "1", _PLUS]), dict(padOffsetY=7)),
    (_FOOTPRINT, "PAD", _PLUS, dict(relativeAngle=15)),
    (_FOOTPRINT, "PAD", _PLUS, dict(padAngle=90)),
    (_FOOTPRINT, "PAD", _PLUS, dict(padOffsetX=0.1)),
    (_FOOTPRINT, "PAD", _PLUS, dict(padOffsetY=0.1)),
    (_FOOTPRINT, "PAD", _PLUS, dict(hole={})),
    (_FOOTPRINT, "PAD", _PLUS, dict(specialPad=[{}])),
    (_FOOTPRINT, "PAD", _PLUS, dict(layerId=2)),
    (_FOOTPRINT, "PAD", _PLUS, dict(centerY=True)),
    (_FOOTPRINT, "PAD", _PLUS, dict(defaultPad=dict(padType="RECT", width=12, height=4, radius=1))),
    (_FOOTPRINT, "PAD", _PLUS, dict(defaultPad=dict(padType="ROUND", width=12, height=4, radius=0))),
])
def test_unsupported_native_pose_and_geometry_fail_closed(section, kind, key, patches):
    bundle = _bundle()
    bundle[section][2][kind, key].update(patches)
    source = _source(bundle)
    with pytest.raises(ContractError, match="UNSUPPORTED_PAD_SOURCE"):
        _query(source, _cli_projection_test_double(source))


def test_rectangle_projection_can_disagree_with_center_still_on_the_grid(pair):
    source, raw = pair
    changed = source.replace(b'"width":12.71342', b'"width":8.7')
    assert _raw_revision(changed) == raw.revision
    with pytest.raises(ContractError, match="PAD_PROJECTION_MISMATCH"):
        _query(changed, raw)


@pytest.mark.parametrize("axis,size", [("width", b"12.71342"), ("height", b"4.321")])
def test_finite_native_size_can_overflow_when_projected_to_a_tenth(pair, axis, size):
    source, raw = pair
    # Immediately below the float64 overflow midpoint. On the nearest tenth
    # grid it is exactly at the midpoint, which cannot be represented.
    midpoint = int(float_info.max) + 2**970
    lexeme = f"{midpoint - 1}.99"
    assert float(lexeme) == float_info.max
    name = f'"{axis}":'.encode("ascii")
    changed = source.replace(name + size, name + lexeme.encode("ascii"), 1)
    assert changed != source and _raw_revision(changed) == raw.revision
    with pytest.raises(ContractError, match="UNSUPPORTED_PAD_SOURCE") as exc:
        _query(changed, raw)
    assert lexeme not in dumps(exc.value.diagnostics)
    assert exc.value.__context__ is None and exc.value.__cause__ is None


def test_overflowing_corners_do_not_count_as_a_finite_rectangle_projection():
    bundle = _bundle()
    bundle[_PCB][2]["COMPONENT", _RX]["x"] = 1.7e308
    for land in (_PLUS, _MINUS):
        row = bundle[_FOOTPRINT][2]["PAD", land]
        row["defaultPad"]["width"] = 1.7e308
        row["centerX"] = 0
    source = _source(bundle)
    raw = _cli_projection_test_double(source)
    raw = replace(raw, pads=tuple(replace(pad, center=(1.7e308, pad.center[1]))
                                  if pad.id.startswith(_RX) else pad for pad in raw.pads))
    with pytest.raises(ContractError, match="PAD_PROJECTION_MISMATCH") as exc:
        _query(source, raw)
    assert exc.value.__context__ is None and exc.value.__cause__ is None


@pytest.mark.parametrize("section", [_PCB, _FOOTPRINT])
@pytest.mark.parametrize(("key", "layer"), [
    ('["LAYER",1.0]', 1.0),  # Numerical alias of the real TOP ID.
    ('["LAYER",true]', True),
    ('["LAYER",4.0]', 4),
    ('["LAYER",4]', 4.0),
    ('["LAYER",4]', 5),
    ('["LAYER", 2]', 2),  # Distinct lexical key for a valid integer ID.
])
def test_all_native_layer_identities_are_strict_and_unique(section, key, layer):
    bundle = _bundle()
    records = bundle[section][2]
    records["LAYER", '["LAYER",2]'] = dict(layerId=2, layerType="BOTTOM", use=True)
    records["LAYER", key] = dict(layerId=layer, layerType="BOTTOM", use=True)
    source = _source(bundle)
    with pytest.raises(ContractError, match="PAD_BINDING_MISMATCH") as exc:
        _query(source, _cli_projection_test_double(source))
    assert exc.value.__context__ is None and exc.value.__cause__ is None


def test_distinct_integer_non_top_layers_are_allowed(pair):
    source, raw = pair
    bundle = _bundle()
    for section in (_PCB, _FOOTPRINT):
        records = bundle[section][2]
        records["LAYER", '["LAYER",2]'] = dict(layerId=2, layerType="BOTTOM", use=True)
        records["LAYER", '["LAYER",3]'] = dict(layerId=3, layerType="TOP_SILK", use=True)
    changed = _source(bundle)
    assert _query(changed, _cli_projection_test_double(changed)) == _query(source, raw)


@pytest.mark.parametrize("problem", ["device", "footprint", "net", "local", "number", "extra-pin", "alias",
                                    "free-pad", "duplicate-attribute", "duplicate-uuid", "wrong-top"])
def test_conflicting_or_ambiguous_live_bindings_are_not_selected(problem):
    bundle = _bundle()
    pcb, footprint = bundle[_PCB][2], bundle[_FOOTPRINT][2]
    if problem == "device":
        pcb["ATTR", _TX + "Device"]["value"] = "invented-other-device"
    elif problem == "footprint":
        bundle[_DEVICE][2]["META", "META"]["attributes"]["Footprint"] = "other-footprint"
    elif problem == "net":
        del pcb["NET", '["NET","N"]']
    elif problem in {"local", "number", "extra-pin", "alias"}:
        key = _json(["PAD_NET", _TX, "1", _PLUS])
        body = pcb[key_kind := ("PAD_NET", key)].copy()
        if problem in {"local", "number"}:
            del pcb[key_kind]
        if problem == "local":
            key = _json(["PAD_NET", _TX, "1", "unknown-local"])
        elif problem == "number":
            key = _json(["PAD_NET", _TX, "X", _PLUS])
        elif problem == "extra-pin":
            key = _json(["PAD_NET", _TX, "3", "not-selected"])
            body["padNet"] = "GND"
        else:
            key = key.replace(",", ", ")
        pcb["PAD_NET", key] = body
    elif problem == "free-pad":
        pcb["PAD", "free-ground-pad"]["netName"] = "N"
    elif problem == "duplicate-attribute":
        pcb["ATTR", "invented-duplicate-attr"] = pcb["ATTR", _RX + "Designator"].copy()
    elif problem == "wrong-top":
        footprint["LAYER", '["LAYER",1]']["layerType"] = "BOTTOM"
    source = _source(bundle)
    if problem == "duplicate-uuid":
        source += b"\n" + _source({_FOOTPRINT: bundle[_FOOTPRINT]})
    with pytest.raises(ContractError, match="PAD_BINDING_MISMATCH"):
        _query(source, _cli_projection_test_double(source))


def test_library_documents_are_scoped_not_merged_even_for_matching_local_ids(pair):
    _, raw = pair
    bundle = _bundle()
    original = bundle[_FOOTPRINT][2]
    decoy = {**original, ("PAD", _PLUS): _land("1", 80, 90)}
    bundle["irrelevant-footprint"] = ("FOOTPRINT", "1", decoy)
    assert _query(_source(bundle), raw)[_TX + _PLUS] == _fractions("13.2357967", "-6.69544")

    # The selected pad is deleted; the other footprint and the PCB both
    # contain the same local ID but cannot supply its provenance.
    original["PAD", _PLUS] = None
    bundle[_PCB][2]["PAD", _PLUS] = _land("1", 0.01234, 3.32456)
    source = _source(bundle)
    with pytest.raises(ContractError, match="UNSUPPORTED_PAD_SOURCE"):
        _query(source, _cli_projection_test_double(source))


def test_attrs_cannot_be_found_in_a_different_pcb():
    bundle = _bundle()
    decoy = _bundle()[_PCB][2]
    bundle["another-pcb"] = ("PCB", "1", decoy)
    del bundle[_PCB][2]["ATTR", _TX + "Designator"]
    source = _source(bundle)
    with pytest.raises(ContractError, match="PAD_BINDING_MISMATCH"):
        _query(source, _cli_projection_test_double(source))


@pytest.mark.parametrize(("needle", "mutation"), [
    (b'"centerX":0.01234', b'"centerX":1e-900'),
    (b'"centerX":0.01234', b'"centerX":NaN'),
    (b'"centerX":0.01234', rb'"centerX":1,"invented-private-\ud800":0'),
    (b'"centerX":0.01234', b'"centerX":0,"centerX":1'),
    (b'"centerX":0.01234', b'"invented-private-text":"\xff"'),
])
def test_strict_parser_also_applies_to_embedded_library_bytes(pair, needle, mutation):
    source, raw = pair
    changed = source.replace(needle, mutation)
    assert changed != source
    with pytest.raises(ContractError, match="BAD_RECORD") as exc:
        _query(changed, raw)
    assert "invented-private" not in dumps(exc.value.diagnostics)
    assert exc.value.__context__ is None and exc.value.__cause__ is None


def test_malformed_nested_device_link_is_also_redacted():
    bundle = _bundle()
    placement = bundle[_PCB][2]["COMPONENT", _TX]
    placement["attrs"]["DeviceName"] = r'{"name":"invented-private-\udfff","source":"","uuid":""}'
    source = _source(bundle)
    with pytest.raises(ContractError, match="UNSUPPORTED_PAD_SOURCE") as exc:
        _query(source, _cli_projection_test_double(source))
    assert "invented-private" not in dumps(exc.value.diagnostics)
    assert exc.value.__context__ is None and exc.value.__cause__ is None


@pytest.mark.parametrize("uuid", [_PCB, _DEVICE, _FOOTPRINT])
def test_each_referenced_document_must_use_the_observed_native_version(uuid):
    bundle = _bundle()
    kind, _, rows = bundle[uuid]
    bundle[uuid] = kind, "2", rows
    source = _source(bundle)
    with pytest.raises(ContractError, match="UNSUPPORTED_PAD_SOURCE"):
        _query(source, _cli_projection_test_double(source))
