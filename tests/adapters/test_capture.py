"""Synthetic CLI envelopes; the jlceda-cli branch below is not field evidence."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from shutil import copytree
import subprocess

import pytest

from jlceda_sipi.adapters.jlceda import Session, _capture, capture, capture_with_copper, discover
from jlceda_sipi.contracts import (
    ContractError, RawBoard, Selection, copper, dumps, loads, to_document,
)
from jlceda_sipi.contracts._validation import validate_normalization_dk


class FakeCLI:
    def __init__(self, board, selection, *, project_uuid="project-1"):
        self.path = board.index.parent / board.relative_path
        self.session = {"id": "2", "projectPath": str(board.index)}
        self.calls = []
        sample = Path("examples/contracts/raw-board.v1.json")
        raw = json.loads(sample.read_bytes())
        layers = [
            {"layerId": i, "kind": layer["kind"], "permittivity": layer.get("er"),
             "thickness": layer["thickness"], "zIndex": j}
            for j, (i, layer) in enumerate(zip((1, 10, 2), raw["layers"], strict=True))
        ]
        for pad in raw["pads"]:
            del pad["layers"]
            pad.update(layer=1, rotation=0, shape=["RECT", 8, 4, 0], special=[], hole=None)
        for line in raw["lines"]:
            line["layer"] = 1
        self.value = {
            "before": [project_uuid, board.document.uuid, "tab"],
            "after": [project_uuid, board.document.uuid, "tab"],
            "source": '{"type":"DOCHEAD"}||{"docType":"PCB"' + self.path.read_text(
                encoding="utf-8").split('{"type":"DOCHEAD"}||{"docType":"PCB"', 1)[1],
            "pair": to_document(selection)["pair"], "version": "4.1.test",
            "coordinates_unit": "mil", "x_positive": "right", "y_positive": "up",
            "stack": {"unit": "mm", "layers": layers},
            "pads": raw["pads"], "lines": raw["lines"], "arcs": [], "vias": [],
            "pours": [{"id": "filled", "layer": 2, "net": "GND", "parent_id": "parent",
                       "fills": [{"id": "part", "solid": True, "width": 0,
                                  "paths": [["R", -20, -10, 140, 20, 0, 0],
                                            [2, 1, "L", 3, 1, 3, 2, 2, 2]]}]}],
            "errors": [],
        }

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        assert not kwargs.get("shell")
        assert argv[0] == "lceda-pro"
        if argv[1:] == ["session", "list"]:
            value = [self.session]
        else:
            assert argv[1:5] == ["invoke", "--session", "2", "--code-file"]
            assert Path(argv[5]).name == "read.js"
            assert Path(argv[5]).is_file()
            value = {"source_after": self.value.get("source"), **self.value} if self.value else self.value
        output = json.dumps({"ok": True, "value": value}).encode()
        return subprocess.CompletedProcess(argv, 0, output)


@pytest.fixture
def sample(project, monkeypatch):
    selection = loads(Selection, Path("examples/contracts/selection.v1.json").read_bytes())
    session = Session("2", discover(project)[0])
    cli = FakeCLI(session.board, selection)
    monkeypatch.setattr(subprocess, "run", cli)
    return session, selection, cli


def _board_id_from_identity(project_uuid, path, pcb_uuid):
    return sha256(json.dumps([project_uuid, path, pcb_uuid], separators=(",", ":")).encode("ascii")).hexdigest()


def test_capture_board_identity_is_stable_across_tab_index_and_revision(sample):
    session, selection, cli = sample
    baseline = capture(session, selection)
    assert baseline.board_id == _board_id_from_identity("project-1", "pcb/a.epcb2", "doc-a")
    cli.value.update(before=["project-1", "doc-a", "new-tab"], after=["project-1", "doc-a", "new-tab"])
    assert capture(session, selection) == baseline

    index = session.board.index
    index.write_text('{"boards":[],"pcb_count":0,"synthetic-refresh":"新"}', encoding="utf-8")
    refreshed = discover(index)[0]
    assert refreshed.index_sha256 != session.board.index_sha256
    assert capture(replace(session, board=refreshed), selection) == baseline

    # Update the same saved and live route, not the project, path or document identity.
    cli.path.write_bytes(cli.path.read_bytes().replace(b'"width":5', b'"width":6'))
    cli.value["source"] = cli.value["source"].replace('"width":5', '"width":6')
    for line in cli.value["lines"]:
        line["width"] = 6
    updated = capture(replace(session, board=discover(index)[0]), selection)
    assert updated.board_id == baseline.board_id
    assert updated.revision != baseline.revision and updated.input_sha256 != baseline.input_sha256


def test_capture_board_identity_separates_selection_and_same_named_projects(sample, tmp_path, monkeypatch):
    session, selection, _ = sample
    first = capture(session, selection)
    other_board = discover(session.board.index)[1]
    monkeypatch.setattr(subprocess, "run", FakeCLI(other_board, selection))
    second = capture(replace(session, board=other_board), selection)
    assert second.board_id == _board_id_from_identity("project-1", "pcb/b.epcb2", "doc-b")

    copy = copytree(session.board.index.parent, tmp_path / "synthetic-other-project")
    same_named_board = discover(copy)[0]
    assert (same_named_board.relative_path, same_named_board.document) == (
        session.board.relative_path, session.board.document,
    )
    monkeypatch.setattr(subprocess, "run", FakeCLI(same_named_board, selection, project_uuid="project-2"))
    other = capture(replace(session, board=same_named_board), selection)
    assert other.board_id == _board_id_from_identity("project-2", "pcb/a.epcb2", "doc-a")
    assert len({first.board_id, second.board_id, other.board_id}) == 3


@pytest.mark.parametrize(("command", "value"), [
    ("session", b"1e-9999"), ("invoke", str(-(10**400)).encode("ascii")),
    ("invoke", rb'["\udfff"]'), ("session", rb'{"\ud800":0}'),
])
def test_bad_cli_response_values_are_not_ignored(sample, monkeypatch, command, value):
    session, selection, cli = sample

    def synthetic_invalid_cli(argv, **kwargs):
        result = cli(argv, **kwargs)
        if argv[1] == command:
            result.stdout = b'{"synthetic-sealed-field":' + value + b',' + result.stdout[1:]
        return result

    monkeypatch.setattr(subprocess, "run", synthetic_invalid_cli)
    with pytest.raises(ContractError) as caught:
        capture(session, selection)
    diagnostic, = caught.value.diagnostics.items
    assert (diagnostic.code, diagnostic.message) == (
        "INVALID_RESPONSE", "Expected a JSON response from lceda-pro",
    )
    assert caught.value.__context__ is None and caught.value.__cause__ is None


def test_bad_active_source_head_never_becomes_an_ignored_dynamic_field(sample):
    session, selection, cli = sample
    cli.value["source"] = cli.value["source"].replace('"uuid":"doc-a"', '"uuid":"doc-a","updateTime":1e-9999')
    with pytest.raises(ContractError) as caught:
        capture(session, selection)
    diagnostic, = caught.value.diagnostics.items
    assert (diagnostic.code, diagnostic.message) == (
        "INVALID_RESPONSE", "Incomplete or malformed JLCEDA result",
    )
    assert caught.value.__context__ is None and caught.value.__cause__ is None


def test_bad_active_source_value_never_replaces_a_saved_zero(sample):
    session, selection, cli = sample
    cli.path.write_bytes(cli.path.read_bytes().replace(b'"startX":0', b'"startX":0.0'))
    session = replace(session, board=discover(session.board.index)[0])
    cli.value["source"] = cli.value["source"].replace('"startX":0', '"startX":1e-9999')
    with pytest.raises(ContractError) as caught:
        capture(session, selection)
    diagnostic, = caught.value.diagnostics.items
    assert (diagnostic.code, diagnostic.message) == ("BAD_RECORD", "session:5: malformed record")
    assert caught.value.__context__ is None and caught.value.__cause__ is None


def test_read_only_reproducible_and_typed(sample):
    session, selection, cli = sample
    before = cli.path.read_bytes()
    raw = capture(session, selection)
    assert cli.path.read_bytes() == before
    assert raw.selection == selection and raw.editor_version == "4.1.test"
    assert raw.layers[0].er == 0 and raw.layers[1].er == 3.4
    assert raw.stack_unit == "mm" and raw.coordinates_unit == "mil"
    p_start = next(pad for pad in raw.pads if pad.endpoint == selection.pair.p.from_pad)
    assert p_start.copper[0].outline[0] == (-4, 3)
    assert raw.pours[0].fill_status == "unknown" and not raw.pours[0].fills
    assert any(i.code == "UNKNOWN_PLANE" for i in raw.diagnostics.items)
    assert loads(RawBoard, dumps(raw)) == raw
    assert "sample.eprj3" not in dumps(raw)
    assert cli.calls[0] == cli.calls[2] == ["lceda-pro", "session", "list"]
    assert json.loads(cli.calls[1][7]) == {"uuid": "doc-a", "pair": cli.value["pair"]}
    cli.value["lines"].reverse()
    assert capture(session, selection) == raw


def test_arc_via_and_inner_layer(sample):
    session, selection, cli = sample
    cli.value["arcs"] = [
        dict(cli.value["lines"][0], id=str(angle), angle=angle, start=[0, 0], end=[10, 0])
        for angle in (-90, 90)
    ]
    cli.value["vias"] = [dict(id="v", net="TX_N", center=[1, 2], drill=2, diameter=4,
                              type=0, locked=True)]
    for kind, items in (("ARC", cli.value["arcs"]), ("VIA", cli.value["vias"])):
        for item in items:
            header = {"type": kind, "id": item["id"]}
            data = dict(netName=item["net"], locked=item["locked"])
            if kind == "ARC":
                data.update(layerId=item["layer"], width=item["width"], angle=item["angle"], arcType="DOT",
                            startX=item["start"][0], startY=item["start"][1],
                            endX=item["end"][0], endY=item["end"][1])
            else:
                data.update(centerX=item["center"][0], centerY=item["center"][1],
                            holeDiameter=item["drill"], viaDiameter=item["diameter"], viaType="NORMAL")
            cli.value["source"] += "|\n" + json.dumps(header) + "||" + json.dumps(data)
    header = {"type": "LAYER_FILL", "id": '["LAYER_FILL",2]'}
    region = {"id": "region", "netName": "GND", "width": 0, "path": [["R", 1, 2, 3, 4, 0, 0]]}
    cli.value["source"] += "\n" + json.dumps(header) + "||" + json.dumps({"fill": [region]})
    cli.path.write_text(cli.value["source"], encoding="utf-8")
    session = Session("2", discover(session.board.index)[0])
    raw = capture(session, selection)
    assert tuple(a.clockwise for a in raw.arcs) == (True, False)
    assert raw.arcs[0].center == pytest.approx((5, -5))
    assert raw.arcs[1].center == pytest.approx((5, 5))
    assert (raw.vias[0].start_layer, raw.vias[0].end_layer) == ("1", "2")
    assert raw.pours[1].parent_id == header["id"] and raw.pours[1].fill_status == "unknown"
    assert not raw.pours[1].fills
    assert raw.pours[1].net == "GND"
    cli.value["arcs"].pop()
    with pytest.raises(ContractError, match="INCOMPLETE_ROUTES"):
        capture(session, selection)


@pytest.mark.parametrize(("mutation", "code"), [
    (lambda v: v.update(before=["other", "doc-b", "tab"]), "WRONG_BOARD"),
    (lambda v: v.update(after=["project-1", "doc-b", "tab2"]), "BOARD_CHANGED"),
    (lambda v: v.update(source=v["source"].replace('"width":5', '"width":6')), "SOURCE_CHANGED"),
    (lambda v: v.update(source_after=v["source"].replace('"width":5', '"width":6')), "SOURCE_CHANGED"),
    (lambda v: v["lines"][0].update(width=5.00003), "SOURCE_CHANGED"),
    (lambda v: v["pair"]["n"].update(to_pad="J3.2"), "SELECTION_MISMATCH"),
    (lambda v: v["pads"].pop(), "INVALID_ENDPOINT"),
    (lambda v: v.update(lines=[]), "INCOMPLETE_ROUTES"),
    (lambda v: v.update(coordinates_unit="px"), "UNKNOWN_UNITS"),
    (lambda v: v["stack"].update(unit="px"), "INVALID"),
    (lambda v: v["stack"].update(layers=[]), "EMPTY_RESULT"),
    (lambda v: v.update(errors=[{"code": "MISSING_API", "method": "pcb_Layer.getStackup"}]),
     "MISSING_API.*4.1.test.*getStackup"),
    (lambda v: v.clear(), "EMPTY_RESULT"),
])
def test_ok_is_not_enough(sample, mutation, code):
    session, selection, cli = sample
    mutation(cli.value)
    with pytest.raises(ContractError, match=code):
        capture(session, selection)


def test_no_fallback_to_first_board_or_different_project(sample):
    session, selection, cli = sample
    with pytest.raises(ContractError, match="BOARD_REQUIRED"):
        capture(Session("2"), selection)
    with pytest.raises(ContractError, match="STALE_BOARD"):
        capture(replace(session, board=replace(session.board, relative_path="pcb/b.epcb2")), selection)
    assert not cli.calls
    cli.session["projectPath"] = str(session.board.index.parent / "other" / "sample.eprj3")
    with pytest.raises(ContractError, match="PROJECT_MISMATCH"):
        capture(session, selection)
    assert len(cli.calls) == 1


def test_timeout_or_disk_mutation_invalidates_capture(sample, monkeypatch):
    session, selection, cli = sample

    def change_file(argv, **kwargs):
        if argv[1] == "invoke":
            cli.path.write_bytes(cli.path.read_bytes() + b"|")
        return cli(argv, **kwargs)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("sensitive", 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(ContractError, match="TIMEOUT"):
        capture(session, selection)
    monkeypatch.setattr(subprocess, "run", change_file)
    with pytest.raises(ContractError, match="SOURCE_CHANGED"):
        capture(session, selection)


def records(*rows):
    return "".join(f"{json.dumps(header, separators=(',', ':'))}||"
                   f"{json.dumps(data, separators=(',', ':'))}|\n" for header, data in rows)


def record(kind, record_id, **fields):
    return {"type": kind, "id": record_id}, fields


@pytest.fixture
def native_sample(sample):
    """4.1.128 transport shapes with invented IDs, geometry and materials."""
    session, selection, cli = sample
    source = cli.value["source"]
    head, meta, *state = source.splitlines()
    disk = "\n".join([head, meta, *state]).replace('"startX":0,"startY":5', '"startX":0.1234567,"startY":5')
    live = "\n".join(state).replace('"startX":0,"startY":5', '"startX":0.1235,"startY":5')
    stmt = record("POLY", "board-edge", polyType="BOARD_OUTLINE",
                  path=[-9, -8, "L", 109.8765432, -8, 109.8765432, 8, -9, 8, -9, -8])
    ring = record("POLY", "board-edge", polyType="BOARD_OUTLINE",
                  path=[109.8765, 8, "L", 109.8765, -8, -9, -8, -9, 8, 109.8765, 8])
    disk += "|\n" + records(stmt)
    live += "|\n" + records(ring)
    cli.value["lines"][0]["start"][0] = 0.1234567
    shared = []
    for ref in ("J1", "J2"):
        part = "component-" + ref
        shared += [record("COMPONENT", part, x=0, y=0),
                   record("ATTR", "ref-" + ref, key="Designator", parentId=part, value=ref)]
    for pad in cli.value["pads"]:
        ref, number = pad["endpoint"].split(".")
        part, local = "component-" + ref, "land-" + number
        pad["id"] = part + local
        key = json.dumps(["PAD_NET", part, number, local], separators=(",", ":"))
        shared.append(record("PAD_NET", key, padNet=pad["net"]))
    pour = cli.value["pours"][0]
    pour["fills"][0]["paths"] = [[-20, -10, "L", -20, 10, 120, 10, 120, -10, -20, -10]]
    shared += [record("POUR", "parent", netName=pour["net"], layerId=pour["layer"]),
               record("POURED", '["POURED","parent"]', pourFill=[
                   {"id": part["id"], "path": part["paths"], "fill": part["solid"], "strokeWidth": part["width"]}
                   for part in pour["fills"]
               ])]
    coat = dict(layerId=501, kind="other", layerType="TOP_SOLDER_MASK", zIndex=-1,
                thickness=0.63, permittivity=3.1, lossTangent=0, material="invented coat")
    silk = dict(layerId=502, kind="other", layerType="TOP_SILK", zIndex=-2, thickness=0,
                permittivity=None, lossTangent=None, material=None)
    cli.value["stack"]["layers"][0]["layerType"] = "TOP"
    cli.value["stack"]["layers"][1]["layerType"] = "SUBSTRATE"
    cli.value["stack"]["layers"][2]["layerType"] = "BOTTOM"
    cli.value["stack"]["layers"][:0] = [silk, coat]
    cli.value["stack"]["unit"] = "mil"
    for row in cli.value["stack"]["layers"]:
        layer, role = row["layerId"], row["layerType"]
        layer_rows = [
            record("LAYER", f'["LAYER",{layer}]', layerId=layer, layerType=role, use=True),
            record("LAYER_PHYS", f'["LAYER_PHYS",{layer}]',
                   **{key: val for key, val in row.items() if key not in ("layerId", "layerType", "kind")}),
        ]
        if row is silk:
            live += records(*layer_rows)
        else:
            shared.extend(layer_rows)
    live += records(record("RULE", '["RULE","TRACK","trackWidth"]', ruleState="DEFAULT", ruleContext={}))
    cli.path.write_text(disk + records(*shared), encoding="utf-8")
    live = live + records(*shared)
    header = {"type": "DOCHEAD"}

    def export(tag, **metadata):
        return records((header, dict(docType="PCB", uuid="doc-a", client=tag, version=tag,
                                     updateTime=len(tag), **metadata))) + live

    cli.value.update(version="4.1.128", source=export("one"), source_after=export("four"))
    return replace(session, board=discover(session.board.index)[0]), selection, cli


def test_native_serialization_preserves_routes_and_coating(native_sample):
    session, selection, cli = native_sample
    raw = capture(session, selection)
    assert [(layer.id, layer.kind) for layer in raw.layers] == [
        ("501", "dielectric"), ("1", "copper"), ("10", "dielectric"), ("2", "copper"),
    ]
    assert (raw.layers[0].thickness, raw.layers[0].er) == (0.63, 3.1)
    assert next(line.start[0] for line in raw.lines if line.id == "P1") == 0.1234567
    assert raw.pours[0].fill_status == "unknown" and not raw.pours[0].fills
    assert any(x.code == "UNVERIFIED_FILL_GEOMETRY" for x in raw.diagnostics.items)
    assert raw.revision == session.board.document.state_sha256
    assert raw == capture(session, selection)


def _add_native_records(native_sample, saved=(), live=()):
    session, selection, cli = native_sample
    if saved:
        with cli.path.open("ab") as output:
            output.write(records(*saved).encode("utf-8"))
        session = replace(session, board=discover(session.board.index)[0])
    for key in ("source", "source_after"):
        cli.value[key] += records(*live)
    return session, selection, cli


def _primitive(key, **fields):
    return record("PRIMITIVE", json.dumps(key, separators=(",", ":")), **fields)


@pytest.mark.parametrize("active_has_display", [
    pytest.param(True, id="active-rgb-and-display"),
    pytest.param(False, id="active-rgb-only"),
])
def test_native_primitive_display_differences_preserve_saved_identity_and_api_projection(
    native_sample, active_has_display,
):
    original_session, selection, cli = native_sample
    original = capture(original_session, selection)
    names = ("BACKGROUND", "BOLDGRID", "COORDINATEAXIS", "CURSOR", "GRID", "SELECTBOX")
    saved = [_primitive(["PRIMITIVE", name], color="#012aBc", display=True) for name in names]
    saved += [
        _primitive(["PRIMITIVE", name, 0], color="#876543")
        for name in ("BOARDSHAPE", "DRC", "PARTITION", "PROHIBITEDREGION")
    ]
    saved += [_primitive(["PRIMITIVE", "ALL", n], color=None, display=True) for n in (0, 48, 49, 50, 51)]
    active_fields = {"color": "#fedcba"}
    if active_has_display:
        active_fields["display"] = False
    live = [_primitive(["PRIMITIVE", name], **active_fields) for name in names]
    # Keep the existing unrelated active-only PRIMITIVE treatment.
    live.append(_primitive(["PRIMITIVE", "EDITOR_INITIALIZED_CONFIG", 1], color="#111111"))
    session, _, _ = _add_native_records(native_sample, saved=saved, live=live)
    board_bytes = cli.path.read_bytes()
    cli.calls.clear()

    raw, witness = capture_with_copper(session, selection)

    assert [call[1] for call in cli.calls] == ["session", "invoke", "session"]
    assert cli.path.read_bytes() == board_bytes
    assert raw.board_id == original.board_id and raw.selection == selection
    assert raw.revision == session.board.document.state_sha256 and raw.revision != original.revision
    assert raw.input_sha256 != original.input_sha256
    assert (raw.lines, raw.pads, raw.layers, raw.pours) == (
        original.lines, original.pads, original.layers, original.pours,
    )
    assert witness.pcb_sha256 == sha256(board_bytes).hexdigest()
    assert witness.raw_sha256 == copper.raw_sha256(raw) and witness.coverage == "UNKNOWN"
    assert all(pour.fill_status == "unknown" and not pour.fills for pour in raw.pours)


@pytest.mark.parametrize(("key", "before", "after"), [
    (["PRIMITIVE", "BOARDSHAPE", 0], {"color": "#012aBc"}, {"color": "#002233"}),
    (["PRIMITIVE", "ALL", 50], {"color": None, "display": True}, {"color": None, "display": False}),
])
def test_native_indexed_primitive_display_only_allows_omission(native_sample, key, before, after):
    session, selection, _ = _add_native_records(
        native_sample, saved=[_primitive(key, **before)], live=[_primitive(key, **after)],
    )
    with pytest.raises(ContractError, match="Saved PRIMITIVE record differs"):
        capture(session, selection)


@pytest.mark.parametrize(("key", "saved", "live"), [
    pytest.param(["PRIMITIVE", "BACKGROUND"], {"color": "#ffffff", "display": True}, None, id="missing-two-part"),
    pytest.param(["PRIMITIVE", "GRID"], {"color": "#ffffff", "display": True},
                 {"color": "#001122", "display": False, "originX": 10}, id="live-geometry"),
    pytest.param(["PRIMITIVE", "BOARDSHAPE", 0], {"color": "#ffffff", "path": []},
                 None, id="saved-geometry"),
    pytest.param(["PRIMITIVE", "DRC", 0], {"color": "#ffffff"},
                 {"color": "#001122", "ruleContext": {}}, id="live-rule"),
    pytest.param(["PRIMITIVE", "GRID"], {"color": "#ffffff", "display": True},
                 {"color": "#112233", "display": 0}, id="numeric-boolean"),
    pytest.param(["PRIMITIVE", "ALL", 0], {"color": None, "display": 1},
                 None, id="saved-numeric-boolean"),
    pytest.param(["PRIMITIVE", "ALL", 51], {"color": None, "display": True},
                 {"color": "#112233", "display": False}, id="mixed-payload"),
    pytest.param(["PRIMITIVE", "GRID"], {"color": "#ffffff", "display": True},
                 {"display": False}, id="missing-color"),
    pytest.param(["PRIMITIVE", "GRID"], {"color": "#ffffff"},
                 {"color": "#112233"}, id="missing-saved-display"),
    pytest.param(["PRIMITIVE", "GRID"], {"color": "#ffffff", "display": True},
                 {"color": "#112233", "lock": False}, id="color-only-with-unknown-field"),
    pytest.param(["PRIMITIVE", "GRID"], {"color": "#ffffff", "display": True},
                 {"color": None}, id="color-only-with-null"),
    pytest.param(["PRIMITIVE", "DRC", 0], {"color": "red"},
                 None, id="named-color"),
    pytest.param(["PRIMITIVE", "DRC", 0], {"color": "#11223344"},
                 None, id="alpha-color"),
    pytest.param(["PRIMITIVE", "DRC", 0], {"color": "#abcz12"},
                 None, id="invalid-hex"),
    pytest.param(["PRIMITIVE", "DRC", False], {"color": "#ffffff"},
                 None, id="bool-index"),
    pytest.param(["PRIMITIVE", "DRC", 0.0], {"color": "#ffffff"},
                 None, id="float-index"),
    pytest.param(["PRIMITIVE", "DRC", "0"], {"color": "#ffffff"},
                 None, id="string-index"),
    pytest.param(["PRIMITIVE", "DRC", 1], {"color": "#ffffff"},
                 None, id="unknown-index"),
    pytest.param(["PRIMITIVE", "ALL", 47], {"color": None, "display": True},
                 None, id="unknown-all-index"),
    pytest.param(["PRIMITIVE", "ALL", 0, 0], {"color": None, "display": True},
                 None, id="extra-key-element"),
    pytest.param(["PRIMITIVE", "grid"], {"color": "#ffffff", "display": True},
                 {"color": "#112233"}, id="unknown-name"),
    pytest.param(["RULE", "DRC", 0], {"color": "#ffffff"},
                 None, id="wrong-key-tag"),
    pytest.param('["PRIMITIVE","DRC",0', {"color": "#ffffff"},
                 None, id="malformed-key"),
])
def test_native_primitive_display_rejects_unknown_saved_or_matched_live_shape(native_sample, key, saved, live):
    rows = (record("PRIMITIVE", key, **saved),) if isinstance(key, str) else (_primitive(key, **saved),)
    session, selection, _ = _add_native_records(
        native_sample, saved=rows, live=() if live is None else (_primitive(key, **live),),
    )
    with pytest.raises(ContractError, match="Saved PRIMITIVE record differs"):
        capture(session, selection)


@pytest.mark.parametrize("alias", ['["PRIMITIVE", "DRC", 0]', '["PRIMITIVE","DRC",0.0]', '["PRIMITIVE","DRC",false]'])
def test_native_primitive_display_does_not_treat_alternate_active_key_as_omission(native_sample, alias):
    session, selection, _ = _add_native_records(
        native_sample, saved=[_primitive(["PRIMITIVE", "DRC", 0], color="#ffffff")],
        live=[record("PRIMITIVE", alias, color="#112233", ruleContext={"enabled": True})],
    )
    with pytest.raises(ContractError, match="Saved PRIMITIVE record differs"):
        capture(session, selection)


def test_native_primitive_display_cannot_ignore_second_export_drift(native_sample):
    display = _primitive(["PRIMITIVE", "GRID"], color="#ffffff", display=True)
    session, selection, cli = _add_native_records(native_sample, saved=[display], live=[display])
    cli.value["source_after"] = cli.value["source_after"].replace("#ffffff", "#112233")
    with pytest.raises(ContractError, match="Active PCB source changed during capture"):
        capture(session, selection)


def test_primitive_display_name_does_not_apply_to_other_record_type(native_sample):
    row = record("RULE", '["PRIMITIVE","DRC",0]', color="#ffffff")
    session, selection, _ = _add_native_records(native_sample, saved=[row])
    with pytest.raises(ContractError, match="Saved RULE record differs"):
        capture(session, selection)


def test_display_projection_does_not_apply_to_other_serializer(native_sample):
    key = ["PRIMITIVE", "GRID"]
    session, selection, cli = _add_native_records(
        native_sample, saved=[_primitive(key, color="#ffffff", display=True)],
        live=[_primitive(key, color="#112233")],
    )
    # Restore META so failure is from the saved/live comparison, not parsing.
    _, meta, *_ = cli.path.read_text(encoding="utf-8").splitlines()
    for key in ("source", "source_after"):
        head, _, tail = cli.value[key].partition("\n")
        cli.value[key] = f"{head}\n{meta}\n{tail}"
    cli.value["version"] = "4.1.129"
    with pytest.raises(ContractError, match="Editor and selected PCB differ"):
        capture(session, selection)


def test_bad_native_compound_key_cannot_claim_layer_fill_evidence(sample):
    session, selection, cli = sample
    extra = "|\n" + records(record("LAYER_FILL", '["LAYER_FILL",1e-9999]', fill=[]))
    cli.path.write_bytes(cli.path.read_bytes() + extra.encode("ascii"))
    session = replace(session, board=discover(session.board.index)[0])
    cli.value["source"] += extra
    with pytest.raises(ContractError) as caught:
        capture(session, selection)
    diagnostic, = caught.value.diagnostics.items
    assert (diagnostic.code, diagnostic.message) == (
        "INVALID_RESPONSE", "Incomplete or malformed JLCEDA result",
    )
    assert caught.value.__context__ is None and caught.value.__cause__ is None


def test_opt_in_reuses_one_capture_and_preserves_distinct_api_id(native_sample):
    session, selection, cli = native_sample
    before = cli.path.read_bytes()
    ordinary = capture(session, selection)
    cli.calls.clear()

    raw, witness = capture_with_copper(session, selection)

    assert [call[1] for call in cli.calls] == ["session", "invoke", "session"]
    assert cli.path.read_bytes() == before and dumps(raw) == dumps(ordinary)
    assert witness.raw_sha256 == copper.raw_sha256(ordinary)
    assert witness.pcb_sha256 == session.board.file_sha256 and witness.pcb_uuid == "doc-a"
    assert witness.coverage == "UNKNOWN" and not raw.pours[0].fills
    assert (witness.pours[0].id, witness.pours[0].parent_id) == ("filled", "parent")
    region, = witness.pours[0].regions
    assert (region.id, region.strokeWidth, region.path[0][:5]) == ("part", 0, (-20, -10, "L", -20, 10))


def test_opt_in_rejects_a_post_capture_change_when_reopening_source(native_sample, monkeypatch):
    session, selection, cli = native_sample
    read = _capture.saved_bytes

    def change_before_reread(board):
        # Adds only whitespace, leaving the logical revision unchanged.
        cli.path.write_bytes(cli.path.read_bytes() + b"\n")
        return read(board)

    monkeypatch.setattr(_capture, "saved_bytes", change_before_reread)
    with pytest.raises(ContractError, match="SOURCE_CHANGED") as fault:
        capture_with_copper(session, selection)
    assert str(cli.path) not in str(fault.value)
    assert [call[1] for call in cli.calls] == ["session", "invoke", "session"]


def test_only_the_opt_in_rejects_unsupported_serializers(sample):
    session, selection, cli = sample
    assert capture(session, selection).editor_version == "4.1.test"
    with pytest.raises(ContractError, match="UNSUPPORTED_SERIALIZER"):
        capture_with_copper(session, selection)


def test_opt_in_hides_source_record_names_and_primitive_ids(native_sample):
    session, selection, cli = native_sample
    marker = "invented-sensitive-marker"
    disk_id = "C:/" + marker
    disk_only_record = records(record(marker, disk_id, source="invented-raw-record-value"))
    with cli.path.open("ab") as output:
        output.write(disk_only_record.encode("utf-8"))
    session = replace(session, board=discover(session.board.index)[0])

    with pytest.raises(ContractError, match="SOURCE_CHANGED") as legacy:
        capture(session, selection)
    assert marker in str(legacy.value) and legacy.value.diagnostics.items[0].primitive_ids == (disk_id,)

    with pytest.raises(ContractError, match="SOURCE_CHANGED") as fault:
        capture_with_copper(session, selection)
    diagnostic, = fault.value.diagnostics.items
    assert diagnostic.blocking and not diagnostic.primitive_ids and "rediscover" in diagnostic.hint
    assert marker not in str(fault.value) and marker not in dumps(fault.value.diagnostics)
    assert fault.value.__cause__ is None and fault.value.__context__ is None


def test_opt_in_hides_bad_record_filename_before_cli(sample):
    session, selection, cli = sample
    filename = "invented-private-pcb.epcb2"
    renamed = cli.path.rename(cli.path.with_name(filename))
    with renamed.open("ab") as output:
        output.write(b"\nsynthetic malformed private record")

    with pytest.raises(ContractError, match="BAD_RECORD") as legacy:
        capture(session, selection)
    assert filename in str(legacy.value)

    with pytest.raises(ContractError, match="BAD_RECORD") as fault:
        capture_with_copper(session, selection)
    assert filename not in str(fault.value) and filename not in dumps(fault.value.diagnostics)
    assert not cli.calls


@pytest.mark.parametrize(("observed_code", "published_code"), [
    ("invented-sensitive-cli-code", "CAPTURE_FAILED"),
    ("SOURCE_CHANGED", "CAPTURE_FAILED"),  # Not a code emitted by read.js.
    ("MISSING_API", "MISSING_API"),         # Known script category, not its details.
])
def test_opt_in_preserves_only_known_read_script_errors(sample, observed_code, published_code):
    session, selection, cli = sample
    version = "invented-private-editor-version"
    method = "invented-private-method"
    disk_id = "C:/invented-cli-primitive-ID"
    cli.value.update(version=version, errors=[dict(code=observed_code, method=method, id=disk_id)])

    with pytest.raises(ContractError, match=observed_code) as legacy:
        capture(session, selection)
    assert version in str(legacy.value) and method in str(legacy.value)
    assert legacy.value.diagnostics.items[0].primitive_ids == (disk_id,)

    with pytest.raises(ContractError, match=published_code) as fault:
        capture_with_copper(session, selection)
    diagnostic, = fault.value.diagnostics.items
    assert diagnostic.code == published_code and diagnostic.hint and not diagnostic.primitive_ids
    rendered = dumps(fault.value.diagnostics) + str(fault.value)
    assert all(token not in rendered for token in (version, method, disk_id))
    if observed_code != published_code:
        assert observed_code not in rendered


def test_opt_in_preserves_safe_field_for_local_stack_verification(native_sample):
    session, selection, cli = native_sample
    cli.value["stack"]["layers"][1]["thickness"] = 0
    with pytest.raises(ContractError, match="STACKUP_MISMATCH") as fault:
        capture_with_copper(session, selection)
    diagnostic, = fault.value.diagnostics.items
    assert diagnostic.path == "/layers" and not diagnostic.primitive_ids


def test_opt_in_uses_only_safe_prefix_of_contract_pointer(sample):
    session, selection, cli = sample
    key = "C:/invented-private-key"
    cli.value["lines"][0][key] = "synthetic extra detail"
    with pytest.raises(ContractError, match="UNKNOWN_FIELD") as fault:
        capture_with_copper(session, selection)
    diagnostic, = fault.value.diagnostics.items
    assert diagnostic.path == "/lines" and "invented-private-key" not in dumps(fault.value.diagnostics)


@pytest.mark.parametrize(("old", "new", "code"), [
    ('"client":"four"', '"client":"new","user":{"role":"unexpected"}', "SOURCE_CHANGED"),
    ('"uuid":"doc-a"', '"uuid":"doc-b"', "WRONG_BOARD"),
    ('"version":"four"', '"version":"four","version":"invalid"', "INVALID_RESPONSE"),
    ('"startX":0.1235', '"startX":0.1236', "SOURCE_CHANGED"),
    ('"width":5,"layerId"', '"width":6,"layerId"', "SOURCE_CHANGED"),
])
def test_active_source_change_rejected(native_sample, old, new, code):
    session, selection, cli = native_sample
    assert old in cli.value["source_after"]
    cli.value["source_after"] = cli.value["source_after"].replace(old, new)
    with pytest.raises(ContractError, match=code):
        capture(session, selection)


@pytest.mark.parametrize(("old", "new"), [
    ('"startX":0.1235', '"startX":0.1236'),
    ('"ruleState":"DEFAULT"', '"ruleState":"CUSTOM"'),
    ('"polyType":"BOARD_OUTLINE"', '"polyType":"OTHER"'),
    ('"permittivity":3.1', '"permittivity":3.2'),
    ('"padNet":"TX_P"', '"padNet":"STALE"'),
    ('"strokeWidth":0', '"strokeWidth":1'),
])
def test_same_export_but_unsaved_data_rejected(native_sample, old, new):
    key = ["PRIMITIVE", "GRID"]
    session, selection, cli = _add_native_records(
        native_sample,
        saved=[_primitive(key, color="#f0f0f0", display=True)],
        live=[_primitive(key, color="#0f0f0f", display=False)],
    )
    for key in ("source", "source_after"):
        assert old in cli.value[key]
        cli.value[key] = cli.value[key].replace(old, new)
    with pytest.raises(ContractError, match="SOURCE_CHANGED"):
        capture(session, selection)


@pytest.mark.parametrize(("mutation", "code"), [
    (lambda v: v["pads"][0].update(id="unbound"), "INVALID_ENDPOINT"),
    (lambda v: v["stack"]["layers"][1].update(thickness=0), "STACKUP_MISMATCH"),
    (lambda v: v["stack"]["layers"][1].update(kind="copper"), "UNKNOWN_LAYER"),
    (lambda v: v["stack"]["layers"].reverse(), "INVALID_STACK_ORDER"),
    (lambda v: v["pours"].clear(), "FILL_MISMATCH"),
])
def test_native_projection_must_match_validated_source(native_sample, mutation, code):
    session, selection, cli = native_sample
    mutation(cli.value)
    with pytest.raises(ContractError, match=code):
        capture(session, selection)


def test_stale_token_and_missing_coating_dk(native_sample):
    session, selection, cli = native_sample
    old, new = '"permittivity":3.1', '"permittivity":null'
    cli.path.write_text(cli.path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    for key in ("source", "source_after"):
        cli.value[key] = cli.value[key].replace(old, new)
    cli.value["stack"]["layers"][1]["permittivity"] = None
    with pytest.raises(ContractError, match="STALE_BOARD"):
        capture(session, selection)
    session = replace(session, board=discover(session.board.index)[0])
    raw = capture(session, selection)
    assert raw.layers[0].er is None
    assert any(x.code == "MISSING_DK" for x in raw.diagnostics.items)
    assert validate_normalization_dk(raw, layer_indices=[0]).blocking


def test_unknown_physical_layer_is_not_filtered_out(native_sample):
    session, selection, cli = native_sample
    old, new = "TOP_SOLDER_MASK", "OTHER"
    cli.path.write_text(cli.path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    for key in ("source", "source_after"):
        cli.value[key] = cli.value[key].replace(old, new)
    cli.value["stack"]["layers"][1]["layerType"] = new
    session = replace(session, board=discover(session.board.index)[0])
    with pytest.raises(ContractError, match="UNKNOWN_LAYER"):
        capture(session, selection)
