"""D02 offline regression on public A. No live editor calls or manual sign-off."""

from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from importlib.util import find_spec, module_from_spec, spec_from_file_location
from io import StringIO
import json
import os
from pathlib import Path
from shutil import copyfile
import subprocess
import sys

import pytest

from jlceda_sipi.adapters.jlceda import Session, capture, discover
from jlceda_sipi.contracts import ContractError, RawBoard, dumps, loads
from jlceda_sipi.geometry.pairing import pair_routes


A = Path(__file__).resolve().parents[2] / "examples/captures/A"
spec = spec_from_file_location("d02_a", A / "capture_a.py")
probe = module_from_spec(spec)
spec.loader.exec_module(probe)
poured_spec = spec_from_file_location("d02_a_poured", A / "check_poured.py")
poured = module_from_spec(poured_spec)
poured_spec.loader.exec_module(poured)


@pytest.fixture
def public_a():
    return probe.read_run(A)


def test_real_a_capture_replays_without_editor_or_b01_checkout(monkeypatch):
    def offline_only(*args, **kwargs):
        pytest.fail("Offline replay attempted to call a subprocess")

    monkeypatch.setattr(probe.subprocess, "run", offline_only)
    raw, values = probe.read_run(A)
    assert loads(RawBoard, dumps(raw)) == raw
    assert raw.kind == "jlceda-cli" and raw.editor_version == "4.1.128"
    assert raw.coordinates_unit == raw.stack_unit == "mil"
    assert (raw.x_positive, raw.y_positive) == ("right", "up")
    assert (values["P_TX_PAD"], values["P_RX_PAD"], values["N_TX_PAD"], values["N_RX_PAD"]) == (
        "J1.1", "J2.1", "J1.2", "J2.2",
    )
    # Compare only to the public design here. Not an independent hand reading.
    for leg in "PN":
        assert abs(values[leg + "_LENGTH"] - 60) <= Decimal("0.10")
        assert abs(values[leg + "_WIDTH"] - Decimal("0.127")) <= Decimal("0.01")
        assert values[f"{leg}_RX_X"] > values[f"{leg}_TX_X"]
    for port in ("TX", "RX"):
        assert values[f"P_{port}_Y"] - values[f"N_{port}_Y"] == Decimal("0.254")
    assert values["PITCH"] == Decimal("0.254")
    assert values["GAP"] == Decimal("0.127")
    assert values["PAIR_WIDTH"] == Decimal("0.381")
    assert values["L1_COPPER"] == values["L2_COPPER"] == Decimal("0.03556")
    assert values["LOWER_DIELECTRIC"] == Decimal("0.1016")
    assert values["COAT"] == Decimal("0.02032") and values["ER"] == Decimal("3.4")
    assert len(values) == 39  # 4 check-band limits and continuity are not measured by D01.


@pytest.mark.skipif(find_spec("shapely") is None, reason="D03 requires the optional geometry extra")
def test_d03_preserves_the_four_actual_landings_and_trace_identity(public_a):
    raw, values = public_a
    route = pair_routes(raw)
    assert route.full_geometry_supported and route.pair == raw.selection.pair
    (segment,), = route.runs
    assert segment.layer == "1" and not segment.locked
    assert segment.p.ids == ("aaddcabf4ddb2e20",)
    assert segment.n.ids == ("b47df379c1f5d6b7",)
    assert route.p.endpoint_ids == ("adde17e6d6c14e1e311e8ffedef6a912", "67204d8b80ee1e29311e8ffedef6a912")
    assert route.n.endpoint_ids == ("adde17e6d6c14e1e21de2cf833c6a51f", "67204d8b80ee1e2921de2cf833c6a51f")
    assert segment.p.end_m[0] > segment.p.start_m[0]
    assert segment.n.end_m[0] > segment.n.start_m[0]
    assert segment.p.start_m[1] > segment.n.start_m[1]
    assert segment.width_m * 1000 == pytest.approx(float(values["P_WIDTH"]))
    assert segment.gap_m * 1000 == pytest.approx(float(values["GAP"]))
    for name, leg in (("P", route.p), ("N", route.n)):
        assert leg.path_lengths.line_count == 1
        assert leg.path_lengths.line_length_m * 1000 == pytest.approx(float(values[name + "_LENGTH"]))


