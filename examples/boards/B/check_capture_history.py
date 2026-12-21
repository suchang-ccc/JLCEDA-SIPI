"""Cross-check local B02 observation copies against three saved K04 capture runs."""

import csv
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from importlib import import_module
from io import BytesIO
import json
from math import isfinite
from ntpath import isreserved
import os
from pathlib import Path
import re
from runpy import run_path
import stat
import sys
from types import SimpleNamespace
import warnings

try:
    from jlceda_sipi.contracts import Diagnostics, RawBoard, RunStatus, Selection, Snapshot, SnapshotSource, dumps, loads
    from jlceda_sipi.geometry.pairing import pair_routes
    from jlceda_sipi.storage import LoadedRun, comparison_key, load_run
    from shapely.errors import ShapelyError
except ImportError:
    if __name__ != "__main__":
        raise
    print("CAPTURE_HISTORY_BLOCKED: install the locked project with the geometry extra.", file=sys.stderr)
    sys.exit(2)


forms = SimpleNamespace(**run_path(str(Path(__file__).with_name("check_observations.py"))))
_CAPTURE_FILES = frozenset({
    "capture.json", "raw.json", "diagnostics.json",
    "inputs/raw.json", "inputs/selection.json", "inputs/overrides.json",
})
_ID_FIELDS = ("board_id", "revision", "editor_version", "input_sha256")
_CAPTURE_FIELDS = {"version", "mode", "board_uuid", "board_file", *_ID_FIELDS, "before", "after"}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_PCB_PATH = re.compile(r"pcb/[^/\\:\x00-\x1f]+[.]epcb2", re.IGNORECASE)
_SYNTHETIC = re.compile(r"(?<![a-z0-9])(?:synthetic|fixture|test[-_ ]double)(?![a-z0-9])", re.IGNORECASE)
_NM_PER_M = 1_000_000_000
_REPLAY_REQUIRED = "CAPTURE_NORMALIZATION_REPLAY_REQUIRED"
_ROLES = ("b0", "wrong", "b1")
_PAD_SLOTS = (("P", "from"), ("P", "to"), ("N", "from"), ("N", "to"))
_PAD_CENTER_FIELDS = {f"{side}_{port}_pad_center" for side, port in _PAD_SLOTS}
_PAD_TOUCH_FIELDS = {f"{side}_{field}" for side in ("P", "N")
                     for field in ("s1_primitive_id_and_endpoints", "to_pad_center")}
_SOURCE_METADATA_MAX = 256 * 1024
_SOURCE_WITNESS_MAX = 64 * 1024
_SOURCE_PCB_MAX = 16 * 1024**2
_ARCHIVE_FILES = _CAPTURE_FILES | {"snapshot.json", "copper-witness.json", "run.json", "manifest.json"}
_ARCHIVE_METADATA = {"manifest.json", "capture.json", "inputs/selection.json", "inputs/overrides.json"}
# Only measured differences may be diagnosed after the route checks have
# completed. Unverified geometry and revision width/lock, layer, primitive
# or port identity conflicts are not exempt.
_SOURCE_GEOMETRY_CODES = {
    "CAPTURE_PAD_CENTER_MISMATCH", "CAPTURE_PAD_SIZE_MISMATCH", "CAPTURE_ENDPOINTS_MISMATCH",
    "CAPTURE_GAP_MISMATCH", "CAPTURE_LENGTH_OR_COUNT_MISMATCH",
    "CAPTURE_THICKNESS_MISMATCH", "CAPTURE_DK_MISMATCH",
}
# K04's messages, paths and arbitrary codes are not safe to forward.
_K04_INSPECTION_CODES = {
    "INVALID_MANIFEST_PIN", "PAD_INSPECTION_UNAVAILABLE", "INVALID_CAPTURE_ARCHIVE",
    "MANIFEST_PIN_MISMATCH", "BINARY_PCB_REQUIRED", "PCB_INPUT_IO", "INVALID_PCB_INPUT_SIZE",
    "PCB_BINDING_MISMATCH", "INVALID_COPPER_SOURCE", "INVALID_EXPECTED_WITNESS", "INVALID_PAD_CENTER_SOURCE",
}


class CaptureProblem(ValueError):
    """A fixed, publishable problem code, never derived from input strings."""


@dataclass(frozen=True)
class Capture:
    loaded: LoadedRun
    raw: RawBoard
    marker: dict
    raw_sha256: str
    overrides: bytes
    snapshot: Snapshot | None

    @property
    def pcb_sha256(self):
        return self.marker["before"]["board_sha256"]


@dataclass(frozen=True)
class PadSource:
    form_pin: str
    manifest_pin: str
    pcb: Path
    witness: Path


@dataclass(frozen=True)
class PadDelta:
    slot: str
    api_minus_manual: tuple[Fraction, Fraction]
    saved_minus_manual: tuple[Fraction, Fraction]
    saved_minus_api: tuple[Fraction, Fraction]
    api_mismatch: bool
    candidate_mismatch: bool


