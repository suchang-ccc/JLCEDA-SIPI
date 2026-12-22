"""V03 independent offline G01 TEST_DOUBLE; no board, editor or sign-off."""

import argparse
import csv
from dataclasses import replace
from decimal import Decimal, localcontext
from io import StringIO
import json
from ntpath import isreserved
from os import fstat, name as os_name
from pathlib import Path
from runpy import run_path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import NamedTuple


# -I does not add the script directory to the import path. Reuse the V03-only
# read-only inventory and fixed stage diagnostics, without changing the pad entry.
TEST_DOUBLE = "V03-B02-G01-HISTORY-TEST_DOUBLE"
try:
    _pad = SimpleNamespace(**run_path(str(Path(__file__).with_name("pad_history.py"))))
except (Exception, KeyboardInterrupt):
    if __name__ != "__main__":
        raise
    print(f"{TEST_DOUBLE}: dependencies/verifier-helper-unavailable", file=sys.stderr)
    raise SystemExit(1) from None
_failure, _phase, _sha = _pad._failure, _pad._phase, _pad._sha
_CHECKER = "check_g01_history.py"
# B02 d6177dda121e6cfc36ee3a75947108ca17476fe0: the previous four inputs are unchanged.
_PINS = {**_pad._PINS, _CHECKER: "ce4c63570c3923467b16b2cf9a92f01807096e0232d2ec64650adee4783f5899"}
_CASES = ("B0", "Bwrong", "B1")
_OPTIONS = ("b0", "wrong", "b1")
_PARTIAL = ("partial", "partial-agrees")
_FIELDS = (
    "P_length_and_segment_count", "N_length_and_segment_count",
    "P_s1_width", "N_s1_width", "s1_gap", "P_s2_width", "N_s2_width", "s2_gap",
    "P_s3_width", "N_s3_width", "s3_gap",
)
_PCB = "6cd750ad4617497fa2f496064c7327fb"
_BOARD_TOKEN = "pcb/g01-protocol-only.epcb2"  # Marker field, never a file.
_EDITOR = "4.1.128"  # Protocol version, not an editor invocation.
_FILL = "L2_real_fill_ids_and_check_rectangle_coverage"
_OVERRIDES = (
    b'{"reference_net":"GND","return_margin_m":0.0005,"return_band_m":[0.004,0.004,0.066,0.006],'
    b'"coat":{"source":"V03-B02-G01-HISTORY-TEST_DOUBLE","thickness_m":0.00002032}}'
)
_BLOCKED = "G01_HISTORY_BLOCKED: no approval for analysis, comparison, or acceptance."
_REVIEW = "REVIEW_REQUIRED: archived B0/Bwrong/B1 G01 correspondence only; not a site read or acceptance."
_UNAVAILABLE = "B-history - G01_DELTAS_UNAVAILABLE"
_INVALID_ARGUMENTS = "INVALID_ARGUMENTS: see --help."

# Authored raw geometry, in mm. Breakpoints are deliberately not all nominal.
# These literal observations do not read the design, manual table, or a snapshot.
_RAW_X = {
    "B0": ("5", "25.0005", "34.9995", "65"),
    "Bwrong": ("5.0003", "24.9998", "35.0004", "64.9998"),
    "B1": ("5", "25.0002", "34.9998", "65"),
}
_RAW_WIDTH = {
    "B0": ("0.127", "0.0762", "0.127"), "Bwrong": ("0.127", "0.1016", "0.127"),
    "B1": ("0.127", "0.127", "0.127"),
}
_RAW_Y = ("5.127", "4.873")

# Independently authored manual stand-in readings. Semicolon is the total-length
# and count field separator; m: explicitly selects mil rather than mm.
_MANUAL = {
    "B0": ("59.9;3", "60.099999999999;3", "0.117", "0.137000000001", "0.136999999999",
           "m:2.99999999", "0.076200000003", "0.1878", "m:5", "m:4.9", "0.127125"),
    "Bwrong": ("60.0997;3", "59.98231;3", "0.126875", "0.12825", "m:4.875",
               "m:4.4", "0.09234567890123", "0.1500001", "0.137", "0.117000000001", "m:5"),
    "B1": ("60.000000005;3", "59.899999999999;3", "0.116999999999", "0.128", "0.127000123456789",
           "m:5", "0.136999999999", "0.117", "0.1270254", "m:5.000005", "0.137000000007"),
}
# Agreement readings for the COMPLETE control and isolation of refusal causes.
# The manual-width-only variant misreads one width by 1 nm.
_AGREES = {
    "B0": ("60;3", "60;3", "m:5", "0.127", "0.127", "m:3", "0.0762", "0.1778", "m:5", "0.127", "0.127"),
    "Bwrong": ("60;3", "60;3", "m:5", "0.127", "0.127", "m:4", "0.1016", "0.1524", "m:5", "0.127", "0.127"),
    "B1": ("60;3", "60;3", "m:5", "0.127", "0.127", "m:5", "0.127", "0.127", "m:5", "0.127", "0.127"),
}


class _Archive(NamedTuple):
    form: Path
    form_sha: str
    run: Path
    manifest_sha: str
    revision: str
    pcb_sha: str
    projection_sha: str
    pcb: Path | None = None


