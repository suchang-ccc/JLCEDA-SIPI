"""D02: replay public A, verify a sealed rebuild offline, or opt into a headless fixture copy."""

import argparse
import csv
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, DecimalException, InvalidOperation, localcontext
from hashlib import sha256
from inspect import Parameter, signature
from io import BytesIO, StringIO
import json
from math import isfinite
import os
from pathlib import Path
import re
from runpy import run_path
import stat
import subprocess
import time

from jlceda_sipi.adapters.jlceda import Session, capture, discover
from jlceda_sipi.adapters.jlceda._project import decode, digest, documents, saved_state
from jlceda_sipi.contracts import (
    ContractError, RawBoard, Selection, dumps, loads, to_document, validate_normalization_dk,
)


B01 = "571cc3f2c61559a70a8125651961ddcf625d3c10"
NAME = "SIPI_A_Uniform"
UUID = "8549831a35e597f3"
PCB = f"pcb/{NAME}.epcb2"
INDEX = f"{NAME}.eprj3"
PUBLISHED = {
    INDEX: "8ed0ddafc647147b628c3b82e8b13821015c1e1b4fc43ce278a090562c404709",
    PCB: "7050016bff60bb08b6f359a6f0662d7b4e560a39bc9e5191611bca82b74d7937",
}
SELECTION_HASH = "8c79e4b553cff424b7411f8666870109b0077674b8d3055e80fdb4a85acb2999"
REVISION = "42b61c54b2b6760892add3cbd0a8673b6acfdcd4bd449ae3c24a741c58cbc7de"
ROOT = Path(__file__).resolve().parents[3]
CAPTURE_DIR = Path(__file__).resolve().parent
PUBLISHED_CAPTURE = {
    "raw.json": "b27aba4d79a3ee83056a1f2cf493f435e27368b7bfa8eaf8b5ee1bc317178aba",
    "capture.json": "db6fc3f5b43997f0772976a38300264a511de5782c3780dddba9e72dce64740b",
}
STABLE_STAGES = ("stable", "after_first", "after_second", "closed")
A_REBUILT_FORMAT = "d02-a-rebuilt-capture/1"
REBUILD_LIMITS = {INDEX: 64 * 1024, PCB: 1024 * 1024}
REBUILT_MANIFEST = "capture-rebuilt.json"
REBUILT_ARCHIVE_LIMITS = {
    REBUILT_MANIFEST: 64 * 1024, "raw.json": 256 * 1024, "copper-witness.json": 256 * 1024,
}
REBUILT_ARCHIVE_MAX_ENTRIES = 256  # per inspected directory, including ignored entries
REBUILT_META_FIELDS = {
    "format", "fixture_commit", "pcb_uuid", "relative_pcb", "selection_sha256", "editor_version",
    "revision", "input_sha256", "raw_sha256", "raw_file_sha256", "witness_file_sha256",
    "original_sha256", "source_sha256", "index_changed_on_activation", "layout_sha256", "fill_sha256",
    "pour_parent", "equal_reads", "strict_native_numbers", "manual_status", "plane_coverage",
}
# Byte hash of the PCB in the original cache-free kit generated at B01, not a receipt.
KIT_INITIAL_PCB = "1d0439afbef43449d7aba38545e8e0ef5eb898b434d8368a3ffd55a2d6fac745"
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
PCB_SAVE_MARKER = re.compile(r"1|[1-9][0-9]{12}")
LENGTH_TO_MM = {"mil": Decimal("0.0254"), "mm": Decimal(1)}
MAX_ERROR_MM = {key: Decimal("0.10") if key.endswith("LENGTH") else Decimal("0.01")
                for key in ("P_LENGTH", "N_LENGTH", "P_WIDTH", "N_WIDTH", "GAP")}
UNKNOWN_OBSERVATION = ("", "unknown", "未知")
EDITOR_COLUMNS = {"id", "unit", "design_nominal", "editor_observed", "raw_value", "raw_unit", "read_from"}
EDITOR_OBSERVATION_MAX_BYTES = 64 * 1024
EDITOR_PAD = re.compile(
    r"(J[12]\.[12])\s*\|\s*图元ID\s+([0-9a-f]{32})"
    r"(?:\s*\|\s*属性面板ID栏\s+[0-9a-fA-F]{4})?"
)
SVG_FILL_KEYS = {"FILL_X_MIN", "FILL_X_MAX", "FILL_Y_MIN", "FILL_Y_MAX"}
SVG_FILL_UNIT = "px(10mil)"
SVG_FILL_SCALE_MM = Decimal("0.254")
FILL_DISPLAY_HALF_STEP_MM = Decimal("0.00005")  # half a four-decimal display step, not G01
NATIVE_FILL_UNIT = "editor_internal_px_10mil"
NATIVE_FILL_SCALE_MM = Decimal("0.254")  # fixed A/4.1.128 comparison hypothesis, not a calibration
OBSERVATION_FORM = "manual-observation-v1.csv"
OBSERVATION_SEAL = "review-evidence/observation-seal.txt"
OBSERVATION_READINGS = "review-evidence/readings"
POUR_SEQUENCE_FIELDS = {"observed_at_local", "recorded_at_local", "session_id", "value"}
POUR_SEQUENCE_COPPER_FIELDS = {"pours", "pouredPrimitiveIds", "poured", "fillPrimitiveIds"}
# The order here is the claimed chronological order in the supported A receipt.
POUR_SEQUENCE_PROFILE = {
    "01-state": (None, {"layers", "stack", "counts", "lineIds", "pourIds", "poured",
                        "fillIds", "compIds", "padIds"}),
    "06-selection-pour-before": (None, {"requestedId", "selected", "selectionIds", "selectedParameters"}),
    "07-poured-after-rebuild-unsaved": ("after UI rebuild button; before save", POUR_SEQUENCE_COPPER_FIELDS),
    "08-after-save-verification": (
        "after explicit save, read-only verification; no repour, no resave",
        {"pouredCount", "pouredId", "pourId", "layer", "fillCount", "borderNet",
         "fillRecordFlags", "getCopperRegionId", "selection", "current"},
    ),
    "09-poured-after-save": ("after explicit save; read-only verification; no repour no resave",
                             POUR_SEQUENCE_COPPER_FIELDS),
}
POUR_SEQUENCE_CURRENT_FIELDS = {"documentType", "uuid", "tabId", "parentProjectUuid"}
POUR_SEQUENCE_STACK = (
    (3, "other", "TOP_SILK"), (7, "other", "TOP_PASTE_MASK"), (5, "other", "TOP_SOLDER_MASK"),
    (1, "copper", "TOP"), (361, "dielectric", "SUBSTRATE"), (2, "copper", "BOTTOM"),
    (6, "other", "BOT_SOLDER_MASK"), (8, "other", "BOT_PASTE_MASK"), (4, "other", "BOT_SILK"),
)
OBSERVATION_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
SEALED_FILES_HEADER = "[SEALED FILES]"
SEALED_SOURCES_HEADER = "[ASSOCIATED PROJECT FILES - hashes fixed at seal time; raw project not handed back]"
SEAL_ENTRY = re.compile(r"([0-9a-f]{64})  ([A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*)")
OBSERVED_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")
OBSERVED_DECIMAL_MAX_CHARS = 64

# Activate only the public document in a newly created headless copy. All
# subsequent data collection is through D01's fixed, read-only adapter.
SELECT_A = """
const {projectPath, uuid} = __CLI__.args;
if (!await eda.dmt_Project.waitForReady(projectPath, 12000)) return false;
const tab = await eda.dmt_EditorControl.openDocument(uuid);
if (!tab || !await eda.dmt_EditorControl.waitForDocumentReady(tab, 8000)) return false;
const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
return doc?.documentType === 3 && doc.uuid === uuid && doc.tabId === tab;
"""


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def public_file(relative, expected, *, offline=False):
    result = subprocess.run(
        ["git", *(["--no-lazy-fetch"] if offline else []), "show", f"{B01}:examples/boards/A/{relative}"], cwd=ROOT,
        capture_output=True, stdin=subprocess.DEVNULL, timeout=15,
    )
    require(not result.returncode and sha256(result.stdout).hexdigest() == expected,
            f"Missing or different B01 {relative}; obtain the pinned public commit")
    return result.stdout


def public_copy(directory):
    selection = loads(Selection, public_file("selection.v1.json", SELECTION_HASH))
    (directory / "pcb").mkdir(parents=True, exist_ok=False)
    for relative, expected in PUBLISHED.items():
        data = public_file(f"{NAME}/{relative}", expected)
        with (directory / relative).open("xb") as stream:
            stream.write(data)
    return directory / INDEX, selection


def hashes(index):
    return {name: sha256((index.parent / name).read_bytes()).hexdigest() for name in PUBLISHED}


