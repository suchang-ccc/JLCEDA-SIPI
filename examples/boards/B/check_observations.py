"""Read-only preflight of local B02 manual observations. Never signs off a board."""

import argparse
import csv
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import re
import sys


BOARDS = Path(__file__).resolve().parent.parent
FROZEN = {
    "B": ("fddd1aeb8a33001f6e8d60f748479397fab101c9290585fc047ed398a863e56c",
          "f21d6df5d501e6797c7437ccb86e9e5e27be3e89816a6701878d6e92e9530a89"),
    "C": ("3688af4069bdf5e051062611a523ee73260accaa901d028cbfe4284a70b11680",
          "ee2c3856cae75098299a24499b0f8e14e7cb99c8962ce3485fc12a5f27c0107e"),
}
HEADER = ["item", "editor_observed", "raw_value", "raw_unit", "evidence_or_missing_reason"]
B_CASES = ("B0", "Bwrong", "B1")
C_SPECIAL = {
    "C-no-room": ("width_cap_for_no_room",),
    "C-missing-thickness": ("dielectric_thickness_field_and_source",),
    "C-t-branch": ("branch_primitive_id_net_layer_and_ends", "branch_junction_coordinates"),
    "C-plane-slot": ("slot_parent_fill_id_and_net", "slot_hole_bounds_and_check_rectangle"),
}
C_CODES = {
    "C-no-room": "TOTAL_WIDTH_EXCEEDED",
    "C-missing-thickness": "MISSING_THICKNESS",
    "C-t-branch": "BRANCH",
    "C-plane-slot": "PLANE_GAP",
}
D1_THICKNESS = "D1_thickness_and_end_surfaces"
FILL = "L2_real_fill_ids_and_check_rectangle_coverage"
DIGEST = "source_sha256_before_read"
COORD_TOL_NM = 1_000
LENGTH_TOL_NM = 100_000
UNIT_NM = {"mm": 1_000_000, "mil": 25_400}
MAX_CSV = 256 * 1024
CSV_CELL = r'(?:[^,"\r\n]*|"(?:[^"]|"")*")'
CSV_LINE = re.compile(rf"{CSV_CELL}(?:,{CSV_CELL})*")
TOKEN = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
DECIMAL = re.compile(r"-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")
SHA256 = re.compile(r"[0-9a-fA-F]{64}")
POINTER = re.compile(r"(?:/(?:[^~/]|~[01])+)+")
INDEX = r"(?:0|[1-9][0-9]*)"


def frozen(board):
    directory = BOARDS / board
    design = (directory / "design.v1.json").read_bytes()
    template = (directory / "manual-observation.v1.csv").read_bytes()
    if tuple(sha256(data).hexdigest() for data in (design, template)) != FROZEN[board]:
        raise ValueError("frozen design or template changed")
    _, *rows = csv.reader(template.decode("utf-8").splitlines(), strict=True)
    return json.loads(design), [row[0] for row in rows]


def near(left, right, tolerance=COORD_TOL_NM):
    return all(abs(a - b) <= tolerance for a, b in zip(left, right, strict=True))


def parts(raw, unit, layout):
    """t token, h digest, p pointer, f ID-list, q exact length, c coord,
    l total length, d dimensionless decimal, n count, - text."""
    if any(kind in layout for kind in "qcl"):
        scale = UNIT_NM[unit]
    elif unit:
        raise ValueError("unexpected unit")
    else:
        scale = 1
    tokens = [raw] if layout == "-" else [token.strip() for token in raw.split(";")]
    result = []
    for token, kind in zip(tokens, layout, strict=True):
        if kind == "-":
            result.append(token)
        elif kind == "t" and TOKEN.fullmatch(token):
            result.append(token)
        elif kind == "h" and SHA256.fullmatch(token):
            result.append(token.lower())
        elif kind == "p" and POINTER.fullmatch(token):
            result.append(token)
        elif kind == "f":
            ids = token.split("|")
            if not all(TOKEN.fullmatch(identity) for identity in ids) or len(ids) != len(set(ids)):
                raise ValueError("invalid fill ID list")
            result.append(tuple(ids))
        elif kind in "qcld" and len(token) <= 32 and DECIMAL.fullmatch(token):
            result.append(Fraction(token) * (1 if kind == "d" else scale))
        elif kind == "n" and re.fullmatch(r"[1-9][0-9]{0,8}", token):
            result.append(int(token))
        else:
            raise ValueError("invalid value")
    return tuple(result)


