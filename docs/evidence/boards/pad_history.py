"""Explicit V03 offline pad-history TEST_DOUBLE; no board, editor or sign-off."""

import argparse
from contextlib import contextmanager
import csv
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
from os import fstat
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import NamedTuple


TEST_DOUBLE = "V03-B02-PAD-HISTORY-TEST_DOUBLE"
# B02 09976ad3a8eacce9ac98efb40d1ac6c327ff8bd4: pin every executed/read input.
_PINS = {
    "check_capture_history.py": "08ae30438df81df757ba4299ccb426a8afd9d1367200283cffcbb564ff2f3d8c",
    "check_observations.py": "d6f8fa9b7d38512940d548238a8a06b301509ab2b372880530c8b604683eb7d5",
    "design.v1.json": "fddd1aeb8a33001f6e8d60f748479397fab101c9290585fc047ed398a863e56c",
    "manual-observation.v1.csv": "f21d6df5d501e6797c7437ccb86e9e5e27be3e89816a6701878d6e92e9530a89",
}
_CASES = ("B0", "Bwrong", "B1")
_OPTIONS = ("b0", "wrong", "b1")
_PORTS = ("P_from", "P_to", "N_from", "N_to")
_PCB = "01f90a493a164c7fa7ea2e8135bb8a28"
_BOARD_FILE_TOKEN = "pcb/protocol-fixture-only.epcb2"  # Metadata only; no file by this name.
_EDITOR = "4.1.128"  # Archived wire profile only; no interaction with this editor.
_PART_IDS = ("fixture-tx-", "fixture-rx-")
_LAND_IDS = ("local-positive", "local-negative")
_NM_PER_MIL = 25_400
_API_MIL = ((196.9, 201.9), (2559.1, 201.9), (196.9, 191.9), (2559.1, 191.9))
# Independently chosen saved placement and local lands. The journal will have
# no route records from which a verifier could infer a pad center.
_LAND_MIL = ((-.005, 4.995), (.005, -5.005))
_PLACEMENT_MIL = {
    "B0": ((196.86, 196.86), (2559.06, 196.88)),
    "Bwrong": ((196.880001, 196.885), (2559.11, 196.915)),
    "B1": ((196.91, 196.905), (2559.065, 196.895)),
}
_MANUAL_OFFSETS_NM = {
    "B0": ((0, 0), (-3, 310), (625, -250), (377, 625)),
    "Bwrong": ((320, 500), (-220, -500), (-950, 900), (-800, -950)),
    "B1": ((800, -865), (330, 635), (750, -546), (Decimal("0.00001"), -254)),
}
# Legacy rejection fixture: observed center (mil), independently authored
# rectangle bounds (mil), and corresponding manual XY (mm); not trace endpoints.
_OFF_GRID_PADS = (
    ((196.851, 201.851), (187.011, 198.901, 206.691, 204.801), "5.0000154;5.1270154"),
    ((2559.055, 201.852), (2549.215, 198.902, 2568.895, 204.802), "64.999997;5.1270408"),
    ((196.852, 191.852), (187.012, 188.902, 206.692, 194.802), "5.0000408;4.8730408"),
    ((2559.054, 191.853), (2549.214, 188.903, 2568.894, 194.803), "64.9999716;4.8730662"),
)
_FILL = "L2_real_fill_ids_and_check_rectangle_coverage"
_BLOCKED = "CAPTURE_HISTORY_BLOCKED: no approval for analysis, comparison, or acceptance."
_B1_RAW_ONLY = "B1 - RAW_CORRESPONDENCE_ONLY: no analysis authorization."
_CHECK_TIMEOUT_S = 45


class PadHistoryError(ValueError):
    """A fixed, portable failure explanation; never forwards a local path or value."""

    def __init__(self, reason, *, located=False):
        super().__init__(reason)
        self.reason = reason
        self.located = located


def _failure(stage, category, scenario=None, detail=None):
    # Stage, scenario and any detail are verifier-owned constants, not input.
    scope = f"{stage}/{category}" + (f" [{scenario}]" if scenario else "")
    return PadHistoryError(f"{scope}: {detail}" if detail else scope, located=True)


