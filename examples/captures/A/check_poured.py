"""Verify the frozen public A POURED witness, not the physical reference plane."""

from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
import sys


FROZEN = {
    "raw.json": "b27aba4d79a3ee83056a1f2cf493f435e27368b7bfa8eaf8b5ee1bc317178aba",
    "capture.json": "db6fc3f5b43997f0772976a38300264a511de5782c3780dddba9e72dce64740b",
    "poured-source.json": "2c132445bab3f4862338a12bf85a50bbfbce6fd8871d740552f12402aefda9dc",
}
PCB_BYTES = 12453  # The one allowlisted source blob; never look for an editor project.
SHA256 = re.compile(r"[0-9a-f]{64}")
OUTLINE = "a2258925a361fcac"
GROUND_PAD = "3e1cedc7569546e9"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def decode(data):
    def unique_object(pairs):
        out = {}
        for key, value in pairs:
            require(key not in out, "Duplicate JSON member")
            out[key] = value
        return out

    def finite_number(text):
        number = float(text)
        require(isfinite(number) and (number != 0 or not Decimal(text)), "Invalid JSON number")
        return number

    try:
        return json.loads(data, object_pairs_hook=unique_object, parse_float=finite_number, parse_constant=finite_number)
    except (json.JSONDecodeError, UnicodeError):
        raise ValueError("Malformed UTF-8 JSON") from None


def digest(value):
    """D01's canonical atom / projection digest, not a raw file byte hash."""
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")).hexdigest()


def input_digest(raw):
    # A v1 on 4.1.128 only: reverse the K02 expansions of this exact projection
    # before hashing the values that D01 persisted. No general RawBoard reader.
    projection = deepcopy(raw)
    del projection["input_sha256"]
    for pad in projection["pads"]:
        for polygon in pad["copper"]:
            if not polygon["holes"]:
                del polygon["holes"]
    for pour in projection["pours"]:
        if not pour["outline"]:
            del pour["outline"]
    for name, fields in (("layers", ("thickness", "er", "df")), ("lines", ("width",))):
        for row in projection[name]:
            for key in fields:
                value = row[key]
                if type(value) is float and value.is_integer():
                    row[key] = int(value)
    return digest(projection)


def read_frozen(directory):
    out = {}
    for name, expected in FROZEN.items():
        content = (directory / name).read_bytes()
        require(sha256(content).hexdigest() == expected, f"Frozen {name} bytes differ")
        out[name] = decode(content)
    return out


def atoms_from_witness(evidence):
    native, all_hashes = {}, {}
    for name in ("native_atoms", "other_pcb_atom_hashes"):
        rows = evidence[name]
        require(isinstance(rows, list), "Malformed PCB atoms")
        for row in rows:
            require(isinstance(row, list) and len(row) == 3
                    and all(isinstance(x, str) and x for x in row[:2]), "Malformed PCB atom")
            kind, identity, value = row
            key = kind, identity
            require(key not in all_hashes, "Duplicate PCB atom")
            if name == "native_atoms":
                require(isinstance(value, dict), "Malformed native PCB atom")
                native[key] = value
                value = digest(value)
            require(isinstance(value, str) and SHA256.fullmatch(value), "Malformed PCB atom digest")
            all_hashes[key] = value
    return native, all_hashes


def verify_source_pcb(content, source, hashes):
    """Optional verification of the exact public blob; not a generic PCB parser."""
    require(len(content) == PCB_BYTES and sha256(content).hexdigest() == source["source_pcb_sha256"],
            "Source is not the pinned public B01 PCB bytes")
    selected = ("PCB", source["pcb_uuid"])
    current, pcbs, checked = None, [], {}
    # The pinned B01 blob has unique, non-deleted atoms. Other document
    # records (e.g. footprint pads) are not part of D01's PCB revision.
    for line in content.splitlines():
        header, separator, data = line.partition(b"||")
        require(separator and data.endswith(b"|"), "Malformed public PCB record")
        header, value = decode(header), decode(data[:-1])
        kind = header["type"]
        if kind == "DOCHEAD":
            current = (value["docType"], value["uuid"])
            if current[0] == "PCB":
                pcbs.append(current)
        elif current == selected:
            key = (kind, header["id"])
            require(key not in checked, "Duplicate public PCB atom")
            checked[key] = digest(value)
    require(pcbs == [selected] and checked == hashes, "Source PCB and D01 logical witness differ")


def rectangle_corners(path):
    require(len(path) == 11 and path[2] == "L", "Unexpected A outline path")
    xy = path[:2] + path[3:]
    corners = list(zip(xy[::2], xy[1::2], strict=True))
    require(corners[-1] == corners[0], "Unclosed A outline")
    return corners[:-1]


def outline_bounds(corners):
    x, y = zip(*corners, strict=True)
    return [min(x), min(y), max(x), max(y)]