def cli(*args):
    result = subprocess.run(["lceda-pro", *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=35)
    envelope = json.loads(result.stdout)
    if result.returncode or envelope.get("ok") is not True:
        if "notLoaded" in json.dumps(envelope.get("error")):
            raise BlockingIOError("Project still loading")
        raise ValueError(f"Editor {args[0]} failed")
    return envelope["value"]


def sessions():
    rows = cli("session", "list")
    if isinstance(rows, dict):
        rows = rows["sessions"]
    require(isinstance(rows, list), "Invalid session inventory")
    return rows


def session_id(row):
    return str(row.get("sessionId", row.get("id")) or "")


def owned_session(sid, index, previous):
    require(sid and sid not in previous, "Not a new session")
    matches = [row for row in sessions() if session_id(row) == sid]
    require(len(matches) == 1, "Missing or ambiguous new session")
    row, = matches
    require(row.get("origin") == "cli" and row.get("headless") is True and row.get("status") != "closed"
            and Path(row.get("projectPath") or row.get("path") or "").resolve() == index,
            "The session is not the isolated public A copy")


def activate_copy(sid, index, previous):
    for attempt in range(3):
        owned_session(sid, index, previous)
        try:
            ready = cli("invoke", "--session", sid, "--timeout", "25000", "--code", SELECT_A,
                        "--args", json.dumps({"projectPath": index.as_posix(), "uuid": UUID}))
        except BlockingIOError:
            ready = False
        if ready is True:
            return
        if attempt != 2:
            time.sleep(2)
    raise ValueError("The public A document did not become ready")


def selected_board(index):
    inventory = discover(index)
    require(len(inventory) == 1, "Expected exactly one public PCB")
    board, = inventory
    require((board.relative_path, board.document.uuid, board.document.title) == (PCB, UUID, NAME)
            and board.file_sha256 == PUBLISHED[PCB] and board.document.state_sha256 == REVISION,
            "Wrong PCB or modified public source")
    return board


def capture_twice(index, selection, sid, snapshots):
    board = selected_board(index)
    snapshots["stable"] = hashes(index)
    session = Session(sid, board, timeout_ms=30_000)
    samples = []
    for stage in ("after_first", "after_second"):
        samples.append(capture(session, selection))
        snapshots[stage] = hashes(index)
        require(snapshots[stage] == snapshots["stable"], "A source changed during capture")
    first, second = samples
    require(first == second and first.selection == selection and first.revision == board.document.state_sha256,
            "The two reads disagree or belong to a different PCB")
    return first


def rectangle(path):
    """Only the pinned A board's axis-aligned outline; not a general pour parser."""
    require(len(path) == 11 and path[2] == "L", "Unexpected A outline")
    xy = path[:2] + path[3:]
    points = list(zip(xy[::2], xy[1::2], strict=True))
    # Same serializer roundoff as B01 outline_rect. Never round measurements
    # for comparing physical dimensions against G01 limits.
    corners = [(round(a, 9), round(b, 9)) for a, b in points]
    require(corners[0] == corners[-1] and len(set(corners[:-1])) == 4
            and all((a == x) != (b == y) for (a, b), (x, y) in zip(corners, corners[1:])),
            "A outline is not a closed rectangle")
    x, y = zip(*points, strict=True)
    return [min(x), min(y), max(x), max(y)]


def source_bounds(index, raw):
    """Additional *disk* evidence, not filled polygons or a fresh-copper assertion."""
    require(raw.editor_version == "4.1.128", "Uncalibrated serializer version")
    board = selected_board(index)
    require(raw.revision == board.document.state_sha256, "Different PCB revision")
    state = saved_state(board)
    outline, = (value for (kind, _), value in state.items()
                if kind == "POLY" and value.get("polyType") == "BOARD_OUTLINE")
    pour, = raw.pours
    parent = state["POUR", pour.parent_id]
    require((str(parent["layerId"]), parent["netName"]) == (pour.layer, pour.net) == ("2", "GND"),
            "A reference does not match its parent")
    regions = state["POURED", json.dumps(["POURED", pour.parent_id], separators=(",", ":"))]["pourFill"]
    solid, = (part for part in regions if part["fill"] is True)
    require(solid["strokeWidth"] == 0, "Expected a solid fill, not strokes")
    return {
        "board_outline_mil": rectangle(outline["path"]),
        "pour_parent_id": pour.parent_id,
        "cache_exterior_native": rectangle(solid["path"][0]),
        "candidate_mm_per_cache_unit": 0.254,  # B01 observation only, not a general conversion
        "openings": len(solid["path"]) - 1, "excluded_strokes": len(regions) - 1,
    }


def measurements(raw, saved):
    """Public A only. Report wire/stack readings separately from the unverified cache."""
    require(raw.kind == "jlceda-cli" and raw.editor_version == "4.1.128" and raw.revision == REVISION,
            "Unsupported capture source or A revision")
    return a_measurements(raw, saved)


def a_measurements(raw, saved):
    """Projection for a caller that has already verified a fixed A capture."""
    require((raw.x_positive, raw.y_positive) == ("right", "up"), "Unexpected A axes")
    require(len(raw.lines) == 2 and len(raw.pads) == 4 and not raw.vias and not raw.arcs, "Unexpected A routing")
    require([(layer.id, layer.kind) for layer in raw.layers] == [
        ("5", "dielectric"), ("1", "copper"), ("361", "dielectric"), ("2", "copper"),
    ], "Unexpected A stack order")
    require(not validate_normalization_dk(raw, layer_indices=(0, 2)).blocking, "Missing dielectric Dk")
    require(all(layer.thickness is not None and layer.thickness > 0 for layer in raw.layers), "Missing thickness")
    require(len(raw.pours) == 1 and raw.pours[0].parent_id == saved["pour_parent_id"]
            and (raw.pours[0].layer, raw.pours[0].net) == ("2", "GND")
            and raw.pours[0].fill_status == "unknown" and not raw.pours[0].fills,
            "Wrong plane association or unsupported coverage claim")
    xy = LENGTH_TO_MM[raw.coordinates_unit]
    thickness = LENGTH_TO_MM[raw.stack_unit]

    def mm(value):
        return Decimal(str(value)) * xy

    fields = {"SIGNAL_LAYER": "L1", "REFERENCE_LAYER": "L2", "REFERENCE_NET": raw.pours[0].net}
    for name, layer in zip(("COAT", "L1_COPPER", "LOWER_DIELECTRIC", "L2_COPPER"), raw.layers, strict=True):
        fields[name] = Decimal(str(layer.thickness)) * thickness
    fields["ER"] = Decimal(str(raw.layers[2].er))
    lines = {line.net: line for line in raw.lines}
    pads = {pad.endpoint: pad for pad in raw.pads}
    sizes = set()
    for name, number, leg in (("P", 1, raw.selection.pair.p), ("N", 2, raw.selection.pair.n)):
        require((leg.net, leg.from_pad, leg.to_pad) == (f"TX_{name}", f"J1.{number}", f"J2.{number}"),
                "Wrong directed P/N selection")
        line = lines[leg.net]
        require(line.layer == "1" and line.end[0] > line.start[0] and line.start[1] == line.end[1],
                "Unexpected A line direction or layer")
        fields[f"{name}_NET"] = leg.net
        fields[f"{name}_LINES"] = Decimal(1)
        fields[f"{name}_LENGTH"] = mm(line.end[0]) - mm(line.start[0])
        fields[f"{name}_WIDTH"] = mm(line.width)
        for port, pad_name in (("TX", leg.from_pad), ("RX", leg.to_pad)):
            pad = pads[pad_name]
            require(pad.net == leg.net and pad.layers == ("1",) and len(pad.copper) == 1,
                    "Missing endpoint copper or wrong endpoint identity")
            fields[f"{name}_{port}_PAD"] = pad_name
            fields[f"{name}_{port}_X"], fields[f"{name}_{port}_Y"] = map(mm, pad.center)
            sizes.add(tuple(round(mm(max(axis)) - mm(min(axis)), 10)
                            for axis in zip(*pad.copper[0].outline, strict=True)))
    require(len(sizes) == 1, "Inconsistent A pads")
    fields["PAD_X"], fields["PAD_Y"] = sizes.pop()
    p, n = lines["TX_P"], lines["TX_N"]
    require(p.start[0] == n.start[0] and p.end[0] == n.end[0], "Misaligned A stations")
    pitch = mm(p.start[1]) - mm(n.start[1])
    half = (fields["P_WIDTH"] + fields["N_WIDTH"]) / 2
    require(pitch > half, "Wrong P/N side or nonpositive gap")
    fields.update(PITCH=pitch, GAP=pitch - half, PAIR_WIDTH=pitch + half)
    require(saved["candidate_mm_per_cache_unit"] == 0.254
            and saved["openings"] == 1 and saved["excluded_strokes"] == 4, "Unrecognized B01 cache evidence")
    for key in ("board_outline_mil", "cache_exterior_native"):
        box = saved[key]
        require(len(box) == 4 and all(type(v) in (int, float) and isfinite(v) for v in box)
                and box[0] < box[2] and box[1] < box[3], "Invalid B01 bounding box")
    x0, y0, x1, y1 = map(lambda value: Decimal(str(value)), saved["board_outline_mil"])
    fields.update(BOARD_X=(x1 - x0) * LENGTH_TO_MM["mil"], BOARD_Y=(y1 - y0) * LENGTH_TO_MM["mil"])
    scale = Decimal(str(saved["candidate_mm_per_cache_unit"]))
    for key, value in zip(("FILL_X_MIN", "FILL_Y_MIN", "FILL_X_MAX", "FILL_Y_MAX"),
                          saved["cache_exterior_native"], strict=True):
        fields[key] = Decimal(str(value)) * scale
    return fields


def a_input_digest(raw, *, revision=REVISION):
    """Reconstruct only fixed A's 4.1.128 projection, with its verified logical revision."""
    require((raw.kind, raw.editor_version, raw.revision) == ("jlceda-cli", "4.1.128", revision),
            "Unsupported capture source or A revision")
    document = to_document(raw)
    del document["input_sha256"]
    # K02 expands these fields, absent from the original projection of this A.
    for pad in document["pads"]:
        for polygon in pad["copper"]:
            if not polygon["holes"]:
                del polygon["holes"]
    for pour in document["pours"]:
        if not pour["outline"]:
            del pour["outline"]
    # At these positions the editor's JS transport uses JSON integer literals
    # for whole numbers; the contract materializes them as floats.
    for rows, fields in ((document["layers"], ("thickness", "er", "df")), (document["lines"], ("width",))):
        for row in rows:
            for field in fields:
                value = row[field]
                if isinstance(value, float) and value.is_integer():
                    row[field] = int(value)
    return digest(document)


def read_run(directory):
    # The committed evidence anchors both default replay and other A captures.
    reference = {name: (CAPTURE_DIR / name).read_bytes() for name in PUBLISHED_CAPTURE}
    require(all(sha256(blob).hexdigest() == PUBLISHED_CAPTURE[name] for name, blob in reference.items()),
            "Published A reference file digest mismatch")
    published = directory.resolve() == CAPTURE_DIR
    meta = decode(reference["capture.json"] if published else (directory / "capture.json").read_bytes())
    data = reference["raw.json"] if published else (directory / "raw.json").read_bytes()
    require(sha256(data).hexdigest() == meta["raw_file_sha256"], "RawBoard file digest mismatch")
    raw = loads(RawBoard, data)
    require((meta["fixture_commit"], meta["pcb_uuid"], meta["relative_pcb"], meta["selection_sha256"])
            == (B01, UUID, PCB, SELECTION_HASH), "Unexpected fixture or PCB")
    require((raw.editor_version, raw.input_sha256, raw.revision)
            == (meta["editor_version"], meta["input_sha256"], meta["revision"]), "Capture identity mismatch")
    require(SHA256_HEX.fullmatch(raw.board_id), "Invalid D01 board ID digest")
    require(a_input_digest(raw) == raw.input_sha256, "D01 input digest mismatch")
    if not published:
        pinned = loads(RawBoard, reference["raw.json"])
        # New copies have their own board ID and D01 input digest. The complete
        # projection, including four pad outlines and their trace IDs, must match.
        require(replace(raw, board_id=pinned.board_id, input_sha256=pinned.input_sha256) == pinned,
                "Pinned A projection mismatch")
        expected_saved = decode(reference["capture.json"])["saved_source"]
        require(digest(meta["saved_source"]) == digest(expected_saved), "Pinned A saved source mismatch")
    snapshots = meta["source_sha256"]
    require(isinstance(snapshots, dict) and set(snapshots) == {"unopened", *STABLE_STAGES},
            "Source hashes or repeated-read evidence disagree")
    stable = snapshots["stable"]
    require(snapshots["unopened"] == PUBLISHED and isinstance(stable, dict) and set(stable) == set(PUBLISHED)
            and stable[PCB] == PUBLISHED[PCB] and isinstance(stable[INDEX], str)
            and SHA256_HEX.fullmatch(stable[INDEX])
            and all(snapshots[k] == stable for k in STABLE_STAGES[1:])
            and type(meta["equal_reads"]) is int and meta["equal_reads"] == 2,
            "Source hashes or repeated-read evidence disagree")
    require((meta["manual_status"], meta["plane_coverage"]) == ("PENDING", "UNKNOWN"),
            "Unsupported acceptance claim")
    return raw, measurements(raw, meta["saved_source"])


def compare_form(fields, stream, *, editor_pad_ids=None):
    """Compare observed values; original values can only add cross-checks."""
    # These four limits describe where to inspect, not observed copper or a
    # substitute for the operator's account of the rebuild and actual fill.
    band = {"CHECK_X_MIN": 4, "CHECK_X_MAX": 66, "CHECK_Y_MIN": 4, "CHECK_Y_MAX": 6}
    expected = {**fields, **band, "FILL_CONTINUITY": "continuous"}
    units = {"ER": "ratio", "FILL_CONTINUITY": "state"}
    for suffix, unit in (("_NET", "net"), ("_PAD", "pad"), ("_LAYER", "layer"), ("_LINES", "count")):
        units.update({name: unit for name in expected if name.endswith(suffix)})
    editor = editor_pad_ids is not None
    rows = csv.DictReader(stream, strict=editor)
    require(rows.fieldnames and len(set(rows.fieldnames)) == len(rows.fieldnames)
            and {"id", "unit", "editor_observed"} <= set(rows.fieldnames), "Invalid observation header")
    if editor:
        require(set(rows.fieldnames) == EDITOR_COLUMNS, "Invalid B01 observation header")
    seen, pending, conflicts, differences = set(), [], [], {}
    readings, raw_mm, fill_display_differences = {}, {}, {}
    for row in rows:
        key = row["id"]
        require(key in expected and key not in seen and None not in row, "Invalid or duplicate observation ID")
        if editor:
            require(None not in row.values(), f"Truncated observation row: {key}")
        seen.add(key)
        require(row["unit"] == units.get(key, "mm"), f"Wrong observation unit: {key}")
        original = (row.get("raw_value") or "").strip()
        raw_unit = (row.get("raw_unit") or "").strip()
        has_original = original.lower() not in UNKNOWN_OBSERVATION
        svg_fill = editor and key in SVG_FILL_KEYS
        if svg_fill:
            require(raw_unit == SVG_FILL_UNIT or not (has_original or raw_unit), f"Wrong raw unit: {key}")
        elif editor:
            require(raw_unit != SVG_FILL_UNIT, f"Wrong raw unit: {key}")
        observed = (row["editor_observed"] or "").strip()
        if observed.lower() in UNKNOWN_OBSERVATION:
            pending.append(key)
            continue
        if isinstance(expected[key], str):
            if editor and key.endswith("_PAD"):
                match = EDITOR_PAD.fullmatch(observed)
                endpoint = expected[key]
                require(match and match.groups() == (endpoint, editor_pad_ids[endpoint]),
                        f"Editor pad identity mismatch: {key}")
                continue
            if observed != expected[key]:
                conflicts.append(key)
            continue
        try:
            reading = Decimal(observed)
        except InvalidOperation:
            raise ValueError(f"Invalid observation: {key}") from None
        require(reading.is_finite(), f"Invalid observation: {key}")
        readings[key] = reading
        if row["unit"] == "mm" and has_original:
            require(svg_fill or raw_unit in LENGTH_TO_MM, f"Wrong raw unit: {key}")
            try:
                value = Decimal(original)
            except InvalidOperation:
                raise ValueError(f"Invalid raw observation: {key}") from None
            require(value.is_finite(), f"Invalid raw observation: {key}")
            if svg_fill:
                # Row IDs name board extrema, not SVG extrema. Board Ymin is
                # SVG Ymax, and board Ymax is SVG Ymin (top-left SVG origin).
                converted = value * SVG_FILL_SCALE_MM
                if key.startswith("FILL_Y_"):
                    converted = fields["BOARD_Y"] - converted
                fill_delta = abs(reading - converted)
                fill_display_differences[key] = str(fill_delta)
                if fill_delta > FILL_DISPLAY_HALF_STEP_MM:
                    conflicts.append(f"raw:{key}")
            else:
                raw_mm[key] = value * LENGTH_TO_MM[raw_unit]
        elif svg_fill:
            pending.append(key)
        delta = abs(reading - expected[key])
        differences[key] = str(delta)
        if ((key in MAX_ERROR_MM and delta > MAX_ERROR_MM[key])
                or ((key.endswith("_LINES") or key in band) and delta != 0)
                or (svg_fill and delta > FILL_DISPLAY_HALF_STEP_MM)):
            conflicts.append(key)
    # The form's normalized mm coordinates use the board axes. Preserve raw
    # signed differences independently; never swap ports or nets to fix a sign.
    directions = (("P_RX_X", "P_TX_X"), ("N_RX_X", "N_TX_X"),
                  ("P_TX_Y", "N_TX_Y"), ("P_RX_Y", "N_RX_Y"))
    signed = {}
    for end, start in directions:
        label = f"{end}-{start}"
        if end in readings and start in readings and readings[end] <= readings[start]:
            conflicts.append(label)
        if end in raw_mm and start in raw_mm:
            delta = raw_mm[end] - raw_mm[start]
            signed[label] = str(delta)
            if delta <= 0:
                conflicts.append(f"raw:{label}")
    pending.extend(set(expected) - seen)
    result = {
        "status": "MISMATCH" if conflicts else "INCOMPLETE" if pending else "REVIEW_REQUIRED",
        "missing": sorted(pending), "conflicts": sorted(conflicts),
        "absolute_deltas_in_form_units": differences, "signed_raw_differences_mm": signed,
    }
    if editor:
        result.update(reason="EDITOR_OBSERVATION_IS_NOT_INDEPENDENT",
                      absolute_fill_display_raw_deltas_mm=fill_display_differences)
    return result


def check_local_path(path, path_error):
    """Reject links on local paths before resolving or opening any file."""
    require(".." not in path.parts and not (path.anchor and not path.is_absolute()), path_error)
    path = path.absolute()
    if os.name == "nt":
        from ctypes import windll
        from ntpath import isreserved

        # Reject UNC, device and reserved paths before filesystem access.
        require(re.fullmatch(r"[A-Za-z]:\\", path.anchor)
                and not any(isreserved(part) for part in path.parts[1:]), path_error)
        # Removable, fixed, optical and RAM disks are local; remote drives are not.
        require(windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 5, 6), path_error)
    for component in reversed((path, *path.parents)):
        info = component.lstat()
        require(not stat.S_ISLNK(info.st_mode) and not (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ), path_error)
    return path, info