def _check_local_info(info, file_limit):
    regular = stat.S_ISDIR(info.st_mode) if file_limit is None else stat.S_ISREG(info.st_mode)
    if not regular or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError
    if file_limit is not None and (info.st_nlink != 1 or not 0 < info.st_size <= file_limit):
        raise ValueError


def _local_path(path, file_limit=None):
    if path.drive and (not path.root or not re.fullmatch(r"[A-Za-z]:", path.drive)):
        raise ValueError
    path = path.absolute()
    if str(path).startswith(("\\\\", "//")) or any(
        part == ".." or isreserved(part) for part in path.parts[1:]
    ):
        raise ValueError
    if os.name == "nt":
        from ctypes import windll

        # Also reject drive letters mapped to a remote share.
        if windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 5, 6):
            raise ValueError
    for parent in reversed(path.parents):
        _check_local_info(parent.lstat(), None)
    info = path.lstat()
    _check_local_info(info, file_limit)
    return path, info


def _read_local_file(path, limit):
    path, info = _local_path(path, limit)
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        _check_local_info(opened, limit)
        if not os.path.samestat(info, opened):
            raise ValueError
        data = stream.read(limit + 1)
    if len(data) != opened.st_size or not 0 < len(data) <= limit:
        raise ValueError
    return path, data


def _pinned_capture_directory(path, manifest_pin):
    # Bound local reads before the B02/K03 loader sees this directory. K04
    # independently checks the exact published profile and the same pin.
    try:
        directory, _ = _local_path(path)
        inputs = directory / "inputs"
        _check_local_info(inputs.lstat(), None)
        for folder, prefix in ((directory, ""), (inputs, "inputs/")):
            with os.scandir(folder) as entries:
                for entry in entries:
                    if not prefix and entry.name == "inputs":
                        continue
                    name = prefix + entry.name
                    if name not in _ARCHIVE_FILES:
                        raise ValueError
                    limit = _SOURCE_METADATA_MAX if name in _ARCHIVE_METADATA else _SOURCE_PCB_MAX
                    _check_local_info(os.lstat(entry.path), limit)
        _, manifest = _read_local_file(directory / "manifest.json", _SOURCE_METADATA_MAX)
    except (OSError, ValueError, RuntimeError):
        raise CaptureProblem("INVALID_CAPTURE_MANIFEST") from None
    if sha256(manifest).hexdigest() != manifest_pin:
        raise CaptureProblem("PAD_SOURCE_MANIFEST_PIN_MISMATCH")
    return directory


def _json_object(data):
    def object_pairs(items):
        obj = dict(items)
        if len(obj) != len(items):
            raise ValueError("repeated member")
        return obj

    def real(text):
        value = float(text)
        if not isfinite(value) or (
            value == 0.0 and any(c in "123456789" for c in text.lower().partition("e")[0])
        ):
            raise ValueError("invalid number")
        return value

    def integer(text):
        value = int(text)
        if not isfinite(value):
            raise ValueError("invalid number")
        return value

    obj = json.loads(data.decode("utf-8"), object_pairs_hook=object_pairs,
                     parse_float=real, parse_int=integer, parse_constant=real)
    if not isinstance(obj, dict):
        raise ValueError("not an object")
    json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return obj


def _raw_geometry_is_exact(content, raw):
    # K02 has already validated the JSON shape and unique keys. Compare
    # numeric values, not spellings, to the numbers v1 would write back.
    wire = json.loads(content.decode("utf-8"), parse_float=str)

    def same_number(observed, decoded):
        if isinstance(decoded, tuple):
            return all(same_number(a, b) for a, b in zip(observed, decoded, strict=True))
        # Any accepted spelling of zero is exact: K02 rejects nonzero underflow.
        return decoded == 0 or Decimal(observed) == Decimal(str(decoded))

    for observed, pad in zip(wire["pads"], raw.pads, strict=True):
        if not same_number(observed["center"], pad.center):
            return False
        for polygon, copper in zip(observed.get("copper", ()), pad.copper, strict=True):
            if (not same_number(polygon["outline"], copper.outline)
                    or not same_number(polygon.get("holes", ()), copper.holes)):
                return False
    return all(same_number(observed[key], getattr(line, key))
               for observed, line in zip(wire["lines"], raw.lines, strict=True)
               for key in ("start", "end", "width"))