def rectangle_center(corners):
    return [sum(Decimal(str(v)) for v in axis) / len(corners) for axis in zip(*corners, strict=True)]


def scale_cross_check(ground, strokes, parent_corners, outer_corners, scale):
    paths = [row["path"][0] for row in strokes]
    joint = paths[0][:2]
    directions = set()
    for x, y, command, u, v in paths:
        require([x, y] == joint and command == "L" and (x == u) != (y == v), "Malformed A thermal stroke")
        directions.add((u > x, u < x, v > y, v < y))
    require(len(directions) == 4, "Repeated A thermal stroke direction")
    mm_per_mil = Decimal("0.0254")
    joint_native = [Decimal(str(v)) for v in joint]
    parent_mil, outer_native = rectangle_center(parent_corners), rectangle_center(outer_corners)
    pad_mil = [ground["centerX"], ground["centerY"]]
    pad_mm = [Decimal(str(v)) * mm_per_mil for v in pad_mil]
    parent_mm = [v * mm_per_mil for v in parent_mil]
    board_delta = [b - a for a, b in zip(pad_mm, parent_mm, strict=True)]
    native_delta = [b - a for a, b in zip(joint_native, outer_native, strict=True)]
    require(all(v > 0 for v in board_delta + native_delta), "Unexpected signed A landmark displacement")

    def offset(mm, native):
        return [str(a - b * scale) for a, b in zip(mm, native, strict=True)]

    return {
        "assumption": "aligned axes and concentric pour outline/cache exterior; same-source check, not a calibration",
        "pad_id": GROUND_PAD, "pad_center_mil": pad_mil, "stroke_joint_native": joint,
        "parent_center_mil": list(map(str, parent_mil)), "cache_exterior_center_native": list(map(str, outer_native)),
        "signed_board_displacement_mm_xy": list(map(str, board_delta)),
        "signed_cache_displacement_native_xy": list(map(str, native_delta)),
        "candidate_mm_per_native_path_unit": str(scale),
        "signed_candidate_displacement_error_mm_xy": [
            str(native * scale - mm) for mm, native in zip(board_delta, native_delta, strict=True)
        ],
        "origin_offset_at_candidate_scale_mm_xy": {
            "pad_and_stroke_joint": offset(pad_mm, joint_native),
            "parent_and_cache_centers": offset(parent_mm, outer_native),
        },
        "inferred_mm_per_native_path_unit_xy": [str(mm / native) for mm, native in zip(board_delta, native_delta, strict=True)],
    }