@contextmanager
def _phase(stage, scenario=None, *, rejection=None):
    try:
        yield
    except PadHistoryError as failure:
        if failure.located or rejection is None:
            raise
        raise _failure(stage, rejection, scenario, failure.reason) from None
    except (Exception, KeyboardInterrupt) as error:
        # Classify without accessing the underlying message or other attributes.
        if isinstance(error, KeyboardInterrupt):
            category = "interrupted"
        elif isinstance(error, ImportError):
            category = "missing-dependency"
        elif isinstance(error, UnicodeDecodeError):
            category = "decode-failed"
        elif stage == "checker" and isinstance(error, subprocess.TimeoutExpired):
            category = f"timeout-{_CHECK_TIMEOUT_S}s"
        elif isinstance(error, OSError):
            category = "io-failed"
            if stage == "checker":
                category = ("start-failed" if isinstance(error, (FileNotFoundError, PermissionError))
                            else "start-or-io-failed")
        else:
            category = "operation-failed"
        raise _failure(stage, category, scenario) from None


def _report_failure(failure):
    print(f"{TEST_DOUBLE}: {failure.reason}", file=sys.stderr)


class _Archive(NamedTuple):
    form: Path
    run: Path
    journal: Path
    witness: Path
    form_sha: str
    manifest_sha: str
    pcb_sha: str
    revision: str


def _sha(data):
    return sha256(data).hexdigest()


def _json(value):
    return json.dumps(value, separators=(",", ":"))


def _fixture_sha(label):
    return _sha(f"{TEST_DOUBLE}:{label}".encode())


def _read_pins(directory):
    try:
        if str(directory).startswith(("\\\\", "//")):
            raise OSError
        directory = directory.resolve(strict=True)
        if str(directory).startswith(("\\\\", "//")) or not directory.is_dir():
            raise OSError
    except (OSError, RuntimeError, ValueError):
        raise PadHistoryError("expected an explicit local B02 review directory") from None
    data, mtimes = {}, {}
    for name, pin in _PINS.items():
        path = directory / name
        try:
            if path.resolve(strict=True) != path or not path.is_file():
                raise OSError
            with path.open("rb") as stream:
                content = stream.read(512 * 1024 + 1)
                mtime = fstat(stream.fileno()).st_mtime_ns
        except (OSError, RuntimeError, ValueError):
            raise PadHistoryError(f"{name}: cannot read pinned B02 input") from None
        if len(content) > 512 * 1024 or _sha(content) != pin:
            raise PadHistoryError(f"{name}: unexpected B02 input SHA-256")
        data[name] = content
        mtimes[name] = mtime
    return data, mtimes