def test_saved_bounds_are_not_verified_copper(public_a):
    raw, fields = public_a
    pour, = raw.pours
    assert (pour.parent_id, pour.layer, pour.net) == ("8ae04fdd0c579834", "2", "GND")
    assert pour.fill_status == "unknown" and not pour.fills
    assert {"UNKNOWN_FRESHNESS", "UNVERIFIED_FILL_GEOMETRY"} <= {d.code for d in raw.diagnostics.items}
    assert "FILL_CONTINUITY" not in fields
    bounds = tuple(float(fields[name]) for name in ("FILL_X_MIN", "FILL_Y_MIN", "FILL_X_MAX", "FILL_Y_MAX"))
    assert bounds == pytest.approx((0.5635, 0.5635, 69.4365, 9.4365), abs=1e-8)
    with pytest.raises(ValueError, match="closed rectangle"):
        probe.rectangle([0, 0, "L", 1, 0, 1, 1, 0, 1, 0.1, 0])


def test_poured_witness_recomputes_the_actual_d01_revision_and_projection(public_a):
    raw, _ = public_a
    evidence = json.loads((A / "poured-source.json").read_bytes())
    atoms = {(kind, id_): probe.digest(value) for kind, id_, value in evidence["native_atoms"]}
    atoms.update({(kind, id_): value for kind, id_, value in evidence["other_pcb_atom_hashes"]})
    assert len(atoms) == 36
    report = poured.verify(A)
    assert report["d01_revision"] == probe.digest(sorted(atoms.items())) == raw.revision
    assert report["d01_input_sha256"] == probe.a_input_digest(raw) == raw.input_sha256
    assert report["source"]["source_pcb_sha256"] == probe.PUBLISHED[probe.PCB]
    assert (report["parent_id"], report["layer"], report["net"]) == ("8ae04fdd0c579834", "2", "GND")
    assert report["native_solid_region_id"] == "9afffe357a1bea4b" and report["opening_arc_count"] == 4
    assert report["native_stroke_region_ids"] == [
        "cc03dd9589d9956a", "8ff683d36c74a9dd", "57e476facb5ab630", "01ed5bc02b3f6cc7",
    ]
    scale = report["scale_cross_check"]
    assert list(map(Decimal, scale["signed_board_displacement_mm_xy"])) == [
        Decimal("32.99999999936"), Decimal("2.99999999948"),
    ]
    assert list(map(float, scale["inferred_mm_per_native_path_unit_xy"])) == pytest.approx([0.254, 0.254], abs=1e-15)
    assert list(map(Decimal, scale["signed_candidate_displacement_error_mm_xy"])) == [
        Decimal("3.175e-16"), Decimal("2.54e-16"),
    ]
    offsets = scale["origin_offset_at_candidate_scale_mm_xy"]
    assert list(map(Decimal, offsets["pad_and_stroke_joint"])) == [0, 0]
    assert list(map(Decimal, offsets["parent_and_cache_centers"])) == [Decimal("-3.175e-16"), Decimal("-2.54e-16")]
    assert (report["plane_coverage"], report["polarity"], report["freshness"]) == ("UNKNOWN", "UNVERIFIED", "UNVERIFIED")


