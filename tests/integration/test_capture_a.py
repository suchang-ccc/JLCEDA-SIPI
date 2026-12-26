"""D02 offline regression on public A. No live editor calls or manual sign-off."""

from copy import deepcopy
import csv
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from importlib.util import find_spec, module_from_spec, spec_from_file_location
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
from shutil import copyfile
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

from jlceda_sipi.adapters.jlceda import Session, capture, discover
from jlceda_sipi.contracts import ContractError, RawBoard, dumps, loads, to_document
from jlceda_sipi.geometry.pairing import pair_routes


A = Path(__file__).resolve().parents[2] / "examples/captures/A"
spec = spec_from_file_location("d02_a", A / "capture_a.py")
probe = module_from_spec(spec)
spec.loader.exec_module(probe)
poured_spec = spec_from_file_location("d02_a_poured", A / "check_poured.py")
poured = module_from_spec(poured_spec)
poured_spec.loader.exec_module(poured)
pads_spec = spec_from_file_location("d02_a_pads", A / "check_pads.py")
pads = module_from_spec(pads_spec)
pads_spec.loader.exec_module(pads)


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


def test_saved_pad_command_fails_closed_in_an_archive_without_explicit_pinned_bytes(tmp_path):
    names = {"check_pads.py", "check_poured.py", *poured.FROZEN}
    initial = {name: (A / name).read_bytes() for name in names}
    for name in names:
        copyfile(A / name, tmp_path / name)
    args = [sys.executable, "-I", "-S", "-B", "check_pads.py"]
    env = {**os.environ, "PATH": ""}
    wrong_pcb = b"synthetic wrong public PCB source".ljust(poured.PCB_BYTES, b" ")
    for options, source, error in (
        ([], b"", b"Usage:"),
        (["--source-pcb-stdin"], b"", b"not the pinned public B01 PCB bytes"),
        (["--source-pcb-stdin"], wrong_pcb, b"not the pinned public B01 PCB bytes"),
    ):
        result = subprocess.run(
            [*args, *options], cwd=tmp_path, input=source, capture_output=True, env=env, timeout=10,
        )
        assert result.returncode == 1 and not result.stdout and error in result.stderr
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == initial


@pytest.fixture
def synthetic_saved_pad_source():
    # Named semantic test double, not a copy of the public source or capture.
    source = {"pcb_uuid": "synthetic-pcb", "board_uuid": "synthetic-board"}
    layer = {pads.TOP: {"layerId": 1, "layerType": "TOP", "layerName": "L1"}}
    fp = {"layerId": 1, "defaultPad": {"padType": "RECT"}, "hole": None, "plated": False,
          "specialPad": [], "padAngle": 0, "relativeAngle": 0, "padOffsetX": 0, "padOffsetY": 0, "centerX": 0.125}
    footprint = {**layer, ("PAD", "synthetic-local-P"): {**fp, "num": "1", "centerY": 6.25},
                 ("PAD", "synthetic-local-N"): {**fp, "num": "2", "centerY": -6.25}}
    device = {("META", "META"): {"attributes": {"Footprint": "synthetic-footprint"}}}
    pcb = {**layer, ("META", "META"): {"board": source["board_uuid"]}}
    observed = []
    for label, x, api_x in (("J7", 23.1234567, "23.2"), ("J8", 108.7654321, "108.9")):
        instance = "synthetic-" + label
        pcb["COMPONENT", instance] = {
            "groupId": 0, "layerId": 1, "locked": False, "zIndex": -1, "x": x, "y": 42.9876543, "angle": 0,
            "attrs": {"DeviceName": '{"uuid":"synthetic-device"}'}, "footprintPrimitives": True,
        }
        for key, value in (("Device", "synthetic-device"), ("Footprint", "synthetic-footprint"), ("Designator", label)):
            # These are displayed text properties, not placement transforms.
            pcb["ATTR", f"{instance}-{key}"] = {
                "parentId": instance, "key": key, "value": value, "layerId": 3,
                "x": 123, "y": -456, "angle": 180, "mirror": True, "reverse": True,
            }
        for leg, pin, api_y in (("P", "1", "49.3"), ("N", "2", "36.7")):
            pad_id = "synthetic-local-" + leg
            net = "synthetic-net-" + leg
            pcb["PAD_NET", json.dumps(["PAD_NET", instance, pin, pad_id])] = {"padNet": net}
            observed.append({
                "endpoint": f"{label}.{pin}", "id": instance + pad_id, "net": net, "layers": ["1"],
                "center": [Decimal(api_x), Decimal(api_y)],
            })
    raw = {
        "coordinates_unit": "mil", "x_positive": "right", "y_positive": "up", "pads": observed[::-1],
        "selection": {
            "pair": {leg.lower(): {"net": "synthetic-net-" + leg, "from_pad": f"J7.{pin}", "to_pad": f"J8.{pin}"}
                     for leg, pin in (("P", "1"), ("N", "2"))},
        },
        "lines": [{"start": [999, 999], "end": [-999, -999]}],  # Decoy, never a center source.
    }
    docs = {"FOOTPRINT": ("synthetic-footprint", footprint), "DEVICE": ("synthetic-device", device),
            "PCB": (source["pcb_uuid"], pcb)}
    return docs, raw, source


def encode_synthetic_saved_documents(docs):
    def record(kind, data, identity=None):
        header = {"type": kind} if identity is None else {"type": kind, "id": identity}
        return f"{json.dumps(header)}||{json.dumps(data)}|\n"

    return "".join(
        record("DOCHEAD", {"docType": scope, "uuid": uuid, "version": "1"})
        + "".join(record(kind, data, identity) for (kind, identity), data in rows.items())
        for scope, (uuid, rows) in docs.items()
    ).encode("utf-8")


def test_saved_pad_deltas_are_decimal_directed_and_independent_of_api_or_line_centers(synthetic_saved_pad_source):
    docs, raw, source = synthetic_saved_pad_source
    native = pads.parse_documents(encode_synthetic_saved_documents(docs))
    before = deepcopy(raw)
    rows = pads.compare_saved_pads(native, raw, source)["pads"]
    assert raw == before
    assert [(row["leg"], row["port"], row["endpoint"]) for row in rows] == [
        ("P", "TX", "J7.1"), ("P", "RX", "J8.1"), ("N", "TX", "J7.2"), ("N", "RX", "J8.2"),
    ]
    centers = [row["saved_center_mil"] for row in rows]
    assert centers == [
        ["23.2484567", "49.2376543"], ["108.8904321", "49.2376543"],
        ["23.2484567", "36.7376543"], ["108.8904321", "36.7376543"],
    ]
    assert [row["saved_minus_api_um"] for row in rows] == [
        ["1.23080018", "-1.58358078"], ["-0.24302466", "-1.58358078"],
        ["1.23080018", "0.95641922"], ["-0.24302466", "0.95641922"],
    ]
    raw.pop("lines")
    for row in raw["pads"]:
        row["center"] = [42, 42]
    changed = pads.compare_saved_pads(native, raw, source)["pads"]
    assert [row["saved_center_mil"] for row in changed] == centers
    assert all(row["api_center_mil"] == ["42", "42"] for row in changed)
    assert changed[0]["saved_minus_api_um"] != rows[0]["saved_minus_api_um"]


def test_only_footprint_moved_preserves_pcb_atoms_but_fails_whole_source_digest(synthetic_saved_pad_source, monkeypatch):
    docs, raw, source = synthetic_saved_pad_source
    original = encode_synthetic_saved_documents(docs)
    initial = pads.parse_documents(original)
    docs["FOOTPRINT"][1]["PAD", "synthetic-local-P"]["centerY"] = 6.75
    moved = encode_synthetic_saved_documents(docs)
    changed = pads.parse_documents(moved)
    assert initial["PCB"] == changed["PCB"] and len(original) == len(moved)
    assert pads.compare_saved_pads(changed, raw, source)["pads"][0]["saved_center_mil"] == ["23.2484567", "49.7376543"]

    # Test the actual, reused source-byte gate with a synthetic pin and PCB atoms.
    source["source_pcb_sha256"] = sha256(original).hexdigest()
    hashes = {key: poured.digest(atom) for key, atom in docs["PCB"][1].items()}
    monkeypatch.setattr(poured, "PCB_BYTES", len(original))
    poured.verify_source_pcb(original, source, hashes)
    with pytest.raises(ValueError, match="not the pinned public B01 PCB bytes"):
        poured.verify_source_pcb(moved, source, hashes)


@pytest.mark.parametrize("edit,reason", [
    ("wrong_scope", "two saved footprint pads"),
    ("duplicate_pin", "ambiguous footprint pin number"),
    ("wrong_device_footprint", "Wrong device footprint link"),
    ("orphan_attr", "Orphaned or duplicate placement attribute"),
    ("duplicate_attr", "Orphaned or duplicate placement attribute"),
    ("wrong_attr_footprint", "Unbound component device or footprint"),
    ("rotation", "Unsupported saved component placement"),
    ("bottom", "Unsupported saved component placement"),
    ("explicit_mirror", "Unsupported saved component placement"),
    ("offset", "Unsupported saved footprint pad geometry"),
    ("pad_rotation", "Unsupported saved footprint pad geometry"),
    ("wrong_pad_net_id", "Wrong or duplicate saved PAD_NET binding"),
    ("wrong_pad_net", "API endpoint instance, net or layer"),
    ("wrong_api_id", "API endpoint instance, net or layer"),
    ("wrong_api_layer", "API endpoint instance, net or layer"),
    ("reversed_tx_rx", "do not retain A's directed P/N"),
])
def test_saved_placement_links_fail_closed(synthetic_saved_pad_source, edit, reason):
    docs, raw, source = synthetic_saved_pad_source
    pcb, fp, device = [docs[key][1] for key in ("PCB", "FOOTPRINT", "DEVICE")]
    component = pcb["COMPONENT", "synthetic-J7"]
    land = "PAD", "synthetic-local-P"
    attr = "ATTR", "synthetic-J7-Footprint"
    binding = "PAD_NET", json.dumps(["PAD_NET", "synthetic-J7", "1", "synthetic-local-P"])
    if edit == "wrong_scope":
        pcb[land] = fp.pop(land)
    elif edit == "duplicate_pin":
        fp["PAD", "synthetic-duplicate-land"] = dict(fp[land])
    elif edit == "wrong_device_footprint":
        device["META", "META"]["attributes"]["Footprint"] = "synthetic-other-footprint"
    elif edit == "orphan_attr":
        pcb[attr]["parentId"] = "synthetic-orphan"
    elif edit == "duplicate_attr":
        pcb["ATTR", "synthetic-duplicate-attr"] = dict(pcb[attr])
    elif edit == "wrong_attr_footprint":
        pcb[attr]["value"] = "synthetic-other-footprint"
    elif edit in {"rotation", "bottom", "explicit_mirror"}:
        component.update({"rotation": {"angle": 90}, "bottom": {"layerId": 2}, "explicit_mirror": {"mirror": True}}[edit])
    elif edit in {"offset", "pad_rotation"}:
        fp[land]["padOffsetX" if edit == "offset" else "relativeAngle"] = 1
    elif edit == "wrong_pad_net_id":
        wrong = "PAD_NET", json.dumps(["PAD_NET", "synthetic-J7", "1", "synthetic-local-N"])
        pcb[wrong] = pcb.pop(binding)
    elif edit == "wrong_pad_net":
        pcb[binding]["padNet"] = "synthetic-swapped-net"
    elif edit == "wrong_api_id":
        raw["pads"][0]["id"] = "synthetic-unrelated-pad"
    elif edit == "wrong_api_layer":
        raw["pads"][0]["layers"] = ["2"]
    else:
        for leg in raw["selection"]["pair"].values():
            leg["from_pad"], leg["to_pad"] = leg["to_pad"], leg["from_pad"]

    with pytest.raises(ValueError, match=reason):
        pads.compare_saved_pads(pads.parse_documents(encode_synthetic_saved_documents(docs)), raw, source)


def test_saved_placement_does_not_accept_another_document_version(synthetic_saved_pad_source):
    docs, _, _ = synthetic_saved_pad_source
    changed = encode_synthetic_saved_documents(docs).replace(b'"version": "1"', b'"version": "2"', 1)
    with pytest.raises(ValueError, match="Unsupported saved document identity"):
        pads.parse_documents(changed)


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


@pytest.fixture
def editor_observation_test_double():
    """Synthetic v1-shaped CSV rows, not data from a returned observation table."""
    # These are literal test inputs, not a table generated from D02's fields.
    values = {
        "BOARD_X": "70", "BOARD_Y": "10", "SIGNAL_LAYER": "L1", "REFERENCE_LAYER": "L2",
        "REFERENCE_NET": "GND", "P_NET": "TX_P", "N_NET": "TX_N",
        "P_TX_PAD": "J1.1 | 图元ID adde17e6d6c14e1e311e8ffedef6a912 | 属性面板ID栏 c0de",
        "P_RX_PAD": "J2.1 | 图元ID 67204d8b80ee1e29311e8ffedef6a912",
        "N_TX_PAD": "J1.2 | 图元ID adde17e6d6c14e1e21de2cf833c6a51f | 属性面板ID栏 c0de",
        "N_RX_PAD": "J2.2 | 图元ID 67204d8b80ee1e2921de2cf833c6a51f",
        "P_TX_X": "5", "P_RX_X": "65", "N_TX_X": "5", "N_RX_X": "65",
        "P_TX_Y": "5.127", "P_RX_Y": "5.127", "N_TX_Y": "4.873", "N_RX_Y": "4.873",
        "P_LENGTH": "60", "N_LENGTH": "60", "P_WIDTH": "0.127", "N_WIDTH": "0.127",
        "P_LINES": "1", "N_LINES": "1", "PAD_X": "0.5", "PAD_Y": "0.15",
        "PITCH": "0.254", "GAP": "0.127", "PAIR_WIDTH": "0.381", "L1_COPPER": "0.03556",
        "LOWER_DIELECTRIC": "0.10160", "L2_COPPER": "0.03556", "COAT": "0.02032", "ER": "3.4",
        "FILL_X_MIN": "0.5635", "FILL_X_MAX": "69.4365", "FILL_Y_MIN": "0.5635", "FILL_Y_MAX": "9.4365",
        "CHECK_X_MIN": "4", "CHECK_X_MAX": "66", "CHECK_Y_MIN": "4", "CHECK_Y_MAX": "6",
        "FILL_CONTINUITY": "continuous",
    }
    units = {"LAYER": "layer", "NET": "net", "PAD": "pad", "LINES": "count",
             "ER": "ratio", "CONTINUITY": "state"}
    rows = {key: [units.get(key.split("_")[-1], "mm"), value, "", ""] for key, value in values.items()}
    for key, raw_value in (
        ("FILL_X_MIN", "2.21850394"), ("FILL_X_MAX", "273.37204724"),
        ("FILL_Y_MIN", "37.15157480"), ("FILL_Y_MAX", "2.21850394"),
    ):
        rows[key][2:] = [raw_value, "px(10mil)"]
    for key, original in (
        ("P_TX_X", "196.9"), ("P_RX_X", "2559.1"), ("P_TX_Y", "201.9"), ("N_TX_Y", "191.9"),
    ):
        rows[key][2:] = [original, "mil"]
    return rows


