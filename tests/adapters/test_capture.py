"""Synthetic CLI envelopes; the jlceda-cli branch below is not field evidence."""

from dataclasses import replace
import json
from pathlib import Path
import subprocess

import pytest

from jlceda_sipi.adapters.jlceda import Session, capture, discover
from jlceda_sipi.contracts import (
    ContractError, RawBoard, Selection, dumps, loads, to_document,
)


class FakeCLI:
    def __init__(self, index, selection):
        self.path = index.parent / "pcb/a.epcb2"
        self.session = {"id": "2", "projectPath": str(index)}
        self.calls = []
        sample = Path("examples/contracts/raw-board.v1.json")
        raw = json.loads(sample.read_bytes())
        layers = [
            {"layerId": i, "kind": layer["kind"], "permittivity": layer.get("er"),
             "thickness": layer["thickness"]}
            for i, layer in zip((1, 10, 2), raw["layers"], strict=True)
        ]
        for pad in raw["pads"]:
            del pad["layers"]
            pad.update(layer=1, rotation=0, shape=["RECT", 8, 4, 0], special=[], hole=None)
        for line in raw["lines"]:
            line["layer"] = 1
        self.value = {
            "before": ["project-1", "doc-a", "tab"],
            "after": ["project-1", "doc-a", "tab"],
            "source": self.path.read_text(encoding="utf-8"),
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
            value = self.value
        output = json.dumps({"ok": True, "value": value}).encode()
        return subprocess.CompletedProcess(argv, 0, output)


@pytest.fixture
def sample(project, monkeypatch):
    selection = loads(Selection, Path("examples/contracts/selection.v1.json").read_bytes())
    cli = FakeCLI(project, selection)
    monkeypatch.setattr(subprocess, "run", cli)
    return Session("2", discover(project)[0]), selection, cli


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
    assert raw.pours[0].fills[0].holes[0][0] == (2, -1)
    assert raw.pours[0].fill_status == "unknown"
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
            cli.value["source"] += "|\n" + json.dumps(header) + "||" + json.dumps({"netName": item["net"]})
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
    assert raw.pours[1].net == "GND"
    cli.value["arcs"].pop()
    with pytest.raises(ContractError, match="INCOMPLETE_ROUTES"):
        capture(session, selection)


@pytest.mark.parametrize(("mutation", "code"), [
    (lambda v: v.update(before=["other", "doc-b", "tab"]), "WRONG_BOARD"),
    (lambda v: v.update(after=["project-1", "doc-b", "tab2"]), "BOARD_CHANGED"),
    (lambda v: v.update(source=v["source"].replace('"width":5', '"width":6')), "SOURCE_CHANGED"),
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
