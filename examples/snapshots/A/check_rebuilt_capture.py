"""Check D04's two copper blockers on a D02-verified public A rebuild archive."""

import argparse
from hashlib import sha256
from inspect import Parameter, signature
import json
import os
from pathlib import Path
import re
import stat
import sys

from jlceda_sipi.adapters import jlceda
from jlceda_sipi.contracts import ContractError, Diagnostics, RawBoard, copper, dumps, loads
from jlceda_sipi.geometry import normalize
from jlceda_sipi.geometry.pairing import pair_routes


PROJECT = "SIPI_A_Uniform"
INDEX = f"{PROJECT}.eprj3"
PCB = f"pcb/{PROJECT}.epcb2"
MANIFEST = "capture-rebuilt.json"
RAW = "raw.json"
WITNESS = "copper-witness.json"
FORMAT = "d02-a-rebuilt-capture/1"
FIXTURE = "571cc3f2c61559a70a8125651961ddcf625d3c10"
PCB_UUID = "8549831a35e597f3"
SELECTION_SHA = "8c79e4b553cff424b7411f8666870109b0077674b8d3055e80fdb4a85acb2999"
ORIGINAL_PCB = {
    "7050016bff60bb08b6f359a6f0662d7b4e560a39bc9e5191611bca82b74d7937",  # Public capture.
    "1d0439afbef43449d7aba38545e8e0ef5eb898b434d8368a3ffd55a2d6fac745",  # Initial kit.
}
PORTS = (("TX_P", "J1.1", "J2.1"), ("TX_N", "J1.2", "J2.2"))
RETURN_BAND_MM = (4, 4, 66, 6)


class Rejected(ValueError):
    """An allowlisted CLI status, not a raw path, identifier or exception."""


def require(condition, code):
    if not condition:
        raise Rejected(code)


def is_hash(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def file_sha(data):
    return sha256(data).hexdigest()


def local_stat(path):
    """Reject indirect or remote paths before reading any file."""
    unsafe = "UNSAFE_ARCHIVE_PATH"
    require(".." not in path.parts and (not path.anchor or path.is_absolute()), unsafe)
    path = path.absolute()
    if os.name == "nt":
        from ctypes import windll
        from ntpath import isreserved

        require(re.fullmatch(r"[A-Za-z]:\\", path.anchor)
                and not any(isreserved(name) for name in path.parts[1:]), unsafe)
        require(windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 5, 6), unsafe)
    for part in reversed((path, *path.parents)):
        info = part.lstat()
        require(not stat.S_ISLNK(info.st_mode)
                and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT, unsafe)
    return path, info


def read_role(path, limit):
    path, info = local_stat(path)
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "UNSAFE_ARCHIVE_ROLE")
    require(info.st_size <= limit, "ARCHIVE_ROLE_TOO_LARGE")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        require(stat.S_ISREG(opened.st_mode) and opened.st_nlink == 1
                and os.path.samestat(info, opened), "UNSAFE_ARCHIVE_ROLE")
        data = stream.read(limit + 1)
        closed = os.fstat(stream.fileno())
    require(len(data) <= limit, "ARCHIVE_ROLE_TOO_LARGE")
    require(len(data) == opened.st_size == closed.st_size
            and opened.st_mtime_ns == closed.st_mtime_ns, "ARCHIVE_ROLE_CHANGED")
    return data


def check_roles(path, wanted, *, source_suffix=None, forbidden=()):
    path, info = local_stat(path)
    require(stat.S_ISDIR(info.st_mode), "UNSAFE_ARCHIVE_ROLE")
    names = []
    with os.scandir(path) as entries:
        for entry in entries:
            require(len(names) < 256, "ARCHIVE_ROLE_LIMIT")
            names.append(entry.name)
    code = "AMBIGUOUS_ARCHIVE_ROLES"
    require(all([name for name in names if name.casefold() == role.casefold()] == [role] for role in wanted), code)
    require(not any(name.casefold() in forbidden for name in names), code)
    if source_suffix is not None:
        require([name for name in names if name.casefold().endswith(source_suffix)] == [wanted[0]], code)