def _read_pins(directory):
    def require_local(path):
        if str(path).startswith(("\\\\", "//")):
            raise _pad.PadHistoryError("expected an explicit local B02 review directory")
        if os_name == "nt":
            # A drive letter need not be local. Check before following links.
            from ctypes import windll
            if windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 5, 6):
                raise _pad.PadHistoryError("expected an explicit local B02 review directory")

    directory = directory.absolute()
    require_local(directory)
    if any(part == ".." or isreserved(part) for part in directory.parts[1:]):
        raise _pad.PadHistoryError("expected an explicit unlinked B02 review directory")
    for folder in (*reversed(directory.parents), directory):
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise _pad.PadHistoryError("expected an explicit unlinked B02 review directory")
    resolved = directory.resolve(strict=True)
    require_local(resolved)
    if resolved != directory:
        raise _pad.PadHistoryError("expected an explicit unlinked B02 review directory")
    data, mtimes = {}, {}
    for name, pin in _PINS.items():
        path = directory / name
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or not 0 < info.st_size <= 512 * 1024):
                raise OSError
            with path.open("rb") as stream:
                opened = fstat(stream.fileno())
                if (info.st_dev, info.st_ino) != (opened.st_dev, opened.st_ino):
                    raise OSError
                content = stream.read(512 * 1024 + 1)
                mtime = fstat(stream.fileno()).st_mtime_ns
            if len(content) != info.st_size or mtime != info.st_mtime_ns:
                raise OSError
        except (OSError, RuntimeError, ValueError):
            raise _pad.PadHistoryError(f"{name}: cannot read a stable pinned B02 input") from None
        if _sha(content) != pin:
            raise _pad.PadHistoryError(f"{name}: unexpected B02 input SHA-256")
        data[name], mtimes[name] = content, mtime
    return data, mtimes


def _readings(case, profile):
    source = _MANUAL if profile == "partial" else _AGREES
    for field, value in zip(_FIELDS, source[case], strict=True):
        if profile == "manual-width-only" and case == "B1" and field == "P_s2_width":
            value = "0.126999"
        yield field, (value[2:], "mil") if value.startswith("m:") else (value, "mm")


def _oracle(case, profile):
    """Return exact signed nm and independently apply the inclusive G01 limits."""
    with localcontext() as context:
        context.prec = 64
        x = tuple(map(Decimal, _RAW_X[case]))
        length = sum(b - a for a, b in zip(x[:-1], x[1:], strict=True))
        center_distance = Decimal(_RAW_Y[0]) - Decimal(_RAW_Y[1])
        widths = tuple(map(Decimal, _RAW_WIDTH[case]))
        observed = (length, length, *(v for w in widths for v in (w, w, center_distance - w)))
        result = []
        for i, (raw_mm, (field, (value, unit))) in enumerate(zip(observed, _readings(case, profile), strict=True)):
            scale = 25400 if unit == "mil" else 1000000
            delta = raw_mm * 1000000 - Decimal(value.split(";", 1)[0]) * scale
            limit = 100000 if i < 2 else 10000
            result.append((field, delta, limit, "WITHIN_LIMIT" if abs(delta) <= limit else "OVER_LIMIT"))
    return tuple(result)


def _expected_stdout(profile):
    def signed(value):
        text = f"{value:+f}" if value else "+0"
        return text.rstrip("0").rstrip(".") if "." in text else text

    return "".join(
        f"G01_DELTA_NM {case} {field} raw_minus_manual={signed(delta)} limit_nm={limit} {status}\n"
        for case in _CASES for field, delta, limit, status in _oracle(case, profile)
    )


def _fixture_sha(label):
    return _sha(f"{TEST_DOUBLE}:{label}".encode("ascii"))


def _line_id(case, side, i):
    return f"g01-{case}-{side}-line-{i + 1}"


