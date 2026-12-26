"""K04 integration on synthetic inputs only. No editor, network or hardware."""

from collections import Counter
import csv
from dataclasses import replace
from hashlib import sha256
from importlib.util import find_spec
from inspect import signature
from io import BytesIO, StringIO
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
from types import SimpleNamespace
import warnings

import pytest

from jlceda_sipi import contracts
from jlceda_sipi.adapters import jlceda
from jlceda_sipi.channel import network
from jlceda_sipi.cli import main
from jlceda_sipi.contracts import (
    ContractError, Diagnostic, Diagnostics, MeshPolicy, Polygon, RawBoard, Response, RunRef, RunStatus,
    SectionResult, SectionStatus, Setup, Snapshot, Stage, copper, dumps, loads, to_document,
)
from jlceda_sipi.field.cache import SectionCache
from jlceda_sipi.pipeline import analysis
from jlceda_sipi.report import render
from jlceda_sipi.storage import RunWriter, StorageError, comparison_key, file_sha256, load_run


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
NECK = EXAMPLES / "design/neck.snapshot.json"
SETUP = EXAMPLES / "contracts/setup.v1.json"
MESH = EXAMPLES / "contracts/mesh-policy.v1.json"
RAW = EXAMPLES / "contracts/raw-board.v1.json"
OPTIONS = (b'{  "reference_net":"GND", "return_margin_m": 0,\n'
           b'   "coat": {"source": "Synthetic fixture; no coat", "thickness_m":0}}\n')
needs_geometry = pytest.mark.skipif(find_spec("shapely") is None, reason="requires the geometry extra")

# Reuse D01's invented journal bytes and CLI transport fixture by explicit
# repository path, including when pytest collects only this file in isolation.
pad_source_capture_test_transport = run_path(str(
    Path(__file__).resolve().parents[1] / "adapters" / "test_pad_source.py"
))["pad_capture"]


def _args(*args):
    return list(map(str, args))


def _command(capsys, *args):
    code = main(_args(*args))
    streams = capsys.readouterr()
    summary = json.loads(streams.out)
    assert bool(streams.err) == bool(code)
    return code, summary


def _analysis(capsys, out, *args, setup=SETUP):
    return _command(capsys, "analyze", "--setup", setup, "--out", out, *args)


def _paths(loaded):
    return {artifact.path for artifact in loaded.run.artifacts}


def _codes(loaded):
    return {item.code for item in loaded.run.diagnostics.items if item.blocking}


def _unexpected(*args, **kwargs):
    pytest.fail("This stage must not be invoked")


def _input_file(path, text):
    path.write_bytes(text if isinstance(text, bytes) else dumps(text).encode("utf-8"))
    return path


def _raw_board_test_fixture():
    """Contract fixture plus exact invented pad polygons for D03 contact."""
    raw = loads(RawBoard, RAW.read_bytes())

    def with_copper(pad):
        x, y = pad.center
        item = Polygon(((x - 4, y - 2), (x + 4, y - 2), (x + 4, y + 2), (x - 4, y + 2)))
        return replace(pad, copper=(item,))

    return replace(raw, pads=tuple(map(with_copper, raw.pads)))


def test_real_neck_replays_exact_inputs_and_exposes_curve_and_section_evidence(tmp_path, capsys, monkeypatch):
    sources = {}
    for example in (SETUP, MESH, NECK):
        data = example.read_bytes()
        file = _input_file(tmp_path / example.name, data)
        sources[file] = data
    read_bytes = Path.read_bytes
    reads = Counter()

    def count_input(path):
        if path in sources:
            reads[path] += 1
        return read_bytes(path)

    real_solve = analysis.solve
    solves = []

    def observe_real_solve(section, mesh, *, refine, cache):
        assert refine and isinstance(cache, SectionCache)
        solves.append((section, cache))
        return real_solve(section, mesh, refine=refine, cache=cache)

    monkeypatch.setattr(Path, "read_bytes", count_input)
    monkeypatch.setattr(analysis, "solve", observe_real_solve)
    monkeypatch.setattr(subprocess, "run", _unexpected)
    out = tmp_path / "neck"
    setup_file, mesh_file, snapshot_file = sources
    code, summary = _analysis(
        capsys, out, "--snapshot", snapshot_file, "--mesh", mesh_file, setup=setup_file,
    )
    run = load_run(out)
    assert code == 0 and summary["status"] == "COMPLETE"
    assert summary["manifest_sha256"] == run.manifest_sha256
    assert summary["comparison_key"] == run.run.comparison_key
    assert run.run.scope == "selected-path" and not run.run.parents
    assert run.run.adapter_version is None and run.run.decision is None
    assert len(solves) == 2 and solves[0][0] != solves[1][0] and solves[0][1] is solves[1][1]
    assert reads == {path: 1 for path in sources}
    for name, file in zip(("setup.json", "mesh.json", "snapshot.json"), sources, strict=True):
        assert run.read_bytes(f"inputs/{name}") == sources[file]
        assert read_bytes(file) == sources[file]
    assert run.read_bytes("snapshot.json") == sources[snapshot_file]
    assert json.loads(run.read_bytes("analysis.json")) == {
        "version": "1.0", "mode": "snapshot", "mesh_source": "file",
    }

    index = json.loads(run.read_bytes("section-index.json"))
    assert index["version"] == "1.0"
    assert [row["segment_id"] for row in index["segments"]] == ["in", "neck", "out"]
    first, middle, last = [row["section_path"] for row in index["segments"]]
    assert first == last and first != middle
    assert {p for p in _paths(run) if p.startswith("sections/")} == {first, middle}
    by_segment = {
        row["segment_id"]: loads(SectionResult, run.read_bytes(row["section_path"]))
        for row in index["segments"]
    }
    for result in by_segment.values():
        assert result.status == SectionStatus.CONVERGED and result.values is not None
        assert f"sections/{result.section_key}.json" in {first, middle}
        assert result.mesh == loads(MeshPolicy, sources[mesh_file])
        assert {level.boundary for level in result.levels} == {"base", "expanded"}
    point = run.run.worst_point
    assert (point.segment_id, point.primitive_ids) == ("neck", ("P2", "N2"))
    assert point.impedance_ohm == by_segment["neck"].values.zdiff_ohm
    assert point.impedance_ohm > by_segment["in"].values.zdiff_ohm
    assert point.deviation_rel == abs(point.impedance_ohm - 100) / 100

    response = loads(Response, run.read_bytes("response.json"))
    setup = loads(Setup, sources[setup_file])
    snapshot = loads(Snapshot, sources[snapshot_file])
    replay_frequency = network.evaluate(snapshot, by_segment, setup).frequency
    assert response.frequency == replay_frequency
    assert response.timebase and response.tdr and response.eye
    assert any("neck" in window.segment_ids for window in response.tdr.windows)
    assert len(response.eye.phase_s) == 129 and len(response.eye.traces_v) == 254

    def rows(name):
        return list(csv.DictReader(StringIO(run.read_bytes(name).decode("utf-8"))))

    sdd, tdr, eye = (rows(name) for name in ("sdd.csv", "tdr.csv", "eye.csv"))
    assert len(sdd) == len(replay_frequency.frequency_hz) == 1191
    assert float(sdd[-1]["frequency_hz"]) == replay_frequency.frequency_hz[-1]
    for row, sample in zip(sdd, replay_frequency.sdd21, strict=True):
        assert complex(float(row["sdd21_re"]), float(row["sdd21_im"])) == sample
    assert len(tdr) == len(response.tdr.time_s)
    assert [float(row["time_s"]) for row in tdr] == list(response.tdr.time_s)
    assert [float(row["rho"]) for row in tdr] == list(response.tdr.rho)
    assert [float(row["impedance_ohm"]) if row["impedance_ohm"] else None for row in tdr] == list(
        response.tdr.impedance_ohm
    )
    assert len(eye) == 254 * 129
    assert (int(eye[-1]["ui_index"]), float(eye[-1]["phase_s"]), float(eye[-1]["differential_v"])) == (
        253, response.eye.phase_s[-1], response.eye.traces_v[-1][-1],
    )
    conditions = json.loads(run.read_bytes("conditions.json"))
    assert comparison_key(conditions) == run.run.comparison_key
    assert conditions["scope"] == "selected-path-analysis-v1"
    assert conditions["setup"] == to_document(setup)
    assert conditions["stack"] == to_document(snapshot)["stack"]
    assert conditions["algorithms"]["section_solver"] == by_segment["neck"].solver_version
    assert conditions["criteria"] == {"impedance_reference_ohm": 100, "eye_threshold_v": 0.25}
    assert [row["width_mm"] for row in conditions["geometry"]] == [0.127, 0.085, 0.127]
    html = render(run)
    assert "运行完成 · 未提供优化决策" in html and "neck" in html and middle in html

    original_digest = run.manifest_sha256
    code, second = _analysis(capsys, out, "--snapshot", snapshot_file, setup=setup_file)
    assert code == 2 and second["manifest_sha256"] is None
    assert second["diagnostics"]["items"][0]["code"] == "OUTPUT_EXISTS"
    assert load_run(out).manifest_sha256 == original_digest
    assert len(solves) == 2

    changed = _input_file(tmp_path / "changed-setup.json", replace(setup, load_ohm=120))
    another = tmp_path / "changed"
    code, summary = _analysis(capsys, another, "--snapshot", snapshot_file, setup=changed)
    repeat = load_run(another)
    assert code == 0 and summary["status"] == "COMPLETE"
    assert repeat.run.comparison_key != run.run.comparison_key
    assert repeat.run.id != run.run.id
    assert loads(MeshPolicy, repeat.read_bytes("mesh.json")) == loads(MeshPolicy, sources[mesh_file])
    assert "inputs/mesh.json" not in _paths(repeat)
    changed_response = loads(Response, repeat.read_bytes("response.json"))
    assert changed_response.frequency.sdd21 == response.frequency.sdd21
    assert changed_response.frequency.load_over_open != response.frequency.load_over_open
    assert changed_response.tdr.rho != response.tdr.rho