def test_poured_command_in_a_minimal_archive_has_no_git_or_package_dependency(tmp_path):
    files = {"check_poured.py", *poured.FROZEN}
    for name in files:
        copyfile(A / name, tmp_path / name)
    args = [sys.executable, "-I", "-S", "-B", "check_poured.py"]
    env = {**os.environ, "PATH": ""}
    ok = subprocess.run(args, cwd=tmp_path, capture_output=True, env=env, timeout=10)
    assert ok.returncode == 0 and not ok.stderr
    assert json.loads(ok.stdout)["source_pcb_bytes_verified"] is False
    wrong_pcb = b"explicit wrong public PCB test double".ljust(poured.PCB_BYTES, b" ")
    failed = subprocess.run(
        [*args, "--source-pcb-stdin"], cwd=tmp_path, input=wrong_pcb, capture_output=True, env=env, timeout=10,
    )
    assert failed.returncode == 1 and not failed.stdout
    assert failed.stderr.strip() == b"D02 POURED witness rejected: Source is not the pinned public B01 PCB bytes"
    assert {path.name for path in tmp_path.iterdir()} == files


@pytest.fixture
def poured_witness_test_double(tmp_path, monkeypatch):
    for name in poured.FROZEN:
        copyfile(A / name, tmp_path / name)
    witness_path = tmp_path / "poured-source.json"

    def rewrite(value, *, repin_witness=False):
        encoded = value if isinstance(value, bytes) else json.dumps(value).encode()
        witness_path.write_bytes(encoded)
        if repin_witness:
            # Exercise semantic links even if a changed bundle's local digest
            # matched. The independent capture and revision roots do not change.
            monkeypatch.setitem(poured.FROZEN, witness_path.name, sha256(encoded).hexdigest())
        return tmp_path

    return json.loads(witness_path.read_bytes()), rewrite


def test_poured_witness_is_pinned_instead_of_trusting_a_supplied_checksum(poured_witness_test_double):
    evidence, rewrite = poured_witness_test_double
    evidence["units"]["candidate_mm_per_native_path_unit"] = 0.0254
    evidence["witness_sha256"] = poured.digest(evidence)
    with pytest.raises(ValueError, match="Frozen poured-source.json"):
        poured.verify(rewrite(evidence))


@pytest.mark.parametrize("edit,reason", [
    ("arc", "D01 logical PCB revision"),
    ("stroke_endpoint", "D01 logical PCB revision"),
    ("region_id_swap", "D01 logical PCB revision"),
    ("width", "fill flags, paths or widths"),
    ("flag", "fill flags, paths or widths"),
    ("duplicate_id", "Duplicate A native POURED region"),
    ("region_id", "diagnostic IDs"),
    ("parent", "witness atoms or parent"),
    ("parent_layer", "ground association"),
    ("parent_net", "ground association"),
    ("wrong_board_uuid", "source identity"),
    ("wrong_pcb_uuid", "source identity"),
    ("source_hash", "source identity"),
    ("scale", "path scale or units"),
    ("unit", "path scale or units"),
    ("duplicate_atom", "Duplicate PCB atom"),
    ("invalid_atom_hash", "Malformed PCB atom digest"),
    ("replace_atom_hash", "D01 logical PCB revision"),
    ("self_rehashed_revision", "source identity"),
])
def test_poured_witness_is_bound_even_if_rehashed(poured_witness_test_double, edit, reason):
    evidence, rewrite = poured_witness_test_double
    native = {(kind, id_): value for kind, id_, value in evidence["native_atoms"]}
    boundary = native["POUR", "8ae04fdd0c579834"]
    regions = native["POURED", '["POURED","8ae04fdd0c579834"]']["pourFill"]
    if edit in {"arc", "self_rehashed_revision"}:
        # 90 -> 45: same exterior and opening/ARC counts, different thermal geometry.
        hole = regions[0]["path"][1]
        assert hole[12:14] == ["ARC", 90]
        hole[13] = 45
        if edit == "self_rehashed_revision":
            _, hashes = poured.atoms_from_witness(evidence)
            evidence["source"]["revision"] = poured.digest(sorted(hashes.items()))
    elif edit == "stroke_endpoint":
        regions[1]["path"][0][3] += 0.1
    elif edit == "region_id_swap":
        regions[0]["id"], regions[1]["id"] = regions[1]["id"], regions[0]["id"]
    elif edit == "width":
        regions[1]["strokeWidth"] = 2
    elif edit == "flag":
        regions[0]["fill"] = False
    elif edit == "duplicate_id":
        regions[1]["id"] = regions[2]["id"]
    elif edit == "region_id":
        regions[1]["id"] = "0" * 16
    elif edit == "parent":
        next(row for row in evidence["native_atoms"] if row[0] == "POUR")[1] = "0" * 16
    elif edit == "parent_layer":
        boundary["layerId"] = 1
    elif edit == "parent_net":
        boundary["netName"] = "TX_P"
    elif edit == "wrong_board_uuid":
        evidence["source"]["board_uuid"] = "0" * 16
    elif edit == "wrong_pcb_uuid":
        evidence["source"]["pcb_uuid"] = "0" * 16
    elif edit == "source_hash":
        evidence["source"]["source_pcb_sha256"] = "0" * 64
    elif edit == "scale":
        evidence["units"]["candidate_mm_per_native_path_unit"] = 0.0254
    elif edit == "unit":
        evidence["units"]["poured_paths"] = "mil"
    elif edit == "duplicate_atom":
        evidence["other_pcb_atom_hashes"].append(["META", "META", "0" * 64])
    else:
        evidence["other_pcb_atom_hashes"][0][2] = "0" * (64 if edit == "replace_atom_hash" else 63)
    with pytest.raises(ValueError, match=reason):
        poured.verify(rewrite(evidence, repin_witness=True))


