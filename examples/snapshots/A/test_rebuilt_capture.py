"""SYNTHETIC_REBUILD_ARCHIVE only: no editor, real receipt, or D02 implementation."""

from dataclasses import replace
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path

import pytest

from jlceda_sipi.adapters.jlceda import discover, verify_copper_source
from jlceda_sipi.contracts import RawBoard, copper, dumps, from_document


spec = spec_from_file_location("d04_check_rebuilt_capture", Path(__file__).with_name("check_rebuilt_capture.py"))
check = module_from_spec(spec)
spec.loader.exec_module(check)


def sha(data):
    return sha256(data).hexdigest()


def record(kind, data, id_=None):
    header = {"type": kind}
    if id_ is not None:
        header["id"] = id_
    return json.dumps(header).encode() + b"||" + json.dumps(data).encode() + b"|\n"


@pytest.fixture
def synthetic_rebuild_archive(tmp_path):
    """Invented geometry/custody; simulate A's live transport shape only in tests."""
    root = tmp_path / "SYNTHETIC_REBUILD_ARCHIVE"
    project = root / check.PROJECT
    board = project / check.PCB
    board.parent.mkdir(parents=True)
    index = project / check.INDEX
    original_index = b'{"SYNTHETIC_INDEX":1}\n'
    index.write_bytes(original_index + b"\n")  # Activation changed only index bytes.
    parent = "SYNTHETIC_CURRENT_PARENT"
    regions = [
        dict(id=f"SYNTHETIC_CURRENT_REGION_{j}", path=[[7.5, j, "L", 8, j]], strokeWidth=0, fill=True)
        for j in range(5)
    ]
    pcb = b"".join((
        record("DOCHEAD", {"docType": "PCB", "uuid": check.PCB_UUID}),
        record("META", {"title": "SYNTHETIC PCB"}, "META"),
        record("POUR", {"layerId": 2, "netName": "GND"}, parent),
        record("POURED", {"pourFill": regions}, json.dumps(["POURED", parent])),
    ))
    board.write_bytes(pcb)
    detected, = discover(index)
    projection = {
        "version": "1.0", "kind": "jlceda-cli", "board_id": sha(b"SYNTHETIC BOARD ID"),
        "revision": detected.document.state_sha256, "coordinates_unit": "mil", "stack_unit": "mil",
        "x_positive": "right", "y_positive": "up", "editor_version": "4.1.128",
        "input_sha256": sha(b"SYNTHETIC PRECONTRACT TRANSPORT"),
        "selection": {"version": "1.0", "pair": {}},
        "layers": [{"id": layer, "kind": kind, "thickness": thick, "er": er} for layer, kind, thick, er in (
            ("5", "dielectric", 0.8, 3.4), ("1", "copper", 1.4, 0), ("361", "dielectric", 4, 3.4),
            ("2", "copper", 1.4, 0),
        )],
        "pads": [], "lines": [], "arcs": [], "vias": [],
        "pours": [{"id": parent, "parent_id": parent, "layer": "2", "net": "GND",
                   "fill_status": "unknown", "fills": []}],
        "diagnostics": {"version": "1.0", "items": [
            {"stage": "capture", "path": "/pours", "code": code, "message": "SYNTHETIC_CAPTURE_WARNING",
             "blocking": False, "primitive_ids": [id_]}
            for code, id_ in [
                ("UNKNOWN_FRESHNESS", parent), *(("UNVERIFIED_FILL_GEOMETRY", region["id"]) for region in regions),
            ]
        ]},
    }
    for side, y, (net, tx, rx) in zip("pn", (200, 190), check.PORTS, strict=True):
        projection["selection"]["pair"][side] = {"net": net, "from_pad": tx, "to_pad": rx}
        for end, x in ((tx, 200), (rx, 2550)):
            outline = [[x + dx, y + dy] for dx, dy in ((-8, -4), (8, -4), (8, 4), (-8, 4))]
            projection["pads"].append({"id": f"SYNTHETIC_PAD_{end}", "endpoint": end, "net": net,
                                       "layers": ["1"], "center": [x, y], "copper": [{"outline": outline}]})
        projection["lines"].append({"id": f"SYNTHETIC_LINE_{side}", "net": net, "layer": "1",
                                    "start": [200, y], "end": [2550, y], "width": 5, "locked": False})
    raw = from_document(RawBoard, projection)
    raw_sha = copper.raw_sha256(raw)
    witness = verify_copper_source(pcb, raw, pcb_uuid=check.PCB_UUID, pcb_sha256=sha(pcb), raw_sha256=raw_sha,
                                  require_exact_numbers=True)
    raw_bytes, witness_bytes = ((text + "\n").encode() for text in (dumps(raw), copper.dumps(witness)))
    (root / check.RAW).write_bytes(raw_bytes)
    (root / check.WITNESS).write_bytes(witness_bytes)
    orig = {check.INDEX: sha(original_index), check.PCB: sha(pcb)}
    closed = {check.INDEX: sha(index.read_bytes()), check.PCB: sha(pcb)}
    meta = dict(format=check.FORMAT, fixture_commit=check.FIXTURE, pcb_uuid=check.PCB_UUID,
                relative_pcb=check.PCB, selection_sha256=check.SELECTION_SHA, editor_version="4.1.128",
                manual_status="PENDING", plane_coverage="UNKNOWN", equal_reads=2, strict_native_numbers=True,
                revision=raw.revision, input_sha256=raw.input_sha256, raw_sha256=raw_sha,
                raw_file_sha256=sha(raw_bytes), witness_file_sha256=sha(witness_bytes),
                original_sha256={"before": orig.copy(), "after": orig.copy()},
                source_sha256={"unopened": orig.copy(), **{
                    stage: closed.copy() for stage in ("stable", "after_first", "after_second", "closed")
                }},
                index_changed_on_activation=True, pour_parent={"id": parent, "layer": "2", "net": "GND"})

    def seal():
        encoded = json.dumps(meta).encode() + b"\n"
        (root / check.MANIFEST).write_bytes(encoded)
        return ["--archive", str(root), "--capture-sha256", sha(encoded),
                "--rebuilt-index-sha256", orig[check.INDEX], "--rebuilt-pcb-sha256", orig[check.PCB]]

    return root, meta, seal, board, orig, raw