def editor_csv_test_double(rows):
    stream = StringIO()
    writer = csv.writer(stream)
    writer.writerow(("id", "unit", "design_nominal", "editor_observed", "raw_value", "raw_unit", "read_from"))
    for key, (unit, observed, original, raw_unit) in rows.items():
        writer.writerow((key, unit, "TEST_DOUBLE_NOMINAL", observed, original, raw_unit, "TEST_DOUBLE_PRIVATE_NOTE"))
    stream.seek(0)
    return stream


def compare_editor_test_double(public_a, rows):
    raw, fields = public_a
    return probe.compare_form(fields, editor_csv_test_double(rows),
                              editor_pad_ids={pad.endpoint: pad.id for pad in raw.pads})


def test_editor_observation_checks_fixed_a_without_independent_credit(public_a, editor_observation_test_double):
    result = compare_editor_test_double(public_a, editor_observation_test_double)
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["reason"] == "EDITOR_OBSERVATION_IS_NOT_INDEPENDENT"
    assert not result["missing"] and not result["conflicts"]
    fill = result["absolute_fill_display_raw_deltas_mm"]
    assert set(fill) == {"FILL_X_MIN", "FILL_X_MAX", "FILL_Y_MIN", "FILL_Y_MAX"}
    assert all(Decimal(delta) < Decimal("0.00000001") for delta in fill.values())
    assert Decimal(result["signed_raw_differences_mm"]["P_RX_X-P_TX_X"]) == Decimal("59.99988")


@pytest.mark.parametrize("key,cell,value,error", [
    ("P_TX_PAD", 1, "J1.1", "Editor pad identity mismatch: P_TX_PAD"),
    ("P_TX_PAD", 1, "J1.1 | 图元ID adde17e6d6c14e1e21de2cf833c6a51f", "Editor pad identity mismatch: P_TX_PAD"),
    ("P_RX_PAD", 1, "J1.1 | 图元ID adde17e6d6c14e1e311e8ffedef6a912", "Editor pad identity mismatch: P_RX_PAD"),
    ("N_TX_PAD", 1, "J1.2 | 图元ID c0de", "Editor pad identity mismatch: N_TX_PAD"),
    ("GAP", 3, "px(10mil)", "Wrong raw unit: GAP"),  # not legal even with no raw value
    ("P_TX_PAD", 3, "px(10mil)", "Wrong raw unit: P_TX_PAD"),
    ("FILL_Y_MIN", 3, "mil", "Wrong raw unit: FILL_Y_MIN"),
    ("FILL_Y_MAX", 2, "NaN", "Invalid raw observation: FILL_Y_MAX"),
])
def test_editor_observation_rejects_misbound_pads_and_illegal_native_unit(
    public_a, editor_observation_test_double, key, cell, value, error,
):
    editor_observation_test_double[key][cell] = value
    with pytest.raises(ValueError, match=error):
        compare_editor_test_double(public_a, editor_observation_test_double)


def test_editor_observation_does_not_infer_missing_rows_or_display_readings(public_a, editor_observation_test_double):
    rows = editor_observation_test_double
    del rows["P_LINES"]
    rows["P_TX_PAD"][1:3] = ["未知", rows["P_TX_PAD"][1]]
    rows["FILL_X_MIN"][1] = ""
    rows["FILL_Y_MAX"][2] = ""
    rows["P_LENGTH"][1:] = ["", "60", "mm"]
    result = compare_editor_test_double(public_a, rows)
    assert result["status"] == "INCOMPLETE"
    assert set(result["missing"]) == {"FILL_X_MIN", "FILL_Y_MAX", "P_TX_PAD", "P_LENGTH", "P_LINES"}
    assert {"FILL_X_MIN", "P_LENGTH"}.isdisjoint(result["absolute_deltas_in_form_units"])
    assert {"FILL_X_MIN", "FILL_Y_MAX"}.isdisjoint(result["absolute_fill_display_raw_deltas_mm"])


def test_editor_observation_flags_reversed_svg_y_and_a_wrong_candidate_extent(public_a, editor_observation_test_double):
    rows = editor_observation_test_double
    rows["FILL_Y_MIN"][2], rows["FILL_Y_MAX"][2] = rows["FILL_Y_MAX"][2], rows["FILL_Y_MIN"][2]
    rows["FILL_X_MIN"][1:3] = ["0.5080", "2"]  # display and SVG agree, but not the frozen A extent
    result = compare_editor_test_double(public_a, rows)
    assert result["status"] == "MISMATCH"
    assert result["conflicts"] == ["FILL_X_MIN", "raw:FILL_Y_MAX", "raw:FILL_Y_MIN"]


@pytest.mark.parametrize("extra", [Decimal(0), Decimal("0.00000001")])
def test_editor_observation_fill_display_precision_and_g01_limits_are_distinct(
    public_a, editor_observation_test_double, extra,
):
    _, fields = public_a
    rows = editor_observation_test_double
    # Synthetic display precision boundary; fixed native X source in this row.
    rows["FILL_X_MIN"][1] = str(Decimal(rows["FILL_X_MIN"][2]) * Decimal("0.254") + Decimal("0.00005") + extra)
    rows["P_LENGTH"][1] = str(fields["P_LENGTH"] + Decimal("0.10") + extra)
    rows["N_WIDTH"][1] = str(fields["N_WIDTH"] - Decimal("0.01") - extra)
    rows["GAP"][1] = str(fields["GAP"] + Decimal("0.01") + extra)
    result = compare_editor_test_double(public_a, rows)
    assert result["status"] == ("MISMATCH" if extra else "REVIEW_REQUIRED")
    assert result["conflicts"] == (["FILL_X_MIN", "GAP", "N_WIDTH", "P_LENGTH", "raw:FILL_X_MIN"] if extra else [])


def editor_test_command(*options):
    return subprocess.run(
        [sys.executable, "-I", "-B", A / "capture_a.py", *options], cwd=A,
        capture_output=True, timeout=20,
    )


def test_explicit_editor_observation_only_is_read_only_and_separate(tmp_path, editor_observation_test_double):
    path = tmp_path / "TEST_DOUBLE_PRIVATE_PATH.csv"
    data = editor_csv_test_double(editor_observation_test_double).getvalue().encode("utf-8-sig")
    path.write_bytes(data)
    default = editor_test_command()
    explicit = editor_test_command("--editor-observation", path)
    assert default.returncode == explicit.returncode == 0 and not default.stderr and not explicit.stderr
    report = json.loads(explicit.stdout)
    comparison = report.pop("editor_observation_comparison")
    assert report == json.loads(default.stdout)
    assert report["manual_comparison"] == {"status": "NOT_PROVIDED"} and report["plane_coverage"] == "UNKNOWN"
    assert comparison["status"] == "REVIEW_REQUIRED"
    assert b"TEST_DOUBLE_" not in explicit.stdout and b"c0de" not in explicit.stdout
    assert b"37.15157480" not in explicit.stdout and b"adde17e6d6c14e1e311e8ffedef6a912" not in explicit.stdout
    assert path.read_bytes() == data and list(tmp_path.iterdir()) == [path]
    legacy = editor_test_command("--manual", path)
    assert legacy.returncode == 1 and b"Wrong raw unit: FILL_X_MIN" in legacy.stderr and not legacy.stdout
    editor_observation_test_double["FILL_X_MIN"][1] = ""
    path.write_bytes(editor_csv_test_double(editor_observation_test_double).getvalue().encode("utf-8"))
    missing = editor_test_command("--editor-observation", path)
    assert missing.returncode == 2 and json.loads(missing.stdout)["editor_observation_comparison"]["status"] == "INCOMPLETE"


@pytest.mark.parametrize("size", [64 * 1024, 64 * 1024 + 1, 2 * 1024 * 1024])
def test_editor_observation_byte_limit_counts_bom_unicode_and_blank_tail(
    tmp_path, editor_observation_test_double, size,
):
    path = tmp_path / "TEST_DOUBLE_PRIVATE_PATH.csv"
    data = editor_csv_test_double(editor_observation_test_double).getvalue().encode("utf-8-sig")
    path.write_bytes(data + b"\n" * (size - len(data)))
    result = editor_test_command("--editor-observation", path)
    if size == 64 * 1024:
        assert result.returncode == 0 and not result.stderr
        assert json.loads(result.stdout)["editor_observation_comparison"]["status"] == "REVIEW_REQUIRED"
    else:
        assert result.returncode == 1 and not result.stdout
        assert result.stderr.strip() == b"D02 stopped: Editor observation CSV exceeds 64 KiB"


def test_editor_observation_file_type_checks_do_not_change_manual_io(tmp_path):
    path = tmp_path / "TEST_DOUBLE_PRIVATE_PATH.csv"
    path.write_bytes(b"id,unit,editor_observed\nP_WIDTH,mm,0.127\n" + b"\n" * (64 * 1024))
    linked = tmp_path / "TEST_DOUBLE_PRIVATE_LINK.csv"
    os.link(path, linked)
    for rejected in (path, linked, tmp_path):
        result = editor_test_command("--editor-observation", rejected)
        assert result.returncode == 1 and not result.stdout
        assert result.stderr.strip() == b"D02 stopped: Editor observation requires an unlinked local regular file"
    legacy = editor_test_command("--manual", linked)
    assert legacy.returncode == 2 and not legacy.stderr
    assert json.loads(legacy.stdout)["manual_comparison"]["status"] == "INCOMPLETE"


@pytest.mark.parametrize("mode,attributes", [(stat.S_IFLNK, 0),
                                            (stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT)])
def test_editor_observation_rejects_linked_ancestor_before_access(tmp_path, monkeypatch, mode, attributes):
    path = tmp_path / "TEST_DOUBLE_NOT_ACCESSED.csv"
    real_lstat = Path.lstat

    def linked_parent_test_double(component):
        if component == tmp_path:
            return SimpleNamespace(st_mode=mode, st_file_attributes=attributes)
        assert component != path, "child of linked directory was accessed"
        return real_lstat(component)

    monkeypatch.setattr(Path, "lstat", linked_parent_test_double)
    with pytest.raises(ValueError, match="requires an unlinked local regular file"):
        probe.read_editor_observation(path)


def test_editor_observation_rejects_unsafe_path_before_access(tmp_path, monkeypatch):
    def no_lstat_test_double(component):
        pytest.fail("Invalid path was accessed")

    monkeypatch.setattr(Path, "lstat", no_lstat_test_double)
    rejected = [tmp_path / ".." / "TEST_DOUBLE_PRIVATE_PATH.csv"]
    if os.name == "nt":
        rejected += [Path(r"\\TEST_DOUBLE_HOST\share\file.csv"), Path(r"\\.\pipe\TEST_DOUBLE_PIPE"),
                     tmp_path / "TEST_DOUBLE_PRIVATE_PATH.csv:stream", tmp_path / "NUL.csv"]
    for path in rejected:
        with pytest.raises(ValueError, match="requires an unlinked local regular file"):
            probe.read_editor_observation(path)


@pytest.mark.parametrize("failure", ["utf8", "field", "columns", "duplicates", "truncated", "csv", "io",
                                     "manual", "live", "argument"])
def test_editor_observation_cli_errors_are_redacted_and_do_not_fall_back(tmp_path, failure):
    path = tmp_path / "TEST_DOUBLE_PRIVATE_PATH.csv"
    unknown = "TEST_DOUBLE_ARBITRARY_TEXT"
    header = "id,unit,design_nominal,editor_observed,raw_value,raw_unit,read_from\n"
    bad_data = {
        "utf8": b"\xff\xfe",
        "field": (header + f"{unknown},mm,,3,,,\n").encode(),
        "columns": f"id,unit,editor_observed,{unknown}\n".encode(),
        "duplicates": (header + "P_WIDTH,mm,,0.127,,,\n" * 2).encode(),
        "truncated": (header + "P_WIDTH,mm,,0.127,,\n").encode(),
        "csv": (header + f'P_WIDTH,mm,,0.127,,,"{unknown}\n').encode(),
    }
    if failure in bad_data:
        path.write_bytes(bad_data[failure])
    args = ("--editor-observation", path)
    if failure == "manual":
        args += ("--manual", path, "--run", tmp_path / unknown)
    elif failure == "live":
        args += ("--live", "--out", tmp_path / unknown)
    elif failure == "argument":
        args += (unknown,)
    result = editor_test_command(*args)
    assert result.returncode == (2 if failure == "argument" else 1) and not result.stdout
    assert b"TEST_DOUBLE_" not in result.stderr and b"Traceback" not in result.stderr
    if failure in ("manual", "live"):
        assert b"cannot be combined" in result.stderr
    assert list(tmp_path.iterdir()) == ([path] if failure in bad_data else [])