@pytest.mark.parametrize("bad_value,reason", [
    (b'{"format": null, "format": null}', "Duplicate JSON member"),
    (b'{"value": NaN}', "Invalid JSON number"),
    (b'{"value": 1e-999}', "Invalid JSON number"),
    (b'{"value": [}', "Malformed UTF-8 JSON"),
])
def test_malformed_poured_witness_fails_even_with_matching_bytes(poured_witness_test_double, bad_value, reason):
    _, rewrite = poured_witness_test_double
    with pytest.raises(ValueError, match=reason):
        poured.verify(rewrite(bad_value, repin_witness=True))


@pytest.mark.parametrize("change", [
    {"candidate_mm_per_cache_unit": 0.0254}, {"cache_exterior_native": [0, 1, 0, 2]},
    {"openings": 0}, {"excluded_strokes": 0}, {"pour_parent_id": "another"},
])
def test_unexpected_cache_evidence_is_not_used_for_calibration(public_a, change):
    saved = json.loads((A / "capture.json").read_bytes())["saved_source"]
    with pytest.raises(ValueError):
        probe.measurements(public_a[0], {**saved, **change})


def test_stack_and_geometry_units_are_independent(public_a):
    raw, fields = public_a
    saved = json.loads((A / "capture.json").read_bytes())["saved_source"]
    layers = tuple(replace(layer, thickness=float(Decimal(str(layer.thickness)) * Decimal("0.0254")))
                   for layer in raw.layers)
    converted = probe.measurements(replace(raw, stack_unit="mm", layers=layers), saved)
    assert fields == converted
    with pytest.raises(ValueError, match="dielectric Dk"):
        probe.measurements(replace(raw, layers=(*raw.layers[:2], replace(raw.layers[2], er=0), raw.layers[3])), saved)
    with pytest.raises(ValueError, match="axes"):
        probe.measurements(replace(raw, y_positive="down"), saved)