def bounded_local_bytes(path, limit, label):
    path_error = f"{label} requires an unlinked local regular file"
    try:
        path, info = check_local_path(path, path_error)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, path_error)
        flags = (os.O_RDONLY | getattr(os, "O_BINARY", 0)
                 | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(os.open(path, flags), "rb", buffering=0) as stream:
            opened = os.fstat(stream.fileno())
            require(stat.S_ISREG(opened.st_mode) and opened.st_nlink == 1
                    and (opened.st_dev, opened.st_ino) == (info.st_dev, info.st_ino), path_error)
            data = stream.read(limit + 1)
    except OSError:
        raise ValueError(f"{label} file could not be read") from None
    unit_label = "Editor observation CSV" if label == "Editor observation" else label
    require(len(data) <= limit, f"{unit_label} exceeds {limit // 1024} KiB")
    require(len(data) == opened.st_size, f"{label} file size changed during read")
    return data


def read_editor_observation(path):
    """Read one bounded, regular local file before decoding or parsing CSV."""
    data = bounded_local_bytes(path, EDITOR_OBSERVATION_MAX_BYTES, "Editor observation")
    return StringIO(data.decode("utf-8-sig"), newline="")


def live_capture(directory):
    # Keep the isolated editor directory local; it may acquire private metadata.
    directory.mkdir(exist_ok=False)
    index, selection = public_copy(directory / NAME)
    snapshots = {"unopened": hashes(index)}
    require(snapshots["unopened"] == PUBLISHED, "Initial byte hashes differ")
    selected_board(index)
    previous = {session_id(row) for row in sessions()}
    opened = cli("open", "--headless", "true", "--path", index.as_posix())
    sid = session_id(opened)
    require(Path(opened["path"]).resolve() == index and opened["headless"] is True,
            "Unexpected project returned by open")
    owned_session(sid, index, previous)
    try:
        activate_copy(sid, index, previous)
        raw = capture_twice(index, selection, sid, snapshots)
        bounds = source_bounds(index, raw)
    finally:
        # Never close on path, ownership or identity ambiguity.
        owned_session(sid, index, previous)
        cli("session", "close", "--session", sid, "--destroy", "true")
    require(all(session_id(row) != sid or row.get("status") == "closed" for row in sessions()),
            "Could not confirm closure of the isolated session")
    snapshots["closed"] = hashes(index)
    require(snapshots["closed"] == snapshots["stable"], "Source changed at close")
    measurements(raw, bounds)
    raw_bytes = (dumps(raw) + "\n").encode("utf-8")
    require(loads(RawBoard, raw_bytes) == raw, "RawBoard round-trip failed")
    metadata = {
        "fixture_commit": B01, "pcb_uuid": UUID, "relative_pcb": PCB,
        "editor_version": raw.editor_version, "source_sha256": snapshots,
        "selection_sha256": SELECTION_HASH, "equal_reads": 2, "revision": raw.revision,
        "input_sha256": raw.input_sha256, "raw_file_sha256": sha256(raw_bytes).hexdigest(),
        "saved_source": bounds,
        "manual_status": "PENDING", "plane_coverage": "UNKNOWN",
    }
    with (directory / "raw.json").open("xb") as stream:
        stream.write(raw_bytes)
    with (directory / "capture.json").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(metadata, indent=2, allow_nan=False) + "\n")
    print(json.dumps(metadata, indent=2))


class RebuiltCaptureError(ValueError):
    """Only these fixed, local D02 messages may reach rebuilt capture stderr."""


def rebuilt_require(condition, reason):
    if not condition:
        raise RebuiltCaptureError(reason)