NEW_REGION = "1234567890abcdef"  # Named fabricated save, never field evidence.
SYNTHETIC_SAVE_MARKER = "1234567890123"


@pytest.fixture
def rebuilt_public_a_test_double(tmp_path, monkeypatch):
    """Pinned public source with synthetic cache identity and fake lceda-pro transport."""
    deps = probe.ROOT / "tests/fixtures/board_a/verify_rebuild.py"
    if not deps.is_file():
        pytest.skip("requires the merged B01 verifier and strict D01 API")
    probe.rebuilt_dependencies()
    public = {name: probe.public_file(f"{probe.NAME}/{name}", expected)
              for name, expected in probe.PUBLISHED.items()}
    index = tmp_path / "TEST_DOUBLE_SOURCE_PATH" / probe.NAME / probe.INDEX
    (index.parent / "pcb").mkdir(parents=True)
    index.write_bytes(public[probe.INDEX] + b"\n")
    pcb = index.parent / probe.PCB
    pcb.write_bytes(public[probe.PCB].replace(b"9afffe357a1bea4b", NEW_REGION.encode("ascii")))
    result = tmp_path / "TEST_DOUBLE_LOCAL_RUN"
    fixed, _ = probe.read_run(A)
    before = {"sessionId": "PREEXISTING_TEST_DOUBLE", "projectPath": "TEST_DOUBLE_OTHER_PROJECT"}
    active = {"sessionId": "OWNED_TEST_DOUBLE", "origin": "cli", "headless": True}
    calls = []
    state = {"activate": True, "opened": False, "reads": 0}
    runner = subprocess.run

    def public_a_transport_test_double(argv, **kwargs):
        if argv[0] == "git":
            assert argv[1:3] == ["--no-lazy-fetch", "show"]
            return runner(argv, **kwargs)
        assert argv[0] == "lceda-pro" and not kwargs.get("shell")
        args = argv[1:]
        calls.append(args)
        if args == ["session", "list"]:
            value = [before, active] if state["opened"] else [before]
        elif args[:3] == ["open", "--headless", "true"]:
            assert args[3:5] == ["--path", (result / probe.NAME / probe.INDEX).as_posix()]
            copied = Path(args[4])
            assert probe.rebuilt_project_bytes(copied) == probe.rebuilt_project_bytes(index)
            active.update(projectPath=str(copied), path=str(copied))
            if state.get("wrong_session"):
                active["origin"] = "user"
            state["opened"] = True
            value = active
        elif args[:2] == ["session", "close"]:
            assert args[2:] == ["--session", "OWNED_TEST_DOUBLE", "--destroy", "true"]
            state["opened"] = False
            if state.get("mutate_original"):
                index.write_bytes(index.read_bytes() + b"\n")
            if state.get("mutate_close"):
                copied = Path(active["path"])
                copied.write_bytes(copied.read_bytes() + b"\n")
            value = {"closed": True}
        else:
            assert args[:3] == ["invoke", "--session", "OWNED_TEST_DOUBLE"]
            copied = Path(active["path"])
            if "--code" in args:
                assert args[args.index("--code") + 1] == probe.SELECT_A
                assert sorted(path.name for path in copied.parent.iterdir()) == [probe.INDEX, "pcb"]
                if not state.get("unchanged_index_on_activation"):
                    copied.write_bytes(copied.read_bytes() + b"\n")
                if state.get("mutate_pcb_on_open"):
                    board = copied.parent / probe.PCB
                    board.write_bytes(board.read_bytes() + b"\n")
                if state.get("unmatched_marker_on_open"):
                    rewrite_synthetic_index_marker(copied, SYNTHETIC_SAVE_MARKER)
                value = state["activate"]
            else:
                assert Path(args[args.index("--code-file") + 1]).name == "read.js"
                assert json.loads(args[args.index("--args") + 1]) == {
                    "pair": to_document(fixed.selection)["pair"], "uuid": probe.UUID,
                }
                state["reads"] += 1
                value = public_a_api_result_test_double(copied, fixed, state)
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "value": value}).encode())

    monkeypatch.setattr(subprocess, "run", public_a_transport_test_double)
    return index, pcb, result, calls, state


def public_a_api_result_test_double(index, raw, state):
    live = probe.saved_state(discover(index)[0])
    records = (index.parent / probe.PCB).read_bytes().splitlines(keepends=True)
    start = next(i for i, record in enumerate(records)
                 if b'"type":"DOCHEAD"' in record and b'"docType":"PCB"' in record)
    source = b"".join(records[start:]).decode()
    project = ("TEST_DOUBLE_CHANGED_PROJECT" if state.get("different_reads") and state["reads"] == 2
               else "TEST_DOUBLE_PROJECT_ID")
    identity = [project, probe.UUID, "TEST_DOUBLE_TAB"]
    stack = []

    def js_number(value):
        return int(value) if type(value) is float and value.is_integer() else value

    for layer_id, kind in ((5, "other"), (1, "copper"), (361, "dielectric"), (2, "copper"), (6, "other")):
        physical = live["LAYER_PHYS", json.dumps(["LAYER_PHYS", layer_id], separators=(",", ":"))]
        descriptor = live["LAYER", json.dumps(["LAYER", layer_id], separators=(",", ":"))]
        stack.append({"layerId": layer_id, "kind": kind, "layerType": descriptor["layerType"],
                      **{key: js_number(value) for key, value in physical.items()}})
    lines = [dict(line, layer=1, width=js_number(line["width"])) for line in to_document(raw)["lines"]]
    if state.get("wrong_width"):
        lines[0]["width"] += 0.25
    pads = [dict(id=pad.id, endpoint=pad.endpoint, net=pad.net, center=pad.center,
                 layer=1, shape=["RECT", 19.7, 5.9, 0], rotation=0, special=[], hole=None)
            for pad in raw.pads]
    if state.get("wrong_endpoint"):
        pads[0]["endpoint"] = "J1.1"
    if state.get("wrong_pad_center"):
        pads[0]["center"] = (0, 0)
    parent = raw.pours[0].parent_id
    native = live["POURED", json.dumps(["POURED", parent], separators=(",", ":"))]["pourFill"]
    pours = [dict(id=parent, parent_id=parent, layer=2, net="GND",
                  fills=[dict(id=row["id"], solid=row["fill"], width=row["strokeWidth"], paths=row["path"])
                         for row in native])]
    if state.get("wrong_cache"):
        pours[0]["fills"][0]["width"] += 1
    return dict(version="4.1.128", errors=[], before=identity, after=identity, source=source, source_after=source,
                coordinates_unit="mil", x_positive="right", y_positive="up", pair=to_document(raw.selection)["pair"],
                stack={"unit": "mil", "layers": stack}, lines=lines, pads=pads, pours=pours, arcs=[], vias=[])


def rebuilt_source_pins(index):
    return probe.byte_hashes(probe.rebuilt_project_bytes(index))


def rewrite_synthetic_index_marker(index, marker, *, extra=None):
    content = json.loads(index.read_bytes())
    content["profile"]["pcbs"][probe.UUID]["version"] = marker
    if extra is not None:
        content["profile"].update(extra)
    index.write_bytes(json.dumps(content).encode("utf-8"))


def rewrite_synthetic_dochead_marker(pcb, scope, marker, *, uuid=None):
    rows = pcb.read_bytes().splitlines(keepends=True)
    for i, row in enumerate(rows):
        header, payload = row.rstrip(b"\r\n").split(b"||", 1)
        if json.loads(header)["type"] == "DOCHEAD":
            data = json.loads(payload.removesuffix(b"|"))
            if data["docType"] == scope:
                data["version"] = marker
                if uuid is not None:
                    data["uuid"] = uuid
                rows[i] = header + b"||" + json.dumps(data, separators=(",", ":")).encode() + b"|\n"
    pcb.write_bytes(b"".join(rows))


@pytest.mark.parametrize("mode", ["changed-index", "unchanged-index", "stamped-pcb"])
def test_rebuilt_capture_runs_strict_d01_twice_on_owned_copy(rebuilt_public_a_test_double, capsys, mode):
    index, pcb, out, calls, state = rebuilt_public_a_test_double
    if mode == "unchanged-index":
        index.write_bytes(probe.public_file(f"{probe.NAME}/{probe.INDEX}", probe.PUBLISHED[probe.INDEX], offline=True))
    elif mode == "stamped-pcb":
        rewrite_synthetic_index_marker(index, SYNTHETIC_SAVE_MARKER)
        rewrite_synthetic_dochead_marker(pcb, "PCB", SYNTHETIC_SAVE_MARKER)
    pins = rebuilt_source_pins(index)
    probe.live_rebuilt(out, index, pins)
    summary = json.loads(capsys.readouterr().out)
    assert summary == {"status": "CAPTURE_RECORDED", "format": probe.A_REBUILT_FORMAT,
                       "manual_status": "PENDING", "plane_coverage": "UNKNOWN"}
    assert state["reads"] == 2 and not state["opened"]
    assert sum(row[:2] == ["session", "close"] for row in calls) == 1
    assert pins == rebuilt_source_pins(index)
    assert not (out / "capture.json").exists()
    assert {path.name for path in out.iterdir()} == {
        "raw.json", "copper-witness.json", "capture-rebuilt.json", probe.NAME,
    }
    evidence_text = (out / "capture-rebuilt.json").read_text(encoding="utf-8")
    assert "TEST_DOUBLE_" not in evidence_text
    evidence = json.loads(evidence_text)
    assert evidence["original_sha256"] == {"before": pins, "after": pins}
    assert evidence["source_sha256"]["unopened"] == pins and evidence["index_changed_on_activation"] is True
    assert evidence["equal_reads"] == 2 and evidence["strict_native_numbers"] is True
    snapshots = evidence["source_sha256"]
    assert all(snapshots[key] == snapshots["stable"] for key in probe.STABLE_STAGES)
    assert all(stage[probe.PCB] == pins[probe.PCB] for stage in snapshots.values())
    raw_bytes = (out / "raw.json").read_bytes()
    sidecar_bytes = (out / "copper-witness.json").read_bytes()
    assert sha256(raw_bytes).hexdigest() == evidence["raw_file_sha256"]
    assert sha256(sidecar_bytes).hexdigest() == evidence["witness_file_sha256"]
    raw = loads(RawBoard, raw_bytes)
    _, _, verify_source, copper = probe.rebuilt_dependencies()
    witness = copper.loads(sidecar_bytes)
    verify_source(pcb.read_bytes(), raw, pcb_uuid=probe.UUID, pcb_sha256=pins[probe.PCB],
                  raw_sha256=evidence["raw_sha256"], expected=witness, require_exact_numbers=True)
    historical, _ = probe.read_run(A)
    assert raw.selection == historical.selection and raw.pads == historical.pads and raw.lines == historical.lines
    assert raw.board_id != historical.board_id and raw.revision != historical.revision
    assert raw.pours[0].fill_status == "unknown" and not raw.pours[0].fills
    assert witness.pours[0].regions[0].id == NEW_REGION and witness.coverage == "UNKNOWN"


@pytest.mark.parametrize("change,reason,opened", [
    ("bad_pin", "supplied pins", False),
    ("bad_shape", "native cache shape", False),
    ("published_pcb", "published or initial B01 PCB", False),
    ("native_version", "native document version", False),
    ("hardlink", "unlinked local source", False),
    ("wrong_session", "isolated session ownership", True),
    ("mutate_pcb_on_open", "PCB changed on open", True),
    ("unmatched_marker_on_open", "save marker differs", True),
    ("wrong_width", "strict D01 capture", True),
    ("wrong_endpoint", "strict D01 capture", True),
    ("wrong_pad_center", "projection differs", True),
    ("wrong_cache", "strict D01 capture", True),
    ("different_reads", "changed between reads", True),
    ("mutate_close", "copy changed at close", True),
    ("mutate_original", "Original rebuilt A files changed", True),
    ("lossy_native", "strict D01 capture", True),
])
def test_rebuilt_capture_rejects_changed_or_ambiguous_evidence(
    rebuilt_public_a_test_double, capsys, change, reason, opened,
):
    index, pcb, out, calls, state = rebuilt_public_a_test_double
    if change == "hardlink":
        os.link(pcb, pcb.parent / "TEST_DOUBLE_LINK")
        pins = {probe.INDEX: sha256(index.read_bytes()).hexdigest(), probe.PCB: sha256(pcb.read_bytes()).hexdigest()}
    else:
        if change == "bad_shape":
            pcb.write_bytes(pcb.read_bytes().replace(b'"strokeWidth":1', b'"strokeWidth":2', 1))
        elif change == "native_version":
            pcb.write_bytes(pcb.read_bytes().replace(b'"version":"1"', b'"version":"2"', 1))
        elif change == "lossy_native":
            pcb.write_bytes(pcb.read_bytes().replace(b"273.37204724", b"273.37204724000000000001", 1))
        elif change == "published_pcb":
            pcb.write_bytes(probe.public_file(f"{probe.NAME}/{probe.PCB}", probe.PUBLISHED[probe.PCB], offline=True))
        pins = rebuilt_source_pins(index)
    if change == "bad_pin":
        pins[probe.PCB] = "0" * 64
    state[change] = True
    with pytest.raises(probe.RebuiltCaptureError, match=reason) as caught:
        probe.live_rebuilt(out, index, pins)
    assert "TEST_DOUBLE_" not in str(caught.value)
    assert not capsys.readouterr().out
    assert (out.exists() and any(row[0] == "open" for row in calls)) is opened
    assert not (out / "capture-rebuilt.json").exists() and not (out / "raw.json").exists()
    assert not (out / "copper-witness.json").exists()
    close = any(row[:2] == ["session", "close"] for row in calls)
    assert close is (opened and change != "wrong_session")