def read_manifest(data, source_pins):
    def unique(pairs):
        result = dict(pairs)
        require(len(pairs) == len(result), "INVALID_MANIFEST")
        return result

    def invalid_number(_):
        raise Rejected("INVALID_MANIFEST")

    meta = json.loads(data.decode("utf-8"), object_pairs_hook=unique,
                      parse_constant=invalid_number, parse_float=invalid_number)
    require(type(meta) is dict and
            (meta.get("format"), meta.get("fixture_commit"), meta.get("pcb_uuid"), meta.get("relative_pcb"),
             meta.get("selection_sha256"), meta.get("editor_version"), meta.get("manual_status"),
             meta.get("plane_coverage")) ==
            (FORMAT, FIXTURE, PCB_UUID, PCB, SELECTION_SHA, "4.1.128", "PENDING", "UNKNOWN")
            and meta.get("strict_native_numbers") is True and type(meta.get("equal_reads")) is int
            and meta["equal_reads"] == 2
            and all(is_hash(meta.get(key)) for key in ("revision", "input_sha256", "raw_sha256",
                                                      "raw_file_sha256", "witness_file_sha256")), "INVALID_MANIFEST")
    require(meta.get("original_sha256") == {"before": source_pins, "after": source_pins}, "ORIGINAL_PIN_MISMATCH")
    stages = meta.get("source_sha256")
    require(type(stages) is dict and
            set(stages) == {"unopened", "stable", "after_first", "after_second", "closed"},
            "INVALID_CLOSED_SOURCE")
    closed = stages["closed"]
    require(type(closed) is dict and set(closed) == set(source_pins)
            and is_hash(closed[INDEX]) and closed[PCB] == source_pins[PCB]
            and stages["unopened"] == source_pins
            and all(stages[key] == closed for key in ("stable", "after_first", "after_second"))
            and meta.get("index_changed_on_activation") is (closed[INDEX] != source_pins[INDEX]),
            "INVALID_CLOSED_SOURCE")
    return meta, closed


def verify_archive(directory, manifest_pin, index_pin, pcb_pin):
    # D02 --verify-rebuilt must already have validated the same manifest and
    # original pins, including the frozen layout, projection and source index.
    require(all(is_hash(value) for value in (manifest_pin, index_pin, pcb_pin)), "INVALID_EXTERNAL_PINS")
    require(pcb_pin not in ORIGINAL_PCB, "NOT_A_REBUILT_PCB")
    manifest = read_role(directory / MANIFEST, 64 * 1024)
    require(file_sha(manifest) == manifest_pin, "MANIFEST_PIN_MISMATCH")
    meta, closed = read_manifest(manifest, {INDEX: index_pin, PCB: pcb_pin})
    project = directory / PROJECT
    check_roles(directory, (MANIFEST, RAW, WITNESS, PROJECT), forbidden=("capture.json", ".capture-rebuilt.tmp"))
    check_roles(project, (INDEX, "pcb"), source_suffix=".eprj3")
    check_roles(project / "pcb", (Path(PCB).name,), source_suffix=".epcb2")
    require(file_sha(read_role(project / INDEX, 64 * 1024)) == closed[INDEX], "CLOSED_INDEX_MISMATCH")
    pcb_data = read_role(project / PCB, 1024 * 1024)
    require(file_sha(pcb_data) == pcb_pin, "PCB_PIN_MISMATCH")
    raw_bytes = read_role(directory / RAW, 256 * 1024)
    witness_bytes = read_role(directory / WITNESS, 256 * 1024)
    require((file_sha(raw_bytes), file_sha(witness_bytes)) ==
            (meta["raw_file_sha256"], meta["witness_file_sha256"]), "ARCHIVE_FILE_HASH_MISMATCH")

    raw = loads(RawBoard, raw_bytes)
    witness = copper.loads(witness_bytes)
    # D02 writes this exact serialization. Round-tripping catches literals
    # that otherwise lose precision even if their decoded values match.
    require(raw_bytes == (dumps(raw) + "\n").encode("utf-8") and
            witness_bytes == (copper.dumps(witness) + "\n").encode("utf-8"), "NONCANONICAL_CAPTURE")
    require(raw.kind == "jlceda-cli" and is_hash(raw.board_id)
            and (raw.revision, raw.editor_version, raw.input_sha256, copper.raw_sha256(raw)) ==
            (meta["revision"], meta["editor_version"], meta["input_sha256"], meta["raw_sha256"])
            and (raw.coordinates_unit, raw.stack_unit, raw.x_positive, raw.y_positive) ==
            ("mil", "mil", "right", "up"), "RAW_IDENTITY_MISMATCH")
    require(len(witness.pours) == 1, "POUR_IDENTITY_MISMATCH")
    pour, = witness.pours
    require(len(pour.regions) == 5 and (pour.layer, pour.net) == ("2", "GND")
            and meta.get("pour_parent") == {"id": pour.parent_id, "layer": "2", "net": "GND"},
            "POUR_IDENTITY_MISMATCH")
    source_kwargs = dict(pcb_uuid=PCB_UUID, pcb_sha256=pcb_pin, raw_sha256=meta["raw_sha256"])
    copper.validate_binding(witness, raw, pcb_uuid=PCB_UUID, pcb_sha256=pcb_pin)
    verifier = getattr(jlceda, "verify_copper_source", None)
    try:
        call = signature(verifier, follow_wrapped=False)
        require(call.parameters["require_exact_numbers"].kind is Parameter.KEYWORD_ONLY, "STRICT_D01_REQUIRED")
        call.bind(pcb_data, raw, **source_kwargs, expected=witness, require_exact_numbers=True)
    except (KeyError, TypeError, ValueError):
        raise Rejected("STRICT_D01_REQUIRED") from None
    try:
        verified = verifier(pcb_data, raw, **source_kwargs, expected=witness, require_exact_numbers=True)
    except ContractError:
        raise Rejected("STRICT_COPPER_SOURCE_REJECTED") from None
    require(verified is witness, "STRICT_COPPER_SOURCE_REJECTED")
    return raw, pour