@pytest.mark.parametrize("before,after,code", [
    ("different", "different", "WRONG_BOARD"),
    (probe.UUID, "different", "BOARD_CHANGED"),
])
def test_wrong_active_pcb_is_rejected_even_with_a_successful_transport(
    public_a, tmp_path, monkeypatch, before, after, code,
):
    raw, _ = public_a
    index = tmp_path / probe.INDEX
    index.write_text("{}", encoding="utf-8")
    (tmp_path / "pcb").mkdir()
    (tmp_path / probe.PCB).write_text(
        '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"' + probe.UUID + '"}|\n'
        '{"type":"META","id":"META"}||{"title":"SIPI_A_Uniform"}|\n'
        '{"type":"LINE","id":"dummy"}||{"netName":"TX_P"}|', encoding="utf-8",
    )
    board, = discover(index)
    session = Session("explicit-test-session", board)

    def switched_pcb_transport_test_double(target, *args):
        assert target == session
        if args == ("session", "list"):
            return [{"sessionId": session.session_id, "path": str(index)}]
        assert args[:3] == ("invoke", "--session", session.session_id)
        return {"errors": [], "before": ["A", before, "tab"], "after": ["A", after, "tab"]}

    monkeypatch.setattr("jlceda_sipi.adapters.jlceda._capture._run", switched_pcb_transport_test_double)
    with pytest.raises(ContractError) as error:
        capture(session, raw.selection)
    assert error.value.diagnostics.blocking
    assert error.value.diagnostics.items[0].code == code


@pytest.mark.parametrize("change", ["preexisting", "user", "visible", "wrong_path", "ambiguous"])
def test_never_use_or_close_an_unowned_session(tmp_path, monkeypatch, change):
    index = tmp_path / probe.INDEX
    record = {"sessionId": "owned", "path": str(index), "origin": "cli", "headless": True}
    if change == "user":
        record["origin"] = "user"
    if change == "visible":
        record["headless"] = False
    if change == "wrong_path":
        record["path"] = str(tmp_path / "other" / probe.INDEX)
    monkeypatch.setattr(probe, "sessions", lambda: [record] * (2 if change == "ambiguous" else 1))
    with pytest.raises(ValueError, match="session|isolated"):
        probe.owned_session("owned", index, {"owned"} if change == "preexisting" else set())


@pytest.mark.parametrize("stage", ["stable", "after_first", "after_second", "closed"])
def test_stale_byte_evidence_blocks_replay(tmp_path, stage):
    copyfile(A / "raw.json", tmp_path / "raw.json")
    evidence = json.loads((A / "capture.json").read_bytes())
    evidence["source_sha256"][stage][probe.PCB] = "a" * 64
    (tmp_path / "capture.json").write_text(json.dumps(evidence), encoding="utf-8")
    with pytest.raises(ValueError, match="Source hashes"):
        probe.read_run(tmp_path)


def test_changed_raw_bytes_are_not_replayed(tmp_path):
    copyfile(A / "capture.json", tmp_path / "capture.json")
    (tmp_path / "raw.json").write_bytes((A / "raw.json").read_bytes() + b"\n")
    with pytest.raises(ValueError, match="file digest"):
        probe.read_run(tmp_path)


@pytest.fixture
def replay_test_double(tmp_path):
    raw = json.loads((A / "raw.json").read_bytes())
    meta = json.loads((A / "capture.json").read_bytes())

    def write():
        data = json.dumps(raw).encode("utf-8")
        meta["raw_file_sha256"] = sha256(data).hexdigest()
        (tmp_path / "raw.json").write_bytes(data)
        (tmp_path / "capture.json").write_text(json.dumps(meta), encoding="utf-8")
        return tmp_path

    return raw, meta, write


@pytest.mark.parametrize("filename", ["raw.json", "capture.json"])
def test_published_reference_checks_both_file_digests(tmp_path, monkeypatch, filename):
    for name in ("raw.json", "capture.json"):
        copyfile(A / name, tmp_path / name)
    changed = tmp_path / filename
    changed.write_bytes(changed.read_bytes() + b"\n")
    monkeypatch.setattr(probe, "CAPTURE_DIR", tmp_path)
    with pytest.raises(ValueError, match="Published A reference file digest"):
        probe.read_run(tmp_path)