@pytest.mark.parametrize("index_marker,scope,native_marker,uuid,extra,reason", [
    ("2", "PCB", "2", None, None, "project profile"),
    ("0234567890123", "PCB", "0234567890123", None, None, "project profile"),
    ("12345678901234", "PCB", "12345678901234", None, None, "project profile"),
    ("123456789012x", "PCB", "123456789012x", None, None, "project profile"),
    ("１２３４５６７８９０１２３", "PCB", "１２３４５６７８９０１２３", None, None, "project profile"),
    (1234567890123, "PCB", 1234567890123, None, None, "project profile"),
    (SYNTHETIC_SAVE_MARKER, "PCB", 1234567890123, None, None, "save marker differs"),
    (SYNTHETIC_SAVE_MARKER, "PCB", "1234567890124", None, None, "save marker differs"),
    (SYNTHETIC_SAVE_MARKER, "PCB", "1", None, None, "save marker differs"),
    ("1", "FOOTPRINT", SYNTHETIC_SAVE_MARKER, None, None, "native document version"),
    ("1", "DEVICE", SYNTHETIC_SAVE_MARKER, None, None, "native document version"),
    (SYNTHETIC_SAVE_MARKER, "PCB", SYNTHETIC_SAVE_MARKER, "synthetic-wrong-pcb", None, "native document version"),
    ("1", "PCB", "1", None, {"simSchematics": {"synthetic-other-scope": {}}}, "project profile"),
])
def test_rebuilt_capture_requires_a_matching_typed_pcb_save_marker(
    rebuilt_public_a_test_double, index_marker, scope, native_marker, uuid, extra, reason,
):
    index, pcb, out, calls, _ = rebuilt_public_a_test_double
    rewrite_synthetic_index_marker(index, index_marker, extra=extra)
    rewrite_synthetic_dochead_marker(pcb, scope, native_marker, uuid=uuid)
    with pytest.raises(probe.RebuiltCaptureError, match=reason):
        probe.live_rebuilt(out, index, rebuilt_source_pins(index))
    assert not out.exists() and not calls


def test_rebuilt_capture_requires_actual_strict_keyword_before_open(rebuilt_public_a_test_double, monkeypatch):
    from functools import wraps

    from jlceda_sipi.adapters import jlceda

    index, _, out, calls, _ = rebuilt_public_a_test_double

    @wraps(jlceda.verify_copper_source)
    def permissive_verifier_test_double(*args, **kwargs):
        pytest.fail("A permissive wrapper must not receive a strict request")

    monkeypatch.setattr(jlceda, "verify_copper_source", permissive_verifier_test_double)
    with pytest.raises(probe.RebuiltCaptureError, match="Strict D01 copper-source verification is required"):
        probe.live_rebuilt(out, index, rebuilt_source_pins(index))
    assert not out.exists() and not calls


def test_rebuilt_capture_rejects_a_different_verified_witness(rebuilt_public_a_test_double, monkeypatch):
    from jlceda_sipi.adapters import jlceda

    index, _, out, _, _ = rebuilt_public_a_test_double
    verify = jlceda.verify_copper_source

    def substitute_witness_test_double(
        content, raw, *, pcb_uuid, pcb_sha256, raw_sha256, expected=None, require_exact_numbers=False,
    ):
        if expected is not None:
            assert require_exact_numbers is True
        checked = verify(content, raw, pcb_uuid=pcb_uuid, pcb_sha256=pcb_sha256, raw_sha256=raw_sha256,
                         expected=expected, require_exact_numbers=require_exact_numbers)
        return replace(checked)

    monkeypatch.setattr(jlceda, "verify_copper_source", substitute_witness_test_double)
    with pytest.raises(probe.RebuiltCaptureError, match="did not verify the supplied rebuilt A witness"):
        probe.live_rebuilt(out, index, rebuilt_source_pins(index))
    assert not (out / "capture-rebuilt.json").exists()


@pytest.mark.parametrize("args,text", [
    (("--live-rebuilt", "--live"), "Invalid arguments"),
    (("--rebuild-project", "TEST_DOUBLE_UNTRUSTED_NAME"), "Rebuild options require"),
    (("--live-rebuilt", "--run", "TEST_DOUBLE_UNTRUSTED_NAME"), "Use --live-rebuilt"),
])
def test_rebuilt_options_do_not_dispatch_into_old_modes(args, text):
    result = editor_test_command(*args)
    assert result.returncode != 0 and not result.stdout
    assert text.encode() in result.stderr and b"TEST_DOUBLE" not in result.stderr


def sha(data):
    return sha256(data).hexdigest()


@pytest.fixture
def sealed_rebuilt_archive_test_double(rebuilt_public_a_test_double, capsys):
    """A synthetic archive; pin its originals before running the writer."""
    index, _, out, calls, _ = rebuilt_public_a_test_double
    pins = rebuilt_source_pins(index)
    probe.live_rebuilt(out, index, pins)
    assert json.loads(capsys.readouterr().out)["status"] == "CAPTURE_RECORDED"
    manifest_pin = sha((out / probe.REBUILT_MANIFEST).read_bytes())
    # Only the portable archive remains at the expected paths; the verification
    # must not follow, read or require any of the original input files.
    index.parent.rename(index.parent.with_name("TEST_DOUBLE_ORIGINALS_MOVED"))
    portable = out.with_name("TEST_DOUBLE_ARCHIVE_RELOCATED")
    out.rename(portable)
    return portable, manifest_pin, pins, calls


def rebuilt_archive_options(directory, manifest_pin, pins):
    return ["--verify-rebuilt", str(directory), "--capture-sha256", manifest_pin,
            "--rebuilt-index-sha256", pins[probe.INDEX], "--rebuilt-pcb-sha256", pins[probe.PCB]]


run_rebuilt_archive_child = subprocess.run


def rebuilt_archive_command(options):
    return run_rebuilt_archive_child(
        [sys.executable, "-I", "-B", A / "capture_a.py", *options],
        cwd=A, capture_output=True, timeout=20,
    )


def assert_archive_rejection(result, phrase):
    assert result.returncode != 0 and not result.stdout
    assert phrase.encode() in result.stderr
    assert b"ARCHIVE_VERIFIED" not in result.stderr
    assert b"TEST_DOUBLE" not in result.stderr and b"Traceback" not in result.stderr


def test_verify_rebuilt_cli_checks_portable_archive_without_editor_or_writes(
    sealed_rebuilt_archive_test_double, monkeypatch, capsys,
):
    directory, manifest_pin, pins, calls = sealed_rebuilt_archive_test_double
    # A non-role leaf (such as an editor-created file) is never read.
    leaf = directory / "TEST_DOUBLE_UNUSED_PRIVATE_NOTE"
    leaf.write_bytes(b"TEST_DOUBLE_MUST_NOT_BE_READ")
    before = {path: (path.stat().st_mtime_ns, path.read_bytes())
              for path in directory.rglob("*") if path.is_file()}
    options = rebuilt_archive_options(directory, manifest_pin, pins)
    summary = {"status": "ARCHIVE_VERIFIED", "format": probe.A_REBUILT_FORMAT,
               "manual_status": "PENDING", "plane_coverage": "UNKNOWN",
               "scale": "UNVERIFIED", "axes": "UNVERIFIED", "polarity": "UNVERIFIED", "freshness": "UNVERIFIED"}
    result = rebuilt_archive_command(options)
    assert result.returncode == 0 and not result.stderr
    assert json.loads(result.stdout) == summary

    # The in-process CLI also uses a strict subprocess allowlist, and observes
    # no lceda-pro calls after the synthetic recording.
    call_count = len(calls)
    runner = subprocess.run

    def offline_subprocess(argv, **kwargs):
        assert argv[:3] == ["git", "--no-lazy-fetch", "show"]
        assert argv[3].startswith(f"{probe.B01}:examples/boards/A/")
        return runner(argv, **kwargs)

    def limited_reader(path, limit, label):
        assert path.is_relative_to(directory) and path != leaf
        return original_reader(path, limit, label)

    original_reader = probe.bounded_local_bytes
    monkeypatch.setattr(probe, "bounded_local_bytes", limited_reader)
    monkeypatch.setattr(subprocess, "run", offline_subprocess)
    monkeypatch.setattr(sys, "argv", ["capture_a.py", *options])
    probe.main()
    assert json.loads(capsys.readouterr().out) == summary and len(calls) == call_count
    assert {path: (path.stat().st_mtime_ns, path.read_bytes())
            for path in directory.rglob("*") if path.is_file()} == before
    assert_archive_rejection(rebuilt_archive_command(["--run", str(directory)]), "D02 stopped")


def test_verify_rebuilt_accepts_an_unchanged_index(rebuilt_public_a_test_double, capsys):
    index, _, directory, _, state = rebuilt_public_a_test_double
    state["unchanged_index_on_activation"] = True
    pins = rebuilt_source_pins(index)
    probe.live_rebuilt(directory, index, pins)
    capsys.readouterr()
    sealed = (directory / probe.REBUILT_MANIFEST).read_bytes()
    assert json.loads(sealed)["index_changed_on_activation"] is False
    probe.verify_rebuilt(directory, sha(sealed), pins)
    assert json.loads(capsys.readouterr().out)["status"] == "ARCHIVE_VERIFIED"


def test_verify_rebuilt_rejects_a_same_named_file_from_a_second_valid_archive(
    rebuilt_public_a_test_double, capsys,
):
    index, pcb, out, _, _ = rebuilt_public_a_test_double
    pins_1 = rebuilt_source_pins(index)
    probe.live_rebuilt(out, index, pins_1)
    first = out.rename(out.with_name("TEST_DOUBLE_FIRST_SEALED_ARCHIVE"))
    seal_1 = sha((first / probe.REBUILT_MANIFEST).read_bytes())
    pcb.write_bytes(pcb.read_bytes().replace(NEW_REGION.encode(), b"fedcba9876543210", 1))
    pins_2 = rebuilt_source_pins(index)
    assert pins_1 != pins_2
    probe.live_rebuilt(out, index, pins_2)
    second = out.rename(out.with_name("TEST_DOUBLE_SECOND_SEALED_ARCHIVE"))
    seal_2 = sha((second / probe.REBUILT_MANIFEST).read_bytes())
    capsys.readouterr()
    probe.verify_rebuilt(first, seal_1, pins_1)
    probe.verify_rebuilt(second, seal_2, pins_2)
    assert [json.loads(line)["status"] for line in capsys.readouterr().out.splitlines()] == ["ARCHIVE_VERIFIED"] * 2

    filename = "copper-witness.json"
    (first / filename).write_bytes((second / filename).read_bytes())
    with pytest.raises(probe.RebuiltCaptureError, match="capture file digest mismatch"):
        probe.verify_rebuilt(first, seal_1, pins_1)
    assert not capsys.readouterr().out


@pytest.mark.parametrize("option", ["--run", "--manual", "--editor-observation", "--out", "--rebuild-project",
                                    "--live", "--live-rebuilt", "--missing-pin", "--bad-pin"])
def test_verify_rebuilt_cli_rejects_mixed_modes_or_missing_pins_before_reads(option, tmp_path):
    directory = tmp_path / "TEST_DOUBLE_MISSING_ARCHIVE"
    pins = {probe.INDEX: "a" * 64, probe.PCB: "b" * 64}
    args = rebuilt_archive_options(directory, "c" * 64, pins)
    if option in ("--live", "--live-rebuilt"):
        args.append(option)
        phrase = "Invalid arguments"
    elif option == "--missing-pin":
        del args[-2:]
        phrase = "three independent"
    elif option == "--bad-pin":
        args[-1] = "TEST_DOUBLE_INVALID_PIN"
        phrase = "lowercase SHA-256"
    else:
        args.extend((option, "TEST_DOUBLE_UNTRUSTED_PATH"))
        phrase = "three independent"
    assert_archive_rejection(rebuilt_archive_command(args), phrase)
    assert not directory.exists()


@pytest.mark.parametrize("pin", ["manifest", "index", "pcb"])
def test_verify_rebuilt_cli_rejects_an_independent_pin_mismatch(sealed_rebuilt_archive_test_double, pin):
    directory, manifest_pin, pins, _ = sealed_rebuilt_archive_test_double
    bad = "0" * 64
    if pin == "manifest":
        manifest_pin = bad
    else:
        pins[{"index": probe.INDEX, "pcb": probe.PCB}[pin]] = bad
    assert_archive_rejection(rebuilt_archive_command(rebuilt_archive_options(directory, manifest_pin, pins)),
                             "independent pin")


def test_verify_rebuilt_hashes_manifest_before_decode_or_other_reads(tmp_path, monkeypatch):
    manifest = tmp_path / probe.REBUILT_MANIFEST
    manifest.write_bytes(b"not JSON or a legitimate archive")
    read = probe.bounded_local_bytes

    def manifest_only(path, limit, label):
        assert path == manifest
        return read(path, limit, label)

    def forbidden(*args, **kwargs):
        pytest.fail("A manifest without a matching pin must not reach decoding, directory scan or dependencies")

    monkeypatch.setattr(probe, "bounded_local_bytes", manifest_only)
    monkeypatch.setattr(probe, "decode", forbidden)
    monkeypatch.setattr(probe, "rebuilt_archive_roles", forbidden)
    monkeypatch.setattr(probe, "rebuilt_dependencies", forbidden)
    with pytest.raises(probe.RebuiltCaptureError, match="manifest does not match the independent pin"):
        probe.verify_rebuilt(tmp_path, "a" * 64, {probe.INDEX: "b" * 64, probe.PCB: "c" * 64})