@pytest.mark.parametrize(("case", "code", "reason"), [
    ("missing-material", 2, "MISSING_FIELD"),
    ("unknown-plane", 2, "REFERENCE_NOT_CONTINUOUS"),
    ("reversed-port", 2, "CHANNEL_PORT_MISMATCH"),
    ("missing-file", 3, "INPUT_IO"),
])
def test_invalid_paths_never_enter_field_or_channel(tmp_path, capsys, monkeypatch, case, code, reason):
    source, setup = json.loads(NECK.read_bytes()), json.loads(SETUP.read_bytes())
    if case == "missing-material":
        del source["stack"]["er"]
    elif case == "unknown-plane":
        source["segments"][1]["plane"] = "unknown"
    elif case == "reversed-port":
        for leg in setup["selection"]["pair"].values():
            leg["from_pad"], leg["to_pad"] = leg["to_pad"], leg["from_pad"]
    source_path = tmp_path / "snapshot.json"
    if case != "missing-file":
        source_path.write_text(json.dumps(source), encoding="utf-8")
    setup_path = _input_file(tmp_path / "selected-setup.json", json.dumps(setup).encode())
    monkeypatch.setattr(analysis, "solve", _unexpected)
    monkeypatch.setattr(analysis.channel, "evaluate", _unexpected)
    out = tmp_path / "failure"
    status, summary = _analysis(capsys, out, "--snapshot", source_path, setup=setup_path)
    assert status == code and summary["status"] != "COMPLETE"
    with pytest.raises(StorageError, match="not complete"):
        load_run(out)
    run = load_run(out, allow_incomplete=True)
    assert reason in _codes(run)
    assert not any(p.startswith("sections/") for p in _paths(run))
    assert not {"sdd.csv", "tdr.csv", "eye.csv", "section-index.json", "response.json", "conditions.json"} & _paths(run)
    assert run.run.worst_point is None and run.run.decision is None and run.run.comparison_key is None


def test_failed_refinement_has_its_own_index_and_no_channel(tmp_path, capsys, monkeypatch):
    mesh = replace(loads(MeshPolicy, MESH.read_bytes()), max_dof=16)
    mesh_path = _input_file(tmp_path / "limited.json", mesh)
    monkeypatch.setattr(analysis.channel, "evaluate", _unexpected)
    out = tmp_path / "limited-run"
    code, summary = _analysis(capsys, out, "--snapshot", NECK, "--mesh", mesh_path)
    assert code == 3 and summary["status"] == "PARTIAL"
    run = load_run(out, allow_incomplete=True)
    index = json.loads(run.read_bytes("section-index.json"))
    assert len(index["segments"]) == 3
    assert len({row["section_path"] for row in index["segments"]}) == 2
    for row in index["segments"]:
        result = loads(SectionResult, run.read_bytes(row["section_path"]))
        assert result.status == SectionStatus.NOT_CONVERGED and result.values is None
        assert result.diagnostics.blocking
    assert len([item for item in run.run.diagnostics.items if item.code == "SECTION_NOT_CONVERGED"]) == 3
    assert "response.json" not in _paths(run) and "conditions.json" not in _paths(run)


def test_tdr_source_restriction_is_not_silently_bypassed(tmp_path, capsys):
    snapshot = loads(Snapshot, NECK.read_bytes())
    setup = replace(loads(Setup, SETUP.read_bytes()), source_ohm=105)
    snap_path = _input_file(tmp_path / "short.json", replace(snapshot, segments=snapshot.segments[:1]))
    setup_path = _input_file(tmp_path / "mismatch.json", setup)
    out = tmp_path / "mismatch"
    code, summary = _analysis(capsys, out, "--snapshot", snap_path, setup=setup_path)
    run = load_run(out, allow_incomplete=True)
    assert code == 2 and summary["status"] == "PARTIAL"
    assert _codes(run) == {"TDR_SOURCE_NOT_MATCHED"}
    assert not {"response.json", "sdd.csv", "tdr.csv", "eye.csv"} & _paths(run)


def _fake_project(directory, raw):
    """Two invented boards with precise saved-route records for D01 discovery."""
    pcb = directory / "pcb"
    pcb.mkdir(parents=True)
    index = directory / "project.eprj3"
    index.write_text("{}", encoding="utf-8")
    for label in ("a", "b"):
        records = [
            ({"type": "DOCHEAD"}, {"docType": "PCB", "uuid": f"doc-{label}"}),
            ({"type": "META", "id": "META"}, {"title": f"test-only-{label}"}),
        ]
        for item in raw.lines:
            records.append(({"type": "LINE", "id": item.id}, {
                "netName": item.net, "layerId": 1, "width": item.width, "locked": item.locked,
                "startX": item.start[0], "startY": item.start[1], "endX": item.end[0], "endY": item.end[1],
            }))
        (pcb / f"{label}.epcb2").write_text("".join(
            f"{json.dumps(header)}||{json.dumps(payload)}|\n" for header, payload in records
        ), encoding="utf-8")
    return index


class FakeReadOnlyTransport:
    """Synthetic subprocess result only; a call outside list/invoke fails the test."""

    def __init__(self, project, raw):
        self.project = project
        self.calls = []
        self.selection = to_document(raw.selection)["pair"]
        source = (project.parent / "pcb/b.epcb2").read_text(encoding="utf-8")
        record = to_document(raw)
        pads = record["pads"]
        for pad in pads:
            del pad["layers"], pad["copper"]
            pad.update(layer=1, shape=["RECT", 8, 4, 0], rotation=0, special=[], hole=None)
        lines = [line | {"layer": 1} for line in record["lines"]]
        self.result = {
            "before": ["test-project", "doc-b", "test-tab"], "after": ["test-project", "doc-b", "test-tab"],
            "source": source, "source_after": source, "pair": self.selection, "version": "4.1.test.k04",
            "coordinates_unit": "mil", "x_positive": "right", "y_positive": "up",
            "stack": {"unit": "mm", "layers": [
                {"layerId": layer_id, "kind": item.kind, "permittivity": item.er,
                 "thickness": item.thickness, "zIndex": i}
                for i, (layer_id, item) in enumerate(zip((1, 10, 2), raw.layers, strict=True))
            ]},
            "pads": pads, "lines": lines, "arcs": [], "vias": [],
            "pours": [{"id": "fill", "layer": 2, "net": "GND", "parent_id": "parent",
                       "fills": [{"id": "unverified-copper"}]}],
            "errors": [],
        }

    def __call__(self, argv, **kwargs):
        self.calls.append(argv[:4])
        assert argv[0] == "lceda-pro" and not kwargs.get("shell")
        if argv[1:] == ["session", "list"]:
            result = [{"id": "fixture-session", "projectPath": str(self.project)}]
        else:
            assert argv[1:5] == ["invoke", "--session", "fixture-session", "--code-file"]
            assert Path(argv[5]).name == "read.js"
            assert argv[6] == "--args" and json.loads(argv[7]) == {"pair": self.selection, "uuid": "doc-b"}
            assert argv[8] == "--timeout"
            result = self.result
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "value": result}).encode())


class FakeReadOnlyNativeTransport(FakeReadOnlyTransport):
    """Invented native PCB records and API response for the real D01 verifier."""

    def __init__(self, project, raw, *, keep_wide_integer=False):
        super().__init__(project, raw)
        records = []

        def record(kind, id_, **fields):
            records.append(f'{json.dumps({"type": kind, "id": id_})}||{json.dumps(fields)}|\n')

        stack = self.result["stack"]
        stack["unit"] = "mil"
        for row, role, thickness in zip(stack["layers"], ("TOP", "SUBSTRATE", "BOTTOM"), (1.4, 4.0, 1.4), strict=True):
            layer = row["layerId"]
            row.update(layerType=role, thickness=thickness)
            record("LAYER", json.dumps(["LAYER", layer]), layerId=layer, layerType=role, use=True)
            record("LAYER_PHYS", json.dumps(["LAYER_PHYS", layer]),
                   **{key: row[key] for key in ("thickness", "permittivity", "zIndex")})
        for ref in ("J1", "J2"):
            record("COMPONENT", f"fixture-{ref}", x=0, y=0)
            record("ATTR", f"ref-{ref}", key="Designator", parentId=f"fixture-{ref}", value=ref)
        for pad in self.result["pads"]:
            ref, number = pad["endpoint"].split(".")
            parent, local = f"fixture-{ref}", f"land-{number}"
            pad["id"] = parent + local
            record("PAD_NET", json.dumps(["PAD_NET", parent, number, local]), padNet=pad["net"])
        self.regions = [
            {"id": "unverified-copper", "fill": True, "strokeWidth": 0,
             "path": [[-20, -10, "L", 120, -10, 120, 10, -20, 10, -20, -10]]},
            {"id": "test-stroke", "fill": False, "strokeWidth": 1.5,
             "path": [[-0.0, 2, "ARC", 90, 0, 3, "L", 2, 9_007_199_254_740_993 if keep_wide_integer else 4]]},
        ]
        pour, = self.result["pours"]
        record("POUR", pour["parent_id"], layerId=pour["layer"], netName=pour["net"])
        record("POURED", json.dumps(["POURED", pour["parent_id"]]), pourFill=self.regions)
        pour["fills"] = [
            dict(id=row["id"], solid=row["fill"], width=row["strokeWidth"], paths=row["path"])
            for row in self.regions
        ]
        self.pcb = project.parent / "pcb/b.epcb2"
        source = self.result["source"] + "".join(records)
        self.pcb.write_bytes(source.encode("utf-8"))
        self.result.update(version="4.1.128", source=source, source_after=source)


@pytest.fixture
def native_capture(tmp_path, monkeypatch, request):
    raw = _raw_board_test_fixture()
    index = _fake_project(tmp_path / "project", raw)
    selection = _input_file(tmp_path / "selection.json", raw.selection)
    overrides = _input_file(tmp_path / "overrides.json", OPTIONS)
    fake = FakeReadOnlyNativeTransport(index, raw, keep_wide_integer=getattr(request, "param", False))
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(analysis, "solve", _unexpected)
    monkeypatch.setattr(analysis.channel, "evaluate", _unexpected)
    return index, selection, overrides, fake


def _capture(capsys, index, selection, overrides, out, *, board_uuid="doc-b", with_copper_witness=False):
    flags = ("--with-copper-witness",) if with_copper_witness else ()
    return _command(capsys, "capture", "--session", "fixture-session", "--project", index,
                    "--board-uuid", board_uuid, "--board-file", "pcb/b.epcb2",
                    "--selection", selection, "--overrides", overrides, "--out", out, *flags)