@dataclass(frozen=True)
class Row:
    line: int
    state: str
    value: str
    unit: str
    evidence: str


class Form:
    def __init__(self, path, label, keys, problems):
        self.label = label
        self.rows = {}
        self.active = set()
        self.problems = problems
        self.data = None
        if str(path).startswith(("\\\\", "//")):
            self.issue("LOCAL_PATH_REQUIRED")
            return
        try:
            if not path.is_file():
                raise OSError
            with path.open("rb") as stream:
                data = stream.read(MAX_CSV + 1)
            if len(data) > MAX_CSV:
                self.issue("FILE_TOO_LARGE")
                return
            text = data.decode("utf-8-sig")
        except (OSError, UnicodeError, ValueError):
            self.issue("UNREADABLE_UTF8_FILE")
            return
        self.data = data
        for number, line in enumerate(text.removesuffix("\n").split("\n"), 1):
            line = line.removesuffix("\r")
            if not CSV_LINE.fullmatch(line) or not line.isprintable():
                self.issue("MALFORMED_CSV", line=number)
                if number == 1:
                    return
                continue
            try:
                entries = next(csv.reader([line], strict=True))
            except csv.Error:
                self.issue("MALFORMED_CSV", line=number)
                if number == 1:
                    return
                continue
            if number == 1:
                if entries != HEADER:
                    self.issue("HEADER_MISMATCH", line=number)
                    return
                continue
            item = entries[0] if entries and entries[0] in keys else None
            if len(entries) != len(HEADER):
                self.issue("COLUMN_COUNT", item, number)
            elif item is None:
                self.issue("UNEXPECTED_ITEM", line=number)
            elif item in self.rows:
                self.issue("DUPLICATE_ITEM", item, number)
            else:
                self.rows[item] = Row(number, *(value.strip() for value in entries[1:]))
        for item in keys:
            if item not in self.rows:
                self.issue("ITEM_MISSING", item)

    def issue(self, code, item=None, line=None):
        if line is None and item in self.rows:
            line = self.rows[item].line
        where = self.label + (f":{line}" if line is not None else "")
        self.problems.append(f"{where} {item or '-'} {code}")

    def states(self, *, na=(), expected_missing=()):
        for item, row in self.rows.items():
            if item in na:
                if row.state or row.value or row.unit or row.evidence:
                    self.issue("NOT_APPLICABLE_MUST_BE_BLANK", item)
            elif row.state == "missing":
                if row.value or row.unit:
                    self.issue("MISSING_WITH_VALUE", item)
                if not row.evidence:
                    self.issue("MISSING_REASON_REQUIRED", item)
                elif item not in expected_missing:
                    self.issue("REQUIRED_OBSERVATION_MISSING", item)
            elif not row.state:
                self.issue("UNFILLED", item)
            elif row.state != "observed":
                self.issue("INVALID_OBSERVATION_STATE", item)
            elif item in expected_missing:
                self.issue("EXPECTED_MISSING", item)
            else:
                if not row.evidence:
                    self.issue("EVIDENCE_REQUIRED", item)
                if not row.value:
                    self.issue("VALUE_REQUIRED", item)
                else:
                    self.active.add(item)

    def field(self, item, layout, *expected, unit=None):
        if item not in self.active:
            return None
        row = self.rows[item]
        try:
            if unit is not None and row.unit != unit:
                raise ValueError("unexpected unit for this field")
            actual = parts(row.value, row.unit, layout)
        except (ValueError, KeyError):
            self.issue("VALUE_OR_UNIT_FORMAT", item)
            return None
        if expected:
            for kind, value, target in zip(layout, actual, expected, strict=True):
                tolerance = {"c": COORD_TOL_NM, "l": LENGTH_TOL_NM}.get(kind)
                if target is not None and (
                    abs(value - target) > tolerance if tolerance is not None else value != target
                ):
                    self.issue("FROZEN_VALUE_CONFLICT", item)
                    break
        return actual


def first(record):
    return record[0] if record is not None else None


def unique(form, entries):
    seen = set()
    for item, value in entries:
        if value is not None:
            if value in seen:
                form.issue("REUSED_ID", item)
            seen.add(value)
    return seen