def check_blockers(raw, pour):
    pair = raw.selection.pair
    require(tuple((leg.net, leg.from_pad, leg.to_pad) for leg in (pair.p, pair.n)) == PORTS, "SELECTION_MISMATCH")
    paired = pair_routes(raw)
    require(paired.pair == pair and paired.full_geometry_supported and len(paired.runs[0]) == 1,
            "UNSUPPORTED_ROUTE")
    section, = paired.runs[0]
    require(section.layer == "1" and len(raw.lines) == 2 and len(raw.pads) == 4
            and not raw.arcs and not raw.vias, "ROUTE_IDENTITY_MISMATCH")
    traces = {}
    for side, leg, trace in (("p", paired.p, section.p), ("n", paired.n, section.n)):
        port = getattr(pair, side)
        pad_ids = tuple(pad.id for name in (port.from_pad, port.to_pad) for pad in raw.pads
                        if (pad.endpoint, pad.net, pad.layers) == (name, port.net, ("1",)))
        line_ids = tuple(line.id for line in raw.lines if (line.net, line.layer) == (port.net, "1"))
        require(len(pad_ids) == 2 and pad_ids == leg.endpoint_ids and len(line_ids) == 1 and line_ids == trace.ids,
                "ROUTE_IDENTITY_MISMATCH")
        traces[side] = {"start_mm": [value * 1000 for value in trace.start_m],
                        "end_mm": [value * 1000 for value in trace.end_m]}

    # Identify scopes by the additional check we request, not issue order or
    # message text. Both diagnostics must use all current route and cache IDs.
    ids = set(section.p.ids + section.n.ids + (pour.id,) + tuple(region.id for region in pour.regions))
    pad_ids = {pad.id for pad in raw.pads}
    require(len(ids) == 8 and not ids.intersection(pad_ids)
            and pour.parent_id not in ((ids - {pour.id}) | pad_ids), "BLOCKER_IDENTITY_MISMATCH")

    def blockers(result, count):
        require(isinstance(result, Diagnostics), "EXPECTED_PLANE_BLOCKERS")
        items = tuple(issue for issue in result.items if issue.blocking)
        require(len(items) == count and all(
            (issue.stage, issue.code, issue.path) == ("normalize", "UNKNOWN_PLANE", "/pours/0/fill_status")
            and len(issue.primitive_ids) == len(ids) and set(issue.primitive_ids) == ids for issue in items
        ), "BLOCKER_IDENTITY_MISMATCH")
        return items

    options = {"reference_net": "GND", "return_margin_m": 0}
    envelope, = blockers(normalize(raw, options), 1)
    both = blockers(normalize(raw, {**options, "return_band_m": tuple(x / 1000 for x in RETURN_BAND_MM)}), 2)
    require(both.count(envelope) == 1, "EXPECTED_DISTINCT_PLANE_BLOCKERS")
    return {
        "status": "BLOCKED_UNKNOWN_PLANE",
        "scope": "PUBLIC_A_REBUILD_REPLAY",
        "candidate": {"traces": traces, "length_mm": section.length_m * 1000,
                      "width_mm": section.width_m * 1000, "gap_mm": section.gap_m * 1000},
        "return_band_bounds_mm": list(RETURN_BAND_MM),
        "blockers": {"pair_copper_envelope": "UNKNOWN_PLANE", "declared_return_band": "UNKNOWN_PLANE"},
        "not_verified": ["final_imaging", "reference_net_effective_copper", "holes_and_slots", "polarity",
                         "axes", "scale", "freshness", "g01"],
    }


class QuietParser(argparse.ArgumentParser):
    def error(self, message):
        raise Rejected("INVALID_ARGUMENTS")


def main(argv=None):
    parser = QuietParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive", required=True, type=Path, help="directory already verified by D02 --verify-rebuilt")
    parser.add_argument("--capture-sha256", required=True, help="external pin of capture-rebuilt.json bytes")
    parser.add_argument("--rebuilt-index-sha256", required=True, help="external pin of original rebuilt index bytes")
    parser.add_argument("--rebuilt-pcb-sha256", required=True, help="external pin of original rebuilt PCB bytes")
    try:
        args = parser.parse_args(argv)
        raw, pour = verify_archive(args.archive, args.capture_sha256, args.rebuilt_index_sha256, args.rebuilt_pcb_sha256)
        report = json.dumps(check_blockers(raw, pour), allow_nan=False)
    except Rejected as exc:
        print(f"D04 rebuilt A: {exc}.", file=sys.stderr)
        return 1
    except FileNotFoundError:
        print("D04 rebuilt A: MISSING_ARCHIVE_ROLE.", file=sys.stderr)
        return 1
    except (OSError, ContractError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        print("D04 rebuilt A: MISSING_OR_INVALID_EVIDENCE.", file=sys.stderr)
        return 1
    print(report)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