def test_two_independent_blockers_with_read_only_redacted_candidate(synthetic_rebuild_archive, capsys):
    root, _, seal, _, _, _ = synthetic_rebuild_archive
    args = seal()
    before = {path: sha(path.read_bytes()) for path in root.rglob("*") if path.is_file()}
    assert check.main(args) == 2
    captured = capsys.readouterr()
    assert not captured.err and "SYNTHETIC" not in captured.out and str(root) not in captured.out
    report = json.loads(captured.out)
    assert report["status"] == "BLOCKED_UNKNOWN_PLANE"
    assert report["blockers"] == {"pair_copper_envelope": "UNKNOWN_PLANE", "declared_return_band": "UNKNOWN_PLANE"}
    assert report["return_band_bounds_mm"] == [4, 4, 66, 6]
    assert report["candidate"]["traces"]["p"]["start_mm"] == pytest.approx([5.08, 5.08])
    assert report["candidate"]["traces"]["n"]["end_mm"] == pytest.approx([64.77, 4.826])
    assert report["candidate"]["length_mm"] == pytest.approx(59.69)
    assert report["candidate"]["width_mm"] == pytest.approx(0.127)
    assert report["candidate"]["gap_mm"] == pytest.approx(0.127)
    assert "g01" in report["not_verified"]
    assert {path: sha(path.read_bytes()) for path in root.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize(("changed", "status"), [
    ("manifest", "MANIFEST_PIN_MISMATCH"), ("original", "ORIGINAL_PIN_MISMATCH"),
    ("closed", "CLOSED_INDEX_MISMATCH"), ("pcb", "PCB_PIN_MISMATCH"),
    ("raw", "ARCHIVE_FILE_HASH_MISMATCH"), ("witness", "ARCHIVE_FILE_HASH_MISMATCH"),
    ("role", "AMBIGUOUS_ARCHIVE_ROLES"), ("oversize", "ARCHIVE_ROLE_TOO_LARGE"),
    ("hardlink", "UNSAFE_ARCHIVE_ROLE"), ("unverified", "INVALID_MANIFEST"),
    ("reordered", "STRICT_COPPER_SOURCE_REJECTED"), ("precision", "NONCANONICAL_CAPTURE"),
    ("native_precision", "STRICT_COPPER_SOURCE_REJECTED"), ("revision", "STRICT_COPPER_SOURCE_REJECTED"),
    ("projection", "RAW_IDENTITY_MISMATCH"), ("selection", "SELECTION_MISMATCH"),
    ("reverse", "SELECTION_MISMATCH"), ("failed-close", "INVALID_CLOSED_SOURCE"),
])
def test_rejects_mixed_or_unverifiable_archives(synthetic_rebuild_archive, capsys, changed, status):
    root, meta, seal, board, orig, raw = synthetic_rebuild_archive
    args = seal()
    if changed == "manifest":
        (root / check.MANIFEST).write_bytes(b"not even JSON")
    elif changed == "original":
        args[5] = "f" * 64
    elif changed == "closed":
        (root / check.PROJECT / check.INDEX).write_bytes(b'{"same role but stale": 1}')
    elif changed == "failed-close":
        meta["source_sha256"]["after_second"][check.INDEX] = "f" * 64
        args = seal()
    elif changed == "pcb":
        board.write_bytes(board.read_bytes() + b"\n")
    elif changed == "role":
        board.with_name("SYNTHETIC_OTHER.epcb2").touch()
    elif changed in ("raw", "witness", "oversize", "hardlink"):
        path = root / (check.WITNESS if changed == "witness" else check.RAW)
        if changed == "hardlink":
            os.link(path, root / "SYNTHETIC_OTHER_LINK")
        else:
            path.write_bytes(path.read_bytes() + (b" " * 256 * 1024 if changed == "oversize" else b"\n"))
    elif changed == "unverified":
        meta["strict_native_numbers"] = False
        args = seal()
    else:
        # Even a self-consistently rehashed test double does not make these
        # violations valid. Such a reseal is not an independent D02 receipt.
        path = root / check.WITNESS
        if changed == "precision":
            path.write_bytes(path.read_bytes().replace(b"7.5,", b"7.50000000000000001,", 1))
        else:
            witness = copper.loads(path.read_bytes())
            if changed == "native_precision":
                source = board.read_bytes().replace(b"7.5,", b"7.50000000000000001,", 1)
                assert source != board.read_bytes()
                board.write_bytes(source)
                orig[check.PCB] = sha(source)
                for stage in (*meta["source_sha256"].values(), *meta["original_sha256"].values()):
                    stage[check.PCB] = orig[check.PCB]
                witness = replace(witness, pcb_sha256=orig[check.PCB])
            elif changed == "reordered":
                pour, = witness.pours
                witness = replace(witness, pours=(replace(pour, regions=pour.regions[::-1]),))
            elif changed == "projection":
                meta["input_sha256"] = "f" * 64
            else:
                if changed == "revision":
                    raw = replace(raw, revision="f" * 64)
                    witness = replace(witness, revision=raw.revision)
                    meta["revision"] = raw.revision
                else:
                    pair = raw.selection.pair
                    if changed == "selection":
                        pair = replace(pair, p=pair.n, n=pair.p)
                    else:
                        pair = replace(pair, p=replace(pair.p, from_pad=pair.p.to_pad, to_pad=pair.p.from_pad))
                    raw = replace(raw, selection=replace(raw.selection, pair=pair))
                raw_bytes = (dumps(raw) + "\n").encode()
                meta["raw_file_sha256"] = sha(raw_bytes)
                meta["raw_sha256"] = copper.raw_sha256(raw)
                witness = replace(witness, raw_sha256=meta["raw_sha256"])
                (root / check.RAW).write_bytes(raw_bytes)
            path.write_bytes((copper.dumps(witness) + "\n").encode())
        meta["witness_file_sha256"] = sha(path.read_bytes())
        args = seal()
    assert check.main(args) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == f"D04 rebuilt A: {status}.\n"


def test_wrong_manifest_and_original_board_stop_before_other_roles(tmp_path, monkeypatch, capsys):
    calls = []

    def failing_manifest_role_test_double(path, limit):
        calls.append((path.name, limit))
        return b"corrupt SYNTHETIC_REBUILD_ARCHIVE"

    monkeypatch.setattr(check, "read_role", failing_manifest_role_test_double)
    args = ["--archive", str(tmp_path), "--capture-sha256", "0" * 64,
            "--rebuilt-index-sha256", "0" * 64, "--rebuilt-pcb-sha256"]
    for old in check.ORIGINAL_PCB:
        assert check.main([*args, old]) == 1 and not calls
        assert capsys.readouterr().err == "D04 rebuilt A: NOT_A_REBUILT_PCB.\n"
    assert check.main([*args, "0" * 64]) == 1 and calls == [(check.MANIFEST, 64 * 1024)]
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == "D04 rebuilt A: MANIFEST_PIN_MISMATCH.\n"


def test_historical_ids_in_diagnostics_cannot_support_the_new_scope(synthetic_rebuild_archive, monkeypatch, capsys):
    _, _, seal, _, _, _ = synthetic_rebuild_archive
    actual_normalize = check.normalize

    def stale_diagnostic_test_double(raw, options):
        actual = actual_normalize(raw, options)
        if "return_band_m" not in options:
            return actual
        return replace(actual, items=tuple(
            replace(item, primitive_ids=(*item.primitive_ids[:-1], "9afffe357a1bea4b"))
            if item.blocking else item for item in actual.items
        ))

    monkeypatch.setattr(check, "normalize", stale_diagnostic_test_double)
    assert check.main(seal()) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == "D04 rebuilt A: BLOCKER_IDENTITY_MISMATCH.\n"


def test_strict_d01_option_is_required(synthetic_rebuild_archive, monkeypatch, capsys):
    _, _, seal, _, _, _ = synthetic_rebuild_archive

    def old_d01_test_double(pcb_bytes, raw, *, pcb_uuid, pcb_sha256, raw_sha256, expected=None):
        pytest.fail("Do not call the verifier without strict native-number support")

    monkeypatch.setattr(check.jlceda, "verify_copper_source", old_d01_test_double)
    assert check.main(seal()) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == "D04 rebuilt A: STRICT_D01_REQUIRED.\n"


def test_ambiguous_argument_and_unsafe_path_are_redacted(capsys, tmp_path):
    assert check.main(["--arch", "SYNTHETIC_SECRET"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == "D04 rebuilt A: INVALID_ARGUMENTS.\n"
    args = ["--archive", str(tmp_path / ".." / "SYNTHETIC_SECRET"), "--capture-sha256", "0" * 64,
            "--rebuilt-index-sha256", "0" * 64, "--rebuilt-pcb-sha256", "1" * 64]
    assert check.main(args) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == "D04 rebuilt A: UNSAFE_ARCHIVE_PATH.\n"
    args[1] = str(tmp_path / "SYNTHETIC_NO_SUCH_ARCHIVE")
    assert check.main(args) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == "D04 rebuilt A: MISSING_ARCHIVE_ROLE.\n"
