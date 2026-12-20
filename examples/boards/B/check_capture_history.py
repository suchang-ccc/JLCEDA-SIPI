"""Cross-check local B02 observation copies against three saved K04 capture runs."""

import csv
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from importlib import import_module
import json
from math import isfinite
from ntpath import isreserved
from pathlib import Path
import re
from runpy import run_path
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


def _route(form, raw, design):
    get = form.field
    report = form.issue
    signal = _layer_checks(form, raw)
    if (raw.x_positive, raw.y_positive) != ("right", "up"):
        report("CAPTURE_AXES_MISMATCH", "board_outline_and_axes")
        return
    shape = design["segments"]
    if len(raw.pads) != 4 or len(raw.lines) != len(shape) * 2 or raw.arcs or raw.vias:
        report("CAPTURE_ROUTE_SHAPE_MISMATCH")
        return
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
        return
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            paired = pair_routes(raw)
    except (ValueError, RuntimeError, ArithmeticError, RuntimeWarning, ShapelyError):
        report("CAPTURE_GEOMETRY_UNREADABLE")
        return
    if not paired.full_geometry_supported or len(paired.runs[0]) != len(shape):
        report("CAPTURE_ROUTE_SHAPE_MISMATCH")
        return
    for segment, section in zip(shape, paired.runs[0], strict=True):
        slot = segment["id"]
        gap_item = f"{slot}_gap"
        gap, = get(gap_item, "q")
        if section.gap_m != float(gap / _NM_PER_M):
            report("CAPTURE_GAP_MISMATCH", gap_item)
        for side in ("P", "N"):
            if getattr(section, side.lower()).ids != (mapping[side, slot],):
                report("CAPTURE_PRIMITIVE_MISMATCH", f"{side}_{slot}_primitive_id_and_endpoints")
    for side, leg in (("P", paired.p), ("N", paired.n)):
        item = f"{side}_length_and_segment_count"
        length, count = get(item, "ln")
        # Use exact original horizontal spans, not D03's float64 SI sum:
        # exactly +/-0.10 mm must land on the accepted side of the boundary.
        if (leg.path_lengths.line_count != count
                or (side in lengths_nm and abs(lengths_nm[side] - length) > forms.LENGTH_TOL_NM)):
            report("CAPTURE_LENGTH_OR_COUNT_MISMATCH", item)


def main(argv=None):
    parser = forms.PrivateParser(prog="check_capture_history.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("--digest-scope", required=True, choices=("pcb-bytes",),
                        help="Both source digests in each form name the stable selected PCB file bytes")
    for role in ("b0", "wrong", "b1"):
        parser.add_argument(f"--{role}-form", type=Path, required=True)
        parser.add_argument(f"--{role}-capture", type=Path, required=True)
    args = parser.parse_args(argv)

    problems = []
    try:
        design, keys = forms.frozen("B")
    except (OSError, ValueError, csv.Error):
        print("CAPTURE_HISTORY_BLOCKED: unreadable or changed bundled design/template.", file=sys.stderr)
        return 2
    observations = forms.check_b((args.b0_form, args.wrong_form, args.b1_form), problems, design, keys,
                                 inspect_missing_fill=True)
    notices = []
    if not problems:
        history = []
        for (form, observed), path in zip(
            observations, (args.b0_capture, args.wrong_capture, args.b1_capture), strict=True,
        ):
            try:
                capture = _capture(path)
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
            _route(form, capture.raw, design)
            raw_corresponds = len(problems) == prior_problem_count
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
            if raw_only:
                notices.append(f"{form.label} - RAW_CORRESPONDENCE_ONLY: no analysis authorization.")
            if observed["fill"] is None:
                form.issue("MANUAL_PLANE_OBSERVATION_MISSING", forms.FILL)

    if problems:
        for item in dict.fromkeys(problems):
            print(item, file=sys.stderr)
        for notice in notices:
            print(notice, file=sys.stderr)
        print("CAPTURE_HISTORY_BLOCKED: no approval for analysis, comparison, or acceptance.", file=sys.stderr)
        return 2
    print("REVIEW_REQUIRED: recorded B0/Bwrong/B1 correspondence only; not a site read or acceptance.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