@needs_geometry
def test_d01_read_only_transport_selects_explicit_board_and_preserves_unknown_plane(tmp_path, capsys, monkeypatch):
    raw = _raw_board_test_fixture()
    index = _fake_project(tmp_path / "project", raw)
    selection = _input_file(tmp_path / "selection.json", raw.selection)
    overrides = _input_file(tmp_path / "overrides.json", OPTIONS)
    fake = FakeReadOnlyTransport(index, raw)
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(analysis, "read_editor_with_copper", _unexpected)
    monkeypatch.setattr(analysis, "solve", _unexpected)
    monkeypatch.setattr(analysis.channel, "evaluate", _unexpected)
    source_files = (index, index.parent / "pcb/a.epcb2", index.parent / "pcb/b.epcb2")
    before = [file_sha256(path) for path in source_files]

    unsafe = index.parent / "must-not-be-created"
    code, summary = _capture(capsys, index.parent, selection, overrides, unsafe)
    assert code == 2 and not unsafe.exists()
    assert summary["diagnostics"]["items"][0]["code"] == "UNSAFE_OUTPUT" and not fake.calls
    code, summary = _capture(capsys, index, selection, overrides, tmp_path / "wrong", board_uuid="doc-a")
    assert code == 2 and summary["diagnostics"]["items"][0]["code"] == "BOARD_MISMATCH" and not fake.calls

    out = tmp_path / "read"
    code, summary = _capture(capsys, index, selection, overrides, out)
    assert code == 2 and summary["status"] == "PARTIAL"
    assert fake.calls == [
        ["lceda-pro", "session", "list"], ["lceda-pro", "invoke", "--session", "fixture-session"],
        ["lceda-pro", "session", "list"],
    ]
    assert [file_sha256(path) for path in source_files] == before
    captured = load_run(out, allow_incomplete=True)
    assert "UNKNOWN_PLANE" in _codes(captured)
    assert not {"snapshot.json", "response.json", "copper-witness.json"} & _paths(captured)
    assert captured.read_bytes("inputs/raw.json") == captured.read_bytes("raw.json")
    assert captured.read_bytes("inputs/overrides.json") == OPTIONS
    assert captured.read_bytes("inputs/selection.json") == selection.read_bytes()
    capture_record = json.loads(captured.read_bytes("capture.json"))
    assert (capture_record["board_uuid"], capture_record["board_file"]) == ("doc-b", "pcb/b.epcb2")
    assert capture_record["before"] == capture_record["after"] == {"index_sha256": before[0], "board_sha256": before[2]}
    assert "fixture-session" not in captured.read_bytes("capture.json").decode()
    assert str(index) not in captured.read_bytes("capture.json").decode()

    rejected = tmp_path / "rejected-capture"
    code, _ = _analysis(capsys, rejected, "--capture", out)
    assert code == 3 and len(fake.calls) == 3
    assert _codes(load_run(rejected, allow_incomplete=True)) == {"INVALID_CAPTURE_PARENT"}


@needs_geometry
def test_opt_in_witness_hashes_one_read_and_remains_unusable_as_a_parent(tmp_path, capsys, monkeypatch, native_capture):
    index, selection, overrides, transport = native_capture
    sources = (index, transport.pcb, transport.pcb.with_name("a.epcb2"), selection, overrides)
    before = {path: file_sha256(path) for path in sources}
    default = tmp_path / "legacy-capture"
    assert _capture(capsys, index, selection, overrides, default)[0] == 2
    legacy = load_run(default, allow_incomplete=True)
    expected_calls = transport.calls.copy()
    assert [call[1] for call in expected_calls] == ["session", "invoke", "session"]
    transport.calls.clear()
    monkeypatch.setattr(analysis, "read_editor", _unexpected)

    unsafe = index.parent / "must-not-be-created"
    code, summary = _capture(capsys, index, selection, overrides, unsafe, with_copper_witness=True)
    assert code == 2 and not unsafe.exists() and not transport.calls
    assert summary["diagnostics"]["items"][0]["code"] == "UNSAFE_OUTPUT"
    code, summary = _capture(capsys, index, selection, overrides, tmp_path / "wrong-board",
                             board_uuid="doc-a", with_copper_witness=True)
    assert code == 2 and not transport.calls and summary["diagnostics"]["items"][0]["code"] == "BOARD_MISMATCH"

    out = tmp_path / "native-capture"
    assert not (out / "manifest.json").exists()
    code, summary = _capture(capsys, index, selection, overrides, out, with_copper_witness=True)
    assert code == 2 and summary["status"] == "PARTIAL" and transport.calls == expected_calls
    assert {path: file_sha256(path) for path in sources} == before
    run = load_run(out, allow_incomplete=True)
    assert _paths(run) == _paths(legacy) | {"copper-witness.json"}
    assert run.run.diagnostics == legacy.run.diagnostics and _codes(run) == {"UNKNOWN_PLANE"}
    assert not run.run.parents and run.run.comparison_key is None and run.run.worst_point is None
    for name in ("raw.json", "capture.json", "inputs/raw.json", "inputs/selection.json", "inputs/overrides.json"):
        assert run.read_bytes(name) == legacy.read_bytes(name)
    raw = loads(RawBoard, run.read_bytes("raw.json"))
    assert all(pour.fill_status == "unknown" and not pour.fills for pour in raw.pours)
    sidecar = run.read_bytes("copper-witness.json")
    witness = copper.loads(sidecar)
    copper.validate_binding(witness, raw, pcb_uuid="doc-b", pcb_sha256=before[transport.pcb])
    assert witness.coverage == "UNKNOWN" and witness.units == "native"
    assert json.dumps(json.loads(sidecar)["pours"][0]["regions"]) == json.dumps(transport.regions)
    manifest = json.loads((out / "manifest.json").read_bytes())
    assert manifest["artifacts"]["copper-witness.json"] == sha256(sidecar).hexdigest()
    assert summary["manifest_sha256"] == run.manifest_sha256
    assert str(index) not in sidecar.decode() and "fixture-session" not in sidecar.decode()

    code, repeated = _capture(capsys, index, selection, overrides, out, with_copper_witness=True)
    assert code == 2 and repeated["diagnostics"]["items"][0]["code"] == "OUTPUT_EXISTS"
    assert load_run(out, allow_incomplete=True).manifest_sha256 == run.manifest_sha256
    with pytest.raises(StorageError, match="Incomplete runs"):
        _ = run.ref
    rejected = tmp_path / "rejected-witness-parent"
    assert _analysis(capsys, rejected, "--capture", out)[0] == 3 and transport.calls == expected_calls
    child = load_run(rejected, allow_incomplete=True)
    assert _codes(child) == {"INVALID_CAPTURE_PARENT"} and not child.run.parents
    assert not {"snapshot.json", "response.json"} & _paths(child)

    (out / "copper-witness.json").write_bytes(sidecar + b" ")
    with pytest.raises(StorageError, match="Missing or changed evidence"):
        load_run(out, allow_incomplete=True)


@pytest.mark.parametrize(("change", "reason"), [
    ("wrong-pcb", "PCB_BINDING_MISMATCH"),
    ("wrong-pcb-bytes", "PCB_BINDING_MISMATCH"),
    ("wrong-raw", "RAW_BINDING_MISMATCH"),
    ("bad-format", "UNSUPPORTED_VERSION"),
    ("changed-pour", "POUR_BINDING_MISMATCH"),
    ("effective-fill", "CONFLICTING_RAW_COPPER"),
    ("source-changed", "SOURCE_CHANGED"),
    ("no-witness", "INVALID_COPPER_WITNESS"),
])
def test_witness_contradiction_leaves_no_apparently_valid_capture(
    tmp_path, capsys, monkeypatch, native_capture, change, reason,
):
    index, selection, overrides, transport = native_capture
    live_reader = analysis.read_editor_with_copper
    private_id = "C:/invented-private-id"

    def inconsistent_capture_test_double(session, selected):
        raw, witness = live_reader(session, selected)
        if change == "wrong-pcb":
            witness = replace(witness, pcb_uuid="doc-a")
        elif change == "wrong-pcb-bytes":
            witness = replace(witness, pcb_sha256=file_sha256(transport.pcb.with_name("a.epcb2")))
        elif change == "wrong-raw":
            witness = replace(witness, raw_sha256=sha256(b"other raw").hexdigest())
        elif change == "bad-format":
            witness = replace(witness, format="copper-witness/2")
        elif change == "changed-pour":
            witness = replace(witness, pours=(replace(witness.pours[0], id=private_id),))
        elif change == "effective-fill":
            polygon = Polygon(((-20, -10), (120, -10), (120, 10), (-20, 10)))
            raw = replace(raw, pours=(replace(raw.pours[0], fill_status="known", fills=(polygon,)),))
            witness = replace(witness, raw_sha256=copper.raw_sha256(raw))
        elif change == "source-changed":
            transport.pcb.write_bytes(transport.pcb.read_bytes() + b"\n")
        elif change == "no-witness":
            return raw
        return raw, witness

    monkeypatch.setattr(analysis, "read_editor_with_copper", inconsistent_capture_test_double)
    monkeypatch.setattr(analysis, "read_editor", _unexpected)
    monkeypatch.setattr(analysis, "normalize", _unexpected)
    out = tmp_path / "bad-witness"
    code, summary = _capture(capsys, index, selection, overrides, out, with_copper_witness=True)
    assert code == 2 and summary["status"] == "FAILED"
    assert [call[1] for call in transport.calls] == ["session", "invoke", "session"]
    run = load_run(out, allow_incomplete=True)
    assert _codes(run) == {reason}
    assert _paths(run) == {"inputs/selection.json", "inputs/overrides.json", "diagnostics.json"}
    assert private_id.encode() not in run.read_bytes("diagnostics.json")


@pytest.mark.parametrize(("problem", "exit_code", "reason"), [
    ("discovery", 2, "BAD_RECORD"),
    ("read-io", 3, "CLI_UNAVAILABLE"),
])
def test_opt_in_failure_has_portable_diagnostics_and_no_fallback(
    tmp_path, capsys, monkeypatch, native_capture, problem, exit_code, reason,
):
    index, selection, overrides, transport = native_capture
    secret = "invented-private-file"
    if problem == "discovery":
        transport.pcb.with_name(secret + ".epcb2").write_bytes(b"invalid native document")
    else:
        def missing_cli_test_double(*args, **kwargs):
            raise FileNotFoundError(secret)

        monkeypatch.setattr(subprocess, "run", missing_cli_test_double)
    monkeypatch.setattr(analysis, "read_editor", _unexpected)
    monkeypatch.setattr(analysis, "normalize", _unexpected)
    out = tmp_path / "failure"
    code, summary = _capture(capsys, index, selection, overrides, out, with_copper_witness=True)
    assert code == exit_code and summary["status"] == "FAILED"
    run = load_run(out, allow_incomplete=True)
    assert _codes(run) == {reason} and not transport.calls
    assert _paths(run) == {"inputs/selection.json", "inputs/overrides.json", "diagnostics.json"}
    assert secret.encode() not in run.read_bytes("diagnostics.json")