def rebuilt_dependencies():
    """Opt in without changing D02's old commands or silently using old D01."""
    verifier = ROOT / "tests/fixtures/board_a/verify_rebuild.py"
    try:
        from jlceda_sipi.adapters.jlceda import capture_with_copper, verify_copper_source
        from jlceda_sipi.contracts import copper
        b01 = run_path(str(verifier))
        check = signature(verify_copper_source, follow_wrapped=False)
        exact = check.parameters.get("require_exact_numbers")
        rebuilt_require(exact is not None and exact.kind is Parameter.KEYWORD_ONLY,
                        "Strict D01 copper-source verification is required")
        check.bind(b"", None, pcb_uuid=UUID, pcb_sha256="", raw_sha256="",
                   expected=None, require_exact_numbers=True)
        return b01, capture_with_copper, verify_copper_source, copper
    except (ImportError, OSError):
        pass
    raise RebuiltCaptureError("Use a checkout with the merged B01 verifier and strict D01 copper API")


def rebuilt_project_bytes(index):
    rebuilt_require(index.name == INDEX and index.parent.name == NAME,
                    "Select the explicit B01 index inside the named A project")
    try:
        # Check both paths before the directory scan; only the fixed files
        # are read, even if an unexpected additional candidate is present.
        resolved, _ = check_local_path(index, "Unsafe rebuilt A index")
        check_local_path(resolved.parent / PCB, "Unsafe rebuilt A PCB")
        rebuilt_require(list(resolved.parent.glob("*.eprj3")) == [resolved]
                        and list((resolved.parent / "pcb").glob("*.epcb2")) == [resolved.parent / PCB],
                        "Ambiguous rebuilt A index or PCB")
        return {key: bounded_local_bytes(resolved.parent / key, limit, "Rebuilt A source")
                for key, limit in REBUILD_LIMITS.items()}
    except RebuiltCaptureError:
        raise
    except (OSError, ValueError):
        pass
    raise RebuiltCaptureError("Rebuilt A requires bounded, unlinked local source files")


def byte_hashes(blobs):
    return {key: sha256(blob).hexdigest() for key, blob in blobs.items()}


def rebuilt_fingerprint(blobs, b01):
    """Bind B01's ticket-based fingerprint to D01's selected logical PCB."""
    index, pcb = blobs[INDEX], blobs[PCB]
    profile = decode(index.decode("utf-8-sig"))["profile"]
    save_marker = profile["pcbs"][UUID]["version"]
    rebuilt_require(type(save_marker) is str and PCB_SAVE_MARKER.fullmatch(save_marker)
                    and not any(profile.get(name) for name in (
                        "schematics", "sheets", "panels", "blockSymbols", "simSchematics", "simulations",
                    )), "Unsupported rebuilt A project profile")

    def check_head(kind, header, data, payload):
        if kind != "DOCHEAD":
            return
        # The editor may stamp the selected PCB's saved revision. Only this
        # document may carry the independently matching index marker.
        rebuilt_require(isinstance(data, dict), "Unsupported rebuilt A native document version")
        if (data.get("docType"), data.get("uuid")) == ("PCB", UUID):
            rebuilt_require(data.get("version") == save_marker,
                            "Rebuilt A PCB save marker differs between the index and PCB")
        else:
            rebuilt_require(data.get("version") == "1", "Unsupported rebuilt A native document version")

    states = {}
    docs = documents(BytesIO(pcb), "A PCB", state_records=states, observe=check_head)
    rebuilt_require(len(docs) == 1 and docs[0].uuid == UUID and docs[0].title == NAME
                    and not docs[0].layer_fill_ids, "Expected the single supported A PCB identity")
    _, live = b01["records"](pcb)
    atoms = {(kind, key): data for (scope, uid, kind, key), data in live.items()
             if (scope, uid) == ("PCB", UUID)}
    rebuilt_require(digest(sorted(atoms.items())) == digest(sorted(states[UUID].items())),
                    "B01 and D01 disagree about the saved PCB records")
    return b01["fingerprint"](index, pcb), docs[0].state_sha256


def require_rebuilt_match(candidate, reference):
    rebuilt_require(candidate["layout_sha256"] == reference["layout_sha256"],
                    "Rebuilt A board identity or layout differs from B01")
    rebuilt_require(candidate["fill_sha256"] == reference["fill_sha256"],
                    "Rebuilt A native cache shape differs from B01")


def rebuilt_projection(raw, witness, pinned, selection, revision):
    """Allow only the copy identity, derived revision/digest, and verified cache region IDs."""
    rebuilt_require(raw.selection == selection and raw.revision == revision
                    and SHA256_HEX.fullmatch(raw.board_id), "Rebuilt A capture identity mismatch")
    pour, = witness.pours
    rebuilt_require((pour.id, pour.parent_id, pour.layer, pour.net) ==
                    (pinned.pours[0].id, pinned.pours[0].parent_id, "2", "GND")
                    and len(pour.regions) == 5, "Rebuilt A cache parent or regions mismatch")

    def projection(value):
        # D01 and the exact source verifier bind every warning's region ID.
        # Normalize only these IDs for comparison with the old public capture;
        # the output always carries the new IDs and original diagnostic order.
        items = tuple(replace(item, primitive_ids=()) if item.code == "UNVERIFIED_FILL_GEOMETRY"
                      else item for item in value.diagnostics.items)
        return dumps(replace(value, board_id=pinned.board_id, input_sha256=pinned.input_sha256,
                             revision=pinned.revision, diagnostics=replace(value.diagnostics, items=items)),
                     indent=None)

    rebuilt_require(projection(raw) == projection(pinned), "Captured A projection differs from the fixed A")


def capture_rebuilt_twice(index, sid, previous, original, fingerprint, reference, selection,
                          pinned, snapshots, dependencies):
    b01, capture_with_copper, verify_source, copper = dependencies
    stable = rebuilt_project_bytes(index)
    snapshots["stable"] = byte_hashes(stable)
    rebuilt_require(stable[PCB] == original[PCB], "Rebuilt A PCB changed on open")
    stable_fingerprint, revision = rebuilt_fingerprint(stable, b01)
    require_rebuilt_match(stable_fingerprint, reference)
    rebuilt_require(revision == fingerprint[1], "Rebuilt A logical PCB revision changed on open")
    board, = discover(index)
    rebuilt_require((board.relative_path, board.document.uuid, board.document.title,
                     board.document.state_sha256, board.index_sha256, board.file_sha256)
                    == (PCB, UUID, NAME, revision, snapshots["stable"][INDEX], snapshots["stable"][PCB]),
                    "Discovery does not match the pinned rebuilt A PCB")
    session = Session(sid, board, timeout_ms=30_000)
    samples = []
    for stage in ("after_first", "after_second"):
        owned_session(sid, index, previous)
        raw, witness = capture_with_copper(session, selection)
        verified = verify_source(original[PCB], raw, pcb_uuid=UUID,
                                 pcb_sha256=snapshots["unopened"][PCB], raw_sha256=copper.raw_sha256(raw),
                                 expected=witness, require_exact_numbers=True)
        rebuilt_require(verified is witness, "Strict D01 did not verify the supplied rebuilt A witness")
        rebuilt_projection(raw, verified, pinned, selection, revision)
        snapshots[stage] = byte_hashes(rebuilt_project_bytes(index))
        rebuilt_require(snapshots[stage] == snapshots["stable"], "Rebuilt A copy changed during capture")
        samples.append((raw, verified, dumps(raw, indent=None), copper.dumps(verified, indent=None)))
    rebuilt_require(samples[0][2:] == samples[1][2:], "Rebuilt A capture or witness changed between reads")
    return samples[0][:2]


def close_rebuilt_session(sid, index, previous):
    # Refuse to close an ambiguous session even after a failed read.
    try:
        owned_session(sid, index, previous)
        cli("session", "close", "--session", sid, "--destroy", "true")
        return
    except (OSError, subprocess.SubprocessError, TypeError, ValueError, AttributeError, KeyError, RecursionError):
        pass
    raise RebuiltCaptureError("Could not safely close the isolated rebuilt A session") from None