def _raw(case, profile, variant, label):
    from jlceda_sipi.contracts import Pair, Polygon, PortLeg, RawBoard, RawLayer, RawLine, RawPad, RawPour, Selection

    selection = Selection(Pair(PortLeg("TX_P", "J1.1", "J2.1"), PortLeg("TX_N", "J1.2", "J2.2")))
    lines = []
    for leg_no, (side, net) in enumerate((("P", "TX_P"), ("N", "TX_N"))):
        y = 5.1275 if leg_no == 0 and variant == "wrong-raw-gap" else float(_RAW_Y[leg_no])
        x = tuple(map(float, _RAW_X[case]))
        for i, (a, b, width) in enumerate(zip(x[:-1], x[1:], _RAW_WIDTH[case], strict=True)):
            if (side, i) == ("P", 2) and variant == "missing-line":
                continue
            ends = ((a, y), (b, y))
            if (i + leg_no) % 2:
                ends = tuple(reversed(ends))  # Storage order is not traversal order.
            if i == 1 and variant == "wrong-width":
                width = "0.1016"
            lines.append(RawLine(_line_id(case, side, i), net, "1", *ends, float(width), i != 1))
    pads = []
    # Raw pad centers and copper rectangles are written independently of the line objects.
    for pad_id, endpoint, net, center, rect in (
        ("g01-tx-p", "J1.1", "TX_P", (5, 5.127), (4.75, 5.052, 5.25, 5.202)),
        ("g01-rx-p", "J2.1", "TX_P", (65, 5.127), (64.75, 5.052, 65.25, 5.202)),
        ("g01-tx-n", "J1.2", "TX_N", (5, 4.873), (4.75, 4.798, 5.25, 4.948)),
        ("g01-rx-n", "J2.2", "TX_N", (65, 4.873), (64.75, 4.798, 65.25, 4.948)),
    ):
        if variant == "raw-center-offset" and pad_id == "g01-tx-p":
            center, rect = (5.0012, 5.127), (4.7512, 5.052, 5.2512, 5.202)
        x0, y0, x1, y1 = rect
        pads.append(RawPad(pad_id, endpoint, net, ("1",), center, (Polygon(((x0, y0), (x1, y0), (x1, y1), (x0, y1))),)))
    if variant == "reversed-ports":
        selection = Selection(Pair(PortLeg("TX_P", "J2.1", "J1.1"), PortLeg("TX_N", "J2.2", "J1.2")))
    fill = (
        RawPour("g01-test-fill", "g01-test-parent", "2", "GND", "known",
                (Polygon(((0.5, 0.5), (69.5, 0.5), (69.5, 9.5), (0.5, 9.5))),))
        if profile not in _PARTIAL else RawPour("g01-test-fill", "g01-test-parent", "2", "GND", "unknown", ())
    )
    reference_thickness = {"missing-reference-thickness": None, "zero-reference-thickness": 0}.get(variant, 1.4)
    return RawBoard(
        kind="jlceda-cli", board_id=_fixture_sha("different-board" if variant == "changed-board" else "same-board"),
        revision=_fixture_sha("Bwrong-partial-agrees:revision" if variant == "reused-revision" else f"{label}:revision"),
        input_sha256=_fixture_sha(f"{label}:projection"), editor_version=_EDITOR,
        coordinates_unit="mm", stack_unit="mil", x_positive="right", y_positive="up", selection=selection,
        layers=(RawLayer("1", "copper", 1.4), RawLayer("361", "dielectric", 4, er=3.4),
                RawLayer("2", "copper", reference_thickness)),
        pads=tuple(reversed(pads)), lines=tuple(reversed(lines)), arcs=(), vias=(), pours=(fill,),
    )


def _form(template, case, profile, variant, label, pcb_sha):
    values = {
        "case_revision": (f"{case};g01-manual-{label}", ""),
        "local_archive_identity": (f"g01-manual-copy-{label}", ""),
        "stable_project_and_pcb_identity": ("g01-protocol-project;g01-protocol-board", ""),
        "editor_version": (_EDITOR, ""),
        "time_and_environment": (TEST_DOUBLE, ""),
        "source_sha256_before_read": (pcb_sha, ""),
        "source_sha256_after_read": (pcb_sha, ""),
        "board_outline_and_axes": ("0;0;70;10;board-lower-left;right;up", "mm"),
        "P_net": ("TX_P", ""), "N_net": ("TX_N", ""),
        "P_from_pad_id": ("J1.1;g01-tx-p", ""), "P_to_pad_id": ("J2.1;g01-rx-p", ""),
        "N_from_pad_id": ("J1.2;g01-tx-n", ""), "N_to_pad_id": ("J2.2;g01-rx-n", ""),
        "P_from_pad_center": ("4.9997;5.1273", "mm"), "P_to_pad_center": ("65.0002;5.1268", "mm"),
        "N_from_pad_center": ("5.0004;4.8727", "mm"), "N_to_pad_center": ("64.9997;4.8732", "mm"),
        "pad_size_xy": ("0.5;0.15", "mm"),
        "L1_layer_identity": ("L1;1", ""), "L1_copper_thickness": ("1.4", "mil"),
        "D1_thickness_and_end_surfaces": ("D1;361;L1-lower;L2-inner;4", "mil"),
        "D1_Dk_and_source": ("D1;3.4", ""), "L1_coat_thickness_and_source": ("0.02032", "mm"),
        "L2_layer_identity_and_copper_thickness": ("L2;2;1.4", "mil"),
        "L2_reference_net_and_ground_pad": ("GND;g01-test-ground;2;2", "mm"),
        **dict(_readings(case, profile)),
    }
    if profile not in _PARTIAL:
        values[_FILL] = ("continuous;g01-test-fill;4;4;66;6", "mm")
    for side, xy in (
        ("P", ("5;5.127;25;5.127", "25;5.127;35;5.127", "35;5.127;65;5.127")),
        ("N", ("5;4.873;25;4.873", "25;4.873;35;4.873", "35;4.873;65;4.873")),
    ):
        for i, endpoints in enumerate(xy):
            values[f"{side}_s{i + 1}_primitive_id_and_endpoints"] = f"{_line_id(case, side, i)};{endpoints}", "mm"
            values[f"{side}_s{i + 1}_lock"] = ("unlocked" if i == 1 else "locked"), ""
    if variant == "wrong-pad":
        values["P_from_pad_id"] = "J1.1;g01-other-pad", ""  # Stable pin name still correct.
    elif variant == "swapped-primitives":
        values["P_s1_primitive_id_and_endpoints"] = f"{_line_id(case, 'P', 2)};5;5.127;25;5.127", "mm"
        values["P_s3_primitive_id_and_endpoints"] = f"{_line_id(case, 'P', 0)};35;5.127;65;5.127", "mm"
    elif variant == "wrong-count":
        values["P_length_and_segment_count"] = "60;2", "mm"
    elif variant == "zero-width":
        values["P_s2_width"] = "0", "mm"
    elif variant == "outside-coordinate-tolerance":
        values["P_from_pad_center"] = "4.998999999;5.127", "mm"
    stream = StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    rows = csv.reader(template.decode("utf-8").splitlines(), strict=True)
    writer.writerow(next(rows))
    for item, *_ in rows:
        if item == "N_s2_width" and variant == "missing-field":
            continue
        fields = ("observed", *values[item]) if item in values else ("missing", "", "")
        writer.writerow((item, *fields, TEST_DOUBLE))
    return stream.getvalue().encode("utf-8")