@pytest.mark.parametrize("mutation", [
    "extra_field", "omit_field", "duplicate_field", "format", "source_role", "uuid", "selection",
    "manual", "coverage", "reads_boolean", "reads_float", "strict_integer", "before", "after",
    "source_role_extra", "source_type", "missing_stage", "stage_order", "unopened", "after_first",
    "after_second", "closed", "pcb_all_stable", "flag_integer", "flag_false", "revision",
    "input_sha256", "raw_sha256", "layout", "fill", "parent",
])
def test_verify_rebuilt_semantics_of_a_test_double_manifest(
    sealed_rebuilt_archive_test_double, capsys, mutation,
):
    directory, _, pins, _ = sealed_rebuilt_archive_test_double
    path = directory / probe.REBUILT_MANIFEST
    meta = json.loads(path.read_bytes())
    stages = meta["source_sha256"]
    wrong_hash = "0" * 64
    plain = {
        "extra_field": ("extra", True), "format": ("format", "d02-a-rebuilt-capture/2"),
        "source_role": ("relative_pcb", "TEST_DOUBLE_FOREIGN_PCB"), "uuid": ("pcb_uuid", "bad"),
        "selection": ("selection_sha256", wrong_hash), "manual": ("manual_status", "ACCEPTED"),
        "coverage": ("plane_coverage", "CONTINUOUS"), "reads_boolean": ("equal_reads", True),
        "reads_float": ("equal_reads", 2.0), "strict_integer": ("strict_native_numbers", 1),
        "source_type": ("source_sha256", []), "flag_integer": ("index_changed_on_activation", 1),
        "flag_false": ("index_changed_on_activation", False), "revision": ("revision", wrong_hash),
        "input_sha256": ("input_sha256", wrong_hash), "raw_sha256": ("raw_sha256", wrong_hash),
        "layout": ("layout_sha256", wrong_hash), "fill": ("fill_sha256", wrong_hash),
    }
    if mutation in plain:
        key, val = plain[mutation]
        meta[key] = val
    elif mutation == "omit_field":
        del meta["witness_file_sha256"]
    elif mutation in ("before", "after"):
        meta["original_sha256"][mutation][probe.INDEX] = wrong_hash
    elif mutation == "source_role_extra":
        stages["closed"]["decoy"] = wrong_hash
    elif mutation == "missing_stage":
        del stages["after_second"]
    elif mutation == "stage_order":
        stages["after_first"] = stages.pop("after_first")
    elif mutation in ("unopened", "after_first", "after_second", "closed"):
        stages[mutation][probe.INDEX] = wrong_hash
    elif mutation == "pcb_all_stable":
        for stage in probe.STABLE_STAGES:
            stages[stage][probe.PCB] = wrong_hash
    elif mutation == "parent":
        meta["pour_parent"]["layer"] = 2
    encoded = json.dumps(meta).encode()
    if mutation == "duplicate_field":
        encoded = encoded.replace(b'{"format":', b'{"format":"duplicate","format":', 1)
    path.write_bytes(encoded)
    # Intentionally pin the malformed test manifest here, independent of the
    # actual fixture seal, to exercise the semantic gates behind the byte hash.
    with pytest.raises(probe.RebuiltCaptureError) as rejected:
        probe.verify_rebuilt(directory, sha(encoded), pins)
    assert "TEST_DOUBLE" not in str(rejected.value)
    assert not capsys.readouterr().out


@pytest.mark.parametrize("mutate", [
    "same_name_index", "same_name_pcb", "two_indexes", "two_pcbs", "missing_raw", "missing_witness",
    "bad_witness_digest", "hardlinked_witness", "non_regular_raw", "oversize_manifest", "oversize_witness",
    "temporary_marker", "legacy_marker",
])
def test_verify_rebuilt_checks_roles_bounds_and_byte_digests(sealed_rebuilt_archive_test_double, capsys, mutate):
    directory, manifest_pin, pins, _ = sealed_rebuilt_archive_test_double
    index = directory / probe.NAME / probe.INDEX
    pcb = directory / probe.NAME / probe.PCB
    raw, witness = (directory / name for name in ("raw.json", "copper-witness.json"))
    if mutate in ("same_name_index", "same_name_pcb"):
        path = index if mutate == "same_name_index" else pcb
        path.write_bytes(path.read_bytes() + b"\n")
    elif mutate == "two_indexes":
        index.with_name("TEST_DOUBLE_DUPLICATE.EPRJ3").write_bytes(index.read_bytes())
    elif mutate == "two_pcbs":
        pcb.with_name("TEST_DOUBLE_DUPLICATE.epcb2").write_bytes(pcb.read_bytes())
    elif mutate == "missing_raw":
        raw.unlink()
    elif mutate == "missing_witness":
        witness.unlink()
    elif mutate == "bad_witness_digest":
        witness.write_bytes(witness.read_bytes() + b"\n")
    elif mutate == "hardlinked_witness":
        os.link(witness, witness.with_name("TEST_DOUBLE_HARD_LINK"))
    elif mutate == "non_regular_raw":
        raw.unlink()
        raw.mkdir()
    elif mutate in ("temporary_marker", "legacy_marker"):
        marker = ".capture-rebuilt.tmp" if mutate == "temporary_marker" else "capture.json"
        (directory / marker).write_bytes(b"TEST_DOUBLE_CONFLICTING_ROLE")
    else:
        name = probe.REBUILT_MANIFEST if mutate == "oversize_manifest" else witness.name
        (directory / name).write_bytes(b"x" * (probe.REBUILT_ARCHIVE_LIMITS[name] + 1))
    with pytest.raises(probe.RebuiltCaptureError) as rejected:
        probe.verify_rebuilt(directory, manifest_pin, pins)
    assert "TEST_DOUBLE" not in str(rejected.value)
    assert not capsys.readouterr().out


@pytest.mark.parametrize("mutate,phase", [
    ("malformed_witness", "RawBoard and copper witness"),
    ("missing_witness_binding", "RawBoard and copper witness"),
    ("foreign_pcb_binding", "strict D01 witness verification"),
    ("hidden_precision", "exact serialization"),
    ("equivalent_spelling", "exact serialization"),
    ("raw_hidden_precision", "exact serialization"),
    ("reversed_ports", "capture identity mismatch"),
    ("line_geometry", "projection differs"),
    ("changed_consistent_input_sha", "fixed projection input digest mismatch"),
])
def test_verify_rebuilt_rejects_resealed_or_cross_archive_capture_content(
    sealed_rebuilt_archive_test_double, capsys, mutate, phase,
):
    directory, original_pin, pins, _ = sealed_rebuilt_archive_test_double
    manifest = directory / probe.REBUILT_MANIFEST
    raw_path, witness_path = (directory / name for name in ("raw.json", "copper-witness.json"))
    meta = json.loads(manifest.read_bytes())
    raw_bytes, witness_bytes = (path.read_bytes() for path in (raw_path, witness_path))
    _, _, _, copper = probe.rebuilt_dependencies()
    raw = loads(RawBoard, raw_bytes)
    witness = copper.loads(witness_bytes)
    if mutate == "malformed_witness":
        witness_bytes += b"TEST_DOUBLE_MALFORMED"
    elif mutate == "missing_witness_binding":
        document = json.loads(witness_bytes)
        del document["raw_sha256"]
        witness_bytes = json.dumps(document).encode()
    elif mutate == "foreign_pcb_binding":
        witness_bytes = (copper.dumps(replace(witness, pcb_sha256="0" * 64)) + "\n").encode()
    elif mutate in ("hidden_precision", "equivalent_spelling"):
        added = b"00000000000001" if mutate == "hidden_precision" else b"0"
        assert b"273.37204724" in witness_bytes
        witness_bytes = witness_bytes.replace(b"273.37204724", b"273.37204724" + added, 1)
        assert copper.loads(witness_bytes) == witness  # K02 alone loses the spelling/extra decimal.
    elif mutate == "raw_hidden_precision":
        assert b"196.9" in raw_bytes
        raw_bytes = raw_bytes.replace(b"196.9", b"196.900000000000000001", 1)
        assert loads(RawBoard, raw_bytes) == raw
    else:
        if mutate == "reversed_ports":
            pair = raw.selection.pair
            raw = replace(raw, selection=replace(raw.selection, pair=replace(
                pair, p=replace(pair.p, from_pad=pair.p.to_pad, to_pad=pair.p.from_pad),
                n=replace(pair.n, from_pad=pair.n.to_pad, to_pad=pair.n.from_pad),
            )))
        elif mutate == "line_geometry":
            line, *rest = raw.lines
            raw = replace(raw, lines=(replace(line, width=line.width + 0.125), *rest))
        else:
            raw = replace(raw, input_sha256="0" * 64)
        if mutate != "changed_consistent_input_sha":
            raw = replace(raw, input_sha256=probe.a_input_digest(raw, revision=raw.revision))
        raw_sha = copper.raw_sha256(raw)
        meta.update(input_sha256=raw.input_sha256, raw_sha256=raw_sha)
        raw_bytes = (dumps(raw) + "\n").encode()
        witness_bytes = (copper.dumps(replace(witness, raw_sha256=raw_sha, input_sha256=raw.input_sha256))
                         + "\n").encode()
    raw_path.write_bytes(raw_bytes)
    witness_path.write_bytes(witness_bytes)
    meta.update(raw_file_sha256=sha(raw_bytes), witness_file_sha256=sha(witness_bytes))
    manifest_bytes = (json.dumps(meta, indent=2) + "\n").encode()
    manifest.write_bytes(manifest_bytes)

    options = rebuilt_archive_options(directory, original_pin, pins)
    if mutate == "hidden_precision":
        assert_archive_rejection(rebuilt_archive_command(options), "manifest does not match the independent pin")
        assert_archive_rejection(rebuilt_archive_command(rebuilt_archive_options(directory, sha(manifest_bytes), pins)),
                                 phase)
    else:
        with pytest.raises(probe.RebuiltCaptureError, match="manifest does not match the independent pin"):
            probe.verify_rebuilt(directory, original_pin, pins)
        with pytest.raises(probe.RebuiltCaptureError, match=phase):
            probe.verify_rebuilt(directory, sha(manifest_bytes), pins)
    assert not capsys.readouterr().out


def test_verify_rebuilt_does_not_fall_back_when_strict_dependency_is_missing(
    sealed_rebuilt_archive_test_double, monkeypatch, capsys,
):
    from jlceda_sipi.adapters import jlceda

    directory, manifest_pin, pins, _ = sealed_rebuilt_archive_test_double
    monkeypatch.delattr(jlceda, "verify_copper_source")
    with pytest.raises(probe.RebuiltCaptureError, match="merged B01 verifier and strict D01 copper API"):
        probe.verify_rebuilt(directory, manifest_pin, pins)
    assert not capsys.readouterr().out


def test_verify_rebuilt_requires_the_verified_instance(sealed_rebuilt_archive_test_double, monkeypatch, capsys):
    from jlceda_sipi.adapters import jlceda

    directory, manifest_pin, pins, _ = sealed_rebuilt_archive_test_double
    verify = jlceda.verify_copper_source

    def substituted_test_verifier(
        content, raw, *, pcb_uuid, pcb_sha256, raw_sha256, expected, require_exact_numbers,
    ):
        assert require_exact_numbers is True
        return replace(verify(content, raw, pcb_uuid=pcb_uuid, pcb_sha256=pcb_sha256, raw_sha256=raw_sha256,
                              expected=expected, require_exact_numbers=require_exact_numbers))

    monkeypatch.setattr(jlceda, "verify_copper_source", substituted_test_verifier)
    with pytest.raises(probe.RebuiltCaptureError, match="did not verify the supplied rebuilt A witness"):
        probe.verify_rebuilt(directory, manifest_pin, pins)
    assert not capsys.readouterr().out


def native_form_test_double(rows, *, without_source=()):
    stream = StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(("id", "unit", "design_nominal", "editor_observed", "raw_value", "raw_unit", "read_from"))
    for key, (unit, observed, original, raw_unit) in rows.items():
        writer.writerow((key, unit, "", observed, original, raw_unit,
                         "" if key in without_source else "TEST_DOUBLE_PRIVATE_NOTE"))
    return stream.getvalue().encode("utf-8-sig")


def seal_observation_test_double(root, pins, *, sealed_at="2000-01-01T00:00:00+00:00"):
    manifest = root / probe.OBSERVATION_SEAL
    payloads = sorted(path for path in root.rglob("*") if path.is_file() and path != manifest)
    contents = [
        "B01 OBSERVATION SEAL",
        "observer_id: TEST_DOUBLE",
        f"sealed_at_local: {sealed_at}",
        f"sealed_regular_files_count: {len(payloads)}",
        "", probe.SEALED_FILES_HEADER,
        *(f"{sha(path.read_bytes())}  {path.relative_to(root).as_posix()}" for path in payloads),
        "", probe.SEALED_SOURCES_HEADER,
        *(f"{pin}  {probe.NAME}/{name}" for name, pin in pins.items()),
        "", "END OF SEAL",
    ]
    data = ("\r\n".join(contents) + "\r\n").encode()
    manifest.write_bytes(data)
    return sha(data)