def live_rebuilt(directory, source, pins):
    """Record two exact reads of a private working copy of the explicitly pinned public rebuild."""
    phase = "dependencies"
    try:
        rebuilt_require(set(pins) == set(REBUILD_LIMITS)
                        and all(type(pin) is str and SHA256_HEX.fullmatch(pin) for pin in pins.values()),
                        "Provide both independent 64-character lowercase SHA-256 pins")
        dependencies = rebuilt_dependencies()
        b01, _, verify_source, copper = dependencies
        phase = "source preflight"
        original = rebuilt_project_bytes(source)
        rebuilt_require(byte_hashes(original) == pins, "Rebuilt A source does not match the supplied pins")
        rebuilt_require(pins[PCB] not in (PUBLISHED[PCB], KIT_INITIAL_PCB),
                        "Rebuilt A PCB cannot be the published or initial B01 PCB")
        published = {key: public_file(f"{NAME}/{key}", value, offline=True) for key, value in PUBLISHED.items()}
        reference, _ = rebuilt_fingerprint(published, b01)
        fingerprint = rebuilt_fingerprint(original, b01)
        require_rebuilt_match(fingerprint[0], reference)
        pinned, _ = read_run(CAPTURE_DIR)
        selection = loads(Selection, public_file("selection.v1.json", SELECTION_HASH, offline=True))
        rebuilt_require(selection == pinned.selection, "Fixed B01 selection disagrees with the frozen capture")
        # Confirm the integrated strict API and fixed sample can be read before
        # opening the editor, and never take digest pins from the new sidecar.
        verify_source(published[PCB], pinned, pcb_uuid=UUID, pcb_sha256=PUBLISHED[PCB],
                      raw_sha256=copper.raw_sha256(pinned), require_exact_numbers=True)
        phase = "copy preparation"
        directory.mkdir(exist_ok=False)
        index = directory / NAME / INDEX
        (index.parent / "pcb").mkdir(parents=True, exist_ok=False)
        for key, blob in original.items():
            with (index.parent / key).open("xb") as stream:
                stream.write(blob)
        snapshots = {"unopened": byte_hashes(rebuilt_project_bytes(index))}
        rebuilt_require(snapshots["unopened"] == pins, "Initial rebuilt A copy differs from the pins")
        phase = "isolated session ownership"
        previous = {session_id(row) for row in sessions()}
        opened = cli("open", "--headless", "true", "--path", index.as_posix())
        sid = session_id(opened)
        rebuilt_require(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]*", sid)
                        and Path(opened["path"]).resolve() == index and opened["headless"] is True,
                        "The opened session is not the isolated rebuilt A copy")
        owned_session(sid, index, previous)
        try:
            phase = "isolated A activation"
            activate_copy(sid, index, previous)
            phase = "strict D01 capture and repeat comparison"
            raw, witness = capture_rebuilt_twice(index, sid, previous, original, fingerprint, reference,
                                                 selection, pinned, snapshots, dependencies)
        finally:
            close_rebuilt_session(sid, index, previous)
        phase = "post-close source comparison"
        rebuilt_require(all(session_id(row) != sid or row.get("status") == "closed" for row in sessions()),
                        "Could not confirm closure of the isolated rebuilt A session")
        snapshots["closed"] = byte_hashes(rebuilt_project_bytes(index))
        rebuilt_require(snapshots["closed"] == snapshots["stable"], "Rebuilt A copy changed at close")
        originals_after = byte_hashes(rebuilt_project_bytes(source))
        rebuilt_require(originals_after == pins, "Original rebuilt A files changed")
        phase = "local evidence write"
        raw_bytes = (dumps(raw) + "\n").encode("utf-8")
        witness_bytes = (copper.dumps(witness) + "\n").encode("utf-8")
        metadata = {
            "format": A_REBUILT_FORMAT, "fixture_commit": B01, "pcb_uuid": UUID, "relative_pcb": PCB,
            "selection_sha256": SELECTION_HASH, "editor_version": raw.editor_version, "revision": raw.revision,
            "input_sha256": raw.input_sha256, "raw_sha256": copper.raw_sha256(raw),
            "raw_file_sha256": sha256(raw_bytes).hexdigest(),
            "witness_file_sha256": sha256(witness_bytes).hexdigest(),
            "original_sha256": {"before": pins, "after": originals_after}, "source_sha256": snapshots,
            "index_changed_on_activation": snapshots["unopened"][INDEX] != snapshots["stable"][INDEX],
            "layout_sha256": fingerprint[0]["layout_sha256"], "fill_sha256": fingerprint[0]["fill_sha256"],
            "pour_parent": {"id": witness.pours[0].parent_id, "layer": "2", "net": "GND"},
            "equal_reads": 2, "strict_native_numbers": True, "manual_status": "PENDING",
            "plane_coverage": "UNKNOWN",
        }
        for name, data in (
            ("raw.json", raw_bytes), ("copper-witness.json", witness_bytes),
            (".capture-rebuilt.tmp", (json.dumps(metadata, indent=2, allow_nan=False) + "\n").encode("utf-8")),
        ):
            with (directory / name).open("xb") as stream:
                stream.write(data)
        (directory / ".capture-rebuilt.tmp").rename(directory / "capture-rebuilt.json")
        print(json.dumps({"status": "CAPTURE_RECORDED", "format": A_REBUILT_FORMAT,
                          "manual_status": "PENDING", "plane_coverage": "UNKNOWN"}))
        return
    except RebuiltCaptureError:
        raise
    except (ContractError, OSError, subprocess.SubprocessError, ValueError, TypeError,
            AttributeError, KeyError, IndexError, RecursionError):
        pass
    raise RebuiltCaptureError(f"Rebuilt A stopped at {phase}; no fallback") from None


def rebuilt_archive_roles(directory, required, *, unique_suffix=None, conflicting=()):
    """Use the actual directory spellings, even on a case-insensitive filesystem."""
    error = "Invalid or ambiguous rebuilt A archive roles"
    path, info = check_local_path(directory, error)
    rebuilt_require(stat.S_ISDIR(info.st_mode), error)
    names = []
    with os.scandir(path) as entries:
        for entry in entries:
            rebuilt_require(len(names) < REBUILT_ARCHIVE_MAX_ENTRIES, error)
            names.append(entry.name)
    for name in required:
        rebuilt_require([entry for entry in names if entry.casefold() == name.casefold()] == [name], error)
    rebuilt_require(not any(name.casefold() in conflicting for name in names), error)
    if unique_suffix is not None:
        candidates = [name for name in names if name.casefold().endswith(unique_suffix)]
        rebuilt_require(candidates == [required[0]], error)


def rebuilt_archive_metadata(meta, pins):
    def is_hash(value):
        return type(value) is str and SHA256_HEX.fullmatch(value) is not None

    rebuilt_require(type(meta) is dict and set(meta) == REBUILT_META_FIELDS,
                    "Invalid rebuilt A manifest fields")
    rebuilt_require(
        (meta["format"], meta["fixture_commit"], meta["pcb_uuid"], meta["relative_pcb"],
         meta["selection_sha256"], meta["editor_version"], meta["manual_status"], meta["plane_coverage"])
        == (A_REBUILT_FORMAT, B01, UUID, PCB, SELECTION_HASH, "4.1.128", "PENDING", "UNKNOWN")
        and meta["strict_native_numbers"] is True and type(meta["equal_reads"]) is int
        and meta["equal_reads"] == 2
        and all(is_hash(meta[key]) for key in ("revision", "input_sha256", "raw_sha256", "raw_file_sha256",
                                             "witness_file_sha256", "layout_sha256", "fill_sha256")),
        "Invalid rebuilt A manifest identity or state",
    )
    original, stages = meta["original_sha256"], meta["source_sha256"]
    rebuilt_require(type(original) is dict and tuple(original) == ("before", "after")
                    and original == {"before": pins, "after": pins},
                    "Recorded rebuilt A originals do not match the independent pins")
    rebuilt_require(type(stages) is dict and tuple(stages) == ("unopened", *STABLE_STAGES)
                    and all(type(stage) is dict and set(stage) == set(pins)
                            and all(is_hash(value) for value in stage.values()) for stage in stages.values()),
                    "Invalid rebuilt A source stages")
    stable = stages["stable"]
    rebuilt_require(stages["unopened"] == pins
                    and all(stage[PCB] == pins[PCB] for stage in stages.values())
                    and all(stages[key] == stable for key in STABLE_STAGES[1:])
                    and meta["index_changed_on_activation"] is (stable[INDEX] != pins[INDEX]),
                    "Inconsistent rebuilt A source stages or index change flag")


def read_verified_rebuilt(directory, manifest_pin, pins):
    """Check only sealed archive bytes and the fixed public A baseline; never invoke the editor."""
    phase = "manifest bytes"
    try:
        rebuilt_require(set(pins) == set(REBUILD_LIMITS)
                        and all(type(value) is str and SHA256_HEX.fullmatch(value)
                                for value in (manifest_pin, *pins.values())),
                        "Provide three independent 64-character lowercase SHA-256 pins")
        rebuilt_require(pins[PCB] not in (PUBLISHED[PCB], KIT_INITIAL_PCB),
                        "Rebuilt A PCB cannot be the published or initial B01 PCB")
        sealed = bounded_local_bytes(directory / REBUILT_MANIFEST, REBUILT_ARCHIVE_LIMITS[REBUILT_MANIFEST],
                                     "Rebuilt A manifest")
        rebuilt_require(sha256(sealed).hexdigest() == manifest_pin,
                        "Rebuilt A manifest does not match the independent pin")
        phase = "manifest structure"
        meta = decode(sealed.decode("utf-8"))
        rebuilt_archive_metadata(meta, pins)

        phase = "archive files"
        rebuilt_archive_roles(directory, (*REBUILT_ARCHIVE_LIMITS, NAME),
                              conflicting=(".capture-rebuilt.tmp", "capture.json"))
        project = directory / NAME
        rebuilt_archive_roles(project, (INDEX, "pcb"), unique_suffix=".eprj3")
        rebuilt_archive_roles(project / "pcb", (Path(PCB).name,), unique_suffix=".epcb2")
        project_bytes = {name: bounded_local_bytes(project / name, limit, "Rebuilt A working source")
                         for name, limit in REBUILD_LIMITS.items()}
        rebuilt_require(byte_hashes(project_bytes) == meta["source_sha256"]["closed"],
                        "Rebuilt A working copy does not match the recorded closed source")
        raw_bytes = bounded_local_bytes(directory / "raw.json", REBUILT_ARCHIVE_LIMITS["raw.json"],
                                        "Rebuilt A RawBoard")
        witness_bytes = bounded_local_bytes(directory / "copper-witness.json",
                                            REBUILT_ARCHIVE_LIMITS["copper-witness.json"], "Rebuilt A copper witness")
        rebuilt_require(sha256(raw_bytes).hexdigest() == meta["raw_file_sha256"]
                        and sha256(witness_bytes).hexdigest() == meta["witness_file_sha256"],
                        "Rebuilt A capture file digest mismatch")

        phase = "fixed B01 reference and D01 dependencies"
        b01, _, verify_source, copper = rebuilt_dependencies()
        published = {key: public_file(f"{NAME}/{key}", value, offline=True) for key, value in PUBLISHED.items()}
        reference, _ = rebuilt_fingerprint(published, b01)
        pinned, _ = read_run(CAPTURE_DIR)
        selection = loads(Selection, public_file("selection.v1.json", SELECTION_HASH, offline=True))
        rebuilt_require(selection == pinned.selection, "Fixed B01 selection disagrees with the frozen capture")
        phase = "working PCB fingerprint"
        candidate, revision = rebuilt_fingerprint(project_bytes, b01)
        require_rebuilt_match(candidate, reference)
        rebuilt_require(all(meta[key] == candidate[key] for key in ("layout_sha256", "fill_sha256")),
                        "Rebuilt A fingerprint does not match its manifest")

        phase = "RawBoard and copper witness content"
        raw = loads(RawBoard, raw_bytes)
        witness = copper.loads(witness_bytes)
        # Only the live writer's exact JSON serialization is admitted. In
        # particular, loads() alone could round a modified decimal token to the
        # original float before the native-source verifier ever sees it.
        rebuilt_require(raw_bytes == (dumps(raw) + "\n").encode("utf-8")
                        and witness_bytes == (copper.dumps(witness) + "\n").encode("utf-8"),
                        "Rebuilt A capture files are not in the writer's exact serialization")
        raw_sha = copper.raw_sha256(raw)
        rebuilt_require(raw.revision == revision == meta["revision"]
                        and (raw.editor_version, raw.input_sha256, raw_sha)
                        == (meta["editor_version"], meta["input_sha256"], meta["raw_sha256"]),
                        "Rebuilt A RawBoard digest or revision mismatch")
        pour, = witness.pours
        rebuilt_require(meta["pour_parent"] == {"id": pour.parent_id, "layer": pour.layer, "net": pour.net},
                        "Rebuilt A witness parent does not match its manifest")

        phase = "strict D01 witness verification"
        verified = verify_source(project_bytes[PCB], raw, pcb_uuid=UUID, pcb_sha256=pins[PCB], raw_sha256=raw_sha,
                                 expected=witness, require_exact_numbers=True)
        rebuilt_require(verified is witness, "Strict D01 did not verify the supplied rebuilt A witness")
        rebuilt_projection(raw, verified, pinned, selection, revision)
        rebuilt_require(a_input_digest(raw, revision=revision) == raw.input_sha256,
                        "Rebuilt A fixed projection input digest mismatch")
        return raw, verified, project_bytes[PCB]
    except RebuiltCaptureError:
        raise
    except (ContractError, OSError, subprocess.SubprocessError, ValueError, TypeError,
            AttributeError, KeyError, IndexError, ArithmeticError, RecursionError):
        raise RebuiltCaptureError(f"Rebuilt A verification stopped at {phase}; no fallback") from None