def test_witness_run_rejects_even_an_unexpected_valid_snapshot(tmp_path, capsys, monkeypatch, native_capture):
    index, selection, overrides, _ = native_capture
    observed = []

    def unsupported_snapshot_test_double(raw, options):
        observed.append(dumps(raw).encode())
        return loads(Snapshot, NECK.read_bytes())

    monkeypatch.setattr(analysis, "normalize", unsupported_snapshot_test_double)
    out = tmp_path / "unsafe-snapshot"
    code, summary = _capture(capsys, index, selection, overrides, out, with_copper_witness=True)
    assert code == 2 and summary["status"] == "PARTIAL"
    run = load_run(out, allow_incomplete=True)
    assert observed == [run.read_bytes("raw.json")] and _codes(run) == {"COPPER_COVERAGE_UNVERIFIED"}
    assert "copper-witness.json" in _paths(run) and "snapshot.json" not in _paths(run)
    assert not run.run.parents and run.run.comparison_key is None


def test_capture_help_and_version_do_not_load_heavy_modules():
    result = subprocess.run([sys.executable, "-I", "-c", """
import sys
from jlceda_sipi.cli import main
for args in (["capture", "--help"], ["inspect-pads", "--help"], ["--version"]):
    try:
        main(args)
    except SystemExit as exc:
        assert exc.code == 0
assert not {"numpy", "scipy", "shapely", "jsonschema", "jlceda_sipi.pipeline.analysis"} & sys.modules.keys()
"""], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    help_text = " ".join(result.stdout.split())
    assert "--with-copper-witness" in help_text and "does not certify coverage" in help_text
    assert "--manifest-sha256" in help_text and "independently" in help_text


@needs_geometry
def test_complete_capture_parent_is_offline_and_cannot_hide_a_changed_raw_plane(tmp_path, capsys, monkeypatch):
    raw = _raw_board_test_fixture()
    index = _fake_project(tmp_path / "project", raw)
    selection = _input_file(tmp_path / "selection.json", raw.selection)
    overrides = _input_file(tmp_path / "overrides.json", OPTIONS)
    calls = []

    def verified_projection_test_double(session, selected):
        # D01 currently cannot supply checked final polygons from the editor.
        # This explicit substitute exercises a future valid capture, not a
        # production claim that these synthetic polygons came from D01.
        assert session.session_id == "fixture-session" and session.board.document.uuid == "doc-b"
        assert selected == raw.selection
        calls.append(session)
        return replace(raw, kind="jlceda-cli", revision=session.board.document.state_sha256,
                       editor_version="synthetic-test-double", board_id=sha256(b"test board").hexdigest(),
                       input_sha256=sha256(b"test projection").hexdigest())

    monkeypatch.setattr(analysis, "read_editor", verified_projection_test_double)
    monkeypatch.setattr(subprocess, "run", _unexpected)
    captured_path = tmp_path / "capture"
    code, summary = _capture(capsys, index, selection, overrides, captured_path)
    assert code == 0 and summary["status"] == "COMPLETE" and len(calls) == 1
    parent = load_run(captured_path)
    selected_raw = loads(RawBoard, parent.read_bytes("inputs/raw.json"))
    snapshot = loads(Snapshot, parent.read_bytes("snapshot.json"))
    assert analysis.replay_normalization(selected_raw, OPTIONS) == snapshot
    assert parent.run.adapter_version == "d01-read-v1" and snapshot.source.input_sha256 == selected_raw.input_sha256

    monkeypatch.setattr(analysis, "read_editor", _unexpected)
    monkeypatch.setattr(analysis, "discover", _unexpected)
    child_path = tmp_path / "replayed"
    code, summary = _analysis(capsys, child_path, "--capture", captured_path)
    assert code == 0 and summary["status"] == "COMPLETE"
    child = load_run(child_path)
    assert child.run.parents == (parent.ref,) and child.run.adapter_version == parent.run.adapter_version
    assert child.read_bytes("snapshot.json") == parent.read_bytes("snapshot.json")
    assert json.loads(child.read_bytes("analysis.json"))["mode"] == "capture-parent"
    assert not {"capture.json", "raw.json", "inputs/raw.json"} & _paths(child)

    raw_path = _input_file(tmp_path / "exported.json", parent.read_bytes("raw.json"))
    offline_path = tmp_path / "offline"
    code, summary = _analysis(capsys, offline_path, "--raw", raw_path, "--overrides", overrides)
    assert code == 0 and summary["status"] == "COMPLETE"
    offline = load_run(offline_path)
    assert offline.read_bytes("raw.json") == offline.read_bytes("inputs/raw.json") == raw_path.read_bytes()
    assert offline.read_bytes("inputs/overrides.json") == OPTIONS
    assert not offline.run.parents and offline.run.adapter_version is None and "capture.json" not in _paths(offline)
    assert json.loads(offline.read_bytes("analysis.json"))["mode"] == "raw"
    assert offline.run.comparison_key == child.run.comparison_key
    assert offline.read_bytes("response.json") == child.read_bytes("response.json")

    # Even a valid *new* K03 manifest is not proof that a snapshot was derived
    # from its claimed raw inputs. Keep the captured snapshot and labels, but
    # replace the actual recorded copper with unknown-plane evidence.
    forged_path = tmp_path / "inconsistent-test-parent"
    writer = RunWriter(forged_path)
    changed_raw = replace(selected_raw, pours=(replace(selected_raw.pours[0], fill_status="unknown", fills=()),))
    for path in sorted(_paths(parent) - {"diagnostics.json"}):
        data = dumps(changed_raw).encode() if path in {"raw.json", "inputs/raw.json"} else parent.read_bytes(path)
        writer.write_bytes(path, data)
    writer.finish(replace(parent.run, id="inconsistent-test-parent", artifacts=()))
    assert load_run(forged_path).run.status is RunStatus.COMPLETE

    extra_path = tmp_path / "complete-with-unexpected-witness"
    writer = RunWriter(extra_path)
    for path in sorted(_paths(parent) - {"diagnostics.json"}):
        writer.write_bytes(path, parent.read_bytes(path))
    witness = EXAMPLES / "contracts/synthetic-copper-witness.v1.json"
    writer.write_bytes("copper-witness.json", witness.read_bytes())
    writer.finish(replace(parent.run, id=extra_path.name, artifacts=()))
    assert load_run(extra_path).run.status is RunStatus.COMPLETE

    monkeypatch.setattr(analysis, "solve", _unexpected)
    monkeypatch.setattr(analysis.channel, "evaluate", _unexpected)
    for attempted in (forged_path, offline_path, extra_path):
        rejected_path = tmp_path / f"rejected-{attempted.name}"
        code, _ = _analysis(capsys, rejected_path, "--capture", attempted)
        rejected = load_run(rejected_path, allow_incomplete=True)
        assert code == 3 and not rejected.run.parents
        expected = "UNKNOWN_PLANE" if attempted == forged_path else "INVALID_CAPTURE_PARENT"
        assert expected in _codes(rejected)
        assert not {"snapshot.json", "response.json"} & _paths(rejected)

    (captured_path / "snapshot.json").write_bytes(parent.read_bytes("snapshot.json") + b" ")
    invalid = tmp_path / "rejected-tampered"
    code, _ = _analysis(capsys, invalid, "--capture", captured_path)
    assert code == 3 and _codes(load_run(invalid, allow_incomplete=True)) == {"INVALID_CAPTURE_PARENT"}


@pytest.fixture
def pad_inspection_api_test_doubles(monkeypatch):
    """Test only the protocol wiring; combined D01/K02 tests check real evidence."""
    private = "C:/invented-sensitive-path/BOARD-ID"
    rejection = ContractError(Diagnostics((Diagnostic(
        Stage.CAPTURE, "TEST_DOUBLE_REJECTED", "/test", private, primitive_ids=(private,),
    ),)))
    expected_record, witness_record = object(), object()
    expected_bytes = '["编排测试替身"]\n'.encode("utf-8")
    serialized_witness = '"编排测试替身，不是产品证据"'
    imported_bytes, verified, bound = [], [], []

    def load_expected_test_double(data):
        assert type(data) is bytes
        imported_bytes.append(data)
        if data != expected_bytes:
            raise rejection
        return expected_record

    def dump_witness_test_double(witness):
        assert witness is witness_record
        return serialized_witness

    def verify_source_test_double(pcb_bytes, raw, *, pcb_uuid, pcb_sha256, raw_sha256, expected=None):
        verified.append((pcb_bytes, raw, pcb_uuid, pcb_sha256, raw_sha256, expected))
        return witness_record

    def check_binding_test_double(witness, raw, *, pcb_uuid, pcb_sha256):
        assert witness is witness_record
        bound.append((raw, pcb_uuid, pcb_sha256))

    monkeypatch.setattr(contracts, "pad_centers", SimpleNamespace(
        loads=load_expected_test_double, dumps=dump_witness_test_double, validate_binding=check_binding_test_double,
    ), raising=False)
    monkeypatch.setattr(jlceda, "verify_pad_center_source", verify_source_test_double, raising=False)
    return SimpleNamespace(
        expected_bytes=expected_bytes, expected_record=expected_record, imported_bytes=imported_bytes,
        stdout=(serialized_witness + "\n").encode("utf-8"), verified=verified, bound=bound,
        rejection=rejection, private=private,
    )


@pytest.fixture
def make_inspect_archive(tmp_path, monkeypatch, native_capture):
    index, selection, overrides, transport = native_capture

    def make(mode="partial"):
        if mode == "complete":
            def verified_projection_test_double(session, selected):
                raw = _raw_board_test_fixture()
                assert selected == raw.selection
                layers = (raw.layers[0], replace(raw.layers[1], thickness=0.0127), raw.layers[2])
                return replace(raw, kind="jlceda-cli", layers=layers, revision=session.board.document.state_sha256,
                               editor_version="4.1.128", board_id=sha256(b"test board").hexdigest(),
                               input_sha256=sha256(b"test projection").hexdigest())

            monkeypatch.setattr(analysis, "read_editor", verified_projection_test_double)
        result = analysis.capture_run(
            session="fixture-session", project=index, board_uuid="doc-b", board_file="pcb/b.epcb2",
            selection=selection, overrides=overrides, out=tmp_path / "logical-capture",
            with_copper_witness=mode == "partial-with-copper",
        )
        assert result.run is not None
        assert result.run.run.status == (RunStatus.COMPLETE if mode == "complete" else RunStatus.PARTIAL)
        for attr in ("RunWriter", "discover", "read_editor", "read_editor_with_copper", "solve"):
            monkeypatch.setattr(analysis, attr, _unexpected)
        monkeypatch.setattr(subprocess, "run", _unexpected)
        return result.run, transport.pcb.read_bytes()

    return make


class UnreadablePcbTestDouble(BytesIO):
    def read(self, *args):
        pytest.fail("Rejected input must not consume the original PCB")


def _inspect_args(directory, pin, *flags):
    return _args("inspect-pads", "--capture", directory, "--manifest-sha256", pin, "--source-pcb-stdin", *flags)


def _inspect(monkeypatch, capsysbinary, archive, pcb, *flags, pin=None):
    stdin = BytesIO(pcb) if type(pcb) is bytes else pcb
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=stdin))
    code = main(_inspect_args(archive.directory, archive.manifest_sha256 if pin is None else pin, *flags))
    return code, capsysbinary.readouterr()