def _archive(root, template, case, *, profile="partial", variant=None, copper_builder=None):
    from jlceda_sipi import __version__
    from jlceda_sipi.contracts import Diagnostic, Diagnostics, Run, RunStatus, Snapshot, Stage, to_document
    from jlceda_sipi.pipeline.analysis import replay_normalization
    from jlceda_sipi.storage import RunWriter, comparison_key, load_run

    label = f"{case}-{variant or profile}"
    pcb_sha = _fixture_sha(f"{label}:not-native-pcb-bytes")
    raw = _raw(case, profile, variant, label)
    witness_bytes = None
    source_bytes = None
    if copper_builder is not None:
        raw, source_bytes, witness_bytes = copper_builder(raw, label, variant, pcb_uuid=_PCB)
        pcb_sha = _sha(source_bytes)
    elif variant == "unverified-copper-attachment":
        from jlceda_sipi.contracts import copper

        # A valid association is weaker than copper coverage. This stand-in
        # has no candidate regions, no saved PCB, and no proven effective fill.
        pour, = raw.pours
        warning = Diagnostic(Stage.CAPTURE, "UNKNOWN_FRESHNESS", "/pours", TEST_DOUBLE,
                             primitive_ids=(pour.id,), blocking=False)
        raw = replace(raw, diagnostics=Diagnostics((warning,)))
        witness = copper.CopperWitness(
            **{key: getattr(raw, key) for key in ("kind", "board_id", "revision", "editor_version", "input_sha256")},
            raw_sha256=copper.raw_sha256(raw), pcb_uuid=_PCB, pcb_sha256=pcb_sha,
            pours=(copper.CopperPour(id=pour.id, parent_id=pour.parent_id, layer=pour.layer, net=pour.net, regions=()),),
        )
        copper.validate_binding(witness, raw, pcb_uuid=_PCB, pcb_sha256=pcb_sha)
        witness_bytes = copper.dumps(witness).encode("utf-8")
    hashes = dict(index_sha256=_fixture_sha("not-native-index-bytes"), board_sha256=pcb_sha)
    marker = dict(version="1.0", mode="live", board_uuid=_PCB, board_file=_BOARD_TOKEN,
                  **{key: getattr(raw, key) for key in ("board_id", "revision", "editor_version", "input_sha256")},
                  before=hashes, after=hashes)
    stored_options = _OVERRIDES
    if variant in ("bad-replay", "bad-complete-replay"):
        stored_options = stored_options.replace(b'"reference_net":"GND",', b"")
    elif variant == "bad-return-band":
        stored_options = stored_options.replace(b"0.066,0.006", b"0.065,0.006")
    result = replay_normalization(raw, stored_options)
    if variant in ("bad-replay", "bad-complete-replay"):
        expected = ("INVALID_NORMALIZATION_OPTION",)
    elif variant == "missing-line":
        expected = ("PAD_NOT_CONNECTED", "DANGLING", "DISCONNECTED", "UNPAIRED", "UNPAIRED", "UNPAIRED")
    elif profile in _PARTIAL:
        expected = ("UNKNOWN_PLANE",) * 4
    else:
        expected = ()
    if expected:
        if not isinstance(result, Diagnostics) or tuple(item.code for item in result.items if item.blocking) != expected:
            raise _pad.PadHistoryError("K04 did not replay the fixture's expected blockers")
    elif not isinstance(result, Snapshot):
        raise _pad.PadHistoryError("K04 did not replay the COMPLETE protocol control")
    if variant == "bad-complete-replay":
        # Seal a real snapshot against different option bytes. K03 should
        # accept the hashes; only K04 replay can reject their physical binding.
        result = replay_normalization(raw, _OVERRIDES)
        if not isinstance(result, Snapshot):
            raise _pad.PadHistoryError("K04 did not produce a real snapshot for the stale-snapshot control")
    directory = root / label
    directory.mkdir()
    form = directory / "manual-TEST_DOUBLE.csv"
    form_bytes = _form(template, case, profile, variant, label, pcb_sha)
    form.write_bytes(form_bytes)
    pcb_path = None
    if source_bytes is not None:
        pcb_path = directory / "copper-journal-TEST_DOUBLE.bin"
        pcb_path.write_bytes(source_bytes)
    writer = RunWriter(directory / "capture-TEST_DOUBLE")
    for name, content in (("capture.json", marker), ("inputs/raw.json", raw), ("raw.json", raw),
                          ("inputs/selection.json", raw.selection)):
        writer.write_json(name, content)
    writer.write_bytes("inputs/overrides.json", stored_options)
    key = None
    if isinstance(result, Snapshot):
        snapshot = to_document(result)
        writer.write_json("snapshot.json", snapshot)
        key = comparison_key(dict(scope="selected-path-capture-v1", capture=marker, snapshot=snapshot))
        status, diagnostics = RunStatus.COMPLETE, raw.diagnostics
    else:
        status = RunStatus.PARTIAL
        diagnostics = Diagnostics(tuple(dict.fromkeys((*raw.diagnostics.items, *result.items))))
        if variant == "restamped-diagnostics":
            index = next(i for i, item in enumerate(diagnostics.items) if item.blocking)
            mutated = replace(diagnostics.items[index], path="/pours/0/outline")
            diagnostics = Diagnostics((*diagnostics.items[:index], mutated, *diagnostics.items[index + 1:]))
        if witness_bytes is not None:
            writer.write_bytes("copper-witness.json", witness_bytes)
    sealed = writer.finish(Run(
        f"g01-run-{label}", status, "selected-path", __version__, (), adapter_version="d01-read-v1",
        selection=raw.selection, comparison_key=key, diagnostics=diagnostics,
    ))
    loaded = load_run(writer.directory, allow_incomplete=True)
    artifacts = {a.path for a in loaded.run.artifacts}
    if (loaded.run.status != status or loaded.run.diagnostics != diagnostics
            or loaded.manifest_sha256 != sealed.manifest_sha256
            or loaded.read_bytes("raw.json") != loaded.read_bytes("inputs/raw.json")
            or loaded.read_bytes("inputs/overrides.json") != stored_options
            or ("snapshot.json" in artifacts) != (status == RunStatus.COMPLETE)
            or ("copper-witness.json" in artifacts) != (witness_bytes is not None)
            or witness_bytes is not None and loaded.read_bytes("copper-witness.json") != witness_bytes):
        raise _pad.PadHistoryError("K03 did not reload the expected capture profile")
    return _Archive(form, _sha(form_bytes), writer.directory, loaded.manifest_sha256, raw.revision, pcb_sha,
                    raw.input_sha256, pcb_path)