def _capture(path):
    if str(path).startswith(("\\\\", "//")):
        raise CaptureProblem("LOCAL_CAPTURE_REQUIRED")
    try:
        loaded = load_run(path, allow_incomplete=True)
    except (OSError, ValueError, RuntimeError, ArithmeticError):
        raise CaptureProblem("INVALID_CAPTURE_MANIFEST") from None
    run = loaded.run
    complete = run.status == RunStatus.COMPLETE
    artifacts = {item.path for item in run.artifacts}
    profiles = (
        (_CAPTURE_FILES | {"snapshot.json"},) if complete
        else (_CAPTURE_FILES, _CAPTURE_FILES | {"copper-witness.json"})
    )
    if (run.status not in (RunStatus.COMPLETE, RunStatus.PARTIAL)
            or run.parents or run.adapter_version != "d01-read-v1" or run.scope != "selected-path"
            or run.worst_point is not None or run.decision is not None or artifacts not in profiles
            or (not complete and run.comparison_key is not None)):
        raise CaptureProblem("K04_CAPTURE_PROFILE_REQUIRED")
    try:
        marker = _json_object(loaded.read_bytes("capture.json"))
        raw_bytes = loaded.read_bytes("inputs/raw.json")
        if raw_bytes != loaded.read_bytes("raw.json"):
            raise CaptureProblem("CAPTURE_RAW_BYTES_MISMATCH")
        raw = loads(RawBoard, raw_bytes)
        if not _raw_geometry_is_exact(raw_bytes, raw):
            raise CaptureProblem("CAPTURE_RAW_GEOMETRY_PRECISION_LOSS")
        selection = loads(Selection, loaded.read_bytes("inputs/selection.json"))
        overrides = loaded.read_bytes("inputs/overrides.json")
        _json_object(overrides)
        if (marker.keys() != _CAPTURE_FIELDS or (marker["version"], marker["mode"]) != ("1.0", "live")
                or not isinstance(marker["board_uuid"], str) or not marker["board_uuid"].strip()
                or not isinstance(marker["board_file"], str) or not _PCB_PATH.fullmatch(marker["board_file"])
                or isreserved(marker["board_file"].split("/", 1)[1])):
            raise CaptureProblem("K04_CAPTURE_MARKER_REQUIRED")
        if raw.kind != "jlceda-cli" or any(
            _SYNTHETIC.search(value) for value in (marker["board_uuid"], raw.editor_version, run.program_version)
        ):
            raise CaptureProblem("SYNTHETIC_CAPTURE_NOT_ALLOWED")
        if (selection != raw.selection or selection != run.selection
                or any(marker[key] != getattr(raw, key) for key in _ID_FIELDS)
                or any(not _SHA256.fullmatch(marker[key]) for key in ("board_id", "revision", "input_sha256"))):
            raise CaptureProblem("CAPTURE_INPUT_BINDING_MISMATCH")
        before = marker["before"]
        if (not isinstance(before, dict) or before.keys() != {"index_sha256", "board_sha256"}
                or before != marker["after"]
                or any(not isinstance(value, str) or not _SHA256.fullmatch(value) for value in before.values())):
            raise CaptureProblem("CAPTURE_SOURCE_UNSTABLE")
        raw_diagnostics = tuple(dict.fromkeys(raw.diagnostics.items))
        run_diagnostics = run.diagnostics.items
        if (run_diagnostics[:len(raw_diagnostics)] != raw_diagnostics
                or (complete and run_diagnostics != raw_diagnostics)):
            raise CaptureProblem("CAPTURE_DIAGNOSTICS_MISMATCH")
        snapshot = None
        if complete:
            content = loaded.read_bytes("snapshot.json")
            snapshot = loads(Snapshot, content)
            source = SnapshotSource(raw.kind, raw.board_id, raw.revision, raw.coordinates_unit,
                                    raw.editor_version, raw.input_sha256)
            if (snapshot.source != source or snapshot.pair != selection.pair
                    or run.comparison_key != comparison_key({
                        "scope": "selected-path-capture-v1", "capture": marker, "snapshot": _json_object(content),
                    })):
                raise CaptureProblem("CAPTURE_SNAPSHOT_BINDING_MISMATCH")
    except CaptureProblem:
        raise
    except (OSError, ValueError, RuntimeError, ArithmeticError):
        raise CaptureProblem("INVALID_CAPTURE_ARTIFACT") from None
    return Capture(loaded, raw, marker, sha256(raw_bytes).hexdigest(), overrides, snapshot)


def _load_replay():
    """B02 alone can read raw correspondence; COMPLETE needs installed K04."""
    try:
        module = import_module("jlceda_sipi.pipeline.analysis")
    except (ImportError, OSError):
        return None
    replay = getattr(module, "replay_normalization", None)
    return replay if callable(replay) else None