def _file_tree(directory):
    return {path.relative_to(directory).as_posix(): file_sha256(path) if path.is_file() else None
            for path in directory.rglob("*")}


def test_inspect_pads_missing_archive_does_not_expose_a_filesystem_error(tmp_path, capsysbinary):
    capture = tmp_path / "invented-private-missing-capture"
    pin = "0" * 64
    assert main(_inspect_args(capture, pin)) == 3
    streams = capsysbinary.readouterr()
    assert not streams.out
    message = "Capture archive must be a published local K04 run of supported layout and size"
    assert streams.err.rstrip(b"\r\n") == f"jlcsipi inspect-pads: error: {message}".encode()
    with pytest.raises(analysis._Failure) as failure:
        analysis.inspect_pads(capture=capture, manifest_sha256=pin, pcb_input=UnreadablePcbTestDouble())
    assert failure.value.exit_code == 3
    item, = failure.value.diagnostics.items
    assert (item.stage, item.code, item.path, item.message) == (Stage.STORAGE, "INVALID_CAPTURE_ARCHIVE", "", message)
    assert failure.value.__context__ is None and failure.value.__cause__ is None
    assert not capture.exists()


@needs_geometry
def test_cli_inspect_pads_with_real_source_verification_stays_candidate_only(
    tmp_path, tmp_path_factory, monkeypatch, capsysbinary, pad_source_capture_test_transport,
):
    from jlceda_sipi.contracts import pad_centers

    # Only the editor transport is synthetic. Its journal and empty index are
    # protocol inputs, not an editor-openable project or measured board.
    session, selection, transport = pad_source_capture_test_transport
    source_before = _file_tree(tmp_path)
    pcb = transport.path.read_bytes()
    board = session.board
    output = tmp_path_factory.mktemp("offline-pad-inspection")
    capture = output / "capture"
    code, summary = _command(
        capsysbinary, "capture", "--session", session.session_id, "--project", transport.index,
        "--board-uuid", board.document.uuid, "--board-file", board.relative_path,
        "--selection", _input_file(output / "selection.json", selection),
        "--overrides", _input_file(output / "overrides.json", OPTIONS),
        "--with-copper-witness", "--out", capture,
    )
    assert (code, summary["status"]) == (2, "PARTIAL")
    pin = summary["manifest_sha256"]
    assert [call[0] for call in transport.calls] == ["session", "invoke", "session"]
    assert _file_tree(tmp_path) == source_before
    archive = load_run(capture, allow_incomplete=True)
    assert pin == archive.manifest_sha256 == file_sha256(capture / "manifest.json")
    assert archive.run.status is RunStatus.PARTIAL
    assert "copper-witness.json" in _paths(archive)
    assert not {"snapshot.json", "response.json", "pad-center-witness.json"} & _paths(archive)
    # UNKNOWN_PLANE is only a capture notice here. The invented routes
    # intentionally miss the pads, so topology blocks an analysis parent.
    plane, = (item for item in archive.run.diagnostics.items if item.code == "UNKNOWN_PLANE")
    assert plane.stage is Stage.CAPTURE and not plane.blocking
    assert _codes(archive) == {"PAD_NOT_CONNECTED", "DANGLING", "DISCONNECTED"}

    # No editor or solver may be invoked by a later offline command.
    monkeypatch.setattr(subprocess, "run", _unexpected)
    monkeypatch.setattr(analysis, "discover", _unexpected)
    monkeypatch.setattr(analysis, "solve", _unexpected)
    monkeypatch.setattr(analysis.channel, "evaluate", _unexpected)
    archive_before = _file_tree(capture)
    before = _file_tree(output)
    code, streams = _inspect(monkeypatch, capsysbinary, archive, pcb, pin=pin)
    assert code == 0 and not streams.err
    original = streams.out
    assert original.endswith(b"}\n")  # A single final LF, not CRLF or a blank line.
    witness = pad_centers.loads(original)
    assert (witness.format, witness.status) == ("pad-center-witness/1", "CANDIDATE_ONLY")
    assert [(pad.role, pad.endpoint, pad.net, pad.api_center_mil, pad.saved_center_mil)
            for pad in witness.pads] == [
        ("p.from_pad", "TA.1", "P", ("13.2", "-6.7"), ("13.2357967", "-6.69544")),
        ("p.to_pad", "RA.1", "P", ("45", "-6.7"), ("44.98354", "-6.69544")),
        ("n.from_pad", "TA.2", "N", ("13.2", "-12.4"), ("13.21345669", "-12.3656789")),
        ("n.to_pad", "RA.2", "N", ("45", "-12.4"), ("44.96119999", "-12.3656789")),
    ]
    assert _file_tree(output) == before

    # Use distinct wire formatting so returning the external input verbatim
    # cannot pass in place of the independently recomputed witness.
    match_bytes = pad_centers.dumps(witness, indent=None).encode("utf-8")
    matching = _input_file(output / "external-matching.json", match_bytes)
    assert match_bytes != original and pad_centers.loads(matching.read_bytes()) == witness
    before = _file_tree(output)
    code, streams = _inspect(monkeypatch, capsysbinary, archive, pcb, "--expected", matching, pin=pin)
    assert code == 0 and streams.out == original and not streams.err
    assert _file_tree(output) == before and _file_tree(tmp_path) == source_before

    # Change only the high-precision claim within the original grid cell.
    first, *other_pads = witness.pads
    changed = replace(first, saved_center_mil=("13.2258", first.saved_center_mil[1]))
    claim = replace(witness, pads=(changed, *other_pads))
    expected = _input_file(output / "external-expected.json", pad_centers.dumps(claim).encode("utf-8"))
    raw = loads(RawBoard, archive.read_bytes("raw.json"))
    pad_centers.validate_binding(pad_centers.loads(expected.read_bytes()), raw,
                                 pcb_uuid=board.document.uuid, pcb_sha256=sha256(pcb).hexdigest())
    before = _file_tree(output)
    code, streams = _inspect(monkeypatch, capsysbinary, archive, pcb, "--expected", expected, pin=pin)
    assert code == 2 and not streams.out
    assert streams.err.rstrip(b"\r\n") == (
        b"jlcsipi inspect-pads: error: Independent pad-center source verification rejected the PCB or expected witness"
    )

    wrong_pcb = pcb.replace(b'"centerX":0.01234', b'"centerX":0.00234', 1)
    assert wrong_pcb != pcb  # Only embedded library bytes changed.
    code, streams = _inspect(monkeypatch, capsysbinary, archive, wrong_pcb, pin=pin)
    assert code == 2 and not streams.out
    assert streams.err.rstrip(b"\r\n") == (
        b"jlcsipi inspect-pads: error: Original PCB bytes do not match the locked capture"
    )
    assert _file_tree(output) == before

    rejected = output / "rejected-analysis"
    assert _analysis(capsysbinary, rejected, "--capture", capture)[0] == 3
    assert _codes(load_run(rejected, allow_incomplete=True)) == {"INVALID_CAPTURE_PARENT"}
    assert load_run(capture, allow_incomplete=True).run == archive.run
    assert _file_tree(capture) == archive_before and _file_tree(tmp_path) == source_before


@pytest.mark.parametrize("mode", ("partial", "partial-with-copper", "complete"))
def test_inspect_pads_delegates_exact_pins_and_writes_only_stdout(
    tmp_path, monkeypatch, capsysbinary, make_inspect_archive, pad_inspection_api_test_doubles, mode,
):
    archive, pcb = make_inspect_archive(mode)
    doubles = pad_inspection_api_test_doubles
    marker = json.loads(archive.read_bytes("capture.json"))
    raw_bytes = archive.read_bytes("raw.json")
    raw = loads(RawBoard, raw_bytes)
    raw_pin = copper.raw_sha256(raw)
    assert raw_pin != sha256(raw_bytes).hexdigest()
    expected = tmp_path / "external-expected.json"
    expected.write_bytes(doubles.expected_bytes)
    before = _file_tree(tmp_path)
    if mode != "partial-with-copper":
        class IncompatibleUnusedVerifierTestDouble:
            @property
            def __signature__(self):
                _unexpected()

            def __call__(self, *args, **kwargs):
                _unexpected()

        monkeypatch.setattr(jlceda, "verify_copper_source", IncompatibleUnusedVerifierTestDouble())

    code, streams = _inspect(monkeypatch, capsysbinary, archive, pcb)
    assert code == 0 and streams.out == doubles.stdout and not streams.err
    code, streams = _inspect(monkeypatch, capsysbinary, archive, pcb, "--expected", expected)
    assert code == 0 and streams.out == doubles.stdout and not streams.err
    request = (pcb, raw, marker["board_uuid"], marker["before"]["board_sha256"], raw_pin)
    assert doubles.verified == [(*request, None), (*request, doubles.expected_record)]
    assert doubles.bound == [request[1:4]] * 2
    assert doubles.imported_bytes == [doubles.expected_bytes]
    assert _file_tree(tmp_path) == before
    assert load_run(archive.directory, allow_incomplete=True).run == archive.run
    if mode != "complete":
        assert "UNKNOWN_PLANE" in _codes(archive)


def _rewrap_capture(path, archive, *, files=None, **run_fields):
    changes = files or {}
    writer = RunWriter(path)
    for name in sorted((_paths(archive) | changes.keys()) - {"diagnostics.json"}):
        writer.write_bytes(name, changes[name] if name in changes else archive.read_bytes(name))
    return writer.finish(replace(archive.run, artifacts=(), **run_fields))


