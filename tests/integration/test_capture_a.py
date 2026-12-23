"""D02 offline regression on public A. No live editor calls or manual sign-off."""

from copy import deepcopy
import csv
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from importlib.util import find_spec, module_from_spec, spec_from_file_location
from io import StringIO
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
from jlceda_sipi.contracts import ContractError, RawBoard, dumps, loads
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
