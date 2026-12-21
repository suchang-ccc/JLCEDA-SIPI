"""Compare independent B observations with three independently pinned K04 captures."""

import csv
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from runpy import run_path
import sys
from types import SimpleNamespace
import warnings


try:
    from jlceda_sipi import __version__ as PROJECT_VERSION

    history = SimpleNamespace(**run_path(str(Path(__file__).with_name("check_capture_history.py"))))
except (ImportError, OSError):
    if __name__ != "__main__":
        raise
    print("G01_HISTORY_BLOCKED: install the locked project with the geometry extra.", file=sys.stderr)
    sys.exit(2)

forms = history.forms
SIDES = ("P", "N")
LENGTH_FIELDS = tuple(f"{side}_length_and_segment_count" for side in SIDES)
WIDTH_GAP_LIMIT_NM = 10_000
NM_PER_M = 1_000_000_000
BLOCKED = "G01_HISTORY_BLOCKED: no approval for analysis, comparison, or acceptance."
REVIEW = "REVIEW_REQUIRED: archived B0/Bwrong/B1 G01 correspondence only; not a site read or acceptance."
# These old diagnostics alone do not invalidate the measured dimensions.
# Counts, frozen raw widths and exact raw gaps are checked separately.
MEASURED_DIFFERENCES = {
    "CAPTURE_PAD_CENTER_MISMATCH", "CAPTURE_WIDTH_MISMATCH",
    "CAPTURE_GAP_MISMATCH", "CAPTURE_LENGTH_OR_COUNT_MISMATCH",
}


@dataclass(frozen=True, slots=True)
class _Input:
    form: Path
    form_pin: str
    archive: Path
    manifest_pin: str


@dataclass(frozen=True, repr=False, slots=True)
class _PinnedFormBytes:
    """Reuse Form's parser on the same bytes whose external pin was checked."""

    data: bytes

    def is_file(self):
        return True

    def open(self, mode):
        return BytesIO(self.data)