@pytest.fixture
def exact_copper_inspect_archive(tmp_path_factory, monkeypatch, pad_source_capture_test_transport):
    """Extend the invented D01 transport with decimal native copper geometry."""
    session, selection, transport = pad_source_capture_test_transport

    def with_decimals(source):
        old, new = b'"strokeWidth":0', b'"strokeWidth":1.5'
        assert source.count(old) == 1
        source = source.replace(old, new)
        old, new = b'"L",40,0,40,40', b'"L",2.5,0,40,40'
        assert source.count(old) == 1
        return source.replace(old, new)

    pcb = with_decimals(transport.path.read_bytes())
    transport.path.write_bytes(pcb)
    for name in ("source", "source_after"):
        transport.value[name] = with_decimals(transport.value[name].encode()).decode()
    region, = transport.value["pours"][0]["fills"]
    region["width"], region["paths"][0][3] = 1.5, 2.5
    output = tmp_path_factory.mktemp("exact-copper-inspection")
    result = analysis.capture_run(
        session=session.session_id, project=transport.index, board_uuid=session.board.document.uuid,
        board_file=session.board.relative_path, selection=_input_file(output / "selection.json", selection),
        overrides=_input_file(output / "overrides.json", OPTIONS), out=output / "capture",
        with_copper_witness=True,
    )
    archive = result.run
    assert archive is not None and (result.exit_code, archive.run.status) == (2, RunStatus.PARTIAL)
    assert "copper-witness.json" in _paths(archive) and "snapshot.json" not in _paths(archive)
    assert [call[0] for call in transport.calls] == ["session", "invoke", "session"]
    for name in ("discover", "read_editor", "read_editor_with_copper", "solve"):
        monkeypatch.setattr(analysis, name, _unexpected)
    monkeypatch.setattr(analysis.channel, "evaluate", _unexpected)
    monkeypatch.setattr(subprocess, "run", _unexpected)
    return archive, pcb


def _repin_inspect_source(archive, source):
    """Re-seal a test-only archive for a different synthetic original byte stream."""
    marker = json.loads(archive.read_bytes("capture.json"))
    sidecar = copper.loads(archive.read_bytes("copper-witness.json"))
    pcb_sha256 = sha256(source).hexdigest()
    assert pcb_sha256 != sidecar.pcb_sha256
    for when in ("before", "after"):
        marker[when]["board_sha256"] = pcb_sha256
    sidecar = replace(sidecar, pcb_sha256=pcb_sha256)
    result = _rewrap_capture(archive.directory.with_name("independently-resealed"), archive, files={
        "capture.json": json.dumps(marker).encode(),
        "copper-witness.json": copper.dumps(sidecar).encode(),
    })
    assert file_sha256(result.directory / "manifest.json") == result.manifest_sha256
    assert result.manifest_sha256 != archive.manifest_sha256
    assert load_run(result.directory, allow_incomplete=True).run == result.run
    assert result.read_bytes("raw.json") == archive.read_bytes("raw.json")
    return result, sidecar


@needs_geometry
@pytest.mark.parametrize("edit", ("stroke-loss", "path-loss", "same-value", "overwritten", "deleted"))
def test_inspect_pads_requires_exact_live_copper_from_the_pinned_original(
    tmp_path, monkeypatch, capsysbinary, exact_copper_inspect_archive, edit,
):
    from jlceda_sipi.contracts import pad_centers

    archive, pcb = exact_copper_inspect_archive
    active, = (record for record in pcb.splitlines() if record.startswith(b'{"type":"POURED",'))
    lossy_stroke = active.replace(b'"strokeWidth":1.5', b'"strokeWidth":1.50000000000000001')
    lossy_path = active.replace(b'"L",2.5,', b'"L",2.50000000000000001,')
    assert lossy_stroke != active and lossy_path != active
    if edit == "stroke-loss":
        changed = lossy_stroke
    elif edit == "path-loss":
        changed = lossy_path
    elif edit == "same-value":
        changed = active.replace(b'"strokeWidth":1.5', b'"strokeWidth":1.50').replace(b'"L",2.5,', b'"L",25e-1,')
    elif edit == "overwritten":
        changed = b"\n".join((lossy_stroke, active))
    else:
        # A different native key no longer in the live state, with a proper tombstone.
        stale = lossy_path.replace(b"cached-parent", b"invented-deleted-parent")
        tombstone = stale.partition(b"||")[0] + b"|||"
        changed = b"\n".join((stale, tombstone, active))
    source = pcb.replace(active, changed, 1)
    assert source != pcb
    archive, sidecar = _repin_inspect_source(archive, source)
    raw = loads(RawBoard, archive.read_bytes("raw.json"))
    marker = json.loads(archive.read_bytes("capture.json"))
    pins = dict(pcb_uuid=marker["board_uuid"], pcb_sha256=marker["before"]["board_sha256"],
                raw_sha256=copper.raw_sha256(raw))
    assert pins["pcb_sha256"] == sha256(source).hexdigest()
    # Binding and the legacy float64 comparison accept every re-sealed fixture.
    # This ensures the lossy cases test strict source verification, not a mismatched pin.
    assert jlceda.verify_copper_source(source, raw, **pins, expected=sidecar) is sidecar
    real_pad_verifier = jlceda.verify_pad_center_source
    pad_calls = []

    def observe_pad_verification(pcb_bytes, raw, **options):
        pad_calls.append(pcb_bytes)
        return real_pad_verifier(pcb_bytes, raw, **options)

    monkeypatch.setattr(jlceda, "verify_pad_center_source", observe_pad_verification)
    monkeypatch.setattr(analysis, "RunWriter", _unexpected)
    output = archive.directory.parent
    before, source_before = _file_tree(output), _file_tree(tmp_path)
    code, streams = _inspect(monkeypatch, capsysbinary, archive, source)
    if edit.endswith("-loss"):
        assert (code, bool(streams.out), bool(pad_calls)) == (2, False, False)
        assert streams.err.rstrip(b"\r\n") == (
            b"jlcsipi inspect-pads: error: Native copper source contains a number that cannot round-trip without loss"
        )
        with pytest.raises(analysis._Failure) as failure:
            analysis.inspect_pads(
                capture=archive.directory, manifest_sha256=archive.manifest_sha256, pcb_input=BytesIO(source),
                expected=tmp_path / "must-not-open-expected-witness.json",
            )
        item, = failure.value.diagnostics.items
        assert (item.stage, item.code, item.path, item.primitive_ids) == (
            Stage.CAPTURE, "COPPER_SOURCE_PRECISION_LOSS", "", (),
        )
        assert failure.value.__context__ is None and not pad_calls
    else:
        assert code == 0 and pad_calls == [source] and not streams.err
        witness = pad_centers.loads(streams.out)
        assert witness.status == "CANDIDATE_ONLY" and witness.pcb_sha256 == pins["pcb_sha256"]
        assert [(pad.role, pad.endpoint, pad.net, pad.saved_center_mil) for pad in witness.pads] == [
            ("p.from_pad", "TA.1", "P", ("13.2357967", "-6.69544")),
            ("p.to_pad", "RA.1", "P", ("44.98354", "-6.69544")),
            ("n.from_pad", "TA.2", "N", ("13.21345669", "-12.3656789")),
            ("n.to_pad", "RA.2", "N", ("44.96119999", "-12.3656789")),
        ]
    assert _file_tree(output) == before and _file_tree(tmp_path) == source_before


@needs_geometry
@pytest.mark.parametrize("interface", (
    "legacy", "keyword-sink", "different-object", "missing-observation",
    "call-warning", "warning-plus-rejection", "signature-warning", "signature-error",
    "incompatible-pins", "runtime-error", "interrupt",
))
def test_inspect_pads_does_not_downgrade_an_incompatible_copper_verifier(
    tmp_path, monkeypatch, capsysbinary, recwarn, exact_copper_inspect_archive, interface,
):
    from jlceda_sipi.adapters.jlceda import _copper

    archive, pcb = exact_copper_inspect_archive
    real_verifier = jlceda.verify_copper_source
    private = "invented-private-verifier-evidence"
    calls = []
    metadata_checks = []

    def legacy_verifier_test_double(source, raw, *, pcb_uuid, pcb_sha256, raw_sha256, expected=None):
        calls.append("legacy")
        return expected

    def keyword_sink_test_double(*args, **kwargs):
        return legacy_verifier_test_double(*args, **{
            name: value for name, value in kwargs.items() if name != "require_exact_numbers"
        })

    def wrong_result_test_double(source, raw, *, pcb_uuid, pcb_sha256, raw_sha256,
                                 expected=None, require_exact_numbers=False):
        assert require_exact_numbers is True
        calls.append("different-object")
        return replace(expected)

    def incompatible_pins_test_double(source, raw, *, pcb_uuid, board_hash, raw_sha256,
                                      expected=None, require_exact_numbers=False):
        _unexpected()  # A complete signature bind must fail before the call.

    def explicit_verifier_test_double(source, raw, *, pcb_uuid, pcb_sha256, raw_sha256,
                                      expected=None, require_exact_numbers=False):
        assert require_exact_numbers is True
        calls.append(interface)
        if interface == "interrupt":
            raise KeyboardInterrupt(private)
        if interface == "runtime-error":
            raise RuntimeError(private)
        if interface in ("call-warning", "warning-plus-rejection"):
            warnings.warn(private, RuntimeWarning, stacklevel=2)
        if interface == "warning-plus-rejection":
            raise ContractError(Diagnostics((Diagnostic(
                Stage.CAPTURE, "COPPER_SOURCE_PRECISION_LOSS", "/invented-private-record", private,
            ),)))
        return real_verifier(source, raw, pcb_uuid=pcb_uuid, pcb_sha256=pcb_sha256, raw_sha256=raw_sha256,
                             expected=expected, require_exact_numbers=require_exact_numbers)

    class SignatureVerifierTestDouble:
        @property
        def __signature__(self):
            metadata_checks.append(interface)
            if interface == "signature-error":
                raise RuntimeError(private)
            warnings.warn(private, RuntimeWarning, stacklevel=2)
            return signature(explicit_verifier_test_double)

        __call__ = staticmethod(explicit_verifier_test_double)

    if interface == "missing-observation":
        real_documents = _copper.documents

        def drop_observer_parser_test_double(records, label, *, state_records, observe=None):
            assert observe is not None
            calls.append("missing-observation")
            return real_documents(records, label, state_records=state_records)

        monkeypatch.setattr(_copper, "documents", drop_observer_parser_test_double)
    else:
        verifier = {
            "legacy": legacy_verifier_test_double, "keyword-sink": keyword_sink_test_double,
            "different-object": wrong_result_test_double,
            "incompatible-pins": incompatible_pins_test_double,
            "signature-warning": SignatureVerifierTestDouble(), "signature-error": SignatureVerifierTestDouble(),
        }.get(interface, explicit_verifier_test_double)
        monkeypatch.setattr(jlceda, "verify_copper_source", verifier)
    pad_calls = []
    real_pad_verifier = jlceda.verify_pad_center_source

    def observe_pad_verification(*args, **kwargs):
        pad_calls.append(True)
        return real_pad_verifier(*args, **kwargs)

    monkeypatch.setattr(jlceda, "verify_pad_center_source", observe_pad_verification)
    before, source_before = _file_tree(archive.directory.parent), _file_tree(tmp_path)
    code, streams = _inspect(monkeypatch, capsysbinary, archive, pcb)
    assert not streams.out and not pad_calls and not recwarn
    assert private.encode() not in streams.err
    failure_type = KeyboardInterrupt if interface == "interrupt" else analysis._Failure
    with pytest.raises(failure_type) as failure:
        analysis.inspect_pads(
            capture=archive.directory, manifest_sha256=archive.manifest_sha256, pcb_input=BytesIO(pcb),
        )
    if interface == "interrupt":
        assert code == 130 and streams.err.rstrip(b"\r\n") == b"jlcsipi inspect-pads: error: Interrupted"
    else:
        assert code == failure.value.exit_code == 3
        message = "Offline pad inspection requires the exact-number D01 copper verifier"
        assert streams.err.rstrip(b"\r\n") == f"jlcsipi inspect-pads: error: {message}".encode()
        item, = failure.value.diagnostics.items
        assert (item.stage, item.code, item.path, item.primitive_ids, item.message) == (
            Stage.CAPTURE, "PAD_INSPECTION_UNAVAILABLE", "", (), message,
        )
        assert failure.value.__context__ is None and failure.value.__cause__ is None
    called = {"different-object", "missing-observation", "call-warning", "warning-plus-rejection",
              "runtime-error", "interrupt"}
    assert calls == ([interface] * 2 if interface in called else [])
    assert metadata_checks == ([interface] * 2 if interface.startswith("signature-") else [])
    assert not pad_calls and not recwarn
    assert _file_tree(archive.directory.parent) == before and _file_tree(tmp_path) == source_before