def _load_pad_inspection():
    """An older install keeps the original command, but cannot diagnose pad sources."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            pipeline = import_module("jlceda_sipi.pipeline.analysis")
            contract = import_module("jlceda_sipi.contracts.pad_centers")
            inspect = pipeline.inspect_pads
    except Exception:
        return None
    return (inspect, contract) if callable(inspect) else None


def _source_witness(form, capture, source, inspect, contract):
    try:
        _, pcb_bytes = _read_local_file(source.pcb, _SOURCE_PCB_MAX)
    except (OSError, ValueError, RuntimeError):
        form.issue("PAD_SOURCE_PCB_FILE_INVALID")
        return None
    if sha256(pcb_bytes).hexdigest() != capture.pcb_sha256:
        form.issue("PAD_SOURCE_PCB_BYTES_MISMATCH", forms.DIGEST)
        return None
    try:
        expected, expected_bytes = _read_local_file(source.witness, _SOURCE_WITNESS_MAX)
    except (OSError, ValueError, RuntimeError):
        form.issue("PAD_SOURCE_WITNESS_FILE_INVALID")
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            # Hand K04 the exact PCB bytes hashed above, not a second read.
            with BytesIO(pcb_bytes) as stream:
                content = inspect(capture=capture.loaded.directory, manifest_sha256=source.manifest_pin,
                                  pcb_input=stream, expected=expected)
            if type(content) is not bytes or not 0 < len(content) <= _SOURCE_WITNESS_MAX:
                raise ValueError
            witness = contract.loads(content)
            if witness != contract.loads(expected_bytes):
                raise ValueError
            # K04 re-extracts source; K02 checks that its result is tied to the
            # very same raw/marker B02 used for route and history checks.
            contract.validate_binding(witness, capture.raw, pcb_uuid=capture.marker["board_uuid"],
                                      pcb_sha256=capture.pcb_sha256)
    except Exception as exc:
        form.issue("PAD_SOURCE_INSPECTION_FAILED")
        diagnostics = getattr(exc, "diagnostics", None)
        if isinstance(diagnostics, Diagnostics):
            for code in sorted(_K04_INSPECTION_CODES.intersection(item.code for item in diagnostics.items)):
                form.issue(code)
        return None
    return witness


def _pad_deltas(form, design, witness):
    centerlines = design["centerlines"]
    x = centerlines["x_breakpoints_nm"]
    signal = form.field("L1_layer_identity", "tt")[1]
    scale = forms.UNIT_NM["mil"]
    result = []
    for (side, port), row in zip(_PAD_SLOTS, witness.pads, strict=True):
        slot = f"{side}_{port}"
        item = f"{slot}_pad_id"
        endpoint, identity = form.field(item, "tt")
        net, = form.field(f"{side}_net", "t")
        if (row.role, row.endpoint, row.id, row.net) != (f"{side.lower()}.{port}_pad", endpoint, identity, net):
            form.issue("CAPTURE_PORT_MISMATCH", item)
            return None
        if row.layer != signal:
            form.issue("CAPTURE_LAYER_MISMATCH", item)
            return None
        manual = form.field(f"{slot}_pad_center", "cc")
        api = tuple(Fraction(value) * scale for value in row.api_center_mil)
        saved = tuple(Fraction(value) * scale for value in row.saved_center_mil)
        frozen = (x[0 if port == "from" else -1], centerlines[side.lower()]["y_nm"])

        def delta(left, right):
            return tuple(a - b for a, b in zip(left, right, strict=True))

        result.append(PadDelta(slot, delta(api, manual), delta(saved, manual), delta(saved, api),
                               not forms.near(api, manual) or not forms.near(api, frozen),
                               any(not forms.near(saved, target) for target in (manual, frozen, api))))
    return result


def _signed_nm(value):
    # All inputs are exact finite decimals times an integer unit scale, so
    # long division terminates, independently of Decimal context or float64.
    sign = "-" if value < 0 else "+"
    whole, rest = divmod(abs(value.numerator), value.denominator)
    digits = []
    while rest:
        digit, rest = divmod(rest * 10, value.denominator)
        digits.append(str(digit))
    return sign + str(whole) + ("." + "".join(digits) if digits else "")


def _delta_line(label, row):
    fields = ("api_minus_manual", "saved_minus_manual", "saved_minus_api")
    pairs = (f"{name}=({','.join(map(_signed_nm, getattr(row, name)))})" for name in fields)
    return f"PAD_DELTA_NM {label} {row.slot} " + " ".join(pairs)


def _snapshot_problems(capture):
    replay = _load_replay()
    if replay is None:
        return (_REPLAY_REQUIRED,)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            result = replay(capture.raw, capture.overrides)
        if isinstance(result, Diagnostics):
            # Only publish fixed codes, never D04 messages, paths or primitive IDs.
            geometry = ("UNKNOWN_PLANE", "PLANE_GAP")
            blocked = {item.code for item in result.items if item.blocking}
            return ("CAPTURE_NORMALIZATION_BLOCKED", *(code for code in geometry if code in blocked))
        if not isinstance(result, Snapshot):
            return ("CAPTURE_NORMALIZATION_REPLAY_FAILED",)
        # The saved snapshot is the same SI/mm/SI v1 wire round trip K04 uses.
        if loads(Snapshot, dumps(result)) != capture.snapshot:
            return ("CAPTURE_NORMALIZATION_MISMATCH",)
    except (TypeError, ValueError, LookupError, RuntimeError, ArithmeticError, RuntimeWarning, OSError, ShapelyError):
        return ("CAPTURE_NORMALIZATION_REPLAY_FAILED",)
    return ()


def _check_frozen_model(form, capture, design):
    """A faithfully replayed K04 model may still describe a different B."""
    get = form.field
    stack = capture.snapshot.stack
    signal = get("L1_layer_identity", "tt")[1]
    reference = get("L2_layer_identity_and_copper_thickness", "ttq")[1]
    net = get("L2_reference_net_and_ground_pad", "ttcc")[0]
    for item, agrees in (
        ("L1_layer_identity", stack.kind == "microstrip" and stack.signal == signal),
        ("L2_reference_net_and_ground_pad", stack.lower_plane == f"{reference}:{net}"),
        ("L1_copper_thickness", stack.trace_m == float(get("L1_copper_thickness", "q")[0] / _NM_PER_M)),
        (forms.D1_THICKNESS, stack.lower_m == float(get(forms.D1_THICKNESS, "ttttq")[-1] / _NM_PER_M)),
        ("D1_Dk_and_source", stack.er == float(get("D1_Dk_and_source", "td")[1])),
        ("L1_coat_thickness_and_source",
         stack.coat_m == float(get("L1_coat_thickness_and_source", "q")[0] / _NM_PER_M)),
    ):
        if not agrees:
            form.issue("CAPTURE_EFFECTIVE_STACK_MISMATCH", item)

    # K04 already checked copper for its declared rectangle; insist that the
    # original options actually included the entire frozen B rectangle.
    band = _json_object(capture.overrides).get("return_band_m")
    field = "inputs/overrides.json:return_band_m"
    if not isinstance(band, list) or len(band) != 4 or any(type(value) not in (int, float) for value in band):
        form.issue("CAPTURE_RETURN_BAND_REQUIRED", field)
    else:
        x0, y0, x1, y1 = (Fraction(str(value)) * _NM_PER_M for value in band)
        xmin, ymin, xmax, ymax = design["reference"]["check_rect_nm"]
        if not (x0 <= xmin < xmax <= x1 and y0 <= ymin < ymax <= y1):
            form.issue("CAPTURE_RETURN_BAND_TOO_SMALL", field)


def _independence(form, previous, current):
    for field in ("board_id", "board_uuid", "board_file", "editor_version"):
        if previous.marker[field] != current.marker[field]:
            form.issue("CAPTURE_BOARD_IDENTITY_CONFLICT", f"capture.{field}")
    if previous.raw.selection != current.raw.selection:
        form.issue("CAPTURE_PORTS_CONFLICT", "inputs.selection")
    for field, a, b in (
        ("run.id", previous.loaded.run.id, current.loaded.run.id),
        ("manifest.sha256", previous.loaded.manifest_sha256, current.loaded.manifest_sha256),
        ("capture.revision", previous.raw.revision, current.raw.revision),
        ("capture.board_sha256", previous.pcb_sha256, current.pcb_sha256),
        ("capture.input_sha256", previous.raw.input_sha256, current.raw.input_sha256),
        ("raw.sha256", previous.raw_sha256, current.raw_sha256),
    ):
        if a == b:
            form.issue("CAPTURE_NOT_INDEPENDENT", field)


def _layer_checks(form, raw):
    get = form.field
    signal = get("L1_layer_identity", "tt")[1]
    thickness = get(forms.D1_THICKNESS, "ttttq")
    dielectric, dielectric_nm = thickness[1], thickness[-1]
    _, reference, reference_nm = get("L2_layer_identity_and_copper_thickness", "ttq")
    layers = {layer.id: layer for layer in raw.layers}
    copper = [i for i, layer in enumerate(raw.layers) if layer.kind == "copper"]
    if tuple(raw.layers[i].id for i in copper) != (signal, reference):
        form.issue("CAPTURE_LAYER_ORDER_MISMATCH", "L1_layer_identity")
    elif tuple(layer.id for layer in raw.layers[copper[0] + 1:copper[1]]) != (dielectric,):
        form.issue("CAPTURE_LAYER_ORDER_MISMATCH", forms.D1_THICKNESS)
    scale = forms.UNIT_NM[raw.stack_unit]
    for identity, expected, item in (
        (signal, get("L1_copper_thickness", "q")[0], "L1_copper_thickness"),
        (dielectric, dielectric_nm, forms.D1_THICKNESS),
        (reference, reference_nm, "L2_layer_identity_and_copper_thickness"),
    ):
        layer = layers.get(identity)
        # Missing/invalid inputs are not filled here; only K04 may apply sourced overrides.
        if layer and layer.thickness not in (None, 0) and Fraction(str(layer.thickness)) * scale != expected:
            form.issue("CAPTURE_THICKNESS_MISMATCH", item)
    layer = layers.get(dielectric)
    if layer and layer.er is not None and layer.er >= 1:
        if Fraction(str(layer.er)) != get("D1_Dk_and_source", "td")[1]:
            form.issue("CAPTURE_DK_MISMATCH", "D1_Dk_and_source")
    return signal


def _lines(form, raw, shape, centerlines, signal):
    scale = forms.UNIT_NM[raw.coordinates_unit]
    lines = {line.id: line for line in raw.lines}
    design_ids = {segment[f"{side}_design_id"] for segment in shape for side in ("p", "n")}
    x = centerlines["x_breakpoints_nm"]
    mapping = {}
    lengths_nm = {}
    for side in ("P", "N"):
        net, = form.field(f"{side}_net", "t")
        y = centerlines[side.lower()]["y_nm"]
        lengths = []
        for i, segment in enumerate(shape):
            slot = segment["id"]
            prefix = f"{side}_{slot}"
            item = f"{prefix}_primitive_id_and_endpoints"
            identity, *observed = form.field(item, "tcccc")
            mapping[side, slot] = identity
            if identity in design_ids:
                form.issue("CAPTURE_DESIGN_ID_NOT_ALLOWED", item)
            line = lines.get(identity)
            if line is None:
                form.issue("CAPTURE_PRIMITIVE_MISMATCH", item)
                continue
            if line.net != net:
                form.issue("CAPTURE_NET_MISMATCH", item)
            if line.layer != signal:
                form.issue("CAPTURE_LAYER_MISMATCH", item)
            # Frozen B runs in +X; the original LINE may be stored either way.
            endpoints = tuple(Fraction(str(v)) * scale for point in sorted((line.start, line.end)) for v in point)
            frozen = (x[i], y, x[i + 1], y)
            if not forms.near(endpoints, observed) or not forms.near(endpoints, frozen):
                form.issue("CAPTURE_ENDPOINTS_MISMATCH", item)
            if endpoints[1] != endpoints[3]:
                form.issue("CAPTURE_NONHORIZONTAL_LINE", item)
            else:
                lengths.append(endpoints[2] - endpoints[0])
            width = f"{prefix}_width"
            if Fraction(str(line.width)) * scale != form.field(width, "q")[0]:
                form.issue("CAPTURE_WIDTH_MISMATCH", width)
            lock = f"{prefix}_lock"
            if line.locked != (form.field(lock, "t")[0] == "locked"):
                form.issue("CAPTURE_LOCK_MISMATCH", lock)
        if len(lengths) == len(shape):
            lengths_nm[side] = sum(lengths)
    return mapping, lengths_nm


def _pad_rectangle_nm(pad, scale):
    if len(pad.copper) != 1 or pad.copper[0].holes:
        return None
    ring = pad.copper[0].outline
    if ring[0] == ring[-1]:
        ring = ring[:-1]
    if len(ring) != 4 or len(set(ring)) != 4:
        return None
    xs, ys = map(set, zip(*ring, strict=True))
    if len(xs) != 2 or len(ys) != 2 or any(
        (a[0] == b[0]) == (a[1] == b[1]) for a, b in zip(ring, ring[1:] + ring[:1], strict=True)
    ):
        return None
    # Extents are meaningful only after establishing a single horizontal rectangle.
    (x0, x1), (y0, y1) = [sorted(Fraction(str(value)) * scale for value in axis) for axis in (xs, ys)]
    return ((x0 + x1) / 2, (y0 + y1) / 2), (x1 - x0, y1 - y0)


def _route(form, raw, design) -> bool:
    """Report legacy route problems; return whether all identity checks ran."""
    get = form.field
    report = form.issue
    signal = _layer_checks(form, raw)
    if (raw.x_positive, raw.y_positive) != ("right", "up"):
        report("CAPTURE_AXES_MISMATCH", "board_outline_and_axes")
        return False
    shape = design["segments"]
    if len(raw.pads) != 4 or len(raw.lines) != len(shape) * 2 or raw.arcs or raw.vias:
        report("CAPTURE_ROUTE_SHAPE_MISMATCH")
        return False
    centerlines = design["centerlines"]
    x = centerlines["x_breakpoints_nm"]
    mapping, lengths_nm = _lines(form, raw, shape, centerlines, signal)
    ports_match = True
    scale = forms.UNIT_NM[raw.coordinates_unit]
    pad_size = get("pad_size_xy", "cc")
    pads = {pad.endpoint: pad for pad in raw.pads}
    for side in ("P", "N"):
        leg = getattr(raw.selection.pair, side.lower())
        y = centerlines[side.lower()]["y_nm"]
        if leg.net != get(f"{side}_net", "t")[0]:
            report("CAPTURE_PORT_MISMATCH", f"{side}_net")
            ports_match = False
        for port, frozen_x in (("from", x[0]), ("to", x[-1])):
            item = f"{side}_{port}_pad_id"
            endpoint, identity = get(item, "tt")
            pad = pads.get(endpoint)
            if getattr(leg, f"{port}_pad") != endpoint or pad is None or (pad.id, pad.net) != (identity, leg.net):
                report("CAPTURE_PORT_MISMATCH", item)
                ports_match = False
            else:
                if pad.layers != (signal,):
                    report("CAPTURE_LAYER_MISMATCH", item)
                center = f"{side}_{port}_pad_center"
                api_center = tuple(Fraction(str(v)) * scale for v in pad.center)
                observed = get(center, "cc")
                frozen = (frozen_x, y)
                # The table already agrees with the frozen design. Do not
                # spend the coordinate budget again by using it as a bridge.
                if not forms.near(api_center, observed) or not forms.near(api_center, frozen):
                    report("CAPTURE_PAD_CENTER_MISMATCH", center)
                rectangle = _pad_rectangle_nm(pad, scale)
                if rectangle is None:
                    report("CAPTURE_PAD_RECTANGLE_UNVERIFIED", item)
                else:
                    copper_center, copper_size = rectangle
                    if any(not forms.near(copper_center, target) for target in (api_center, observed, frozen)):
                        report("CAPTURE_PAD_CENTER_MISMATCH", center)
                    if (not forms.near(copper_size, pad_size)
                            or not forms.near(copper_size, design["pad_size_xy_nm"])):
                        report("CAPTURE_PAD_SIZE_MISMATCH", item)
    if not ports_match:
        return False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            paired = pair_routes(raw)
    except (ValueError, RuntimeError, ArithmeticError, RuntimeWarning, ShapelyError):
        report("CAPTURE_GEOMETRY_UNREADABLE")
        return False
    if not paired.full_geometry_supported or len(paired.runs[0]) != len(shape):
        report("CAPTURE_ROUTE_SHAPE_MISMATCH")
        return False
    for segment, section in zip(shape, paired.runs[0], strict=True):
        slot = segment["id"]
        gap_item = f"{slot}_gap"
        gap, = get(gap_item, "q")
        if section.gap_m != float(gap / _NM_PER_M):
            report("CAPTURE_GAP_MISMATCH", gap_item)
        for side in ("P", "N"):
            if getattr(section, side.lower()).ids != (mapping[side, slot],):
                report("CAPTURE_PRIMITIVE_MISMATCH", f"{side}_{slot}_primitive_id_and_endpoints")
    counts_match = True
    for side, leg in (("P", paired.p), ("N", paired.n)):
        item = f"{side}_length_and_segment_count"
        length, count = get(item, "ln")
        # Use exact original horizontal spans, not D03's float64 SI sum:
        # exactly +/-0.10 mm must land on the accepted side of the boundary.
        count_matches = leg.path_lengths.line_count == count
        counts_match = counts_match and count_matches
        if (not count_matches
                or (side in lengths_nm and abs(lengths_nm[side] - length) > forms.LENGTH_TOL_NM)):
            report("CAPTURE_LENGTH_OR_COUNT_MISMATCH", item)
    return counts_match


def _parse_pad_sources(args, parser):
    groups = [getattr(args, f"{role}_pad_source") for role in _ROLES]
    if not any(groups) and not args.show_pad_deltas_nm:
        return None
    if (not all(group and len(group) == 1 for group in groups)
            or any(len(getattr(args, f"{role}_{field}")) != 1 for role in _ROLES for field in ("form", "capture"))):
        parser.error("All three pad sources, forms and capture archives must each be specified once.")
    sources = []
    for ((form_pin, manifest_pin, pcb, witness),) in groups:
        # Fixed nargs can consume an option as the final missing value.
        # A relative filename beginning with '-' can be prefixed with './'.
        if (not _SHA256.fullmatch(form_pin) or not _SHA256.fullmatch(manifest_pin)
                or any(not text or text.startswith("-") for text in (pcb, witness))):
            parser.error("Use independent lowercase SHA-256 pins and complete paths.")
        sources.append(PadSource(form_pin, manifest_pin, Path(pcb), Path(witness)))
    return sources


def _manual_center_geometry_only(problems):
    # A measured center exceeding the tolerance can be diagnosed if the
    # complete pinned table still has valid identities and revision/shape.
    for problem in problems:
        _, item, code = problem.rsplit(" ", 2)
        if code == "FROZEN_VALUE_CONFLICT" and item in _PAD_CENTER_FIELDS:
            continue
        if code == "PATH_ENDPOINT_CONFLICT" and item in _PAD_TOUCH_FIELDS:
            continue
        return False
    return True


def _report(problems, notices=()):
    if problems:
        for item in dict.fromkeys(problems):
            print(item, file=sys.stderr)
        for notice in notices:
            print(notice, file=sys.stderr)
        print("CAPTURE_HISTORY_BLOCKED: no approval for analysis, comparison, or acceptance.", file=sys.stderr)
        return 2
    print("REVIEW_REQUIRED: recorded B0/Bwrong/B1 correspondence only; not a site read or acceptance.")
    return 0


def main(argv=None):
    parser = forms.PrivateParser(prog="check_capture_history.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("--digest-scope", required=True, choices=("pcb-bytes",),
                        help="Both source digests in each form name the stable selected PCB file bytes")
    for role in _ROLES:
        parser.add_argument(f"--{role}-form", type=Path, action="append", required=True)
        parser.add_argument(f"--{role}-capture", type=Path, action="append", required=True)
        parser.add_argument(f"--{role}-pad-source", nargs=4, action="append",
                            metavar=("FORM_SHA256", "MANIFEST_SHA256", "PCB_PATH", "WITNESS_PATH"),
                            help="Require offline pad source verification for all three revisions")
    parser.add_argument("--show-pad-deltas-nm", action="store_true",
                        help="Opt in to local signed deltas after all three pad sources are bound")
    args = parser.parse_args(argv)
    sources = _parse_pad_sources(args, parser)
    form_paths = tuple(getattr(args, f"{role}_form")[-1] for role in _ROLES)
    capture_paths = tuple(getattr(args, f"{role}_capture")[-1] for role in _ROLES)

    problems = []
    try:
        design, keys = forms.frozen("B")
    except (OSError, ValueError, csv.Error):
        print("CAPTURE_HISTORY_BLOCKED: unreadable or changed bundled design/template.", file=sys.stderr)
        return 2

    if sources is not None:
        local_paths = []
        for label, path in zip(forms.B_CASES, form_paths, strict=True):
            try:
                local, _ = _local_path(path, forms.MAX_CSV)
            except (OSError, ValueError, RuntimeError):
                problems.append(f"{label} - PAD_SOURCE_FORM_FILE_INVALID")
            else:
                local_paths.append(local)
        if problems:
            return _report(problems)
        form_paths = tuple(local_paths)
    observations = forms.check_b(form_paths, problems, design, keys, inspect_missing_fill=True)
    if sources is not None:
        for (form, _), source in zip(observations, sources, strict=True):
            # Form.data is the exact buffer from which all observations were
            # parsed, including a BOM or CRLF if present.
            if form.data is not None and sha256(form.data).hexdigest() != source.form_pin:
                form.issue("PAD_SOURCE_FORM_PIN_MISMATCH")
    manual_problem_roles = {item.split(" ", 1)[0].split(":", 1)[0] for item in problems}

    notices = []
    pad_jobs = []
    if not problems or (sources is not None and _manual_center_geometry_only(problems)):
        history = []
        source_slots = sources if sources is not None else (None,) * len(_ROLES)
        for (form, observed), path, source in zip(observations, capture_paths, source_slots, strict=True):
            try:
                if source is not None:
                    path = _pinned_capture_directory(path, source.manifest_pin)
                capture = _capture(path)
                if source is not None and capture.loaded.manifest_sha256 != source.manifest_pin:
                    raise CaptureProblem("PAD_SOURCE_MANIFEST_PIN_MISMATCH")
            except CaptureProblem as exc:
                form.issue(str(exc))
                continue
            prior_problem_count = len(problems)
            for previous in history:
                _independence(form, previous, capture)
            history.append(capture)
            if capture.pcb_sha256 != observed["digest"]:
                form.issue("CAPTURE_PCB_BYTES_DIGEST_MISMATCH", forms.DIGEST)
            if capture.raw.editor_version != observed["editor"]:
                form.issue("CAPTURE_EDITOR_VERSION_MISMATCH", "editor_version")
            route_start = len(problems)
            route_checked = _route(form, capture.raw, design)
            if (source is not None and route_checked and route_start == prior_problem_count
                    and all(problem.rsplit(" ", 1)[-1] in _SOURCE_GEOMETRY_CODES
                            for problem in problems[route_start:])):
                pad_jobs.append((form, capture, source))
            raw_corresponds = len(problems) == prior_problem_count and form.label not in manual_problem_roles
            if capture.snapshot is None:
                raw_only = raw_corresponds
                form.issue("CAPTURE_PARTIAL")
                if any(item.blocking and item.code == "UNKNOWN_PLANE" for item in capture.loaded.run.diagnostics.items):
                    form.issue("UNKNOWN_PLANE")
            else:
                replay_problems = _snapshot_problems(capture) if raw_corresponds else ()
                raw_only = _REPLAY_REQUIRED in replay_problems
                for reason in replay_problems:
                    form.issue(reason, "snapshot.json")
                if raw_corresponds and not replay_problems:
                    _check_frozen_model(form, capture, design)
            if raw_only and source is None:
                notices.append(f"{form.label} - RAW_CORRESPONDENCE_ONLY: no analysis authorization.")
            if observed["fill"] is None:
                form.issue("MANUAL_PLANE_OBSERVATION_MISSING", forms.FILL)

    if len(pad_jobs) == len(_ROLES):
        inspection = _load_pad_inspection()
        if inspection is None:
            problems.append("B-history - PAD_SOURCE_INSPECTION_REQUIRED")
        else:
            series = []
            for form, capture, source in pad_jobs:
                witness = _source_witness(form, capture, source, *inspection)
                if witness is not None:
                    deltas = _pad_deltas(form, design, witness)
                    if deltas is not None:
                        series.append((form, deltas))
            if len(series) == len(_ROLES):
                for form, deltas in series:
                    for row in deltas:
                        if row.api_mismatch:
                            form.issue("CAPTURE_PAD_CENTER_MISMATCH", f"{row.slot}_pad_center")
                        if row.candidate_mismatch:
                            form.issue("CAPTURE_SAVED_PAD_CENTER_MISMATCH", f"{row.slot}_pad_center")
                if args.show_pad_deltas_nm:
                    # Buffer the whole table; no per-revision or partial output.
                    print("\n".join(_delta_line(form.label, row) for form, deltas in series for row in deltas))
    return _report(problems, notices)


if __name__ == "__main__":
    sys.exit(main())