@pytest.fixture
def sealed_native_observation_test_double(
    tmp_path, sealed_rebuilt_archive_test_double, editor_observation_test_double, public_a,
):
    """Fabricated operator records for the public A fixture, not field evidence."""
    archive, manifest_pin, pins, calls = sealed_rebuilt_archive_test_double
    root = tmp_path / "TEST_DOUBLE_OBSERVATION_DIRECTORY"
    reading_dir = root / probe.OBSERVATION_READINGS
    reading_dir.mkdir(parents=True)
    raw = public_a[0]
    witness = json.loads((archive / "copper-witness.json").read_bytes())
    pour, = witness["pours"]
    flags = [{"id": r["id"], "fill": r["fill"], "lineWidth": r["strokeWidth"]} for r in pour["regions"]]

    def reading(role, value):
        (reading_dir / (role + ".json")).write_text(
            json.dumps({"session_id": "TEST_DOUBLE_OBSERVER", "value": value}), encoding="utf-8",
        )

    def selected(role, ident, primitive_type, layer, **extra):
        reading("06-selection-" + role, {
            "selected": True, "requestedId": ident, "selectionIds": [ident],
            "selectedParameters": [dict(globalIndex=ident, pcbItemPrimitiveType=primitive_type,
                                        layerId=layer, **extra)],
        })

    for pad in raw.pads:
        selected(pad.endpoint.replace(".", "-"), pad.id, "Pad", 1, net=pad.net,
                 num=pad.endpoint.split(".")[1], center=dict(zip("xy", pad.center)), parentId=pad.id[:16])
    for line in raw.lines:
        start = tuple(round(v, 1) for v in line.start)
        end = tuple(round(v, 1) for v in line.end)
        selected(line.net[-1] + "-line", line.id, "Track", 1, net=line.net, width=5,
                 start=dict(zip("xy", start)), end=dict(zip("xy", end)),
                 startX=start[0], startY=start[1], endX=end[0], endY=end[1])
    selected("board-outline", "a2258925a361fcac", "Polygon", 11,
             pathString=[[0, 0, "L", 0, 393.7008, 2755.9055, 393.7008, 2755.9055, 0, 0, 0]])
    reading("08-after-save-verification", {
        "current": {"uuid": probe.UUID, "documentType": 3}, "pouredCount": 1, "fillCount": 5,
        "pouredId": pour["id"], "getCopperRegionId": pour["id"], "pourId": pour["parent_id"],
        "borderNet": "GND", "layer": 2, "fillRecordFlags": flags,
    })
    reading("09-poured-after-save", {
        "poured": [{"id": pour["id"], "pourPrimitiveId": pour["parent_id"], "layer": 2,
                    "fills": [dict(flag, strictSource=r["path"])
                              for flag, r in zip(flags, pour["regions"], strict=True)]}],
    })
    rows = {}
    for key, (unit, observed, _, _) in editor_observation_test_double.items():
        base_units = {"layer": "label", "net": "label"}
        if unit == "pad":
            endpoint, _, rest = observed.partition(" | 图元ID ")
            rows[key] = [unit, endpoint, rest.split()[0], "primitive_id"]
        else:
            rows[key] = [unit, observed, observed, base_units.get(unit, unit)]
    for key, original in (
        ("FILL_X_MIN", "2.21850394"), ("FILL_X_MAX", "273.37204724"),
        ("FILL_Y_MIN", "2.21850394"), ("FILL_Y_MAX", "37.15157480"),
    ):
        rows[key][2:] = [original, "editor_internal_px_10mil"]
    for key, original in (("BOARD_X", "2755.9055"), ("BOARD_Y", "393.7008"),
                          ("L1_COPPER", "1.4"), ("LOWER_DIELECTRIC", "4"),
                          ("L2_COPPER", "1.4"), ("COAT", "0.8")):
        rows[key][2:] = [original, "mil"]
    (root / probe.OBSERVATION_FORM).write_bytes(native_form_test_double(rows))
    unused = root / "TEST_DOUBLE_NOT_A_REQUIRED_ROLE.py"
    unused.write_text("raise AssertionError('not a required role')\n", encoding="utf-8")
    seal_pin = seal_observation_test_double(root, pins)
    return SimpleNamespace(archive=archive, manifest_pin=manifest_pin, pins=pins, calls=calls, root=root,
                           reading_dir=reading_dir, rows=rows, seal_pin=seal_pin, unused=unused)


def native_observation_options(sample, *, seal_pin=None):
    return [*rebuilt_archive_options(sample.archive, sample.manifest_pin, sample.pins),
            "--rebuilt-observation-dir", str(sample.root),
            "--observation-seal-sha256", sample.seal_pin if seal_pin is None else seal_pin]


def sequence_reading_test_double(sample, name, observation=None):
    path = sample.reading_dir / (name + ".json")
    if observation is None:
        return json.loads(path.read_bytes())
    path.write_text(json.dumps(observation), encoding="utf-8")


SEQUENCE_TEST_ROLES = (
    "01-state", "06-selection-pour-before", "07-poured-after-rebuild-unsaved",
    "08-after-save-verification", "09-poured-after-save",
)
SEQUENCE_TEST_SAVED_STATES = (
    "after UI rebuild button; before save",
    "after explicit save, read-only verification; no repour, no resave",
    "after explicit save; read-only verification; no repour no resave",
)
SEQUENCE_TEST_STACK = (
    (3, "other", "TOP_SILK"), (7, "other", "TOP_PASTE_MASK"), (5, "other", "TOP_SOLDER_MASK"),
    (1, "copper", "TOP"), (361, "dielectric", "SUBSTRATE"), (2, "copper", "BOTTOM"),
    (6, "other", "BOT_SOLDER_MASK"), (8, "other", "BOT_PASTE_MASK"), (4, "other", "BOT_SILK"),
)


@pytest.fixture
def sealed_pour_sequence_test_double(sealed_native_observation_test_double, public_a):
    """Fabricated stages derived from public A, not an observation or field sign-off."""
    sample = sealed_native_observation_test_double
    read = sequence_reading_test_double
    raw, _ = public_a
    saved, complete = (read(sample, role) for role in ("08-after-save-verification", "09-poured-after-save"))
    pcb = (sample.archive / probe.NAME / probe.PCB).read_bytes()
    records = {}
    probe.documents(BytesIO(pcb), "TEST_DOUBLE", state_records=records)
    board = records[probe.UUID]
    poured, = complete["value"]["poured"]
    parent_id = poured["pourPrimitiveId"]
    border = board["POUR", parent_id]
    polygon, = border["path"]
    polygon = [round(v, 4) if type(v) is float else v for v in polygon]
    # The display may enumerate the same axis-aligned border in reverse.
    polygon = [*polygon[:3], *polygon[7:9], *polygon[5:7], *polygon[3:5], *polygon[9:]]
    for fill in poured["fills"]:
        paths = fill["strictSource"]
        fill.update(source=deepcopy(paths[0] if len(paths) == 1 else paths), center={"x": 11.5, "y": 23.75})
    complete["value"].update(
        pours=[{"id": parent_id, "type": "Pour", "net": "GND", "layer": 2, "name": border["name"],
                "fillMethod": "solid", "preserveSilos": False, "priority": 0, "lineWidth": border["width"],
                "borderPath": {"polygon": polygon}, "copperRegionId": poured["id"]}],
        pouredPrimitiveIds=[poured["id"]], fillPrimitiveIds=[],
    )
    saved["value"]["current"].update(tabId="TEST_DOUBLE_TAB", parentProjectUuid="TEST_DOUBLE_PROJECT")
    saved["value"]["selection"] = []
    stages = [
        {"counts": {"lines": 2, "components": 2, "pads": 5, "pours": 1, "fills": 0, "poured": 0},
         "lineIds": [line.id for line in raw.lines],
         "compIds": [key for kind, key in board if kind == "COMPONENT"],
         "padIds": [pad.id for pad in raw.pads] + [key for kind, key in board if kind == "PAD"],
         "pourIds": [parent_id], "poured": [], "fillIds": [],
         "layers": [{"id": 1, "type": "SIGNAL", "name": "L1"}, {"id": 2, "type": "SIGNAL", "name": "L2"}],
         "stack": {"unit": "mil", "totalThickness": 7,
                   "layers": [{"layerId": ident, "layerName": ("L1" if ident == 1 else "L2" if ident == 2 else kind),
                               "kind": kind, "layerType": layer_type, "zIndex": index, "thickness": 1}
                              for index, (ident, kind, layer_type) in enumerate(SEQUENCE_TEST_STACK)]}},
        {"selected": True, "requestedId": parent_id, "selectionIds": [parent_id],
         "selectedParameters": [{"globalIndex": parent_id, "pcbItemPrimitiveType": "Polygon",
                                 "type": "Copper Region", "layerId": 2, "net": "GND",
                                 "pathString": [polygon], "strokeWidth": border["width"]}]},
        deepcopy(complete["value"]), saved["value"], complete["value"],
    ]
    for i, (role, value) in enumerate(zip(SEQUENCE_TEST_ROLES, stages, strict=True)):
        observation = {"session_id": saved["session_id"], "method": "TEST_DOUBLE_DESCRIPTION",
                       "observed_at_local": f"2000-01-01T08:00:{i * 2:02d}.125+08:00",
                       "recorded_at_local": f"2000-01-01T08:00:{i * 2 + 1:02d}.125+08:00",
                       "value": value}
        if i >= 2:
            observation["state"] = SEQUENCE_TEST_SAVED_STATES[i - 2]
        if i == 0:
            del observation["method"]  # Free description is optional, not part of identity.
        read(sample, role, observation)
    sample.sealed_at = "2000-01-01T00:00:10Z"  # Actual instants, not lexical timestamp order.

    def reseal():
        sample.seal_pin = seal_observation_test_double(sample.root, sample.pins, sealed_at=sample.sealed_at)

    sample.reseal = reseal
    reseal()
    return sample


def pour_sequence_options(sample):
    return [*native_observation_options(sample), "--check-pour-sequence"]


def test_rebuilt_pour_sequence_opt_in_adds_only_redacted_status(sealed_pour_sequence_test_double, monkeypatch, capsys):
    sample = sealed_pour_sequence_test_double
    paths = [p for root in (sample.root, sample.archive) for p in root.rglob("*") if p.is_file()]
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}
    old = rebuilt_archive_command(native_observation_options(sample))
    now = rebuilt_archive_command(pour_sequence_options(sample))
    assert old.returncode == now.returncode == 0 and not old.stderr and not now.stderr
    for token in (b"TEST_DOUBLE", b"observed_at_local", b"recorded_at_local", b"strictSource", b"selectedParameters"):
        assert token not in now.stdout
    current = json.loads(now.stdout)
    assert current.pop("rebuilt_pour_sequence") == {
        "status": "RECORDS_CONSISTENT", "basis": "SEALED_OBSERVATIONS_AND_CAPTURE_ONLY",
    }
    assert current == json.loads(old.stdout)

    opened = []
    original_reader = probe.bounded_local_bytes
    runner = run_rebuilt_archive_child

    def bounded_read(path, limit, label):
        assert path in before and path != sample.unused
        opened.append(path)
        return original_reader(path, limit, label)

    def offline_subprocess(argv, **kwargs):
        assert argv[:3] == ["git", "--no-lazy-fetch", "show"]
        assert argv[3].startswith(f"{probe.B01}:examples/boards/A/")
        return runner(argv, **kwargs)

    monkeypatch.setattr(probe, "bounded_local_bytes", bounded_read)
    monkeypatch.setattr(subprocess, "run", offline_subprocess)
    monkeypatch.setattr(sys, "argv", ["capture_a.py", *pour_sequence_options(sample)])
    probe.main()
    assert json.loads(capsys.readouterr().out) == json.loads(now.stdout)
    assert len(opened) == len(set(opened)) == len(paths) - 1
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths} == before


@pytest.mark.parametrize("options", [
    [],
    ["--live"],
    ["--verify-rebuilt", "TEST_DOUBLE_ARCHIVE"],
    ["--verify-rebuilt", "TEST_DOUBLE_ARCHIVE", "--rebuilt-observation-dir", "TEST_DOUBLE_DIRECTORY"],
])
def test_rebuilt_pour_sequence_requires_both_observation_options_with_offline_mode(options):
    assert_archive_rejection(
        rebuilt_archive_command([*options, "--check-pour-sequence"]),
        "Use --check-pour-sequence with --verify-rebuilt and both observation options",
    )


@pytest.mark.parametrize("role", SEQUENCE_TEST_ROLES[:3])
def test_rebuilt_pour_sequence_new_roles_are_required_only_when_requested(sealed_pour_sequence_test_double, role):
    sample = sealed_pour_sequence_test_double
    path = sample.reading_dir / (role + ".json")
    path.write_bytes(path.read_bytes() + b"\n")
    assert rebuilt_archive_command(native_observation_options(sample)).returncode == 0
    assert_archive_rejection(rebuilt_archive_command(pour_sequence_options(sample)), "observation file digest mismatch")
    path.unlink()
    sample.reseal()
    assert rebuilt_archive_command(native_observation_options(sample)).returncode == 0
    assert_archive_rejection(rebuilt_archive_command(pour_sequence_options(sample)), "Missing sealed rebuilt observation role")