def observation_timestamp(value):
    error = "Invalid rebuilt pour sequence timestamp or timezone"
    rebuilt_require(type(value) is str and OBSERVATION_TIMESTAMP.fullmatch(value)
                    and not value.endswith("-00:00"), error)
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise RebuiltCaptureError(error) from None


def observation_seal(directory, seal_pin, pins, *, check_pour_sequence=False):
    data = bounded_local_bytes(directory / OBSERVATION_SEAL, 32 * 1024, "Rebuilt observation seal")
    rebuilt_require(sha256(data).hexdigest() == seal_pin,
                    "Rebuilt observation seal does not match the independent pin")
    lines = data.decode("utf-8-sig").splitlines()
    rebuilt_require(lines and lines[0] == "B01 OBSERVATION SEAL" and lines[-1] == "END OF SEAL"
                    and lines.count(SEALED_FILES_HEADER) == lines.count(SEALED_SOURCES_HEADER) == 1,
                    "Invalid rebuilt observation seal structure")
    start, end = lines.index(SEALED_FILES_HEADER), lines.index(SEALED_SOURCES_HEADER)
    rebuilt_require(start < end, "Invalid rebuilt observation seal sections")

    def entries(block):
        mapped = {}
        aliases = set()
        for line in filter(None, block):
            match = SEAL_ENTRY.fullmatch(line)
            rebuilt_require(match is not None, "Invalid rebuilt observation seal entry")
            digest_value, role = match.groups()
            folded = role.casefold()
            rebuilt_require(folded not in aliases, "Duplicate rebuilt observation seal role")
            aliases.add(folded)
            mapped[role] = digest_value
        return mapped

    files = entries(lines[start + 1:end])
    sources = entries(lines[end + 1:-1])
    header = [line for line in lines[1:start] if line.startswith("sealed_regular_files_count:")]
    rebuilt_require(header == [f"sealed_regular_files_count: {len(files)}"]
                    and 0 < len(files) <= REBUILT_ARCHIVE_MAX_ENTRIES
                    and OBSERVATION_SEAL.casefold() not in {role.casefold() for role in files},
                    "Invalid rebuilt observation sealed file inventory")
    rebuilt_require(sources == {f"{NAME}/{name}": value for name, value in pins.items()}
                    and not ({role.casefold() for role in files} & {role.casefold() for role in sources}),
                    "Rebuilt observation seal is not for the same saved index and PCB")
    sealed_at = None
    if check_pour_sequence:
        times = [line for line in lines[1:start]
                 if line.partition(":")[0].strip().casefold() == "sealed_at_local"]
        rebuilt_require(len(times) == 1 and times[0].startswith("sealed_at_local: "),
                        "Missing or ambiguous rebuilt pour sequence seal timestamp")
        sealed_at = observation_timestamp(times[0].removeprefix("sealed_at_local: "))
    return files, sealed_at


def exact_observed_native(observed, native):
    """Compare saved number types and exact decimal values before any unit conversion."""
    if type(native) is tuple:
        return (type(observed) is list and len(observed) == len(native)
                and all(exact_observed_native(a, b) for a, b in zip(observed, native)))
    if type(native) is float:
        expected = Decimal(str(native))
        return type(observed) is Decimal and observed == expected and observed.is_signed() == expected.is_signed()
    return type(observed) is type(native) and observed == native


def same_observation_json(left, right):
    """Exact decoded JSON values, including native number kinds and list order."""
    kind = type(left)
    if kind is not type(right):
        return False
    if kind is dict:
        return left.keys() == right.keys() and all(same_observation_json(left[k], right[k]) for k in left)
    if kind is list:
        return len(left) == len(right) and all(same_observation_json(a, b) for a, b in zip(left, right))
    if kind is Decimal:
        return left == right and left.is_signed() == right.is_signed()
    return left == right


def pour_sequence_role(sample, state, value_fields):
    """Check role labels and reject unexpected identity-bearing fields."""
    error = "Invalid rebuilt pour sequence role"
    required = POUR_SEQUENCE_FIELDS | ({"state"} if state is not None else set())
    rebuilt_require(type(sample) is dict and required <= sample.keys() <= required | {"method"}
                    and type(sample.get("method", "")) is str and sample.get("state") == state,
                    error)
    value = sample["value"]
    rebuilt_require(type(value) is dict and value.keys() <= value_fields, error)
    if "current" in value_fields:
        current = value.get("current")
        rebuilt_require(type(current) is dict and current.keys() <= POUR_SEQUENCE_CURRENT_FIELDS
                        and all(type(current.get(key)) is str and current[key].strip()
                                for key in ("tabId", "parentProjectUuid"))
                        and value.get("selection") == [], error)
    elif "pouredPrimitiveIds" in value_fields:
        rebuilt_require(type(value.get("poured")) is list, error)
    return value


def verify_cold_observation_layers(cold, stack_unit):
    """Bind recorded layer identity and order, not material or thickness readings."""
    error = "Rebuilt pour sequence cold layer or stack identity differs from fixed A"
    layers, stack = cold.get("layers"), cold.get("stack")
    rebuilt_require(type(layers) is list and type(stack) is dict and stack.get("unit") == stack_unit == "mil"
                    and all(type(row) is dict and type(row.get("id")) is int for row in layers), error)
    rebuilt_require(len({row["id"] for row in layers}) == len(layers), error)
    used_layers = sorted((row for row in layers if row["id"] in (1, 2) or row.get("name") in ("L1", "L2")),
                         key=lambda row: row["id"])
    rebuilt_require([(row["id"], row.get("name"), row.get("type")) for row in used_layers]
                    == [(1, "L1", "SIGNAL"), (2, "L2", "SIGNAL")], error)
    rows = stack.get("layers")
    rebuilt_require(type(rows) is list and len(rows) == len(POUR_SEQUENCE_STACK)
                    and all(type(row) is dict and type(row.get("layerId")) is int
                            and type(row.get("zIndex")) is int for row in rows)
                    and tuple((row["layerId"], row.get("kind"), row.get("layerType")) for row in rows) == POUR_SEQUENCE_STACK
                    and all(row.get("layerName") == f"L{row['layerId']}" for row in rows if row["layerId"] in (1, 2))
                    and all(before["zIndex"] < after["zIndex"] for before, after in zip(rows, rows[1:])), error)


def verify_pour_sequence(reading, seal_time, session, raw, pour, board_state):
    """Check a sealed B01 record sequence, without inferring an editor action."""
    values = []
    previous = None
    for role, (state, value_fields) in POUR_SEQUENCE_PROFILE.items():
        sample = reading(role)
        value = pour_sequence_role(sample, state, value_fields)
        rebuilt_require(sample["session_id"] == session, "Mixed rebuilt pour sequence sessions")
        observed = observation_timestamp(sample.get("observed_at_local"))
        recorded = observation_timestamp(sample.get("recorded_at_local"))
        rebuilt_require((previous is None or previous < observed) and observed <= recorded <= seal_time,
                        "Rebuilt pour sequence timestamps are out of order")
        previous = recorded
        values.append(value)
    cold, selected, unsaved, _, after = values

    def inventory(value, expected):
        return (type(value) is list and all(type(ident) is str for ident in value)
                and len(value) == len(expected) and set(value) == expected)

    identities = {
        "lineIds": {line.id for line in raw.lines},
        "compIds": {key for kind, key in board_state if kind == "COMPONENT"},
        "padIds": {pad.id for pad in raw.pads} | {key for kind, key in board_state if kind == "PAD"},
        "pourIds": {pour.parent_id},
    }
    expected_counts = {"lines": 2, "components": 2, "pads": 5, "pours": 1, "fills": 0, "poured": 0}
    rebuilt_require(same_observation_json(cold["counts"], expected_counts)
                    and cold["poured"] == cold["fillIds"] == []
                    and all(inventory(cold[key], ids) for key, ids in identities.items()),
                    "Rebuilt pour sequence cold inventory differs from the fixed unfilled A")
    verify_cold_observation_layers(cold, raw.stack_unit)

    border = board_state["POUR", pour.parent_id]
    item, = selected["selectedParameters"]
    polygon, = item["pathString"]
    saved_polygon, = border["path"]
    rebuilt_require(selected["selected"] is True and selected["selectionIds"] == [pour.parent_id]
                    and selected["requestedId"] == item["globalIndex"] == pour.parent_id
                    and item["pcbItemPrimitiveType"] == "Polygon" and item["type"] == "Copper Region"
                    and type(item["layerId"]) is int and str(item["layerId"]) == pour.layer
                    and item["net"] == pour.net and exact_observed_native(item["strokeWidth"], border["width"])
                    and type(polygon) is list and len(polygon) == 11
                    and all(type(v) in (int, Decimal) and v == round(v, 4) for v in polygon[:2] + polygon[3:])
                    and rectangle(polygon) == [round(Decimal(str(v)), 4) for v in rectangle(saved_polygon)],
                    "Rebuilt pour sequence does not show the selected saved A boundary")

    rebuilt_require(same_observation_json(unsaved, after),
                    "Rebuilt pour sequence saved and unsaved copper records differ")
    parent, = unsaved["pours"]
    rebuilt_require((parent["id"], parent["copperRegionId"], parent["net"], parent["name"],
                     parent["type"], parent["fillMethod"]) ==
                    (pour.parent_id, pour.id, pour.net, border["name"], "Pour", "solid")
                    and type(parent["layer"]) is int and str(parent["layer"]) == pour.layer
                    and parent["preserveSilos"] is False and type(parent["priority"]) is int
                    and parent["priority"] == border["order"]
                    and exact_observed_native(parent["lineWidth"], border["width"])
                    and same_observation_json(parent["borderPath"]["polygon"], polygon)
                    and unsaved["pouredPrimitiveIds"] == [pour.id] and unsaved["fillPrimitiveIds"] == [],
                    "Rebuilt pour sequence parent or region inventory differs from the saved capture")
    for fill in unsaved["poured"][0]["fills"]:
        strict_source = fill["strictSource"]
        # The display alias flattens single subpaths. Neither it nor the
        # display center is a physical interpretation of the native records.
        source = strict_source[0] if len(strict_source) == 1 else strict_source
        center = fill.get("center")
        rebuilt_require(same_observation_json(fill.get("source"), source)
                        and type(center) is dict and center.keys() == {"x", "y"}
                        and all(type(v) in (int, Decimal) for v in center.values()),
                        "Rebuilt pour sequence has incomplete or conflicting displayed copper")