@pytest.mark.parametrize("edit", ["line_id", "translated_lines", "pad_id"])
@pytest.mark.parametrize("recalculate_input", [False, True])
def test_replay_rejects_rehashed_raw_of_a_different_projection(replay_test_double, edit, recalculate_input):
    raw, meta, write = replay_test_double
    if edit == "line_id":
        raw["lines"][0]["id"] = "changed-line"
    elif edit == "pad_id":
        raw["pads"][0]["id"] = "changed-pad"
    else:
        for line in raw["lines"]:
            line["start"][0] += 100
            line["end"][0] += 100
    if recalculate_input:
        meta["input_sha256"] = raw["input_sha256"] = probe.a_input_digest(
            loads(RawBoard, json.dumps(raw)),
        )
    with pytest.raises(ValueError, match="Pinned A projection" if recalculate_input else "input digest"):
        probe.read_run(write())


def test_replay_rejects_same_forged_input_digest_in_both_files(replay_test_double):
    raw, meta, write = replay_test_double
    meta["input_sha256"] = raw["input_sha256"] = "d" * 64
    with pytest.raises(ValueError, match="input digest"):
        probe.read_run(write())


def test_replay_accepts_new_copy_identity_with_matching_input_digest(public_a, replay_test_double):
    raw, meta, write = replay_test_double
    # Explicit clone test double, not a third actual capture. Its index digest
    # may differ once opened, while PCB bytes and projected geometry may not.
    for stage in ("stable", "after_first", "after_second", "closed"):
        meta["source_sha256"][stage][probe.INDEX] = "c" * 64
    raw["board_id"] = "b" * 64
    # Independently computed expected D01 digest for this projected content.
    meta["input_sha256"] = raw["input_sha256"] = "aad45a17231ac90d5cb654155a7a4d7c9fb910d769a6aee7a5a5374ea34423b9"
    result, fields = probe.read_run(write())
    assert (result.board_id, result.input_sha256) == (raw["board_id"], raw["input_sha256"])
    assert fields == public_a[1]


@pytest.mark.parametrize("change", [
    {"cache_exterior_native": [1, 1, 2, 2]}, {"board_outline_mil": [1, 1, 2, 2]},
    {"openings": True}, {"unrecognized_field": "not saved"},
])
def test_replay_rejects_an_unbound_saved_source(replay_test_double, change):
    _, meta, write = replay_test_double
    meta["saved_source"].update(change)
    with pytest.raises(ValueError, match="Pinned A saved source"):
        probe.read_run(write())


@pytest.mark.parametrize("index_hash", ["!" * 64, "A" * 64, "a" * 63])
def test_replay_rejects_malformed_index_digest_even_if_all_stages_agree(replay_test_double, index_hash):
    _, meta, write = replay_test_double
    for stage in ("stable", "after_first", "after_second", "closed"):
        meta["source_sha256"][stage][probe.INDEX] = index_hash
    with pytest.raises(ValueError, match="Source hashes"):
        probe.read_run(write())


@pytest.mark.parametrize("stage", ["after_first", "after_second", "closed"])
def test_replay_requires_stable_index_digest_through_close(replay_test_double, stage):
    _, meta, write = replay_test_double
    meta["source_sha256"][stage][probe.INDEX] = "d" * 64
    with pytest.raises(ValueError, match="Source hashes"):
        probe.read_run(write())


def manual_form_test_double(rows):
    return StringIO("id,unit,design_nominal,editor_observed,raw_value\n" + rows)


def test_never_grade_from_nominal_or_raw_placeholders(public_a):
    _, fields = public_a
    check = probe.compare_form(fields, manual_form_test_double("P_LENGTH,mm,60,,60\n"))
    assert check["status"] == "INCOMPLETE" and len(check["missing"]) == 44
    assert not check["absolute_deltas_in_form_units"]