@pytest.mark.parametrize("case,error", [
    ("cold-session", "Mixed rebuilt pour sequence sessions"),
    ("cold-already-poured", "cold inventory differs"),
    ("cold-hidden-fill", "cold inventory differs"),
    ("duplicate-pad", "cold inventory differs"),
    ("cold-parent", "cold inventory differs"),
    ("not-selected", "does not show the selected saved A boundary"),
    ("wrong-net", "does not show the selected saved A boundary"),
    ("wrong-layer", "does not show the selected saved A boundary"),
    ("wrong-border-bounds", "does not show the selected saved A boundary"),
    ("different-parent", "parent or region inventory differs"),
    ("unexpected-fill-id", "parent or region inventory differs"),
    ("border-order", "parent or region inventory differs"),
    ("flag-change", "saved and unsaved copper records differ"),
    ("strict-native-kind", "saved and unsaved copper records differ"),
    ("strict-path-kind", "saved and unsaved copper records differ"),
    ("strict-native-order", "saved and unsaved copper records differ"),
    ("strict-decimal-tail", "saved and unsaved copper records differ"),
    ("same-precision-loss", "native copper differs from the saved capture"),
    ("conflicting-source", "incomplete or conflicting displayed copper"),
    ("missing-center", "incomplete or conflicting displayed copper"),
    ("bad-timezone", "timestamp or timezone"),
    ("offset-overlap", "timestamps are out of order"),
    ("recorded-before-observed", "timestamps are out of order"),
    ("seventh-fractional-digit", "timestamp or timezone"),
    ("sealed-before-save", "timestamps are out of order"),
    ("ambiguous-seal-time", "Missing or ambiguous rebuilt pour sequence seal timestamp"),
])
def test_rebuilt_pour_sequence_rejects_resealed_record_conflicts(sealed_pour_sequence_test_double, case, error):
    sample = sealed_pour_sequence_test_double
    cold, selection, unsaved, saved, after = SEQUENCE_TEST_ROLES
    roles = {
        "cold-session": (cold,), "cold-already-poured": (cold,), "cold-hidden-fill": (cold,),
        "duplicate-pad": (cold,), "cold-parent": (cold,), "not-selected": (selection,),
        "wrong-net": (selection,), "wrong-layer": (selection,), "wrong-border-bounds": (selection,),
        "different-parent": (unsaved, after), "unexpected-fill-id": (unsaved, after),
        "border-order": (unsaved, after), "flag-change": (unsaved,), "strict-native-kind": (unsaved,),
        "strict-path-kind": (unsaved,), "same-precision-loss": (unsaved, after),
        "strict-native-order": (unsaved,), "strict-decimal-tail": (unsaved,), "bad-timezone": (cold,),
        "offset-overlap": (saved,), "recorded-before-observed": (after,),
        "conflicting-source": (unsaved, after), "missing-center": (unsaved, after),
        "seventh-fractional-digit": (cold,),
    }
    if case == "sealed-before-save":
        sample.sealed_at = "2000-01-01T00:00:05Z"
    elif case == "ambiguous-seal-time":
        sample.sealed_at += "\n SEALED_AT_LOCAL : 2000-01-01T00:00:11Z"
    for role in roles.get(case, ()):
        record = sequence_reading_test_double(sample, role)
        value = record["value"]
        if case == "cold-session":
            record["session_id"] = "TEST_DOUBLE_OTHER_SESSION"
        elif case == "cold-already-poured":
            value["counts"]["poured"] = 1
        elif case == "cold-hidden-fill":
            value["fillIds"] = ["TEST_DOUBLE_CONFLICTING_FILL"]
        elif case == "duplicate-pad":
            value["padIds"][0] = value["padIds"][-1]
        elif case == "cold-parent":
            value["pourIds"] = ["TEST_DOUBLE_WRONG_PARENT"]
        elif case == "not-selected":
            value["selected"] = False
        elif case == "wrong-net":
            value["selectedParameters"][0]["net"] = "TEST_DOUBLE_WRONG_NET"
        elif case == "wrong-layer":
            value["selectedParameters"][0]["layerId"] = 3
        elif case == "wrong-border-bounds":
            polygon, = value["selectedParameters"][0]["pathString"]
            # Keep a valid closed rectangle while changing one side.
            indices = (0, 3, 5, 7, 9)
            largest_x = max(polygon[index] for index in indices)
            for index in indices:
                if polygon[index] == largest_x:
                    polygon[index] -= 1
        elif case == "different-parent":
            value["pours"][0]["id"] = "TEST_DOUBLE_WRONG_PARENT"
        elif case == "unexpected-fill-id":
            value["fillPrimitiveIds"] = ["TEST_DOUBLE_UNSUPPORTED_LAYER_FILL"]
        elif case == "border-order":
            polygon = value["pours"][0]["borderPath"]["polygon"]
            value["pours"][0]["borderPath"]["polygon"] = [*polygon[:3], *polygon[7:9], *polygon[5:7],
                                                         *polygon[3:5], *polygon[9:]]
        elif case == "flag-change":
            value["poured"][0]["fills"][0]["fill"] = 1
        elif case == "strict-native-kind":
            value["poured"][0]["fills"][0]["lineWidth"] = 0.0
        elif case == "strict-path-kind":
            path = value["poured"][0]["fills"][0]["strictSource"][1]
            angle = next(index for index, token in enumerate(path)
                         if token == "ARC" and type(path[index + 1]) is int) + 1
            path[angle] = float(path[angle])
        elif case == "strict-native-order":
            value["poured"][0]["fills"].reverse()
        elif case == "conflicting-source":
            value["poured"][0]["fills"][0]["source"][0][0] += 1
        elif case == "missing-center":
            value["poured"][0]["fills"][0].pop("center")
        elif case == "bad-timezone":
            record["observed_at_local"] = "2000-01-01T08:00:00.125"
        elif case == "offset-overlap":
            record["observed_at_local"] = "2000-01-01T09:00:06.125+09:01"
        elif case == "recorded-before-observed":
            record["recorded_at_local"] = "2000-01-01T08:00:07.125+08:00"
        elif case == "seventh-fractional-digit":
            record["observed_at_local"] = "2000-01-01T08:00:00.1250001+08:00"
        if case in ("strict-decimal-tail", "same-precision-loss"):
            fill = value["poured"][0]["fills"][0]["strictSource"][0][0]
            text = json.dumps(record).replace(f'"strictSource": [[{fill},',
                                              f'"strictSource": [[{fill}0000000000001,', 1)
            assert text != json.dumps(record)
            (sample.reading_dir / (role + ".json")).write_text(text, encoding="utf-8")
        else:
            sequence_reading_test_double(sample, role, record)
    sample.reseal()
    result = rebuilt_archive_command(pour_sequence_options(sample))
    assert result.returncode == 1
    assert_archive_rejection(result, error)
    assert b"RECORDS_CONSISTENT" not in result.stderr


@pytest.mark.parametrize("roles,location,key,value,remove", [
    ((2,), (), "state", "saved", False),
    ((3,), (), "state", "unsaved", False),
    ((4,), (), "state", "unsaved", False),
    ((3,), (), "state", {"phase": "TEST_DOUBLE"}, False),
    ((4,), (), "state", None, True),
    ((0,), (), "method", {"description": "TEST_DOUBLE"}, False),
    ((1,), (), "project", {"uuid": "TEST_DOUBLE_WRONG_BOARD"}, False),
    ((0,), ("value",), "current", {"uuid": "TEST_DOUBLE_WRONG_BOARD"}, False),
    ((1,), ("value",), "current", {"uuid": "TEST_DOUBLE_WRONG_BOARD"}, False),
    ((2, 4), ("value",), "current", {"uuid": "TEST_DOUBLE_WRONG_BOARD"}, False),
    ((3,), ("value", "current"), "boardUuid", "TEST_DOUBLE_WRONG_BOARD", False),
    ((3,), ("value", "current"), "tabId", "", False),
    ((3,), ("value", "current"), "parentProjectUuid", " ", False),
    ((3,), ("value", "current"), "tabId", None, True),
    ((3,), ("value", "current"), "parentProjectUuid", 0, False),
    ((3,), ("value",), "selection", [{"uuid": "TEST_DOUBLE_WRONG_BOARD"}], False),
    ((3,), ("value",), "selection", {}, False),
    ((3,), ("value",), "selection", None, True),
])
def test_rebuilt_pour_sequence_rejects_unrecognized_roles_without_changing_legacy(
    sealed_pour_sequence_test_double, roles, location, key, value, remove,
):
    sample = sealed_pour_sequence_test_double
    for index in roles:
        role = SEQUENCE_TEST_ROLES[index]
        record = sequence_reading_test_double(sample, role)
        target = record
        for part in location:
            target = target[part]
        if remove:
            del target[key]
        else:
            target[key] = value
        sequence_reading_test_double(sample, role, record)
    sample.reseal()
    before = rebuilt_archive_command(native_observation_options(sample))
    assert before.returncode == 0 and not before.stderr
    assert json.loads(before.stdout)["rebuilt_observation_comparison"]["status"] == "REVIEW_REQUIRED"
    assert_archive_rejection(rebuilt_archive_command(pour_sequence_options(sample)), "Invalid rebuilt pour sequence role")


@pytest.mark.parametrize("case", [
    "missing-layer-table", "duplicate-l2", "wrong-l2-name", "wrong-l2-kind", "wrong-stack-unit",
    "duplicate-unrelated-layer-id", "other-layer-named-l2", "wrong-stack-l2-name", "wrong-stack-copper",
    "missing-substrate", "wrong-stack-order", "same-z-index",
])
def test_rebuilt_pour_sequence_rejects_conflicting_cold_layer_inventory(sealed_pour_sequence_test_double, case):
    sample = sealed_pour_sequence_test_double
    role = "01-state"
    record = sequence_reading_test_double(sample, role)
    cold = record["value"]
    if case == "missing-layer-table":
        del cold["layers"]
    elif case == "duplicate-l2":
        cold["layers"].append(dict(cold["layers"][1], name="TEST_DOUBLE_WRONG_LAYER"))
    elif case == "duplicate-unrelated-layer-id":
        cold["layers"].extend({"id": 20, "name": "TEST_DOUBLE_LAYER", "type": "OTHER"} for _ in range(2))
    elif case == "other-layer-named-l2":
        cold["layers"].append({"id": 20, "name": "L2", "type": "SIGNAL"})
    elif case == "wrong-l2-name":
        cold["layers"][1]["name"] = "TEST_DOUBLE_WRONG_LAYER"
    elif case == "wrong-l2-kind":
        cold["layers"][1]["type"] = "TEST_DOUBLE_WRONG_TYPE"
    elif case == "wrong-stack-unit":
        cold["stack"]["unit"] = "mm"
    elif case == "wrong-stack-l2-name":
        cold["stack"]["layers"][5]["layerName"] = "TEST_DOUBLE_WRONG_LAYER"
    elif case == "wrong-stack-copper":
        cold["stack"]["layers"][5]["kind"] = "dielectric"
    elif case == "missing-substrate":
        del cold["stack"]["layers"][4]
    elif case == "wrong-stack-order":
        rows = cold["stack"]["layers"]
        rows[3], rows[5] = rows[5], rows[3]
    elif case == "same-z-index":
        rows = cold["stack"]["layers"]
        rows[4]["zIndex"] = rows[3]["zIndex"]
    sequence_reading_test_double(sample, role, record)
    sample.reseal()
    assert_archive_rejection(rebuilt_archive_command(pour_sequence_options(sample)), "cold layer or stack identity")


@pytest.mark.parametrize("index", [2, 4])
def test_rebuilt_pour_sequence_rejects_nonarray_poured_records(sealed_pour_sequence_test_double, index):
    sample = sealed_pour_sequence_test_double
    role = SEQUENCE_TEST_ROLES[index]
    record = sequence_reading_test_double(sample, role)
    record["value"]["poured"] = {"TEST_DOUBLE_POUR": record["value"]["poured"][0]}
    sequence_reading_test_double(sample, role, record)
    sample.reseal()
    assert_archive_rejection(rebuilt_archive_command(pour_sequence_options(sample)), "D02 stopped:")


@pytest.mark.parametrize("missing_width", [False, True])
def test_rebuilt_pour_sequence_preserves_existing_form_decision(sealed_pour_sequence_test_double, missing_width):
    sample = sealed_pour_sequence_test_double
    sample.rows["P_WIDTH"][1] = "" if missing_width else "0.147"
    (sample.root / probe.OBSERVATION_FORM).write_bytes(native_form_test_double(sample.rows))
    sample.reseal()
    old = rebuilt_archive_command(native_observation_options(sample))
    new = rebuilt_archive_command(pour_sequence_options(sample))
    assert old.returncode == new.returncode == 2 and not new.stderr
    after = json.loads(new.stdout)
    assert after.pop("rebuilt_pour_sequence")["status"] == "RECORDS_CONSISTENT"
    assert after == json.loads(old.stdout)
    assert after["rebuilt_observation_comparison"]["status"] == ("INCOMPLETE" if missing_width else "MISMATCH")

    # An otherwise reportable form must not leak any values when the
    # explicitly requested sequence is invalid.
    role = "07-poured-after-rebuild-unsaved"
    record = sequence_reading_test_double(sample, role)
    record["session_id"] = "TEST_DOUBLE_WRONG_SESSION"
    sequence_reading_test_double(sample, role, record)
    sample.reseal()
    assert_archive_rejection(rebuilt_archive_command(pour_sequence_options(sample)), "Mixed rebuilt pour sequence sessions")


@pytest.mark.parametrize("role,limit,overflow", [
    ("01-state", 256 * 1024, False),
    ("01-state", 256 * 1024, True),
    ("07-poured-after-rebuild-unsaved", 64 * 1024, True),
])
def test_rebuilt_pour_sequence_only_expands_cold_record_byte_limit(sealed_pour_sequence_test_double, role, limit, overflow):
    sample = sealed_pour_sequence_test_double
    path = sample.reading_dir / (role + ".json")
    data = path.read_bytes()
    path.write_bytes(data + b" " * (limit + int(overflow) - len(data)))
    sample.reseal()
    result = rebuilt_archive_command(pour_sequence_options(sample))
    if overflow:
        assert_archive_rejection(result, "Invalid rebuilt observation evidence")
    else:
        assert result.returncode == 0 and not result.stderr
        assert json.loads(result.stdout)["rebuilt_pour_sequence"]["status"] == "RECORDS_CONSISTENT"


def test_verify_rebuilt_native_observation_separates_observer_claims_from_capture(
    sealed_native_observation_test_double, monkeypatch, capsys,
):
    sample = sealed_native_observation_test_double
    paths = [p for root in (sample.root, sample.archive) for p in root.rglob("*") if p.is_file()]
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}
    proc = rebuilt_archive_command(native_observation_options(sample))
    assert proc.returncode == 0 and not proc.stderr and b"TEST_DOUBLE" not in proc.stdout
    report = json.loads(proc.stdout)
    assert report["status"] == "ARCHIVE_VERIFIED" and report["manual_status"] == "PENDING"
    assert report["manual_comparison"] == {"status": "NOT_PROVIDED"} and report["plane_coverage"] == "UNKNOWN"
    assert {report[key] for key in ("scale", "axes", "polarity", "freshness")} == {"UNVERIFIED"}
    comparison = report["rebuilt_observation_comparison"]
    assert comparison["status"] == "REVIEW_REQUIRED" and comparison["reason"] == "EDITOR_OBSERVATION_IS_NOT_INDEPENDENT"
    assert not comparison["conflicts"] and not comparison["missing"]
    assert comparison["fill_continuity"] == "NOT_EVALUATED"
    assert comparison["return_band_basis"] == "SPECIFIED_SCOPE_NOT_A_MEASUREMENT"
    assert all(key not in comparison["absolute_deltas_in_form_units"] for key in (
        "CHECK_X_MIN", "FILL_CONTINUITY",
    ))
    assert Decimal(comparison["absolute_deltas_in_form_units"]["P_TX_Y"]) == Decimal(".00126")
    assert Decimal(comparison["absolute_deltas_in_form_units"]["GAP"]) == 0

    opened = []
    read = probe.bounded_local_bytes

    def only_role_files(path, limit, label):
        assert path in before and path != sample.unused
        opened.append(path)
        return read(path, limit, label)

    count = len(sample.calls)
    monkeypatch.setattr(probe, "bounded_local_bytes", only_role_files)
    monkeypatch.setattr(sys, "argv", ["capture_a.py", *native_observation_options(sample)])
    probe.main()
    assert json.loads(capsys.readouterr().out) == report and len(sample.calls) == count
    assert len(opened) == len(set(opened)) == len(paths) - 1
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths} == before