def verify(directory, pcb_bytes=None):
    files = read_frozen(directory)
    raw, capture, evidence = (files[name] for name in ("raw.json", "capture.json", "poured-source.json"))
    source, units = evidence["source"], evidence["units"]
    saved = capture["saved_source"]
    require(set(evidence) == {"format", "source", "units", "native_atoms", "other_pcb_atom_hashes"}
            and evidence["format"] == "D02-A-POURED-WITNESS-1", "Unexpected A witness format")
    pcb_path = capture["relative_pcb"]
    require(source == {
        "fixture_commit": capture["fixture_commit"], "relative_pcb": pcb_path, "pcb_uuid": capture["pcb_uuid"],
        "board_uuid": "ac4e732af9aeab36", "source_pcb_sha256": capture["source_sha256"]["unopened"][pcb_path],
        "revision": capture["revision"],
    } and all(stage[pcb_path] == source["source_pcb_sha256"] for stage in capture["source_sha256"].values()),
        "Witness source identity differs from A capture")
    require(raw["kind"] == "jlceda-cli" and raw["editor_version"] == capture["editor_version"] == "4.1.128"
            and raw["revision"] == capture["revision"] and capture["raw_file_sha256"] == FROZEN["raw.json"]
            and raw["input_sha256"] == capture["input_sha256"] == input_digest(raw),
            "D01 projection or capture identity differs")
    require((raw["coordinates_unit"], raw["stack_unit"], raw["x_positive"], raw["y_positive"])
            == ("mil", "mil", "right", "up"), "Unexpected A coordinate or stack convention")
    require(units == {"coordinates": "mil", "stack": "mil", "poured_paths": "native", "poured_stroke_width": "native",
                      "candidate_mm_per_native_path_unit": saved["candidate_mm_per_cache_unit"]},
            "Unexpected A candidate path scale or units")

    native, hashes = atoms_from_witness(evidence)
    pour, = raw["pours"]
    parent = pour["parent_id"]
    poured_key = json.dumps(["POURED", parent], separators=(",", ":"))
    layer_key = ("LAYER", '["LAYER",2]')
    require(set(native) == {layer_key, ("META", "META"), ("POLY", OUTLINE), ("PAD", GROUND_PAD),
                            ("POUR", parent), ("POURED", poured_key)}, "Unexpected A witness atoms or parent")
    ground = native["PAD", GROUND_PAD]
    boundary = native["POUR", parent]
    layer = native[layer_key]
    require(native["META", "META"]["board"] == source["board_uuid"]
            and native["META", "META"]["title"] == "SIPI_A_Uniform", "Wrong A board META")
    require((type(layer["layerId"]), layer["layerId"], layer["layerType"], layer["layerName"])
            == (int, 2, "BOTTOM", "L2") and (type(boundary["layerId"]), boundary["layerId"], boundary["netName"])
            == (int, 2, "GND") and (type(ground["layerId"]), ground["layerId"], ground["netName"]) == (int, 2, "GND")
            and (pour["layer"], pour["net"], pour["id"], parent) == ("2", "GND", parent, saved["pour_parent_id"]),
            "Wrong A ground association, layer, or parent")
    require((pour["fill_status"], pour["fills"], capture["plane_coverage"]) == ("unknown", [], "UNKNOWN"),
            "Unsupported A coverage claim")

    cache = native["POURED", poured_key]
    regions = cache["pourFill"]
    require(set(cache) == {"pourFill"} and len(regions) == 5
            and all(set(row) == {"id", "strokeWidth", "fill", "path"} and type(row["fill"]) is bool
                    and type(row["strokeWidth"]) is int for row in regions), "Malformed A POURED regions")
    solid, *strokes = regions
    require(solid["fill"] and solid["strokeWidth"] == 0 and len(solid["path"]) == 2
            and all(not row["fill"] and row["strokeWidth"] == 1 and len(row["path"]) == 1 for row in strokes),
            "A native fill flags, paths or widths differ")
    ids = [row["id"] for row in regions]
    require(len(set(ids)) == 5, "Duplicate A native POURED region")

    def recorded_ids(code):
        return [row["primitive_ids"] for row in raw["diagnostics"]["items"]
                if row["blocking"] is False
                and (row["code"], row["stage"], row["path"]) == (code, "capture", "/pours")]

    require(recorded_ids("UNVERIFIED_FILL_GEOMETRY") == [[id_] for id_ in sorted(ids)]
            and recorded_ids("UNKNOWN_FRESHNESS") == [[parent]]
            and recorded_ids("UNKNOWN_PLANE") == [[]] and all(kind != "LAYER_FILL" for kind, _ in hashes),
            "D01 POURED diagnostic IDs or source association differ")
    revision = digest(sorted(hashes.items()))
    require(revision == capture["revision"], "D01 logical PCB revision differs")
    if pcb_bytes is not None:
        verify_source_pcb(pcb_bytes, source, hashes)

    exterior, opening = solid["path"]
    outer_corners = rectangle_corners(exterior)
    require(outline_bounds(rectangle_corners(native["POLY", OUTLINE]["path"])) == saved["board_outline_mil"]
            and outline_bounds(outer_corners) == saved["cache_exterior_native"]
            and saved["openings"] == 1 and saved["excluded_strokes"] == len(strokes),
            "A legacy saved-source summary differs from the witness")
    parent_path, = boundary["path"]
    scale = Decimal(str(units["candidate_mm_per_native_path_unit"]))
    return {
        "status": "WITNESS_MATCH", "source_pcb_bytes_verified": pcb_bytes is not None, "source": source,
        "capture_board_id": raw["board_id"], "editor_version": raw["editor_version"], "d01_revision": revision,
        "d01_input_sha256": raw["input_sha256"], "layer": pour["layer"], "net": pour["net"], "parent_id": parent,
        "native_solid_region_id": solid["id"], "opening_arc_count": opening.count("ARC"),
        "native_stroke_region_ids": [row["id"] for row in strokes], "units": units,
        "scale_cross_check": scale_cross_check(ground, strokes, rectangle_corners(parent_path), outer_corners, scale),
        "plane_coverage": "UNKNOWN", "polarity": "UNVERIFIED", "freshness": "UNVERIFIED",
    }


def main(argv):
    usage = "Usage: python -I -B check_poured.py [--source-pcb-stdin]"
    if argv in (["-h"], ["--help"]):
        print(usage)
        return
    if argv not in ([], ["--source-pcb-stdin"]):
        raise SystemExit(usage)
    try:
        source = sys.stdin.buffer.read(PCB_BYTES + 1) if argv else None
        print(json.dumps(verify(Path(__file__).resolve().parent, source), indent=2))
    except (OSError, TypeError, KeyError, IndexError, ArithmeticError, RecursionError):
        raise SystemExit("D02 POURED witness rejected: unreadable or malformed data") from None
    except ValueError as error:
        raise SystemExit(f"D02 POURED witness rejected: {error}") from None


if __name__ == "__main__":
    main(sys.argv[1:])