def test_manual_signed_coordinates_are_not_reordered(public_a):
    form = StringIO("id,unit,editor_observed,raw_value,raw_unit\n"
                    "P_TX_X,mm,65,100,mil\nP_RX_X,mm,5,1,mm\n"
                    "N_TX_Y,mm,5,0.5,mm\nP_TX_Y,mm,4,10,mil\n")
    result = probe.compare_form(public_a[1], form)
    assert result["status"] == "MISMATCH"
    assert set(result["conflicts"]) == {
        "P_RX_X-P_TX_X", "P_TX_Y-N_TX_Y", "raw:P_RX_X-P_TX_X", "raw:P_TX_Y-N_TX_Y",
    }
    assert Decimal(result["signed_raw_differences_mm"]["P_RX_X-P_TX_X"]) == Decimal("-1.54")
    assert Decimal(result["signed_raw_differences_mm"]["P_TX_Y-N_TX_Y"]) == Decimal("-0.246")


@pytest.mark.parametrize("original_rx, original_p_y, expected_status, expected_conflicts", [
    ("1", "10", "MISMATCH", ["raw:P_RX_X-P_TX_X", "raw:P_TX_Y-N_TX_Y"]),
    ("2.54", "20", "MISMATCH", ["raw:P_RX_X-P_TX_X"]),
    ("6", "20", "INCOMPLETE", []),
])
def test_raw_observation_checks_direction_even_when_normalized_mm_agrees(
    public_a, original_rx, original_p_y, expected_status, expected_conflicts,
):
    form = StringIO("id,unit,editor_observed,raw_value,raw_unit\n"
                    f"P_TX_X,mm,5,100,mil\nP_RX_X,mm,65,{original_rx},mm\n"
                    f"N_TX_Y,mm,4.873,0.5,mm\nP_TX_Y,mm,5.127,{original_p_y},mil\n")
    result = probe.compare_form(public_a[1], form)
    assert result["status"] == expected_status
    assert result["conflicts"] == expected_conflicts
    assert Decimal(result["signed_raw_differences_mm"]["P_RX_X-P_TX_X"]) == Decimal(original_rx) - Decimal("2.54")


def test_even_a_complete_synthetic_form_cannot_sign_off(public_a):
    fields = public_a[1]
    # Test double only; no filled observation table is written to disk.
    form = {**fields, "CHECK_X_MIN": 4, "CHECK_X_MAX": 66, "CHECK_Y_MIN": 4,
            "CHECK_Y_MAX": 6, "FILL_CONTINUITY": "continuous"}
    units = {"ER": "ratio", "FILL_CONTINUITY": "state"}
    for name in form:
        for suffix, unit in (("_NET", "net"), ("_PAD", "pad"), ("_LAYER", "layer"), ("_LINES", "count")):
            if name.endswith(suffix):
                units[name] = unit
    stream = manual_form_test_double("".join(f"{name},{units.get(name, 'mm')},,{value},\n"
                                             for name, value in form.items()))
    assert probe.compare_form(fields, stream)["status"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize("key", ["P_LENGTH", "N_LENGTH", "P_WIDTH", "N_WIDTH", "GAP"])
def test_inclusive_g01_limits_and_just_outside(public_a, key):
    _, fields = public_a
    tolerance = Decimal("0.10") if key.endswith("LENGTH") else Decimal("0.01")
    for extra in (Decimal(0), Decimal("0.00000001")):
        observed = fields[key] + tolerance + extra
        result = probe.compare_form(fields, manual_form_test_double(f"{key},mm,,{observed},\n"))
        assert (key in result["conflicts"]) == bool(extra)
        assert result["status"] == ("MISMATCH" if extra else "INCOMPLETE")


@pytest.mark.parametrize("rows", [
    "P_WIDTH,mil,,5,\n", "N_LENGTH,mm,,NaN,\n", "GAP,mm,,0.127,\nGAP,mm,,0.127,\n",
])
def test_malformed_manual_rows_are_not_guessed(public_a, rows):
    with pytest.raises(ValueError):
        probe.compare_form(public_a[1], manual_form_test_double(rows))