@pytest.mark.parametrize("case,error", [
    ("bad-pin", "seal does not match the independent pin"),
    ("bad-source", "not for the same saved index and PCB"),
    ("modified-form", "observation file digest mismatch"),
    ("missing-role", "Missing sealed rebuilt observation role"),
    ("duplicate-role", "Duplicate rebuilt observation seal role"),
    ("traversal", "Invalid rebuilt observation seal entry"),
    ("invalid-utf8", "Invalid rebuilt observation evidence"),
])
def test_verify_rebuilt_native_observation_rejects_bad_custody(sealed_native_observation_test_double, case, error):
    sample = sealed_native_observation_test_double
    seal_pin = sample.seal_pin
    if case == "bad-pin":
        seal_pin = "a" * 64
    elif case == "bad-source":
        seal_pin = seal_observation_test_double(sample.root, {**sample.pins, probe.PCB: "b" * 64})
    elif case == "modified-form":
        path = sample.root / probe.OBSERVATION_FORM
        path.write_bytes(path.read_bytes() + b"\n")
    elif case == "missing-role":
        (sample.reading_dir / "06-selection-P-line.json").unlink()
        seal_pin = seal_observation_test_double(sample.root, sample.pins)
    else:
        path = sample.root / probe.OBSERVATION_SEAL
        data = path.read_bytes()
        if case == "duplicate-role":
            entry = next(line for line in data.splitlines() if line.endswith(probe.OBSERVATION_FORM.encode()))
            data = data.replace(entry, entry + b"\r\n" + entry[:66] + entry[66:].upper(), 1)
        elif case == "traversal":
            data = data.replace(probe.OBSERVATION_FORM.encode(), b"../outside.csv", 1)
        else:
            data = b"\xff" + data
        path.write_bytes(data)
        seal_pin = sha(data)
    assert_archive_rejection(rebuilt_archive_command(native_observation_options(sample, seal_pin=seal_pin)), error)


@pytest.mark.parametrize("case,error", [
    ("pcb", "does not match the selected saved PCB"),
    ("session", "Mixed rebuilt observation sessions"),
    ("region-order", "native copper differs"),
    ("region-flag", "native copper differs"),
    ("decimal-tail", "native copper differs"),
    ("decimal-kind", "native copper differs"),
    ("selected-pad", "selection identity mismatch"),
    ("pad-parent", "pad parent identity mismatch"),
    ("line-direction", "directed line readings mismatch"),
    ("line-alias", "directed line readings mismatch"),
    ("outline", "board outline differs"),
    ("outline-bool", "board outline coordinates"),
])
def test_verify_rebuilt_native_observation_rejects_resealed_editor_readings(
    sealed_native_observation_test_double, case, error,
):
    sample = sealed_native_observation_test_double
    roles = {"pcb": "08-after-save-verification", "region-flag": "08-after-save-verification",
             "selected-pad": "06-selection-J1-1", "pad-parent": "06-selection-J1-1",
             "line-direction": "06-selection-P-line", "line-alias": "06-selection-P-line",
             "outline": "06-selection-board-outline", "outline-bool": "06-selection-board-outline"}
    path = sample.reading_dir / (roles.get(case, "09-poured-after-save") + ".json")
    data = json.loads(path.read_bytes())
    value = data["value"]
    if case == "pcb":
        value["current"]["uuid"] = "TEST_DOUBLE_WRONG_PCB"
    elif case == "session":
        data["session_id"] = "TEST_DOUBLE_OTHER_SESSION"
    elif case == "region-order":
        value["poured"][0]["fills"].reverse()
    elif case == "region-flag":
        value["fillRecordFlags"][0]["fill"] = 1
    elif case == "selected-pad":
        value["selectedParameters"][0]["globalIndex"] = "TEST_DOUBLE_WRONG_PAD"
    elif case == "pad-parent":
        value["selectedParameters"][0]["parentId"] = "TEST_DOUBLE_WRONG_COMPONENT"
    elif case == "line-direction":
        item = value["selectedParameters"][0]
        item["start"], item["end"] = item["end"], item["start"]
    elif case == "line-alias":
        value["selectedParameters"][0]["startX"] = 12.345
    elif case == "outline":
        value["selectedParameters"][0]["pathString"][0] = [0, 0, "L", 0, 3, 5, 3, 5, 0, 0, 0]
    elif case == "outline-bool":
        value["selectedParameters"][0]["pathString"][0][0] = False
    elif case == "decimal-kind":
        value["poured"][0]["fills"][0]["lineWidth"] = 0.0
    else:
        payload = value["poured"][0]["fills"][0]["strictSource"][0][0]
        data = json.dumps(data).replace(str(payload), str(payload) + "0000000000001", 1)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    seal_pin = seal_observation_test_double(sample.root, sample.pins)
    assert_archive_rejection(rebuilt_archive_command(native_observation_options(sample, seal_pin=seal_pin)), error)


@pytest.mark.parametrize("key,index,value,status", [
    ("P_LENGTH", 1, "", "INCOMPLETE"),
    ("P_TX_PAD", 2, "c0de", "pad identity mismatch"),
    ("FILL_Y_MIN", 3, "px(10mil)", "Unsupported rebuilt observation raw unit"),
    ("FILL_Y_MIN", 2, "37.15157480", "MISMATCH"),
    ("FILL_CONTINUITY", 1, "discontinuous", "MISMATCH"),
    ("P_WIDTH", 1, "0.140", "MISMATCH"),
    ("P_WIDTH", 1, "NaN", "Invalid rebuilt observation decimal"),
    ("N_RX_Y", 2, "0.1", "MISMATCH"),
])
def test_verify_rebuilt_native_observation_form_failure(
    sealed_native_observation_test_double, key, index, value, status,
):
    sample = sealed_native_observation_test_double
    sample.rows[key][index] = value
    (sample.root / probe.OBSERVATION_FORM).write_bytes(native_form_test_double(sample.rows))
    seal_pin = seal_observation_test_double(sample.root, sample.pins)
    result = rebuilt_archive_command(native_observation_options(sample, seal_pin=seal_pin))
    if status in ("INCOMPLETE", "MISMATCH"):
        assert result.returncode == 2 and not result.stderr
        report = json.loads(result.stdout)
        checked = report["rebuilt_observation_comparison"]
        assert checked["status"] == status
        assert checked["missing" if status == "INCOMPLETE" else "conflicts"] == [key]
        assert report["plane_coverage"] == "UNKNOWN" and report["manual_status"] == "PENDING"
    else:
        assert_archive_rejection(result, status)


@pytest.mark.parametrize("key,observed,raw,raw_unit,has_source,status", [
    ("FILL_CONTINUITY", "discontinuous", "", "state", True, "MISMATCH"),
    ("FILL_CONTINUITY", "未知", "discontinuous", "state", True, "MISMATCH"),
    ("FILL_CONTINUITY", "discontinuous", "discontinuous", "state", False, "MISMATCH"),
    ("P_WIDTH", "0.140", "", "mm", True, "MISMATCH"),
    ("P_WIDTH", "", "0.1370000000000000000000000000000001", "mm", True, "MISMATCH"),
    ("P_WIDTH", "0.128", "0.127", "mm", False, "MISMATCH"),
    ("P_WIDTH", "0.140", "5", "", True, "MISMATCH"),
    ("P_WIDTH", "0.127", "5", "", True, "INCOMPLETE"),
    ("P_WIDTH", "", "0.137", "mm", True, "INCOMPLETE"),
    ("N_RX_Y", "3.5", "", "mm", True, "MISMATCH"),
    ("FILL_Y_MIN", "9.4365", "", "editor_internal_px_10mil", True, "MISMATCH"),
    ("FILL_Y_MIN", "", "37.15157480", "editor_internal_px_10mil", True, "MISMATCH"),
    ("BOARD_X", "", "3000", "mil", True, "MISMATCH"),
    ("CHECK_X_MIN", "", "3", "mm", True, "MISMATCH"),
])
def test_native_observation_checks_known_values_on_incomplete_rows(
    sealed_native_observation_test_double, key, observed, raw, raw_unit, has_source, status,
):
    sample = sealed_native_observation_test_double
    sample.rows[key][1:] = [observed, raw, raw_unit]
    csv_bytes = native_form_test_double(sample.rows, without_source=() if has_source else (key,))
    (sample.root / probe.OBSERVATION_FORM).write_bytes(csv_bytes)
    seal_pin = seal_observation_test_double(sample.root, sample.pins)
    proc = rebuilt_archive_command(native_observation_options(sample, seal_pin=seal_pin))
    assert proc.returncode == 2 and not proc.stderr and b"TEST_DOUBLE" not in proc.stdout
    report = json.loads(proc.stdout)
    comparison = report["rebuilt_observation_comparison"]
    assert comparison["status"] == status and comparison["missing"] == [key]
    assert comparison["conflicts"] == ([key] if status == "MISMATCH" else [])
    if not observed or key == "FILL_CONTINUITY" or key.startswith("CHECK_"):
        assert key not in comparison["absolute_deltas_in_form_units"]
    assert report["manual_status"] == "PENDING" and report["plane_coverage"] == "UNKNOWN"
    assert comparison["fill_continuity"] == "NOT_EVALUATED"


@pytest.mark.parametrize("key,observed,raw,raw_unit,error", [
    ("P_TX_PAD", "J2.1", "", "primitive_id", "pad identity mismatch"),
    ("P_TX_PAD", "unknown", "c0de", "primitive_id", "pad identity mismatch"),
    ("P_WIDTH", "NaN", "", "mm", "Invalid rebuilt observation decimal"),
    ("P_WIDTH", "", "Infinity", "", "Invalid rebuilt observation decimal"),
])
def test_native_observation_rejects_malformed_provided_cells_in_partial_rows(
    sealed_native_observation_test_double, key, observed, raw, raw_unit, error,
):
    sample = sealed_native_observation_test_double
    sample.rows[key][1:] = [observed, raw, raw_unit]
    (sample.root / probe.OBSERVATION_FORM).write_bytes(native_form_test_double(sample.rows))
    seal_pin = seal_observation_test_double(sample.root, sample.pins)
    proc = rebuilt_archive_command(native_observation_options(sample, seal_pin=seal_pin))
    assert proc.returncode == 1
    assert_archive_rejection(proc, error)


@pytest.mark.parametrize("options", [
    ["--rebuilt-observation-dir", "TEST_DOUBLE_DIRECTORY"],
    ["--observation-seal-sha256", "a" * 64],
    ["--rebuilt-observation-dir", "TEST_DOUBLE_DIRECTORY", "--observation-seal-sha256", "a" * 64, "--live"],
    ["--rebuilt-observation-dir", "TEST_DOUBLE_DIRECTORY", "--observation-seal-sha256", "X" * 64,
     "--verify-rebuilt", "TEST_DOUBLE_ARCHIVE"],
])
def test_native_observation_mode_requires_both_paired_options_with_offline_verification(options):
    assert_archive_rejection(rebuilt_archive_command(options), "Use both observation options with --verify-rebuilt")


@pytest.mark.parametrize("key,value,status", [
    ("P_LENGTH", "60.09999999976", "REVIEW_REQUIRED"),
    ("P_LENGTH", "60.09999999977", "MISMATCH"),
    ("P_WIDTH", ".137", "REVIEW_REQUIRED"),
    ("P_WIDTH", ".13700000001", "MISMATCH"),
    ("GAP", ".117", "REVIEW_REQUIRED"),
    ("GAP", ".11699999999", "MISMATCH"),
])
def test_native_observation_preserves_inclusive_g01_thresholds(
    sealed_native_observation_test_double, public_a, key, value, status,
):
    sample = sealed_native_observation_test_double
    fields = public_a[1]
    pad_ids = {key: row[2] for key, row in sample.rows.items() if key.endswith("_PAD")}
    extents = {key: Decimal(row[2]) for key, row in sample.rows.items() if key in probe.SVG_FILL_KEYS}
    sample.rows[key][1:3] = [value, value]
    result = probe.compare_rebuilt_form(native_form_test_double(sample.rows).decode("utf-8-sig"),
                                       fields, pad_ids, extents)
    assert result["status"] == status
    assert result["conflicts"] == ([key] if status == "MISMATCH" else [])


@pytest.mark.parametrize("unit,raw_value,status", [
    ("mm", "0.1370000000000000000000000000000000", "REVIEW_REQUIRED"),
    ("mm", "0.1370000000000000000000000000000001", "MISMATCH"),
    ("mil", "5.0000000000000000000000000000000001", "MISMATCH"),
])
def test_native_observation_does_not_round_away_conflicting_raw_digits(
    sealed_native_observation_test_double, unit, raw_value, status,
):
    sample = sealed_native_observation_test_double
    sample.rows["P_WIDTH"][1:] = ["0.137" if unit == "mm" else "0.127", raw_value, unit]
    (sample.root / probe.OBSERVATION_FORM).write_bytes(native_form_test_double(sample.rows))
    seal_pin = seal_observation_test_double(sample.root, sample.pins)
    proc = rebuilt_archive_command(native_observation_options(sample, seal_pin=seal_pin))
    assert proc.returncode == (2 if status == "MISMATCH" else 0) and not proc.stderr
    report = json.loads(proc.stdout)
    comparison = report["rebuilt_observation_comparison"]
    assert comparison["status"] == status
    assert comparison["conflicts"] == (["P_WIDTH"] if status == "MISMATCH" else [])
    assert report["manual_status"] == "PENDING" and report["plane_coverage"] == "UNKNOWN"