@pytest.mark.parametrize("native_capture", [True], indirect=True)
@pytest.mark.parametrize("edit", ("stroke", "integer-type", "hidden-decimal", "equivalent-spelling"))
def test_inspect_pads_rechecks_real_copper_witness_against_the_same_original(
    tmp_path, monkeypatch, capsysbinary, make_inspect_archive, pad_inspection_api_test_doubles, edit,
):
    archive, pcb = make_inspect_archive("partial-with-copper")
    data = archive.read_bytes("copper-witness.json")
    if edit == "stroke":
        changed = data.replace(b'"strokeWidth": 0,', b'"strokeWidth": 0.125,', 1)
    elif edit == "integer-type":
        changed = data.replace(b'"strokeWidth": 0,', b'"strokeWidth": 0.0,', 1)
    elif edit == "hidden-decimal":
        changed = data.replace(b'"strokeWidth": 1.5,', b'"strokeWidth": 1.50000000000000001,', 1)
    else:
        assert edit == "equivalent-spelling"
        changed = data.replace(b'"strokeWidth": 1.5,', b'"strokeWidth": 1.50,', 1)
    assert changed != data
    forged = _rewrap_capture(tmp_path / "with-a-new-valid-manifest", archive, files={"copper-witness.json": changed})
    assert load_run(forged.directory, allow_incomplete=True).manifest_sha256 == forged.manifest_sha256

    raw = loads(RawBoard, archive.read_bytes("raw.json"))
    marker = json.loads(archive.read_bytes("capture.json"))
    pins = {"pcb_uuid": marker["board_uuid"], "pcb_sha256": marker["before"]["board_sha256"]}
    expected = copper.loads(changed)
    exact_integer = expected.pours[0].regions[1].path[0][-1]
    assert type(exact_integer) is int and exact_integer == 9_007_199_254_740_993
    # Binding checks alone accept these edits, even though two alter the cache
    # and another loses precision in the standard float64 reader.
    copper.validate_binding(expected, raw, **pins)
    if edit in ("stroke", "integer-type"):
        with pytest.raises(ContractError) as exc:
            jlceda.verify_copper_source(pcb, raw, **pins, raw_sha256=copper.raw_sha256(raw), expected=expected)
        assert exc.value.diagnostics.items[0].code == "COPPER_WITNESS_MISMATCH"
    else:
        assert copper.dumps(expected) == copper.dumps(copper.loads(data))

    before = _file_tree(tmp_path)
    source = UnreadablePcbTestDouble() if edit == "hidden-decimal" else pcb
    code, streams = _inspect(monkeypatch, capsysbinary, forged, source)
    doubles = pad_inspection_api_test_doubles
    if edit == "equivalent-spelling":
        assert code == 0 and streams.out == doubles.stdout and not streams.err
        assert len(doubles.verified) == len(doubles.bound) == 1
    else:
        message = (b"provenance and replay" if edit == "hidden-decimal"
                   else b"Native copper witness does not match the locked PCB")
        assert code in (2, 3) and not streams.out and message in streams.err
        if edit == "hidden-decimal":
            with pytest.raises(analysis._Failure) as failure:
                analysis.inspect_pads(
                    capture=forged.directory, manifest_sha256=forged.manifest_sha256,
                    pcb_input=UnreadablePcbTestDouble(),
                )
            assert failure.value.exit_code == 3
            assert failure.value.diagnostics.items[0].code == "INVALID_CAPTURE_ARCHIVE"
            assert failure.value.__context__ is None and failure.value.__cause__ is None
        assert not doubles.verified and not doubles.bound
        assert all(private not in streams.err for private in (str(tmp_path).encode(), b"test-stroke", b"Traceback"))
    assert _file_tree(tmp_path) == before
    assert _codes(archive) == {"UNKNOWN_PLANE"} and load_run(
        archive.directory, allow_incomplete=True,
    ).run.status == RunStatus.PARTIAL


@pytest.mark.parametrize("problem", [
    "untrusted-reseal", "file-tamper", "program", "adapter", "scope", "wrong-parent",
    "comparison-key", "failed-status", "marker-version", "marker-mode", "marker-editor", "changed-source",
    "selection-direction", "divergent-raw", "narrowed-decimal", "narrowed-integer", "invalid-options", "lossy-option",
    "forged-diagnostics", "partial-snapshot", "extra-file", "extra-directory", "wrong-copper", "large-evidence",
])
def test_inspect_pads_rejects_untrusted_or_inconsistent_archive_before_stdin(
    tmp_path, monkeypatch, capsysbinary, make_inspect_archive, pad_inspection_api_test_doubles, problem,
):
    archive, _ = make_inspect_archive("partial-with-copper" if problem == "wrong-copper" else "partial")
    pin = archive.manifest_sha256
    files, fields = {}, {}
    raw_bytes = archive.read_bytes("raw.json")
    if problem == "file-tamper":
        (archive.directory / "raw.json").write_bytes(raw_bytes + b" ")
    elif problem == "extra-directory":
        (archive.directory / "unexpected").mkdir()
    elif problem == "large-evidence":
        monkeypatch.setattr(analysis, "_INSPECT_EVIDENCE_MAX", len(raw_bytes) - 1)
    elif problem == "program":
        fields["program_version"] = "invented-version"
    elif problem == "adapter":
        fields["adapter_version"] = "invented-adapter"
    elif problem == "scope":
        fields["scope"] = "local-segment"
    elif problem == "wrong-parent":
        fields["parents"] = (RunRef("other-capture", "1" * 64, "2" * 64),)
    elif problem == "comparison-key":
        fields["comparison_key"] = "3" * 64
    elif problem == "failed-status":
        fields["status"] = RunStatus.FAILED
    elif problem.startswith("marker-") or problem == "changed-source":
        marker = json.loads(archive.read_bytes("capture.json"))
        if problem == "changed-source":
            marker["after"]["board_sha256"] = "1" * 64
        else:
            field = {"marker-version": "version", "marker-mode": "mode", "marker-editor": "editor_version"}[problem]
            marker[field] = "invented"
        files["capture.json"] = json.dumps(marker).encode()
    elif problem == "selection-direction":
        selection = json.loads(archive.read_bytes("inputs/selection.json"))
        p = selection["pair"]["p"]
        p["from_pad"], p["to_pad"] = p["to_pad"], p["from_pad"]
        files["inputs/selection.json"] = json.dumps(selection).encode()
    elif problem == "divergent-raw":
        files["raw.json"] = raw_bytes + b" "
    elif problem.startswith("narrowed-"):
        changed = raw_bytes.replace(b"5.0,", b"5.00000000000000001," if problem == "narrowed-decimal"
                                    else b"9007199254740993,", 1)
        assert changed != raw_bytes
        if problem == "narrowed-decimal":
            assert loads(RawBoard, changed) == loads(RawBoard, raw_bytes)
        files["raw.json"] = files["inputs/raw.json"] = changed
    elif problem == "invalid-options":
        files["inputs/overrides.json"] = b'{"reference_net":"TX_P","return_margin_m":0}'
        raw = loads(RawBoard, raw_bytes)
        issues = analysis.replay_normalization(raw, files["inputs/overrides.json"]).items
        fields["diagnostics"] = Diagnostics((*raw.diagnostics.items, *issues))
    elif problem == "lossy-option":
        files["inputs/overrides.json"] = OPTIONS.replace(b"thickness_m\":0", b"thickness_m\":1e-999")
    elif problem == "forged-diagnostics":
        fields["diagnostics"] = Diagnostics((Diagnostic(Stage.CAPTURE, "INVENTED", "", "Invented"),))
    elif problem in ("partial-snapshot", "extra-file"):
        files["snapshot.json" if problem == "partial-snapshot" else "conditions.json"] = NECK.read_bytes()
    elif problem == "wrong-copper":
        sidecar = copper.loads(archive.read_bytes("copper-witness.json"))
        files["copper-witness.json"] = copper.dumps(replace(sidecar, pcb_uuid="other-board")).encode()
    else:
        assert problem == "untrusted-reseal"
        fields["id"] = "new-identity"
    if files or fields:
        archive = _rewrap_capture(tmp_path / "rewrapped", archive, files=files, **fields)
        assert load_run(archive.directory, allow_incomplete=True).manifest_sha256 == archive.manifest_sha256
        if problem != "untrusted-reseal":
            pin = archive.manifest_sha256

    before = _file_tree(tmp_path)
    code, streams = _inspect(monkeypatch, capsysbinary, archive, UnreadablePcbTestDouble(), pin=pin)
    assert code in (2, 3) and not streams.out and b"Capture" in streams.err
    assert str(tmp_path).encode() not in streams.err and b"Traceback" not in streams.err
    assert not pad_inspection_api_test_doubles.verified and _file_tree(tmp_path) == before