def rebuilt_observation_fields(raw, witness, pcb_bytes, reading, *, sequence_seal_time=None):
    """Bind the sealed operator-side selections and all native regions to this capture."""
    after = reading("08-after-save-verification")
    session, saved = after["session_id"], after["value"]
    current = saved["current"]
    pour, = witness.pours
    rebuilt_require(type(session) is str and session.strip()
                    and type(current["documentType"]) is int and current["documentType"] == 3
                    and current["uuid"] == witness.pcb_uuid == UUID
                    and type(saved["layer"]) is int and str(saved["layer"]) == pour.layer
                    and (saved["pouredId"], saved["pourId"], saved["borderNet"]) ==
                    (pour.id, pour.parent_id, pour.net)
                    and saved["getCopperRegionId"] == pour.id
                    and type(saved["pouredCount"]) is int and saved["pouredCount"] == 1
                    and type(saved["fillCount"]) is int and saved["fillCount"] == len(pour.regions),
                    "Rebuilt observation does not match the selected saved PCB and reference layer")

    def same_session(role):
        sample = reading(role)
        rebuilt_require(sample["session_id"] == session, "Mixed rebuilt observation sessions")
        return sample["value"]

    active, = same_session("09-poured-after-save")["poured"]
    records = active["fills"]

    def same_flags(record, region):
        return (record["id"] == region.id and record["fill"] is region.fill
                and exact_observed_native(record["lineWidth"], region.strokeWidth))

    flags = saved["fillRecordFlags"]
    rebuilt_require((active["id"], active["pourPrimitiveId"]) == (pour.id, pour.parent_id)
                    and type(active["layer"]) is int and str(active["layer"]) == pour.layer
                    and type(records) is type(flags) is list and len(records) == len(flags) == len(pour.regions)
                    and all(same_flags(record, region) and same_flags(flag, region)
                            and exact_observed_native(record["strictSource"], region.path)
                            for record, flag, region in zip(records, flags, pour.regions)),
                    "Rebuilt observation native copper differs from the saved capture")

    def selection(role, ident, kind, layer):
        captured = same_session("06-selection-" + role)
        item, = captured["selectedParameters"]
        rebuilt_require(captured["selected"] is True and captured["selectionIds"] == [ident]
                        and captured["requestedId"] == item["globalIndex"] == ident
                        and item["pcbItemPrimitiveType"] == kind and type(item["layerId"]) is int
                        and str(item["layerId"]) == layer, "Rebuilt observation selection identity mismatch")
        return item

    def reading_matches(value, expected):
        return type(value) in (int, Decimal) and value == expected

    pads = {}
    lines = {line.net: line for line in raw.lines}
    by_endpoint = {pad.endpoint: pad for pad in raw.pads}
    for name, leg in (("P", raw.selection.pair.p), ("N", raw.selection.pair.n)):
        track = lines[leg.net]
        item = selection(name + "-line", track.id, "Track", track.layer)
        rebuilt_require(raw.coordinates_unit == "mil" and item["net"] == track.net
                        and reading_matches(item["width"], Decimal(str(track.width))),
                        "Rebuilt observation directed line readings mismatch")
        for side, point in (("start", track.start), ("end", track.end)):
            for axis, value in zip(("x", "y"), point, strict=True):
                target = round(Decimal(str(value)), 1)
                alias = side + axis.upper()
                rebuilt_require(reading_matches(item[side][axis], target)
                                and (alias not in item or reading_matches(item[alias], target)),
                                "Rebuilt observation directed line readings mismatch")
        for port, endpoint in (("TX", leg.from_pad), ("RX", leg.to_pad)):
            pad = by_endpoint[endpoint]
            item = selection(endpoint.replace(".", "-"), pad.id, "Pad", pad.layers[0])
            # This fixed A/4.1.128 instance ID concatenates the 16-character
            # component ID with the 16-character footprint pad ID.
            rebuilt_require(re.fullmatch(r"[0-9a-f]{32}", pad.id) and item.get("parentId") == pad.id[:16],
                            "Rebuilt observation pad parent identity mismatch")
            rebuilt_require(item["net"] == pad.net and item["num"] == endpoint.split(".")[1]
                            and all(reading_matches(item["center"][axis], Decimal(str(v)))
                                    for axis, v in zip(("x", "y"), pad.center, strict=True)),
                            "Rebuilt observation pad coordinates or network mismatch")
            pads[f"{name}_{port}_PAD"] = pad.id

    states = {}
    documents(BytesIO(pcb_bytes), "Rebuilt observation PCB", state_records=states)
    board_state = states[UUID]
    if sequence_seal_time is not None:
        verify_pour_sequence(reading, sequence_seal_time, session, raw, pour, board_state)
    (outline_id, outline), = ((key, item) for (kind, key), item in board_state.items()
                              if kind == "POLY" and item.get("polyType") == "BOARD_OUTLINE")
    outline_item = selection("board-outline", outline_id, "Polygon", str(outline["layerId"]))
    observed_outline, = outline_item["pathString"]
    rebuilt_require(type(observed_outline) is list and len(observed_outline) == 11
                    and all(type(v) in (int, Decimal) for v in observed_outline[:2] + observed_outline[3:]),
                    "Invalid rebuilt observation board outline coordinates")
    bounds = rectangle(outline["path"])
    rebuilt_require(rectangle(observed_outline) == [round(Decimal(str(v)), 4) for v in bounds],
                    "Rebuilt observation board outline differs from the saved PCB")
    solid, = (part for part in pour.regions if part.fill)
    rebuilt_require(solid.strokeWidth == 0, "Rebuilt observation requires the fixed A solid path")
    exterior = rectangle(list(solid.path[0]))
    fields = a_measurements(raw, {
        "pour_parent_id": pour.parent_id, "board_outline_mil": bounds, "cache_exterior_native": exterior,
        "candidate_mm_per_cache_unit": float(NATIVE_FILL_SCALE_MM), "openings": len(solid.path) - 1,
        "excluded_strokes": len(pour.regions) - 1,
    })
    native_extents = dict(zip(("FILL_X_MIN", "FILL_Y_MIN", "FILL_X_MAX", "FILL_Y_MAX"), exterior, strict=True))
    return fields, pads, native_extents


def rebuilt_number_delta(key, unit, value, native, raw_unit, target, native_extents):
    """Compare each available reading without inferring a missing raw unit."""
    if not raw_unit:
        native = None  # The caller has already checked any raw number's syntax.
    # Cover the entire span of two bounded decimal literals plus the unit
    # factor. The default context can erase a raw digit past the G01 limit.
    with localcontext(prec=2 * OBSERVED_DECIMAL_MAX_CHARS + 8):
        delta = None if value is None else abs(value - target)
        if key in native_extents or key.startswith("BOARD_"):
            if key in native_extents:
                # This observation profile can display path coordinates at
                # eight native decimal places without rounding the mm reading.
                exact = Decimal(str(native_extents[key]))
                expected_native = (exact, round(exact, 8))
                scale = NATIVE_FILL_SCALE_MM
            else:
                scale = LENGTH_TO_MM["mil"]
                expected_native = (round(target / scale, 4),)
            agrees = ((delta is None or delta <= FILL_DISPLAY_HALF_STEP_MM)
                      and (native is None or native in expected_native)
                      and (value is None or native is None
                           or abs(value - native * scale) <= FILL_DISPLAY_HALF_STEP_MM))
        else:
            converted = native * LENGTH_TO_MM[raw_unit] if native is not None and unit == "mm" else native
            if key.startswith(("P_TX_", "P_RX_", "N_TX_", "N_RX_")) or key in ("PAD_X", "PAD_Y"):
                # The fixed A projection exposes only a 0.1 mil grid for pads.
                step = LENGTH_TO_MM["mil"]
                agrees = all(v is None or round(v / step, 1) == target / step for v in (value, converted))
            else:
                tolerance = MAX_ERROR_MM.get(key, Decimal(0))
                agrees = ((delta is None or delta <= tolerance)
                          and (converted is None or abs(converted - target) <= tolerance)
                          and (value is None or converted is None or value == converted))
    return delta, agrees


def compare_rebuilt_form(text, fields, pads, native_extents):
    """Only this A observation format; not --manual or the legacy y-down SVG form."""
    scope = {"CHECK_X_MIN": 4, "CHECK_X_MAX": 66, "CHECK_Y_MIN": 4, "CHECK_Y_MAX": 6}
    expected = {**fields, **scope, "FILL_CONTINUITY": "continuous"}
    units = {"ER": "ratio", "FILL_CONTINUITY": "state"}
    for suffix, unit in (("_NET", "net"), ("_PAD", "pad"), ("_LAYER", "layer"), ("_LINES", "count")):
        units.update({key: unit for key in expected if key.endswith(suffix)})
    rows = csv.DictReader(StringIO(text, newline=""), strict=True)
    rebuilt_require(rows.fieldnames is not None and len(rows.fieldnames) == len(EDITOR_COLUMNS)
                    and set(rows.fieldnames) == EDITOR_COLUMNS, "Invalid rebuilt observation CSV header")
    seen, missing, mismatch, deltas = set(), set(), set(), {}

    def number(value):
        rebuilt_require(len(value) <= OBSERVED_DECIMAL_MAX_CHARS and OBSERVED_DECIMAL.fullmatch(value),
                        "Invalid rebuilt observation decimal")
        return Decimal(value)

    def reading_or_none(value):
        value = value.strip()
        return None if value.lower() in UNKNOWN_OBSERVATION else value

    for row in rows:
        key = row["id"]
        rebuilt_require(key in expected and key not in seen and None not in row and None not in row.values()
                        and row["unit"] == units.get(key, "mm") and not row["design_nominal"].strip(),
                        "Invalid rebuilt observation CSV row")
        seen.add(key)
        observed, original = (reading_or_none(row[k]) for k in ("editor_observed", "raw_value"))
        raw_unit = row["raw_unit"].strip()
        unit = row["unit"]
        if key in pads:
            raw_units = {"primitive_id"}
        elif key in native_extents:
            raw_units = {NATIVE_FILL_UNIT}
        elif unit in ("layer", "net"):
            raw_units = {"label"}
        elif key.startswith("BOARD_"):
            raw_units = {"mil"}
        else:
            raw_units = set(LENGTH_TO_MM) if unit == "mm" else {unit}
        rebuilt_require(not raw_unit or raw_unit in raw_units, "Unsupported rebuilt observation raw unit")
        if observed is None or original is None or not raw_unit or not row["read_from"].strip():
            missing.add(key)
        target = expected[key]
        if key in pads:
            rebuilt_require(observed in (None, target) and original in (None, pads[key]),
                            "Rebuilt observation CSV pad identity mismatch")
        elif isinstance(target, str):
            if observed not in (None, target) or original not in (None, target):
                mismatch.add(key)
        else:
            value, native = (None if item is None else number(item) for item in (observed, original))
            delta, agrees = rebuilt_number_delta(key, unit, value, native, raw_unit, target, native_extents)
            if delta is not None and key not in scope:
                deltas[key] = str(delta)
            if not agrees:
                mismatch.add(key)
    missing.update(expected.keys() - seen)
    return {
        "status": "MISMATCH" if mismatch else "INCOMPLETE" if missing else "REVIEW_REQUIRED",
        "reason": "EDITOR_OBSERVATION_IS_NOT_INDEPENDENT",
        "missing": sorted(missing), "conflicts": sorted(mismatch), "absolute_deltas_in_form_units": deltas,
        "fill_extents_basis": "A_NATIVE_X_RIGHT_Y_UP_CANDIDATE_ONLY",
        "return_band_basis": "SPECIFIED_SCOPE_NOT_A_MEASUREMENT", "fill_continuity": "NOT_EVALUATED",
    }