def check_board(form, design, case, geometry, *, d1_missing=False, slot=False, inspect_missing_fill=False):
    expected_missing = [D1_THICKNESS] if d1_missing else []
    if inspect_missing_fill and FILL in form.rows and form.rows[FILL].state == "missing":
        # The capture-history caller still blocks; allow it to inspect raw identity.
        expected_missing.append(FILL)
    form.states(expected_missing=expected_missing)
    get = form.field
    profile = design["profile"]
    revision = get("case_revision", "tt", case, None)
    identity = get("stable_project_and_pcb_identity", "tt")
    archive = first(get("local_archive_identity", "t"))
    editor = first(get("editor_version", "t"))
    get("time_and_environment", "-")
    before = first(get(DIGEST, "h"))
    after = first(get("source_sha256_after_read", "h"))
    if before and after and before != after:
        form.issue("SOURCE_CHANGED_DURING_READ", "source_sha256_after_read")

    axes = design["axes"]
    get("board_outline_and_axes", "ccccttt", *design["board_rect_nm"],
        axes["origin"], axes["x_positive"], axes["y_positive"])
    get("pad_size_xy", "cc", *design["pad_size_xy_nm"])
    l1 = get("L1_layer_identity", "tt", profile["signal_layer"], None)
    get("L1_copper_thickness", "q", profile["signal_copper_nm"])
    d1 = get(D1_THICKNESS, "ttttq", profile["dielectric_layer"], None,
             "L1-lower", "L2-inner", profile["dielectric_nm"])
    get("D1_Dk_and_source", "td", profile["dielectric_layer"], Fraction(str(profile["er"])))
    get("L1_coat_thickness_and_source", "q", profile["coat_nm"])
    l2 = get("L2_layer_identity_and_copper_thickness", "ttq", profile["reference_layer"],
             None, profile["reference_copper_nm"])
    unique(form, [(item, layer[1] if layer else None) for item, layer in (
        ("L1_layer_identity", l1), (D1_THICKNESS, d1), ("L2_layer_identity_and_copper_thickness", l2),
    )])
    ground_item = "L2_reference_net_and_ground_pad"
    ground = get(ground_item, "ttcc", profile["reference_net"], None,
                 *design["reference"]["ground_pad_center_nm"])
    fill = get(FILL, "tfcccc", "interrupted" if slot else "continuous", None,
               *design["reference"]["check_rect_nm"])

    ids = [(ground_item, ground[1] if ground else None)]
    traces = {}
    x = design["centerlines"]["x_breakpoints_nm"]
    middle = design["revisions"][geometry]
    for side in ("P", "N"):
        leg = design["centerlines"][side.lower()]
        y = leg["y_nm"]
        get(f"{side}_net", "t", leg["net"])
        pads = []
        for port, endpoint in (("from", x[0]), ("to", x[-1])):
            item = f"{side}_{port}_pad_id"
            pad = get(item, "tt", leg[f"{port}_pad"], None)
            ids.append((item, pad[1] if pad else None))
            center = f"{side}_{port}_pad_center"
            pads.append((center, get(center, "cc", endpoint, y)))
        path = []
        for pos, section in enumerate(design["segments"]):
            segment = section["id"]
            prefix = f"{side}_{segment}"
            line_item = f"{prefix}_primitive_id_and_endpoints"
            line = get(line_item, "tcccc", None, x[pos], y, x[pos + 1], y)
            ids.append((line_item, first(line)))
            path.append((line_item, line[1:] if line else None))
            traces[prefix] = line[1:] if line else None
            width = middle["s2_width_nm"] if segment == "s2" else design["fixed_width_nm"]
            get(f"{prefix}_width", "q", width)
            get(f"{prefix}_lock", "t", "locked" if section["locked"] else "unlocked")
        length_item = f"{side}_length_and_segment_count"
        length = get(length_item, "ln", x[-1] - x[0], len(path))
        points = [(key, point[:2] if point else None, point[2:] if point else None)
                  for key, point in path]
        starts = [(key, start) for key, start, _ in points] + [pads[1]]
        ends = [pads[0][1]] + [end for _, _, end in points]
        for (key, start), end in zip(starts, ends, strict=True):
            if start and end and not near(start, end):
                form.issue("PATH_ENDPOINT_CONFLICT", key)
        if length and all(start and end for _, start, end in points):
            dx = sum(end[0] - start[0] for _, start, end in points)
            if abs(length[0] - dx) > LENGTH_TOL_NM:
                form.issue("PATH_LENGTH_CONFLICT", length_item)
    for section in design["segments"]:
        segment = section["id"]
        gap_item = f"{segment}_gap"
        get(gap_item, "q", middle["s2_gap_nm"] if segment == "s2" else design["fixed_gap_nm"])
        p, n = traces[f"P_{segment}"], traces[f"N_{segment}"]
        if p and n and any(abs(p[i] - n[i] - design["center_distance_nm"]) > COORD_TOL_NM
                           for i in (1, 3)):
            form.issue("CENTER_DISTANCE_CONFLICT", gap_item)
    return {
        "revision": revision[1] if revision else None, "archive": archive, "identity": identity,
        "digest": before, "editor": editor, "ids": unique(form, ids), "fill": fill, "traces": traces,
    }