def _check_result(result, label, *, stdout="", exit_code=2, required=(), argument_refusal=False):
    def mismatch(detail):
        return _failure("result-check", "mismatch", label, detail)

    if result.returncode != exit_code:
        raise mismatch("wrong B02 exit status")
    if result.stdout != stdout:
        raise mismatch("wrong directed nm rows or output when redacted")
    lines = result.stderr.splitlines()
    if argument_refusal:
        # argparse wraps usage according to console width. Compare the fixed
        # synopsis after splitting whitespace, never any received argument.
        usage = " ".join(lines[:-1]).split()
        expected = ["usage:", _CHECKER, "[-h]", "--digest-scope", "{pcb-bytes}",
                    *(value for role in _OPTIONS
                      for value in (f"--{role}", "FORM", "FORM_SHA256", "CAPTURE_DIR", "MANIFEST_SHA256")),
                    "[--show-g01-deltas-nm]",
                    *(value for role in _OPTIONS for value in (f"[--{role}-copper-pcb", "FILE]"))]
        if not lines or lines[-1] != _INVALID_ARGUMENTS or usage != expected:
            raise mismatch("unexpected or unredacted B02 argument refusal")
        return
    final = _BLOCKED if exit_code == 2 else _REVIEW
    need = {*required, final}
    if not lines or lines[-1] != final or not need <= set(lines):
        raise mismatch("expected B02 diagnostic missing")
    if len(lines) != len(set(lines)) or set(lines) != need:
        raise mismatch("unexpected, duplicate or unredacted B02 diagnostic")


def _run_check(root, label, script, archives, *, show=False, copper_pcbs=None, **expectation):
    command = [sys.executable, "-I", "-B", "-X", "utf8", str(script), "--digest-scope", "pcb-bytes"]
    for role, archive in zip(_OPTIONS, archives, strict=True):
        command.extend((f"--{role}", *map(str, archive[:4])))
    if copper_pcbs is not None:
        for role, path in zip(_OPTIONS, copper_pcbs, strict=True):
            if path is not None:
                command.extend((f"--{role}-copper-pcb", str(path)))
    if show:
        command.append("--show-g01-deltas-nm")
    with _phase("inventory-before", label, rejection="invalid-entry"):
        before = _pad._inventory(root)
    with _phase("checker", label):
        result = subprocess.run(
            command, cwd=script.parent, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=_pad._CHECK_TIMEOUT_S, check=False,
        )
    with _phase("inventory-after", label, rejection="invalid-entry"):
        if _pad._inventory(root) != before:
            raise _failure("inventory-after", "changed", label, "temporary input bytes or modification time changed")
    with _phase("checker", label):
        # Decode strictly on the main thread, preserving all content except OS newlines.
        result.stdout = result.stdout.decode("utf-8").replace("\r\n", "\n")
        result.stderr = result.stderr.decode("utf-8").replace("\r\n", "\n")
    _check_result(result, label, **expectation)
    return dict(exit_code=result.returncode, delta_rows=len(result.stdout.splitlines()))


def _stage_inputs(root, inputs):
    staged = root / "pinned-input" / "B"
    staged.mkdir(parents=True)
    for name, data in inputs.items():
        (staged / name).write_bytes(data)
    template = inputs["manual-observation.v1.csv"]
    lines = {row[0]: i for i, row in enumerate(csv.reader(template.decode("utf-8").splitlines(), strict=True), 1)}
    def field(case, item, reason):
        return f"{case}:{lines[item]} {item} {reason}"

    return staged / _CHECKER, template, field