@pytest.mark.parametrize("problem", ("changed-dielectric", "narrowed-mm"))
def test_inspect_pads_complete_reuses_offline_snapshot_reconstruction(
    tmp_path, monkeypatch, capsysbinary, make_inspect_archive, pad_inspection_api_test_doubles, problem,
):
    archive, _ = make_inspect_archive("complete")
    original = archive.read_bytes("snapshot.json")
    snapshot = json.loads(original)
    marker = json.loads(archive.read_bytes("capture.json"))
    if problem == "changed-dielectric":
        snapshot["stack"]["er"] += 1.0
    else:
        assert snapshot["stack"]["lower_mm"] == 0.0127
        snapshot["stack"]["lower_mm"] = 0.012700000000000001
        assert loads(Snapshot, json.dumps(snapshot)) == loads(Snapshot, original)
    forged = _rewrap_capture(tmp_path / "forged-complete", archive, files={"snapshot.json": json.dumps(snapshot).encode()},
                             comparison_key=comparison_key({
                                 "scope": "selected-path-capture-v1", "capture": marker, "snapshot": snapshot,
                             }))
    assert load_run(forged.directory).run.status == RunStatus.COMPLETE
    code, streams = _inspect(monkeypatch, capsysbinary, forged, UnreadablePcbTestDouble())
    assert code == 3 and not streams.out and b"provenance and replay" in streams.err
    assert not pad_inspection_api_test_doubles.verified


@pytest.mark.parametrize("problem", (
    "empty", "large", "changed-bytes", "text-stdin", "tty", "bad-expected", "large-expected",
    "verifier-rejection", "binding-rejection", "missing-verifier", "missing-contract",
))
def test_inspect_pads_rejects_bad_source_inputs_portably(
    tmp_path, monkeypatch, capsysbinary, make_inspect_archive, pad_inspection_api_test_doubles, problem,
):
    archive, pcb = make_inspect_archive()
    doubles = pad_inspection_api_test_doubles
    flags = ()
    if problem == "empty":
        pcb = b""
    elif problem == "large":
        monkeypatch.setattr(analysis, "_INSPECT_BOARD_MAX", len(pcb) - 1)
    elif problem == "changed-bytes":
        pcb += b"\r\n"
    elif problem == "text-stdin":
        pcb = None
    elif problem == "tty":
        pcb = UnreadablePcbTestDouble()
        monkeypatch.setattr(pcb, "isatty", lambda: True)
    elif problem in ("bad-expected", "large-expected"):
        expected = tmp_path / "private-expected.json"
        expected.write_bytes(doubles.private.encode() if problem == "bad-expected" else b" " * (64 * 1024 + 1))
        flags = ("--expected", expected)
    elif problem == "verifier-rejection":
        def reject_source_test_double(*args, **options):
            raise doubles.rejection

        monkeypatch.setattr(jlceda, "verify_pad_center_source", reject_source_test_double)
    elif problem == "binding-rejection":
        def reject_binding_test_double(*args, **options):
            raise doubles.rejection

        monkeypatch.setattr(contracts.pad_centers, "validate_binding", reject_binding_test_double)
    elif problem == "missing-contract":
        monkeypatch.delattr(contracts, "pad_centers")
        monkeypatch.setitem(sys.modules, "jlceda_sipi.contracts.pad_centers", None)
        pcb = UnreadablePcbTestDouble()
    else:
        assert problem == "missing-verifier"
        monkeypatch.delattr(jlceda, "verify_pad_center_source")
        pcb = UnreadablePcbTestDouble()
    code, streams = _inspect(monkeypatch, capsysbinary, archive, pcb, *flags)
    missing_dependency = problem.startswith("missing-")
    assert code == (3 if missing_dependency else 2)
    assert not streams.out and streams.err.startswith(b"jlcsipi inspect-pads: error:")
    assert all(private not in streams.err for private in (doubles.private.encode(), str(tmp_path).encode(), b"Traceback"))
    if problem == "bad-expected":
        with pytest.raises(analysis._Failure) as failure:
            analysis.inspect_pads(
                capture=archive.directory, manifest_sha256=archive.manifest_sha256,
                pcb_input=BytesIO(pcb), expected=expected,
            )
        assert failure.value.exit_code == 2
        assert failure.value.diagnostics.items[0].code == "INVALID_EXPECTED_WITNESS"
        assert failure.value.__context__ is None and failure.value.__cause__ is None
    assert bool(doubles.verified) == (problem == "binding-rejection") and not doubles.bound
    if missing_dependency:
        assert b"requires the installed D01 verifier and K02" in streams.err


@pytest.mark.parametrize("flags", (
    ("--out", "PRIVATE-VALUE"),
    ("--manifest-sha", "PRIVATE-VALUE"),
    ("--manifest-sha256", "PRIVATE-VALUE"),
    ("--source-pcb-stdin",),
))
def test_inspect_pads_usage_errors_do_not_echo_inputs(capsysbinary, flags):
    args = _inspect_args("PRIVATE-DIRECTORY", "0" * 64, *flags)
    with pytest.raises(SystemExit, match="2"):
        main(args)
    with pytest.raises(SystemExit, match="2"):
        main(args[:5])  # omitted explicit stdin opt-in
    result = capsysbinary.readouterr()
    assert not result.out and b"invalid arguments" in result.err and b"PRIVATE" not in result.err


def test_inspect_pads_requires_lowercase_independent_manifest_digest(monkeypatch, capsysbinary):
    monkeypatch.setattr(analysis, "_inspect_layout", _unexpected)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=UnreadablePcbTestDouble()))
    for supplied in ("PRIVATE-VALUE", "A" * 64, "0" * 63):
        assert main(_inspect_args("PRIVATE-PATH", supplied)) == 2
        streams = capsysbinary.readouterr()
        assert not streams.out and b"obtained independently" in streams.err and b"PRIVATE" not in streams.err


@needs_geometry
@pytest.mark.parametrize("use_parent_alias", [
    pytest.param(False, id="projected-other-layer-pour"),
    pytest.param(True, id="unscoped-parent-alias"),
])
def test_analyze_raw_requires_projected_identity_for_board_wide_freshness_warning(
    tmp_path, capsys, monkeypatch, use_parent_alias,
):
    raw = _raw_board_test_fixture()
    reference, = raw.pours
    remote = replace(reference, id="K04-OTHER-POUR-TEST-DOUBLE",
                     parent_id="K04-OTHER-PARENT-TEST-DOUBLE", layer=raw.lines[0].layer,
                     net="K04-OTHER-NET", fill_status="unknown", fills=())
    warning_id = remote.parent_id if use_parent_alias else remote.id
    warning = Diagnostic(Stage.CAPTURE, "UNKNOWN_FRESHNESS", "/pours",
                         "Synthetic test double: unknown copper cache age", False, (warning_id,))
    raw = replace(raw, pours=(reference, remote), diagnostics=Diagnostics((warning,)))
    source = dumps(raw).encode("utf-8")
    raw_path = _input_file(tmp_path / "synthetic-raw.json", source)
    overrides = _input_file(tmp_path / "overrides.json", OPTIONS)
    out = tmp_path / "analysis"
    monkeypatch.setattr(subprocess, "run", _unexpected)
    if use_parent_alias:
        monkeypatch.setattr(analysis, "solve", _unexpected)
        monkeypatch.setattr(analysis.channel, "evaluate", _unexpected)

    code, summary = _analysis(capsys, out, "--raw", raw_path, "--overrides", overrides)
    assert raw_path.read_bytes() == source
    if not use_parent_alias:
        assert code == 0 and summary["status"] == "COMPLETE"
        result = load_run(out)
        snapshot = loads(Snapshot, result.read_bytes("snapshot.json"))
        assert snapshot.pair == raw.selection.pair
        segment, = snapshot.segments
        assert segment.plane == "verified"
        return

    assert code == 2 and summary["status"] == "PARTIAL"
    result = load_run(out, allow_incomplete=True)
    assert warning in result.run.diagnostics.items
    blocker, = (item for item in result.run.diagnostics.items if item.blocking)
    assert (blocker.code, blocker.path) == ("UNKNOWN_PLANE", warning.path)
    assert {reference.id, warning_id} <= set(blocker.primitive_ids)
    assert result.read_bytes("raw.json") == result.read_bytes("inputs/raw.json") == source
    assert not any(path.startswith("sections/") for path in _paths(result))
    assert not {"snapshot.json", "section-index.json", "response.json", "conditions.json",
                "sdd.csv", "tdr.csv", "eye.csv"} & _paths(result)
    assert result.run.worst_point is None and result.run.comparison_key is None


@needs_geometry
def test_missing_raw_dk_keeps_only_source_evidence_and_d04_diagnostics(tmp_path, capsys, monkeypatch):
    good = _raw_board_test_fixture()
    bad = replace(good, layers=(good.layers[0], replace(good.layers[1], er=None), good.layers[2]))
    path = _input_file(tmp_path / "bad-raw.json", bad)
    overrides = _input_file(tmp_path / "options.json", b'{"reference_net":"GND", "return_margin_m":0}')
    monkeypatch.setattr(analysis, "solve", _unexpected)
    monkeypatch.setattr(analysis.channel, "evaluate", _unexpected)
    out = tmp_path / "missing-dk"
    code, summary = _analysis(capsys, out, "--raw", path, "--overrides", overrides)
    assert code == 2 and summary["status"] == "PARTIAL"
    result = load_run(out, allow_incomplete=True)
    assert "MISSING_DK" in _codes(result)
    assert any(item.path == "/layers/1/er" for item in result.run.diagnostics.items)
    assert {"raw.json", "inputs/raw.json", "inputs/overrides.json"} <= _paths(result)
    assert not {"snapshot.json", "response.json", "section-index.json"} & _paths(result)


@pytest.mark.parametrize("options", [
    b'{"reference_net":"GND","reference_net":"GND"}',
    b'{"reference_net":"\\ud800","return_margin_m":0}',
    b'{"reference_net":"GND","return_margin_m":1' + b'0' * 400 + b'}',
    b'{"reference_net":"GND","return_margin_m":1e-999}',
])
def test_options_decoder_reports_invalid_json_without_traceback(tmp_path, capsys, options):
    problem = analysis.replay_normalization(_raw_board_test_fixture(), options)
    assert isinstance(problem, Diagnostics) and problem.blocking
    assert problem.items[0].code == "INVALID_JSON_OBJECT" and problem.items[0].path == "/overrides"
    file = _input_file(tmp_path / "options.json", options)
    code, summary = _analysis(capsys, tmp_path / "failure", "--raw", RAW, "--overrides", file)
    assert code == 2 and summary["diagnostics"] == to_document(problem)