def _arguments(argv):
    parser = forms.PrivateParser(prog="check_g01_history.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("--digest-scope", required=True, choices=("pcb-bytes",), action="append")
    for role in history._ROLES:
        parser.add_argument(f"--{role}", required=True, action="append", nargs=4,
                            metavar=("FORM", "FORM_SHA256", "CAPTURE_DIR", "MANIFEST_SHA256"))
    parser.add_argument("--show-g01-deltas-nm", action="count", default=0,
                        help="Opt in to local raw-minus-manual deltas only after all three inputs bind")
    args = parser.parse_args(argv)
    groups = [getattr(args, role) for role in history._ROLES]
    if len(args.digest_scope) != 1 or args.show_g01_deltas_nm > 1 or any(len(group) != 1 for group in groups):
        parser.error("Specify each option once.")
    inputs = []
    for ((form, form_pin, archive, manifest_pin),) in groups:
        if (any(not path or path.startswith("-") for path in (form, archive))
                or not all(history._SHA256.fullmatch(pin) for pin in (form_pin, manifest_pin))):
            parser.error("Use independent lowercase SHA-256 pins and complete local paths.")
        inputs.append(_Input(Path(form), form_pin, Path(archive), manifest_pin))
    return inputs, args.show_g01_deltas_nm


def _form_inputs(inputs, problems):
    checked = []
    for label, source in zip(forms.B_CASES, inputs, strict=True):
        try:
            _, data = history._read_local_file(source.form, forms.MAX_CSV)
        except (OSError, ValueError, RuntimeError):
            problems.append(f"{label} - G01_FORM_FILE_INVALID")
            continue
        if sha256(data).hexdigest() != source.form_pin:
            problems.append(f"{label} - G01_FORM_PIN_MISMATCH")
        else:
            checked.append(_PinnedFormBytes(data))
    return checked


def _manual_values(form, fields, count, form_problems):
    for problem in form_problems:
        role, item, code = problem.rsplit(" ", 2)
        if role.split(":", 1)[0] == form.label and not (
            (item in fields and code == "FROZEN_VALUE_CONFLICT")
            or (item in LENGTH_FIELDS and code == "PATH_LENGTH_CONFLICT")
        ):
            return None
    values = {}
    valid = True
    for item in fields:
        value, *extra = form.field(item, "ln" if item in LENGTH_FIELDS else "q")
        if extra and extra != [count]:
            form.issue("G01_SEGMENT_COUNT_MISMATCH", item)
            valid = False
        if value <= 0:
            form.issue("G01_POSITIVE_READING_REQUIRED", item)
            valid = False
        values[item] = value
    return values if valid else None


def _raw_values(form, raw, design):
    """After D03 and legacy route checks, use only the six archived LINEs."""
    scale = forms.UNIT_NM[raw.coordinates_unit]
    lines = {line.id: line for line in raw.lines}
    revision = design["revisions"][form.label]
    values = dict.fromkeys(LENGTH_FIELDS, Fraction(0))
    for segment in design["segments"]:
        slot = segment["id"]
        widths, ys = [], []
        for side, length_item in zip(SIDES, LENGTH_FIELDS, strict=True):
            prefix = f"{side}_{slot}"
            identity, *_ = form.field(f"{prefix}_primitive_id_and_endpoints", "tcccc")
            line = lines[identity]
            width = Fraction(str(line.width)) * scale
            values[f"{prefix}_width"] = width
            widths.append(width)
            ys.append(Fraction(str(line.start[1])) * scale)
            values[length_item] += abs(Fraction(str(line.end[0])) - Fraction(str(line.start[0]))) * scale
            if width != (revision["s2_width_nm"] if slot == "s2" else design["fixed_width_nm"]):
                form.issue("CAPTURE_FROZEN_WIDTH_CONFLICT", f"{prefix}_width")
        gap = ys[0] - ys[1] - sum(widths) / 2  # Frozen B has P above N; do not take |P − N|.
        values[f"{slot}_gap"] = gap
        if gap != (revision["s2_gap_nm"] if slot == "s2" else design["fixed_gap_nm"]):
            form.issue("CAPTURE_FROZEN_GAP_CONFLICT", f"{slot}_gap")
    return values


class _PrecisionLoss(ValueError):
    pass


def _exact_number(text):
    value = Decimal(text)
    if Decimal(str(float(text))) != value:
        raise _PrecisionLoss
    return value


def _check_frozen_stack(form, raw, options, design):
    """Verify evidence not fully represented in the K04 Snapshot."""
    bare = ("copper", "dielectric", "copper")
    coated = ("dielectric", *bare)
    shape = tuple(layer.kind for layer in raw.layers)
    if options.get("confirmed_planes"):
        # This tool has no independent evidence for textual confirmation.
        form.issue("CAPTURE_PLANE_CONFIRMATION_UNVERIFIED", "inputs/overrides.json:confirmed_planes")
    if shape not in (bare, coated):
        form.issue("CAPTURE_LAYER_ORDER_MISMATCH", "L1_layer_identity")
        return

    # _route has already matched all three layer IDs to the manual table.
    # D04's effective stack omits L2 copper thickness and cannot supply it.
    scale = forms.UNIT_NM[raw.stack_unit]
    ref_thickness_item = "L2_layer_identity_and_copper_thickness"
    ref_thickness = raw.layers[-1].thickness
    expected_ref = form.field(ref_thickness_item, "ttq")[-1]
    if ref_thickness is None or ref_thickness <= 0:
        form.issue("CAPTURE_REFERENCE_THICKNESS_REQUIRED", ref_thickness_item)
    elif Fraction(str(ref_thickness)) * scale != expected_ref:
        form.issue("CAPTURE_THICKNESS_MISMATCH", ref_thickness_item)

    expected_coat = design["profile"]["coat_nm"]
    if shape == coated:
        layer = raw.layers[0]
        coat_ok = ("coat" not in options and layer.thickness is not None and layer.er is not None
                   and Fraction(str(layer.thickness)) * scale == expected_coat
                   and Fraction(str(layer.er)) == Fraction(str(design["profile"]["er"])))
    else:
        coat = options.get("coat")
        coat_ok = isinstance(coat, dict) and coat.get("thickness_m") == Fraction(expected_coat, NM_PER_M)
    if not coat_ok:
        form.issue("CAPTURE_EFFECTIVE_STACK_MISMATCH", "L1_coat_thickness_and_source")


def _check_partial_options(form, raw, options, design):
    """A blocked replay has no Snapshot with which to check effective supplements."""
    if (any(not layer.thickness for layer in raw.layers[:-1])
            or len(raw.layers) < 2 or raw.layers[-2].er is None or raw.layers[-2].er < 1
            or options.get("layer_overrides")):
        form.issue("CAPTURE_PARTIAL_STACK_UNVERIFIED")
    ref_item = "L2_reference_net_and_ground_pad"
    ref = form.field(ref_item, "ttcc")[0]
    if options.get("reference_net") != ref:
        form.issue("CAPTURE_EFFECTIVE_STACK_MISMATCH", ref_item)
    band = options.get("return_band_m")
    field = "inputs/overrides.json:return_band_m"
    if not isinstance(band, list) or len(band) != 4 or any(type(value) is not Decimal for value in band):
        form.issue("CAPTURE_RETURN_BAND_REQUIRED", field)
    else:
        x0, y0, x1, y1 = (Fraction(value) * NM_PER_M for value in band)
        xmin, ymin, xmax, ymax = design["reference"]["check_rect_nm"]
        if not (x0 <= xmin < xmax <= x1 and y0 <= ymin < ymax <= y1):
            form.issue("CAPTURE_RETURN_BAND_TOO_SMALL", field)


def _verify_replay(form, capture, design):
    partial = capture.snapshot is None
    item = "diagnostics.json" if partial else "snapshot.json"
    if partial and any(a.path == "copper-witness.json" for a in capture.loaded.run.artifacts):
        form.issue("CAPTURE_PARTIAL_WITNESS_UNSUPPORTED", "copper-witness.json")
        return
    replay = history._load_replay()
    if replay is None:
        form.issue("CAPTURE_NORMALIZATION_REPLAY_REQUIRED", item)
        return
    if capture.loaded.run.program_version != PROJECT_VERSION:
        form.issue("CAPTURE_PROGRAM_VERSION_MISMATCH", "run.program_version")
        return
    # Recheck exact archive decimals for replay too, not just selected raw XY/widths.
    try:
        field = "raw.json"
        json.loads(capture.loaded.read_bytes(field), parse_float=_exact_number, parse_int=_exact_number)
        field = "inputs/overrides.json"
        options = json.loads(capture.overrides, parse_float=_exact_number, parse_int=_exact_number)
        _check_frozen_stack(form, capture.raw, options, design)
        if partial:
            _check_partial_options(form, capture.raw, options, design)
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            result = replay(capture.raw, capture.overrides)
        if isinstance(result, history.Diagnostics):
            blocked = {row.code for row in result.items if row.blocking}
            if not partial or blocked != {"UNKNOWN_PLANE"}:
                form.issue("CAPTURE_NORMALIZATION_BLOCKED", item)
                for reason in ("UNKNOWN_PLANE", "PLANE_GAP"):
                    if reason in blocked:
                        form.issue(reason, item)
            elif (capture.loaded.run.diagnostics.items
                  != tuple(dict.fromkeys((*capture.raw.diagnostics.items, *result.items)))):
                form.issue("CAPTURE_DIAGNOSTICS_MISMATCH", item)
        elif not isinstance(result, history.Snapshot):
            form.issue("CAPTURE_NORMALIZATION_REPLAY_FAILED", item)
        elif partial:
            form.issue("CAPTURE_PARTIAL_REPLAY_MISMATCH", item)
        else:
            replayed = history.dumps(result)
            if (history.loads(history.Snapshot, replayed) != capture.snapshot
                    or json.loads(replayed, parse_float=Decimal)
                    != json.loads(capture.loaded.read_bytes(item), parse_float=Decimal)):
                form.issue("CAPTURE_NORMALIZATION_MISMATCH", item)
            else:
                history._check_frozen_model(form, replace(capture, snapshot=result), design)
    except _PrecisionLoss:
        form.issue("CAPTURE_REPLAY_INPUT_PRECISION_LOSS", field)
    except (TypeError, ValueError, LookupError, RuntimeError, ArithmeticError, RuntimeWarning, OSError,
            history.ShapelyError):
        form.issue("CAPTURE_NORMALIZATION_REPLAY_FAILED", item)


def _compare(form, observed, source, previous_captures, design, problems):
    try:
        path = history._pinned_capture_directory(source.archive, source.manifest_pin)
        capture = history._capture(path)
        if capture.loaded.manifest_sha256 != source.manifest_pin:
            raise history.CaptureProblem("PAD_SOURCE_MANIFEST_PIN_MISMATCH")
    except history.CaptureProblem as exc:
        code = str(exc)
        form.issue("G01_MANIFEST_PIN_MISMATCH" if code == "PAD_SOURCE_MANIFEST_PIN_MISMATCH" else code)
        return None

    begin = len(problems)
    for previous in previous_captures:
        history._independence(form, previous, capture)
        if tuple(layer.id for layer in previous.raw.layers) != tuple(layer.id for layer in capture.raw.layers):
            form.issue("CAPTURE_LAYER_IDENTITY_CONFLICT", "L1_layer_identity")
    previous_captures.append(capture)
    if capture.pcb_sha256 != observed["digest"]:
        form.issue("CAPTURE_PCB_BYTES_DIGEST_MISMATCH", forms.DIGEST)
    if capture.raw.editor_version != observed["editor"]:
        form.issue("CAPTURE_EDITOR_VERSION_MISMATCH", "editor_version")
    bound = len(problems) == begin

    begin = len(problems)
    route_ok = history._route(form, capture.raw, design)
    route_ok &= all(p.rsplit(" ", 1)[-1] in MEASURED_DIFFERENCES for p in problems[begin:])
    values = None
    if bound and route_ok:
        begin = len(problems)
        candidate = _raw_values(form, capture.raw, design)
        if len(problems) == begin:
            _verify_replay(form, capture, design)
            if len(problems) == begin:
                values = candidate
    if capture.snapshot is None:
        form.issue("CAPTURE_PARTIAL")
        if any(row.blocking and row.code == "UNKNOWN_PLANE" for row in capture.loaded.run.diagnostics.items):
            form.issue("UNKNOWN_PLANE")
    return values


def main(argv=None):
    inputs, show = _arguments(argv)
    try:
        design, keys = forms.frozen("B")
    except (OSError, ValueError, csv.Error):
        print("G01_HISTORY_BLOCKED: unreadable or changed bundled design/template.", file=sys.stderr)
        return 2
    slots = (segment["id"] for segment in design["segments"])
    fields = (*LENGTH_FIELDS, *(item for slot in slots for item in
                                (f"P_{slot}_width", f"N_{slot}_width", f"{slot}_gap")))
    problems, previous_captures, series = [], [], []
    pinned = _form_inputs(inputs, problems)
    if len(pinned) == len(inputs):
        observations = forms.check_b(pinned, problems, design, keys, inspect_missing_fill=True)
        preflight = tuple(problems)
        for (form, observed), source in zip(observations, inputs, strict=True):
            manual = _manual_values(form, fields, len(design["segments"]), preflight)
            if manual is None:
                continue
            raw = _compare(form, observed, source, previous_captures, design, problems)
            if observed["fill"] is None:
                form.issue("MANUAL_PLANE_OBSERVATION_MISSING", forms.FILL)
            if raw is not None:
                series.append((form, raw, manual))
    if len(series) != len(inputs):
        problems.append("B-history - G01_DELTAS_UNAVAILABLE")
    else:
        output = []
        for form, raw, manual in series:
            for item in fields:
                delta = raw[item] - manual[item]
                limit = forms.LENGTH_TOL_NM if item in LENGTH_FIELDS else WIDTH_GAP_LIMIT_NM
                state = "WITHIN_LIMIT"
                if abs(delta) > limit:
                    state = "OVER_LIMIT"
                    form.issue("G01_DELTA_OVER_LIMIT", item)
                if show:
                    output.append(f"G01_DELTA_NM {form.label} {item} raw_minus_manual={history._signed_nm(delta)}"
                                  f" limit_nm={limit} {state}")
        if output:
            print("\n".join(output))
    for problem in dict.fromkeys(problems):
        print(problem, file=sys.stderr)
    print(BLOCKED if problems else REVIEW, file=sys.stderr)
    return 2 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