def _independent(trio):
    if any(len({getattr(entry, field) for entry in trio}) != 3
           for field in ("form_sha", "manifest_sha", "revision", "pcb_sha", "projection_sha")):
        raise _pad.PadHistoryError("test controls do not have independent pins and raw revision markers")
    return trio


def _partial_diagnostics(field, case, *, capture=True, unknown=True, manual_missing=True):
    return (
        *((f"{case} - CAPTURE_PARTIAL",) if capture else ()),
        *((f"{case} - UNKNOWN_PLANE",) if capture and unknown else ()),
        *((field(case, _FILL, "MANUAL_PLANE_OBSERVATION_MISSING"),) if manual_missing else ()),
    )


def _dimension_diagnostics(field, case):
    required = []
    manual = dict(_readings(case, "partial"))
    for item, delta, _, status in _oracle(case, "partial"):
        is_length = item.endswith("_segment_count")
        length_conflicts = is_length and abs(Decimal(manual[item][0].split(";")[0]) - Decimal("60")) > Decimal("0.1")
        if length_conflicts or (not is_length and delta):
            required.append(field(case, item, "FROZEN_VALUE_CONFLICT"))
        if length_conflicts:
            required.append(field(case, item, "PATH_LENGTH_CONFLICT"))
        if is_length and status == "OVER_LIMIT":
            required.append(field(case, item, "CAPTURE_LENGTH_OR_COUNT_MISMATCH"))
        elif not is_length and delta:
            required.append(field(case, item, "CAPTURE_WIDTH_MISMATCH" if item.endswith("_width")
                                  else "CAPTURE_GAP_MISMATCH"))
        if status == "OVER_LIMIT":
            required.append(field(case, item, "G01_DELTA_OVER_LIMIT"))
    return tuple(required)