def _saved_mil(case, i):
    xy = _PLACEMENT_MIL[case][i % 2]
    local = _LAND_MIL[i // 2]
    return tuple(Decimal(str(a)) + Decimal(str(b)) for a, b in zip(xy, local, strict=True))


def _manual_nm(design, case, i):
    lines = design["centerlines"]
    x = lines["x_breakpoints_nm"][-1 if i % 2 else 0]
    y = lines[_PORTS[i][0].lower()]["y_nm"]
    dx, dy = _MANUAL_OFFSETS_NM[case][i]
    return x + dx, y + dy


def _expected_output(design):
    # An exact decimal oracle on the authored fixture inputs, not a parser for or
    # copy of the witness, and not a result of B02/D01 or of routing geometry.
    def signed(delta):
        return f"{delta.normalize():+f}" if delta else "+0"

    def subtract(a, b):
        return "(" + ",".join(signed(x - y) for x, y in zip(a, b, strict=True)) + ")"

    output = []
    for case in _CASES:
        for i, port in enumerate(_PORTS):
            api = tuple(Decimal(str(value)) * _NM_PER_MIL for value in _API_MIL[i])
            saved = tuple(value * _NM_PER_MIL for value in _saved_mil(case, i))
            manual = _manual_nm(design, case, i)
            output.append(
                f"PAD_DELTA_NM {case} {port} api_minus_manual={subtract(api, manual)} "
                f"saved_minus_manual={subtract(saved, manual)} saved_minus_api={subtract(saved, api)}\n"
            )
    return "".join(output)


def _test_journal(case, tag=None):
    """Small D01 parser byte stream, lacking an index, a board outline and all routing/copper records."""
    records = []

    def add(kind, body, key=None):
        header = {"type": kind}
        if key is not None:
            header["id"] = key
        records.append(f"{_json(header)}||{_json(body)}|\n")

    def head(kind, uuid):
        add("DOCHEAD", dict(docType=kind, uuid=uuid, version="1"))

    def top_canvas():
        add("CANVAS", dict(unit="mm", originX=0, originY=0), "CANVAS")
        add("LAYER", dict(layerId=1, layerType="TOP", use=True), '["LAYER",1]')

    footprint, device = "fixture-footprint", "fixture-device"
    head("FOOTPRINT", footprint)
    top_canvas()
    add("META", dict(title=TEST_DOUBLE, source=""), "META")
    for i, (local, (dx, dy)) in enumerate(zip(_LAND_IDS, _LAND_MIL, strict=True), 1):
        add("PAD", dict(groupId=0, layerId=1, locked=False, zIndex=-1, netName="", num=str(i),
                        centerX=dx, centerY=dy, padAngle=0, hole=None, plated=False, padType="TEST",
                        defaultPad=dict(padType="RECT", width=19.685, height=5.905, radius=0),
                        specialPad=[], padOffsetX=0, padOffsetY=0, relativeAngle=0,
                        topSolderExpansion=None, bottomSolderExpansion=None, topPasteExpansion=None,
                        bottomPasteExpansion=None, connectMode=None, spokeSpace=None, spokeWidth=None,
                        spokeAngle=None, padLen=0, propagationDelay=0), local)
    head("DEVICE", device)
    add("META", dict(title=TEST_DOUBLE, source="", attributes={
        "Designator": "J?", "Footprint": footprint, "Add into BOM": "no", "Convert to PCB": "yes",
    }), "META")
    head("PCB", _PCB)
    top_canvas()
    add("META", dict(title=f"{TEST_DOUBLE}:{tag}" if tag else TEST_DOUBLE), "META")
    for net in ("TX_P", "TX_N"):
        add("NET", {}, _json(["NET", net]))
    for i, (owner, (x, y)) in enumerate(zip(_PART_IDS, _PLACEMENT_MIL[case], strict=True), 1):
        add("COMPONENT", dict(groupId=0, layerId=1, locked=False, zIndex=-1,
                              x=x, y=y, angle=0, footprintPrimitives=True,
                              attrs={"DeviceName": _json(dict(name=TEST_DOUBLE, source="", uuid=device))}), owner)
        for key, value in (("Designator", f"J{i}"), ("Device", device), ("Footprint", footprint)):
            add("ATTR", dict(parentId=owner, key=key, value=value, mirror=False), owner + key)
        for pin, (local, net) in enumerate(zip(_LAND_IDS, ("TX_P", "TX_N"), strict=True), 1):
            add("PAD_NET", dict(padNet=net, padLen=0, propagationDelay=0), _json(["PAD_NET", owner, str(pin), local]))
    return "".join(records).encode("utf-8")


def _mil(nm):
    return float(Fraction(nm, _NM_PER_MIL))


def _mm(nm):
    return f"{Decimal(nm).scaleb(-6):f}"


def _raw_and_form(design, case, revision, pcb_sha):
    """Use only a named protocol stand-in for the B02 observation and K04 capture inputs."""
    from jlceda_sipi.contracts import Diagnostics, Diagnostic, Pair, Polygon, PortLeg, RawBoard, RawLayer
    from jlceda_sipi.contracts import RawLine, RawPad, RawPour, Selection, Stage

    selection = Selection(Pair(PortLeg("TX_P", "J1.1", "J2.1"), PortLeg("TX_N", "J1.2", "J2.2")))
    xs = design["centerlines"]["x_breakpoints_nm"]
    values = {
        "case_revision": (f"{case};fixture-revision-{case}", ""),
        "local_archive_identity": (f"fixture-archive-{case}", ""),
        "stable_project_and_pcb_identity": ("fixture-project;fixture-pcb", ""),
        "editor_version": (_EDITOR, ""),
        "time_and_environment": (TEST_DOUBLE, ""),
        "source_sha256_before_read": (pcb_sha, ""),
        "source_sha256_after_read": (pcb_sha, ""),
        "board_outline_and_axes": ("0;0;70;10;board-lower-left;right;up", "mm"),
        "pad_size_xy": ("0.5;0.15", "mm"),
        "L1_layer_identity": ("L1;1", ""),
        "L1_copper_thickness": ("1.4", "mil"),
        "D1_thickness_and_end_surfaces": ("D1;361;L1-lower;L2-inner;4", "mil"),
        "D1_Dk_and_source": ("D1;3.4", ""),
        "L1_coat_thickness_and_source": ("0.02032", "mm"),
        "L2_layer_identity_and_copper_thickness": ("L2;2;1.4", "mil"),
        "L2_reference_net_and_ground_pad": ("GND;fixture-ground;2;2", "mm"),
    }
    pads, lines = [], []
    for leg_no, (side, leg) in enumerate((("P", selection.pair.p), ("N", selection.pair.n))):
        values[f"{side}_net"] = leg.net, ""
        for port_no, (direction, endpoint) in enumerate((("from", leg.from_pad), ("to", leg.to_pad))):
            i = 2 * leg_no + port_no
            x, y = _API_MIL[i]
            corners = ((x - 9.85, y - 2.95), (x + 9.85, y - 2.95), (x + 9.85, y + 2.95), (x - 9.85, y + 2.95))
            pad_id = _PART_IDS[port_no] + _LAND_IDS[leg_no]
            pads.append(RawPad(pad_id, endpoint, leg.net, ("1",), (x, y), (Polygon(corners),)))
            values[f"{side}_{direction}_pad_id"] = f"{endpoint};{pad_id}", ""
            values[f"{side}_{direction}_pad_center"] = ";".join(map(_mm, _manual_nm(design, case, i))), "mm"
        y_nm = design["centerlines"][side.lower()]["y_nm"]
        middle = design["revisions"][case]
        for k, (segment, xa, xb) in enumerate(zip(design["segments"], xs[:-1], xs[1:], strict=True)):
            slot, locked = segment["id"], segment["locked"]
            prefix = f"{side}_{slot}"
            trace = f"fixture-{case}-{prefix}"
            width = middle["s2_width_nm"] if k == 1 else design["fixed_width_nm"]
            gap = middle["s2_gap_nm"] if k == 1 else design["fixed_gap_nm"]
            a, b = (_mil(xa), _mil(y_nm)), (_mil(xb), _mil(y_nm))
            lines.append(RawLine(trace, leg.net, "1", *((b, a) if k == 1 or side == "N" else (a, b)),
                                 _mil(width), locked))
            values[f"{prefix}_primitive_id_and_endpoints"] = f"{trace};{_mm(xa)};{_mm(y_nm)};{_mm(xb)};{_mm(y_nm)}", "mm"
            values[f"{prefix}_width"] = _mm(width), "mm"
            values[f"{prefix}_lock"] = ("locked" if locked else "unlocked"), ""
            values[f"{slot}_gap"] = _mm(gap), "mm"
        values[f"{side}_length_and_segment_count"] = "60;3", "mm"
    raw = RawBoard(
        kind="jlceda-cli", board_id=_sha(_json(["fixture-project", _BOARD_FILE_TOKEN, _PCB]).encode()),
        revision=revision, editor_version=_EDITOR, input_sha256=_fixture_sha(f"projection-{case}"),
        coordinates_unit="mil", stack_unit="mil", x_positive="right", y_positive="up", selection=selection,
        layers=(RawLayer("1", "copper", 1.4), RawLayer("361", "dielectric", 4, er=3.4), RawLayer("2", "copper", 1.4)),
        pads=tuple(reversed(pads)), lines=tuple(reversed(lines)), arcs=(), vias=(),
        pours=(RawPour("fixture-pour", "fixture-pour-parent", "2", "GND", "unknown", ()),),
        diagnostics=Diagnostics((Diagnostic(Stage.CAPTURE, "UNKNOWN_PLANE", "/pours", TEST_DOUBLE, blocking=False),)),
    )
    return raw, values


def _write_form(path, template, values):
    header, *rows = list(csv.reader(template.decode("utf-8").splitlines()))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(header)
        for item, *_ in rows:
            state = ("missing", "", "") if item == _FILL else ("observed", *values[item])
            writer.writerow((item, *state, TEST_DOUBLE))


def _off_grid_b1(raw, values):
    """Model a legacy raw-only archive; do not invent a source for its centers."""
    from jlceda_sipi.contracts import Polygon

    pads = []
    for port, pad, (center, (x0, y0, x1, y1), manual) in zip(
        _PORTS, reversed(raw.pads), _OFF_GRID_PADS, strict=True,
    ):
        outline = Polygon(((x0, y0), (x1, y0), (x1, y1), (x0, y1)))
        pads.append(replace(pad, center=center, copper=(outline,)))
        values[f"{port}_pad_center"] = manual, "mm"
    values["pad_size_xy"] = "0.499872;0.14986", "mm"
    return replace(raw, pads=tuple(reversed(pads)))


def _archive(root, design, template, case, *, variant=None):
    from jlceda_sipi.adapters.jlceda._project import documents
    from jlceda_sipi.contracts import Diagnostics, RawBoard, Run, RunStatus, loads, pad_centers
    from jlceda_sipi.pipeline.analysis import inspect_pads, replay_normalization
    from jlceda_sipi.storage import RunWriter, load_run

    route_faults = ("incomplete-route", "wrong-width")
    if variant is not None and (case != "B1" or variant not in (*route_faults, "off-grid")):
        raise PadHistoryError("unexpected archived rejection variant")
    archive_name = f"{case}-{variant}" if variant else case
    directory = root / archive_name
    directory.mkdir()
    journal = directory / "journal-TEST_DOUBLE.bin"
    source = _test_journal(case, variant)
    pcb_sha = _sha(source)
    document, = documents(BytesIO(source), TEST_DOUBLE)
    if document.uuid != _PCB:
        raise PadHistoryError("fixture journal did not resolve to one fixed document")
    raw, values = _raw_and_form(design, case, document.state_sha256, pcb_sha)
    expected_blockers = (("UNKNOWN_PLANE", "/pours/0/fill_status"),) * 4
    if variant in route_faults:
        width = _mil(design["revisions"]["Bwrong"]["s2_width_nm"])
        raw = replace(raw, lines=tuple(
            replace(line, width=width) if line.id in ("fixture-B1-P_s2", "fixture-B1-N_s2") else line
            for line in raw.lines if variant != "incomplete-route" or line.id != "fixture-B1-P_s3"
        ))
        if variant == "incomplete-route":
            expected_blockers = (
                ("PAD_NOT_CONNECTED", "/pads/2/copper"), ("DANGLING", "/lines/3"),
                ("DISCONNECTED", "/selection/pair/p"),
                ("UNPAIRED", "/lines/2"), ("UNPAIRED", "/lines/1"), ("UNPAIRED", "/lines/0"),
            )
    elif variant == "off-grid":
        raw = _off_grid_b1(raw, values)
    if variant:
        raw = replace(raw, input_sha256=_fixture_sha(f"projection-{archive_name}"))
    source_path = directory / "manual-TEST_DOUBLE.csv"
    _write_form(source_path, template, values)
    hashes = dict(index_sha256=_fixture_sha("index"), board_sha256=pcb_sha)
    marker = dict(version="1.0", mode="live", board_uuid=_PCB, board_file=_BOARD_FILE_TOKEN,
                  **{key: getattr(raw, key) for key in ("board_id", "revision", "editor_version", "input_sha256")},
                  before=hashes, after=hashes)
    overrides = _json(dict(reference_net="GND", return_margin_m=.0005,
                           return_band_m=[.004, .004, .066, .006],
                           coat=dict(source=TEST_DOUBLE, thickness_m=.00002032))).encode()
    issues = replay_normalization(raw, overrides)
    if not isinstance(issues, Diagnostics) or tuple(
        (item.code, item.path) for item in issues.items if item.blocking
    ) != expected_blockers:
        raise PadHistoryError("K04 did not replay the expected normalization blockers")
    run = directory / "capture-TEST_DOUBLE"
    writer = RunWriter(run)
    for name, content in (("capture.json", marker), ("inputs/raw.json", raw), ("raw.json", raw),
                          ("inputs/selection.json", raw.selection)):
        writer.write_json(name, content)
    writer.write_bytes("inputs/overrides.json", overrides)
    writer.finish(Run(f"fixture-run-{archive_name}", RunStatus.PARTIAL, "selected-path", "0.1.0", (),
                      adapter_version="d01-read-v1", selection=raw.selection,
                      diagnostics=Diagnostics(tuple(dict.fromkeys((*raw.diagnostics.items, *issues.items))))))
    loaded = load_run(run, allow_incomplete=True)
    if loaded.run.status != RunStatus.PARTIAL or any(a.path == "snapshot.json" for a in loaded.run.artifacts):
        raise PadHistoryError("K03 did not retain a partial test archive without a snapshot")
    journal.write_bytes(source)
    witness_path = directory / "witness-TEST_DOUBLE.json"
    if variant != "off-grid":
        candidates = {_PART_IDS[i % 2] + _LAND_IDS[i // 2]: tuple(map(Fraction, _saved_mil(case, i)))
                      for i in range(len(_PORTS))}
        # The wire round-trip can normalize numeric types (e.g. 4 -> 4.0).
        # Claim against the exact domain view that B02 independently decodes.
        archived_raw = loads(RawBoard, loaded.read_bytes("raw.json"))
        witness = pad_centers.build(archived_raw, pcb_uuid=_PCB, pcb_sha256=pcb_sha, candidates_mil=candidates)
        witness_path.write_bytes(pad_centers.dumps(witness).encode("utf-8"))
        if variant in route_faults:
            # Make sure B02's route gate is what prevents disclosure, not a bad
            # manifest or source which would have blocked even the older checker.
            try:
                with BytesIO(source) as stream:
                    verified = inspect_pads(capture=run, manifest_sha256=loaded.manifest_sha256,
                                            pcb_input=stream, expected=witness_path)
            except (ImportError, OSError, UnicodeDecodeError):
                raise
            except Exception:
                raise PadHistoryError("route rejection variant failed real K04/D01 source verification") from None
            if pad_centers.loads(verified) != witness:
                raise PadHistoryError("route rejection variant has an unrelated pad binding failure")
    return _Archive(source_path, run, journal, witness_path, _sha(source_path.read_bytes()),
                    loaded.manifest_sha256, pcb_sha, raw.revision)


def _run(script, archives, *, show=False, binding=True, switch=None):
    args = ["--digest-scope", "pcb-bytes"]
    if show:
        args.append("--show-pad-deltas-nm")
    for i, (role, archive) in enumerate(zip(_OPTIONS, archives, strict=True)):
        if switch is not None and i == 2:
            archive = switch(archive)
        args.extend((f"--{role}-form", str(archive.form), f"--{role}-capture", str(archive.run)))
        if binding:
            args.extend((f"--{role}-pad-source", archive.form_sha, archive.manifest_sha,
                         str(archive.journal), str(archive.witness)))
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", str(script), *args],
        cwd=script.parent, stdin=subprocess.DEVNULL, capture_output=True, timeout=_CHECK_TIMEOUT_S, check=False,
    )
    # Keep Windows pipe readers in binary mode: decode here on the main thread
    # so a UTF-8 failure cannot escape through a reader thread's traceback.
    def decode(data):
        return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")

    result.stdout = decode(result.stdout)
    result.stderr = decode(result.stderr)
    return result


def _check_output(result, label, stdout, required):
    def mismatch(detail):
        return _failure("result-check", "mismatch", label, detail)

    if result.returncode != 2:
        raise mismatch("expected a blocked B02 invocation (2)")
    if result.stdout != stdout:
        raise mismatch("incorrect directed nm rows or output when redacted")
    lines = result.stderr.splitlines()
    required = {*required, _BLOCKED}
    if not lines or lines[-1] != _BLOCKED or not required <= set(lines):
        raise mismatch("expected B02 blocker missing")
    if len(lines) != len(set(lines)) or set(lines) - required:
        raise mismatch("unexpected or unredacted B02 diagnostics")


def _inventory(root):
    """Digest the local temporary tree and record mtimes, not read-access times."""
    state = {}
    for path in (root, *root.rglob("*")):
        if path.is_symlink() or path.is_junction():
            raise PadHistoryError("unexpected link inside the test-double tree")
        mtime = path.stat().st_mtime_ns
        if path.is_dir():
            digest = None
        elif path.is_file():
            digest = _sha(path.read_bytes())
        else:
            raise PadHistoryError("unexpected entry inside the test-double tree")
        state[path.relative_to(root).as_posix()] = mtime, digest
    return state


def _run_check(root, label, script, archives, *, stdout, required, **options):
    with _phase("inventory-before", label, rejection="invalid-entry"):
        before = _inventory(root)
    with _phase("checker", label):
        result = _run(script, archives, **options)
    with _phase("inventory-after", label, rejection="invalid-entry"):
        if _inventory(root) != before:
            raise _failure("inventory-after", "changed", label, "temporary input data or modification time changed")
    with _phase("result-check", label):
        _check_output(result, label, stdout, required)
        return dict(exit_code=result.returncode, delta_rows=len(result.stdout.splitlines()))


def _exercise(root, inputs):
    with _phase("dependencies"):
        from jlceda_sipi.adapters.jlceda._project import documents
        from jlceda_sipi.contracts import RawBoard, loads, pad_centers
        from jlceda_sipi.storage import load_run

    staged = root / "pinned-input" / "B"
    staged.mkdir(parents=True)
    for name, data in inputs.items():
        (staged / name).write_bytes(data)
    design = json.loads(inputs["design.v1.json"])
    template = inputs["manual-observation.v1.csv"]

    def archive(case, *, variant=None):
        label = f"{case}-{variant}" if variant else case
        with _phase("fixture-manifest", label, rejection="check-failed"):
            return _archive(root, design, template, case, variant=variant)

    archives = tuple(archive(case) for case in _CASES)
    if any(len({getattr(archive, attr) for archive in archives}) != len(_CASES)
           for attr in ("form_sha", "manifest_sha", "pcb_sha", "revision")):
        raise PadHistoryError("B0/Bwrong/B1 test archives must have independent pins and revisions")

    visible = _expected_output(design)
    # Only a temporary copy created by this script is passed to the reviewed B02 code.
    script = staged / "check_capture_history.py"
    fields = {row[0]: i for i, row in enumerate(csv.reader(template.decode("utf-8").splitlines()), 1)}

    def field_diag(case, field, code):
        return f"{case}:{fields[field]} {field} {code}"

    def partial_blockers(case, *, plane=True):
        return (
            f"{case} - CAPTURE_PARTIAL", *((f"{case} - UNKNOWN_PLANE",) if plane else ()),
            field_diag(case, _FILL, "MANUAL_PLANE_OBSERVATION_MISSING"),
        )

    def ordinary_blockers(cases):
        return tuple(
            field_diag(case, f"{port}_pad_center", "CAPTURE_PAD_CENTER_MISMATCH")
            for case in cases for port in _PORTS
        ) + tuple(line for case in cases for line in partial_blockers(case))

    blockers = ordinary_blockers(_CASES)
    # With the authored numbers, precisely these candidate rows exceed 1 µm
    # against at least one of the fixed references. Keep the gate in B02.
    saved_mismatches = (
        ("B0", ("P_from", "P_to", "N_from")),
        ("Bwrong", ("P_to", "N_from", "N_to")),
        ("B1", _PORTS),
    )
    saved_blockers = tuple(
        field_diag(case, f"{port}_pad_center", "CAPTURE_SAVED_PAD_CENTER_MISMATCH")
        for case, ports in saved_mismatches for port in ports
    )
    bad_pcb = field_diag("B1", "source_sha256_before_read", "PAD_SOURCE_PCB_BYTES_MISMATCH")
    checks = {}

    def run(label, *, stdout="", required, **kwargs):
        checks[label] = _run_check(root, label, script, archives, stdout=stdout, required=required, **kwargs)

    run("legacy-redacted", binding=False, required=blockers)
    for label, show, stdout in (("bound-redacted", False, ""), ("explicit-deltas", True, visible)):
        run(label, show=show, stdout=stdout, required=(*blockers, *saved_blockers))
    run("wrong-version", show=True, switch=lambda a: a._replace(journal=archives[1].journal),
        required=(*blockers, bad_pcb))
    run("wrong-manifest-pin", show=True, switch=lambda a: a._replace(manifest_sha="0" * 64),
        required=(*ordinary_blockers(_CASES[:2]), "B1 - PAD_SOURCE_MANIFEST_PIN_MISMATCH"))
    run("missing-witness", show=True, switch=lambda a: a._replace(witness=root / "missing-witness-TEST_DOUBLE.json"),
        required=(*blockers, "B1 - PAD_SOURCE_WITNESS_FILE_INVALID"))

    last = archives[-1]
    data = last.journal.read_bytes()
    changed = data.replace(b'"centerX":-0.005', b'"centerX":-0.004', 1)
    doc, = documents(BytesIO(changed), TEST_DOUBLE)
    if changed == data or _sha(changed) == last.pcb_sha or doc.state_sha256 != last.revision:
        raise PadHistoryError("PCB library-only replacement did not preserve the PCB logical revision")
    revised_journal = root / "changed-library-TEST_DOUBLE.bin"
    revised_journal.write_bytes(changed)
    run("changed-library-bytes", show=True, switch=lambda a: a._replace(journal=revised_journal),
        required=(*blockers, bad_pcb))

    revised_form = root / "changed-table-TEST_DOUBLE.csv"
    revised_form.write_bytes(last.form.read_bytes().replace(TEST_DOUBLE.encode(), b"edited note TEST_DOUBLE", 1))
    run("changed-form-bytes", show=True, switch=lambda a: a._replace(form=revised_form),
        required=("B1 - PAD_SOURCE_FORM_PIN_MISMATCH",))

    loaded = load_run(last.run, allow_incomplete=True)
    raw = loads(RawBoard, loaded.read_bytes("raw.json"))
    witness = pad_centers.loads(last.witness.read_bytes())
    pad = witness.pads[-1]
    altered = replace(pad, saved_center_mil=("2559.071", pad.saved_center_mil[1]))
    if altered == pad:
        raise PadHistoryError("in-cell witness mutation did not change its last pad")
    altered_witness = replace(witness, pads=(*witness.pads[:-1], altered))
    pad_centers.validate_binding(altered_witness, raw, pcb_uuid=_PCB, pcb_sha256=last.pcb_sha)
    changed_witness = root / "edited-grid-cell-TEST_DOUBLE.json"
    changed_witness.write_bytes(pad_centers.dumps(altered_witness).encode("utf-8"))
    run("in-cell-candidate-edit", show=True, switch=lambda a: a._replace(witness=changed_witness),
        required=(*blockers, "B1 - PAD_SOURCE_INSPECTION_FAILED", "B1 - INVALID_PAD_CENTER_SOURCE"))

    earlier = ordinary_blockers(_CASES[:2])
    incomplete = archive("B1", variant="incomplete-route")
    run("incomplete-route-resealed", show=True, switch=lambda _: incomplete,
        required=(*earlier, "B1 - CAPTURE_ROUTE_SHAPE_MISMATCH", *partial_blockers("B1", plane=False)))
    wrong_width = archive("B1", variant="wrong-width")
    run("six-line-wrong-width", show=True, switch=lambda _: wrong_width, required=(
        *blockers, field_diag("B1", "P_s2_width", "CAPTURE_WIDTH_MISMATCH"),
        field_diag("B1", "N_s2_width", "CAPTURE_WIDTH_MISMATCH"), field_diag("B1", "s2_gap", "CAPTURE_GAP_MISMATCH"),
    ))

    off_grid = archive("B1", variant="off-grid")
    raw_only_blockers = (*earlier, *partial_blockers("B1"))
    run("off-grid-missing-witness", show=True, switch=lambda _: off_grid,
        required=(*raw_only_blockers, "B1 - PAD_SOURCE_WITNESS_FILE_INVALID"))
    run("off-grid-legacy-notice", binding=False, switch=lambda _: off_grid,
        required=(*raw_only_blockers, _B1_RAW_ONLY))

    return dict(mode=TEST_DOUBLE, checks=checks, inputs_unchanged=True,
                verified_delta_stdout_sha256=_sha(visible.encode("ascii")))


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, f"{TEST_DOUBLE}: invalid arguments; see --help.\n")


def main(argv=None):
    parser = _Parser(prog="pad_history.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("--b-dir", type=Path, required=True, help="B02 fixed review archive's examples/boards/B")
    args = parser.parse_args(argv)
    try:
        with _phase("fixed-input-pin"):
            pinned = _read_pins(args.b_dir)
        with _phase("temp-create"):
            temporary = TemporaryDirectory(prefix=f"{TEST_DOUBLE}-")
        try:
            with _phase("fixture-manifest", rejection="check-failed"):
                summary = _exercise(Path(temporary.name), pinned[0])
        except PadHistoryError as failure:
            # Report the body first; cleanup must not hide this failure.
            _report_failure(failure)
            return 1
        finally:
            with _phase("temp-cleanup"):
                temporary.cleanup()
        with _phase("external-input-recheck", rejection="pin-rejected"):
            if _read_pins(args.b_dir) != pinned:
                raise _failure("external-input-recheck", "changed", detail="pinned B02 input modification time changed")
    except PadHistoryError as failure:
        _report_failure(failure)
        return 1
    print(json.dumps(summary, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