def check_distinct_revisions(base, other, form):
    if base["identity"] and other["identity"] and base["identity"] != other["identity"]:
        form.issue("BOARD_IDENTITY_CONFLICT", "stable_project_and_pcb_identity")
    for key, item in (("revision", "case_revision"), ("digest", DIGEST), ("archive", "local_archive_identity")):
        if base[key] and other[key] and base[key] == other[key]:
            form.issue("INDEPENDENT_REVISION_REQUIRED", item)


def check_b(paths, problems, design, keys, *, inspect_missing_fill=False):
    checked = []
    for case, path in zip(B_CASES, paths, strict=True):
        form = Form(path, case, keys, problems)
        observed = check_board(form, design, case, case, inspect_missing_fill=inspect_missing_fill)
        for _, previous in checked:
            check_distinct_revisions(previous, observed, form)
            if previous["editor"] and observed["editor"] and previous["editor"] != observed["editor"]:
                form.issue("EDITOR_VERSION_CONFLICT", "editor_version")
        checked.append((form, observed))
    return checked


def check_c(args, problems, design, keys_b, controls, keys_c):
    case = args.variant
    variant = controls["variants"][case]
    baseline = controls["baseline"]["revision"]
    base_form = Form(args.b0, "C-base", keys_b, problems)
    base = check_board(base_form, design, baseline, baseline)
    detail = Form(args.detail, "C-detail", keys_c, problems)
    detail.states(na=set().union(*C_SPECIAL.values()) - set(C_SPECIAL[case]))
    get = detail.field
    get("case_variant", "t", case)
    get("base_revision_and_source_digest", "th", baseline, base["digest"])
    change_item = "changed_input_and_provenance"
    change = get(change_item, "tt", variant["change"], None)
    allowed = {
        "C-no-room": ("limits-only",), "C-missing-thickness": ("native", "independent-input"),
        "C-t-branch": ("native",), "C-plane-slot": ("native",),
    }[case]
    if change and change[1] not in allowed:
        detail.issue("PROVENANCE_CONFLICT", change_item)
    same = case == "C-no-room" or (
        case == "C-missing-thickness" and change is not None and change[1] == "independent-input"
    )
    if same:
        common = base
        if args.common is not None:
            common_form = Form(args.common, "C-common", keys_b, problems)
            if common_form.data is not None and base_form.data is not None and common_form.data != base_form.data:
                common_form.issue("B0_TABLE_BYTES_REQUIRED")
    else:
        if args.common is None:
            problems.append("C-common - NATIVE_COMMON_TABLE_REQUIRED")
            return
        common_form = Form(args.common, "C-common", keys_b, problems)
        common = check_board(common_form, design, case, baseline, d1_missing=case == "C-missing-thickness",
                             slot=case == "C-plane-slot")
        check_distinct_revisions(base, common, common_form)

    get("whole_path_model_blocked_or_supported", "t", "supported" if case == "C-no-room" else "blocked")
    diagnostic_item = "diagnostic_code_and_field_path"
    diag = get(diagnostic_item, "ttp", variant["expected_decision"], C_CODES[case], None)
    if case == "C-no-room":
        cap = first(get("width_cap_for_no_room", "q", variant["max_total_width_nm"], unit="mm"))
        limits = design["limits"]
        if cap is not None and cap >= 2 * limits["min_width_nm"] + limits["min_gap_nm"]:
            detail.issue("NO_ROOM_NOT_PROVEN", "width_cap_for_no_room")
        pointer_pattern = r"/max_total_width_nm"
    elif case == "C-missing-thickness":
        item = "dielectric_thickness_field_and_source"
        absence = get(item, "tpt", variant["layer_id"], None, "absent")
        pointer_pattern = rf"/layers/{INDEX}/thickness"
        if absence and (not re.fullmatch(pointer_pattern, absence[1]) or (diag and diag[2] != absence[1])):
            detail.issue("THICKNESS_PATH_CONFLICT", item)
    elif case == "C-t-branch":
        branch = variant["branch"]
        item = "branch_primitive_id_net_layer_and_ends"
        record = get(item, "tttccccq", None, branch["net"], branch["layer"],
                     *branch["start_nm"], *branch["end_nm"], branch["width_nm"])
        joint_item = "branch_junction_coordinates"
        joint = get(joint_item, "cc", *branch["start_nm"])
        if record and record[0] in common["ids"]:
            detail.issue("REUSED_ID", item)
        p1, p2 = common["traces"]["P_s1"], common["traces"]["P_s2"]
        if joint and any(not near(joint, pt) for pt in (
            record[3:5] if record else None, p1[2:] if p1 else None, p2[:2] if p2 else None,
        ) if pt is not None):
            detail.issue("BRANCH_JUNCTION_CONFLICT", joint_item)
        pointer_pattern = rf"/lines/{INDEX}"
    else:  # C-plane-slot
        item = "slot_parent_fill_id_and_net"
        parent = get(item, "tt", None, design["profile"]["reference_net"])
        if parent and common["fill"] and parent[0] not in common["fill"][1]:
            detail.issue("SLOT_FILL_ID_CONFLICT", item)
        bounds = "slot_hole_bounds_and_check_rectangle"
        record = get(bounds, "cccccccc", *variant["hole_rect_nm"], *design["reference"]["check_rect_nm"])
        if record:
            x0, y0, x1, y1, cx0, cy0, cx1, cy1 = record
            fill_rect = common["fill"][2:] if common["fill"] else None
            p2 = common["traces"]["P_s2"]
            if not (cx0 < x0 < x1 < cx1 and y0 <= cy0 < cy1 <= y1
                    and (not p2 or p2[0] < x0 < x1 < p2[2])
                    and (not fill_rect or near(fill_rect, record[4:]))):
                detail.issue("SLOT_CHECK_RECT_CONFLICT", bounds)
        pointer_pattern = rf"/pours/{INDEX}/fills"
    if diag and not re.fullmatch(pointer_pattern, diag[2]):
        detail.issue("DIAGNOSTIC_PATH_CONFLICT", diagnostic_item)


class PrivateParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes arbitrary argument text, including paths.
        self.print_usage(sys.stderr)
        self.exit(2, "INVALID_ARGUMENTS: see --help.\n")


def main(argv=None):
    parser = PrivateParser(prog="check_observations.py", description=__doc__, allow_abbrev=False)
    command = parser.add_subparsers(dest="command", required=True)
    b = command.add_parser("b", help="Compare the three saved B revisions", allow_abbrev=False)
    c = command.add_parser("c", help="Check one C control against B0", allow_abbrev=False)
    c.add_argument("variant", choices=C_SPECIAL)
    for target in (b, c):
        target.add_argument("--b0", type=Path, required=True, help="Local B0 observations CSV")
    b.add_argument("--wrong", type=Path, required=True, help="Local Bwrong observations CSV")
    b.add_argument("--b1", type=Path, required=True, help="Local B1 observations CSV")
    c.add_argument("--common", type=Path, help="Required for a native C revision; otherwise reuse --b0 byte-for-byte")
    c.add_argument("--detail", type=Path, required=True, help="Local C-template CSV for this C variant")
    args = parser.parse_args(argv)
    try:
        design, keys_b = frozen("B")
        controls, keys_c = frozen("C")
    except (OSError, ValueError, csv.Error):
        print("PRECHECK_BLOCKED: unreadable or changed bundled design/template.", file=sys.stderr)
        return 2
    problems = []
    if args.command == "b":
        check_b((args.b0, args.wrong, args.b1), problems, design, keys_b)
    else:
        check_c(args, problems, design, keys_b, controls, keys_c)
    if problems:
        for problem in dict.fromkeys(problems):
            print(problem, file=sys.stderr)
        print("PRECHECK_BLOCKED: correct or independently investigate the listed fields.", file=sys.stderr)
        return 2
    print("REVIEW_REQUIRED: form checks only; no source, editor, or acceptance verification.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