def _exercise(root, inputs):
    with _phase("dependencies"):
        from jlceda_sipi.pipeline.analysis import replay_normalization
        from jlceda_sipi.storage import RunWriter

    script, template, field = _stage_inputs(root, inputs)
    checks = {}

    def archive(case, *, profile="partial", variant=None):
        with _phase("fixture-manifest", f"{case}-{variant or profile}", rejection="check-failed"):
            return _archive(root, template, case, profile=profile, variant=variant)

    def history(profile):
        return _independent(tuple(archive(case, profile=profile) for case in _CASES))

    def run(label, archives, **expected):
        checks[label] = _run_check(root, label, script, archives, **expected)

    def partial(case, **details):
        return _partial_diagnostics(field, case, **details)

    archives = history("partial")
    all_partial = tuple(item for case in _CASES for item in (*partial(case), *_dimension_diagnostics(field, case)))
    visible = _expected_stdout("partial")
    run("default-redacted", archives, required=all_partial)
    run("all-33-directed-rows", archives, show=True, stdout=visible, required=all_partial)

    complete = history("complete")
    run("complete-correspondence-only", complete, show=True, stdout=_expected_stdout("complete"), exit_code=0)
    disagree = (*complete[:-1], archive("B1", profile="manual-width-only"))
    manual_only = _expected_stdout("manual-width-only")
    run("manual-frozen-width-conflict-within-g01", disagree, show=True, stdout=manual_only,
        required=tuple(field("B1", "P_s2_width", reason) for reason in
                       ("FROZEN_VALUE_CONFLICT", "CAPTURE_WIDTH_MISMATCH")))
    offset = (*complete[:-1], archive("B1", profile="complete", variant="raw-center-offset"))
    run("raw-center-preflight-still-blocks", offset, show=True, stdout=_expected_stdout("complete"),
        required=(field("B1", "P_from_pad_center", "CAPTURE_PAD_CENTER_MISMATCH"),))

    isolated = history("partial-agrees")
    run("unknown-plane-only", isolated, show=True, stdout=_expected_stdout("partial-agrees"),
        required=tuple(item for case in _CASES for item in partial(case)))
    earlier = (*partial("B0"), *partial("Bwrong"))
    last = isolated[-1]

    def rejected(label, required, *, replacement=None, **partials):
        altered = replacement or archive("B1", profile="partial-agrees", variant=label)
        run(label, (*isolated[:-1], altered), show=True,
            required=(_UNAVAILABLE, *earlier, *partial("B1", **partials), *required))

    def b1(item, *reasons):
        return tuple(field("B1", item, reason) for reason in reasons)

    run("form-pin", (*isolated[:-1], last._replace(form_sha="0" * 64)), show=True,
        required=(_UNAVAILABLE, "B1 - G01_FORM_PIN_MISMATCH"))
    rejected("manifest-pin", ("B1 - G01_MANIFEST_PIN_MISMATCH",),
             replacement=last._replace(manifest_sha="0" * 64), capture=False)
    rejected("missing-field", ("B1 N_s2_width ITEM_MISSING",), capture=False, manual_missing=False)
    rejected("wrong-count", b1("P_length_and_segment_count", "FROZEN_VALUE_CONFLICT", "G01_SEGMENT_COUNT_MISMATCH"),
             capture=False, manual_missing=False)
    rejected("zero-width", b1("P_s2_width", "FROZEN_VALUE_CONFLICT", "G01_POSITIVE_READING_REQUIRED"),
             capture=False, manual_missing=False)
    rejected("outside-coordinate-tolerance", (*b1("P_from_pad_center", "FROZEN_VALUE_CONFLICT"),
                                               *b1("P_s1_primitive_id_and_endpoints", "PATH_ENDPOINT_CONFLICT")),
             capture=False, manual_missing=False)
    rejected("wrong-pad", b1("P_from_pad_id", "CAPTURE_PORT_MISMATCH"))
    rejected("swapped-primitives", tuple(line for slot in (1, 3) for line in b1(
        f"P_s{slot}_primitive_id_and_endpoints", "CAPTURE_PRIMITIVE_MISMATCH", "CAPTURE_ENDPOINTS_MISMATCH")))
    rejected("missing-line", ("B1 - CAPTURE_ROUTE_SHAPE_MISMATCH",), unknown=False)
    rejected("wrong-width", (*b1("P_s2_width", "CAPTURE_WIDTH_MISMATCH", "CAPTURE_FROZEN_WIDTH_CONFLICT"),
                             *b1("N_s2_width", "CAPTURE_WIDTH_MISMATCH", "CAPTURE_FROZEN_WIDTH_CONFLICT"),
                             *b1("s2_gap", "CAPTURE_GAP_MISMATCH", "CAPTURE_FROZEN_GAP_CONFLICT")))
    rejected("wrong-raw-gap", tuple(line for slot in (1, 2, 3) for line in b1(
        f"s{slot}_gap", "CAPTURE_GAP_MISMATCH", "CAPTURE_FROZEN_GAP_CONFLICT")))
    rejected("reversed-ports", ("B1 inputs.selection CAPTURE_PORTS_CONFLICT", *(
        field("B1", f"{port}_pad_id", "CAPTURE_PORT_MISMATCH") for port in ("P_from", "P_to", "N_from", "N_to"))))
    rejected("changed-board", ("B1 capture.board_id CAPTURE_BOARD_IDENTITY_CONFLICT",))
    rejected("reused-revision", ("B1 capture.revision CAPTURE_NOT_INDEPENDENT",))
    rejected("bad-replay", ("B1 diagnostics.json CAPTURE_NORMALIZATION_BLOCKED",
                            *b1("L2_reference_net_and_ground_pad", "CAPTURE_EFFECTIVE_STACK_MISMATCH")), unknown=False)
    rejected("bad-return-band", ("B1 inputs/overrides.json:return_band_m CAPTURE_RETURN_BAND_TOO_SMALL",))
    rejected("restamped-diagnostics", ("B1 diagnostics.json CAPTURE_DIAGNOSTICS_MISMATCH",))
    rejected("unverified-copper-attachment", ("B1 copper-witness.json CAPTURE_PARTIAL_WITNESS_UNSUPPORTED",))

    run("bad-complete-replay", (*complete[:-1], archive("B1", profile="complete", variant="bad-complete-replay")),
        show=True, required=(_UNAVAILABLE, "B1 snapshot.json CAPTURE_NORMALIZATION_BLOCKED"))
    for variant in ("missing-reference-thickness", "zero-reference-thickness"):
        # K04 produces a real snapshot and the K03 archive is COMPLETE. The
        # detailed manual claim cannot supply missing original copper thickness.
        altered = archive("B1", profile="complete", variant=variant)
        run(variant, (*complete[:-1], altered), show=True,
            required=(_UNAVAILABLE, *b1("L2_layer_identity_and_copper_thickness", "CAPTURE_REFERENCE_THICKNESS_REQUIRED")))
    return dict(mode=TEST_DOUBLE, checks=checks, inputs_unchanged=True,
                verified_delta_stdout_sha256=_sha(visible.encode("ascii")))