def review_rebuilt_observation(directory, seal_pin, pins, raw, witness, pcb_bytes, *, check_pour_sequence=False):
    """Consume only bounded, hash-checked roles; no arbitrary seal-listed file is read."""
    try:
        files, sealed_at = observation_seal(directory, seal_pin, pins, check_pour_sequence=check_pour_sequence)

        def read(role, limit):
            rebuilt_require(role in files, "Missing sealed rebuilt observation role")
            data = bounded_local_bytes(directory / role, limit, "Rebuilt observation evidence")
            rebuilt_require(sha256(data).hexdigest() == files[role], "Rebuilt observation file digest mismatch")
            return data.decode("utf-8-sig")

        readings = {}

        def reading(name):
            if name not in readings:
                limit = (256 if name == "01-state" and check_pour_sequence else 64) * 1024
                readings[name] = decode(read(f"{OBSERVATION_READINGS}/{name}.json", limit), exact_decimals=True)
            return readings[name]

        text = read(OBSERVATION_FORM, EDITOR_OBSERVATION_MAX_BYTES)
        fields, pads, native_extents = rebuilt_observation_fields(
            raw, witness, pcb_bytes, reading, sequence_seal_time=sealed_at,
        )
        return compare_rebuilt_form(text, fields, pads, native_extents)
    except RebuiltCaptureError:
        raise
    except (ContractError, OSError, csv.Error, ValueError, KeyError,
            TypeError, IndexError, AttributeError, ArithmeticError, RecursionError):
        raise RebuiltCaptureError("Invalid rebuilt observation evidence; no fallback") from None


def verify_rebuilt(directory, manifest_pin, pins, *, observation=None, check_pour_sequence=False):
    rebuilt_require(not check_pour_sequence or observation is not None,
                    "Use --check-pour-sequence with --verify-rebuilt and both observation options")
    raw, witness, pcb_bytes = read_verified_rebuilt(directory, manifest_pin, pins)
    report = {
        "status": "ARCHIVE_VERIFIED", "format": A_REBUILT_FORMAT,
        "manual_status": "PENDING", "plane_coverage": "UNKNOWN",
        "scale": "UNVERIFIED", "axes": "UNVERIFIED", "polarity": "UNVERIFIED", "freshness": "UNVERIFIED",
    }
    if observation is None:
        print(json.dumps(report))
        return
    observation_dir, seal_pin = observation
    comparison = review_rebuilt_observation(
        observation_dir, seal_pin, pins, raw, witness, pcb_bytes, check_pour_sequence=check_pour_sequence,
    )
    report.update(manual_comparison={"status": "NOT_PROVIDED"}, rebuilt_observation_comparison=comparison)
    if check_pour_sequence:
        report["rebuilt_pour_sequence"] = {
            "status": "RECORDS_CONSISTENT", "basis": "SEALED_OBSERVATIONS_AND_CAPTURE_ONLY",
        }
    print(json.dumps(report, allow_nan=False))
    if comparison["status"] != "REVIEW_REQUIRED":
        raise SystemExit(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__, exit_on_error=False)
    live = parser.add_mutually_exclusive_group()
    live.add_argument("--live", action="store_true", help="open a new headless A copy")
    live.add_argument("--live-rebuilt", action="store_true", help="capture a new headless copy of the pinned B01 rebuild")
    live.add_argument("--verify-rebuilt", type=Path, help="verify a sealed rebuilt A capture directory offline")
    parser.add_argument("--rebuild-project", type=Path, help="explicit local rebuilt B01 .eprj3")
    parser.add_argument("--rebuilt-index-sha256", help="independently verified rebuilt index SHA-256")
    parser.add_argument("--rebuilt-pcb-sha256", help="independently verified rebuilt PCB SHA-256")
    parser.add_argument("--capture-sha256", help="independent capture-rebuilt.json SHA-256 for --verify-rebuilt")
    parser.add_argument("--out", type=Path, help="new live directory directly under ignored out/")
    parser.add_argument("--run", type=Path, help="offline capture directory; default: published example")
    parser.add_argument("--manual", type=Path, help="local B01 CSV with independently observed values")
    parser.add_argument("--editor-observation", type=Path, help="local B01 CSV with auxiliary editor observations")
    parser.add_argument("--rebuilt-observation-dir", type=Path,
                        help="sealed auxiliary observation directory for --verify-rebuilt")
    parser.add_argument("--observation-seal-sha256", help="independently retained observation-seal.txt SHA-256")
    parser.add_argument("--check-pour-sequence", action="store_true",
                        help="also verify sealed pour-stage records; requires --verify-rebuilt and both observation options")
    try:
        args = parser.parse_args()
    except argparse.ArgumentError:
        parser.error("Invalid arguments (see --help)")
    observation = None
    if args.check_pour_sequence:
        rebuilt_require(args.verify_rebuilt is not None and args.rebuilt_observation_dir is not None
                        and args.observation_seal_sha256 is not None,
                        "Use --check-pour-sequence with --verify-rebuilt and both observation options")
    if args.rebuilt_observation_dir is not None or args.observation_seal_sha256 is not None:
        rebuilt_require(args.verify_rebuilt is not None and args.rebuilt_observation_dir is not None
                        and SHA256_HEX.fullmatch(args.observation_seal_sha256 or ""),
                        "Use both observation options with --verify-rebuilt and an independent lowercase SHA-256")
        observation = (args.rebuilt_observation_dir, args.observation_seal_sha256)
    if args.verify_rebuilt is not None:
        rebuilt_require(all(value is not None for value in (
            args.capture_sha256, args.rebuilt_index_sha256, args.rebuilt_pcb_sha256,
        )) and all(value is None for value in (
            args.rebuild_project, args.out, args.run, args.manual, args.editor_observation,
        )), "Use --verify-rebuilt with the three independent SHA-256 pins only")
        verify_rebuilt(args.verify_rebuilt, args.capture_sha256,
                       {INDEX: args.rebuilt_index_sha256, PCB: args.rebuilt_pcb_sha256}, observation=observation,
                       check_pour_sequence=args.check_pour_sequence)
        return
    require(args.capture_sha256 is None, "--capture-sha256 requires --verify-rebuilt")
    rebuild_options = (args.rebuild_project, args.rebuilt_index_sha256, args.rebuilt_pcb_sha256)
    if args.live_rebuilt:
        rebuilt_require(all(value is not None for value in rebuild_options) and args.out is not None
                        and not (args.run or args.manual or args.editor_observation),
                        "Use --live-rebuilt with --rebuild-project, both SHA-256 pins and a new --out only")
        path_error = "Use a new direct subdirectory of the local out/ folder"
        rebuilt_require(".." not in args.out.parts and not (args.out.anchor and not args.out.is_absolute()),
                        path_error)
        out = args.out.absolute()
        rebuilt_require(out.parent == ROOT / "out", path_error)
        # Check the existing repository ancestry before creating the shared
        # ignored out/ folder; check out/ itself before creating a child.
        try:
            check_local_path(ROOT, path_error)
            out.parent.mkdir(exist_ok=True)
            check_local_path(out.parent, path_error)
        except (OSError, ValueError):
            raise RebuiltCaptureError(path_error) from None
        live_rebuilt(out, args.rebuild_project,
                     {INDEX: args.rebuilt_index_sha256, PCB: args.rebuilt_pcb_sha256})
        return
    require(all(value is None for value in rebuild_options), "Rebuild options require --live-rebuilt")
    require(args.editor_observation is None or (not args.live and args.manual is None),
            "--editor-observation cannot be combined with --manual or --live")
    if not args.live:
        require(args.out is None, "Only --live accepts --out")
        raw, fields = read_run(args.run or CAPTURE_DIR)
        report = {"editor_version": raw.editor_version, "measurements_in_form_units": fields,
                  "fill_bounds_basis": "candidate only: 0.254 mm per native cache unit",
                  "plane_coverage": "UNKNOWN", "manual_comparison": {"status": "NOT_PROVIDED"}}
        if args.manual:
            with args.manual.open("r", encoding="utf-8-sig", newline="") as stream:
                report["manual_comparison"] = compare_form(fields, stream)
        if args.editor_observation:
            # Only the pinned A projection (or an equivalent verified replay)
            # can define this local CSV's 4.1.128 identities and coordinates.
            try:
                with read_editor_observation(args.editor_observation) as stream:
                    report["editor_observation_comparison"] = compare_form(
                        fields, stream, editor_pad_ids={pad.endpoint: pad.id for pad in raw.pads},
                    )
            except (UnicodeError, csv.Error, DecimalException):
                raise ValueError("Invalid editor observation CSV") from None
        print(json.dumps(report, indent=2, allow_nan=False, default=str))
        comparison = report.get("editor_observation_comparison", report["manual_comparison"])
        if comparison["status"] in ("INCOMPLETE", "MISMATCH"):
            raise SystemExit(2)
        return
    require(args.out is not None and not args.run and not args.manual, "Use --live --out out/NEW_NAME")
    out = args.out.resolve()
    require(out.parent == ROOT / "out", "Use a new direct subdirectory of the local out/ folder")
    out.parent.mkdir(exist_ok=True)
    live_capture(out)


if __name__ == "__main__":
    try:
        main()
    except ContractError as error:
        raise SystemExit("Capture rejected: " + ", ".join(d.code for d in error.diagnostics.items)) from None
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, KeyError, TypeError) as error:
        raise SystemExit(f"D02 stopped ({type(error).__name__}); no fallback session") from None
    except ValueError as error:
        raise SystemExit(f"D02 stopped: {error}") from None