def _exercise_copper(root, inputs):
    with _phase("dependencies"):
        from jlceda_sipi.adapters.jlceda import verify_copper_source
        from jlceda_sipi.contracts import copper
        from jlceda_sipi.pipeline.analysis import replay_normalization
        from jlceda_sipi.storage import RunWriter

        fixture = SimpleNamespace(**run_path(str(Path(__file__).with_name("g01_copper_fixture.py"))))
    script, template, field = _stage_inputs(root, inputs)
    checks = {}

    def archive(case, profile, variant, *, attach=True):
        with _phase("fixture-manifest", f"{case}-{variant or profile}", rejection="check-failed"):
            try:
                return _archive(root, template, case, profile=profile, variant=variant,
                                copper_builder=fixture.build if attach else None)
            except fixture.FixtureError as exc:
                raise _pad.PadHistoryError(str(exc)) from None

    def history(profile):
        return _independent(tuple(archive(case, profile, None) for case in _CASES))

    def run(label, archives, *, supplied=True, paths=None, **expectation):
        if supplied and paths is None:
            paths = tuple(entry.pcb for entry in archives)
            if any(path is None for path in paths):
                raise _pad.PadHistoryError("fixture is missing a protocol journal")
        checks[label] = _run_check(root, label, script, archives, copper_pcbs=paths, **expectation)

    partial = tuple(row for case in _CASES for row in _partial_diagnostics(field, case))
    measured = partial + tuple(row for case in _CASES for row in _dimension_diagnostics(field, case))
    visible = _expected_stdout("partial")
    varied = history("partial")
    run("copper-bound-redacted", varied, required=measured)
    run("copper-bound-explicit", varied, show=True, stdout=visible, required=measured)
    equivalent = archive("B1", "partial", "equivalent-decimal")
    run("equivalent-decimal", (*varied[:-1], equivalent), show=True, stdout=visible, required=measured)
    equivalent_source = archive("B1", "partial", "equivalent-source-decimal")
    run("equivalent-source-decimal", (*varied[:-1], equivalent_source), show=True, stdout=visible, required=measured)

    isolated = history("partial-agrees")
    paths = tuple(entry.pcb for entry in isolated)
    run("attached-but-not-opted-in", isolated, show=True, supplied=False, required=(
        _UNAVAILABLE, *partial, *(f"{case} copper-witness.json CAPTURE_PARTIAL_WITNESS_UNSUPPORTED" for case in _CASES),
    ))
    run("incomplete-copper-arguments", isolated, show=True, paths=(*paths[:-1], None), argument_refusal=True)
    run("swapped-copper-original", isolated, show=True, paths=(*paths[:-1], paths[1]),
        required=(_UNAVAILABLE, *partial, "B1 - G01_COPPER_PCB_DIGEST_MISMATCH"))
    run("missing-copper-original", isolated, show=True, paths=(*paths[:-1], root / "absent-TEST_DOUBLE.bin"),
        required=(_UNAVAILABLE, *partial, "B1 - G01_COPPER_PCB_FILE_INVALID"))

    def blocked(variant, reason, item="copper-witness.json"):
        last = archive("B1", "partial-agrees", variant)
        run(variant, (*isolated[:-1], last), show=True, required=(_UNAVAILABLE, *partial, f"B1 {item} {reason}"))

    missing = archive("B1", "partial-agrees", "missing-attachment")
    # An unrelated unavailable B0 file must not get as far as an attempted
    # source read when the third K02 attachment is already absent.
    run("missing-attachment", (*isolated[:-1], missing), show=True,
        paths=(root / "not-read-TEST_DOUBLE.bin", paths[1], missing.pcb),
        required=(_UNAVAILABLE, *partial, "B1 copper-witness.json CAPTURE_PARTIAL_COPPER_WITNESS_REQUIRED"))
    complete = archive("B1", "complete", None, attach=False)
    run("complete-in-copper-mode", (*isolated[:-1], complete), show=True, paths=paths, required=(
        _UNAVAILABLE, *_partial_diagnostics(field, "B0"), *_partial_diagnostics(field, "Bwrong"),
        "B1 copper-witness.json CAPTURE_PARTIAL_COPPER_WITNESS_REQUIRED",
    ))
    blocked("missing-reference-pour", "G01_COPPER_REFERENCE_POUR_REQUIRED")
    blocked("wrong-witness-raw-pin", "G01_COPPER_WITNESS_BINDING_MISMATCH")
    blocked("invalid-sidecar", "G01_COPPER_WITNESS_INVALID")
    blocked("hidden-decimal", "G01_COPPER_WITNESS_PRECISION_LOSS")
    blocked("hidden-source-decimal", "G01_COPPER_SOURCE_PRECISION_LOSS")
    blocked("restamped-diagnostics", "CAPTURE_DIAGNOSTICS_MISMATCH", "diagnostics.json")
    for variant in ("changed-arc", "reversed-ring", "reordered-subpaths", "integer-to-float", "signed-zero",
                    "other-document-uuid", "other-logical-revision"):
        blocked(variant, "G01_COPPER_SOURCE_MISMATCH")
    return dict(mode=fixture.TEST_DOUBLE, checks=checks, inputs_unchanged=True,
                verified_delta_stdout_sha256=_sha(visible.encode("ascii")))


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, f"{TEST_DOUBLE}: invalid arguments; see --help.\n")


def main(argv=None):
    parser = _Parser(prog="g01_history.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("--b-dir", type=Path, action="append", required=True,
                        help="unlinked local examples/boards/B from the fixed B02 review archive")
    parser.add_argument("--copper-controls", action="count", default=0,
                        help="explicitly exercise three offline POURED attachments without asserting coverage")
    args = parser.parse_args(argv)
    if len(args.b_dir) != 1 or args.copper_controls > 1:
        parser.error("specify each argument only once")
    directory, = args.b_dir
    try:
        with _phase("fixed-input-pin", rejection="pin-rejected"):
            pinned = _read_pins(directory)
        with _phase("temp-create"):
            temporary = TemporaryDirectory(prefix=f"{TEST_DOUBLE}-")
        try:
            with _phase("fixture-manifest", rejection="check-failed"):
                verify = _exercise_copper if args.copper_controls else _exercise
                summary = verify(Path(temporary.name), pinned[0])
        except _pad.PadHistoryError as failure:
            print(f"{TEST_DOUBLE}: {failure.reason}", file=sys.stderr)
            return 1
        finally:
            with _phase("temp-cleanup"):
                temporary.cleanup()
        with _phase("external-input-recheck", rejection="pin-rejected"):
            if _read_pins(directory) != pinned:
                raise _failure("external-input-recheck", "changed", detail="pinned B02 input bytes or mtime changed")
    except _pad.PadHistoryError as failure:
        print(f"{TEST_DOUBLE}: {failure.reason}", file=sys.stderr)
        return 1
    print(json.dumps(summary, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
