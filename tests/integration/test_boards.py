"""Default V03 tests exercise the verifier, not an unmerged product CLI."""

import builtins
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from itertools import product
import json
from math import copysign
from os import utime
from pathlib import Path
import re
from stat import S_IFLNK
from subprocess import CompletedProcess, TimeoutExpired

import pytest

from jlceda_sipi import contracts
from jlceda_sipi.adapters.jlceda import _project as d01_project
from jlceda_sipi.channel.eye import evaluate_eye
from jlceda_sipi.contracts import (
    Candidate, CandidateStatus, Decision, DecisionStatus, Diagnostic, Diagnostics, Diff, DiffStatus, MeshLevel,
    MeshPolicy, RawBoard, Run, RunRef, RunStatus, SectionResult, SectionStatus, SectionValues, SegmentMatch, Selection, Setup,
    Snapshot, SnapshotSource, Stage, WorstPoint, loads,
)
from jlceda_sipi.report import render
from jlceda_sipi.report._render import _BoardLinks, _comparison
from jlceda_sipi.storage import RunWriter, comparison_key, load_run


_path = Path(__file__).resolve().parents[2] / "docs" / "evidence" / "boards" / "replay.py"
_spec = spec_from_file_location("v03_board_replay", _path)
replay = module_from_spec(_spec)
_spec.loader.exec_module(replay)
_g05_spec = spec_from_file_location("v03_g05_compare", _path.with_name("g05_compare.py"))
g05 = module_from_spec(_g05_spec)
_g05_spec.loader.exec_module(g05)
_pad_history_spec = spec_from_file_location("v03_pad_history", _path.with_name("pad_history.py"))
pad_history = module_from_spec(_pad_history_spec)
_pad_history_spec.loader.exec_module(pad_history)
_g01_history_spec = spec_from_file_location("v03_g01_history", _path.with_name("g01_history.py"))
g01_history = module_from_spec(_g01_history_spec)
_g01_history_spec.loader.exec_module(g01_history)
_copper_fixture_spec = spec_from_file_location("v03_g01_copper_fixture", _path.with_name("g01_copper_fixture.py"))
g01_copper = module_from_spec(_copper_fixture_spec)
_copper_fixture_spec.loader.exec_module(g01_copper)


@pytest.fixture
def golden_g01_delta_test_double():
    # Pencil checks from the authored protocol observations, not B02 stdout.
    # A '!' marks a known over-limit value independently of the signed text.
    readings = {
        "B0": "+100000 -99999.999999 +10000 !-10000.000001 -9999.999999 +0.000254 -0.000003 -10000 +0 +2540 -125",
        "Bwrong": "!-100200 +17190 +125 -1250 +3175 !-10160 +9254.32109877 +2399.9 -10000 +9999.999999 +0",
        "B1": "-0.005 !+100000.000001 !+10000.000001 -1000 -0.123456789 +0 -9999.999999 +10000 -25.4 -0.127 !-10000.000007",
    }
    fields = (
        "P_length_and_segment_count", "N_length_and_segment_count",
        "P_s1_width", "N_s1_width", "s1_gap", "P_s2_width", "N_s2_width", "s2_gap",
        "P_s3_width", "N_s3_width", "s3_gap",
    )
    return "".join(
        f"G01_DELTA_NM {case} {field} raw_minus_manual={value.lstrip('!')} "
        f"limit_nm={100000 if i < 2 else 10000} {'OVER_LIMIT' if value.startswith('!') else 'WITHIN_LIMIT'}\n"
        for case, values in readings.items()
        for i, (field, value) in enumerate(zip(fields, values.split(), strict=True))
    )


def test_g01_history_uses_directed_decimal_nm_and_preserves_the_frozen_width_control(golden_g01_delta_test_double):
    assert g01_history._expected_stdout("partial") == golden_g01_delta_test_double
    complete = g01_history._expected_stdout("complete")
    agree = "G01_DELTA_NM B1 P_s2_width raw_minus_manual=+0 limit_nm=10000 WITHIN_LIMIT\n"
    disagree = agree.replace("manual=+0", "manual=+1")
    assert agree in complete
    assert g01_history._expected_stdout("manual-width-only") == complete.replace(agree, disagree)


@pytest.mark.parametrize(("variant", "thickness"), (
    ("missing-reference-thickness", None), ("zero-reference-thickness", 0),
))
def test_g01_history_missing_reference_copper_controls_change_only_the_reference_thickness(variant, thickness):
    # Default tests need no joined K04. The explicit offline entry proves both
    # variants can still produce a real snapshot and be sealed as COMPLETE.
    raw = g01_history._raw("B1", "complete", None, "B1-reference-thickness-TEST_DOUBLE")
    altered = g01_history._raw("B1", "complete", variant, "B1-reference-thickness-TEST_DOUBLE")
    assert raw.layers[2].id == altered.layers[2].id == "2"
    assert raw.layers[2].thickness == 1.4 and altered.layers[2].thickness == thickness
    assert replace(altered, layers=(*altered.layers[:2], replace(altered.layers[2], thickness=1.4))) == raw


def test_g01_copper_journal_has_only_parser_atoms_and_keeps_native_token_types():
    source = g01_copper.journal("not-an-editor-board", "B0-fixture", "boundary-test", "GND")
    data = [line.split(b"||", 1) for line in source.splitlines()]
    headers = [json.loads(header) for header, _ in data]
    bodies = [json.loads(body.removesuffix(b"|")) for _, body in data]
    assert [header["type"] for header in headers] == ["DOCHEAD", "META", "POUR", "POURED"]
    assert g01_copper.TEST_DOUBLE in bodies[1]["title"]
    assert bodies[2] == {"layerId": 2, "netName": "GND"}
    assert json.loads(headers[3]["id"]) == ["POURED", "boundary-test"]
    solid, stroke = bodies[3]["pourFill"]
    assert solid["path"][1][2:6] == ["ARC", -90, 8, 1]
    assert not stroke["fill"] and stroke["strokeWidth"] == 1.5
    first, _, _, wide, _ = stroke["path"][0]
    assert type(first) is float and copysign(1, first) == -1
    assert type(wide) is int and wide == 9007199254740993 and int(float(wide)) != wide


@pytest.mark.parametrize("variant", ("changed-arc", "reversed-ring", "reordered-subpaths", "integer-to-float", "signed-zero"))
def test_g01_copper_identity_mutations_preserve_ids_but_change_exact_native_evidence(variant):
    before = g01_copper.regions()
    after = g01_copper.mutate_paths(variant)
    assert [(row["id"], row["fill"], row["strokeWidth"]) for row in before] == [
        (row["id"], row["fill"], row["strokeWidth"]) for row in after
    ]
    assert json.dumps(before) != json.dumps(after)
    if variant == "integer-to-float":
        assert before == after and type(after[0]["path"][0][3]) is float
    elif variant == "signed-zero":
        assert before == after and copysign(1, after[1]["path"][0][0]) == 1
    elif variant == "changed-arc":
        assert before[0]["path"][1][3] == -90 and after[0]["path"][1][3] == -75
    elif variant == "reversed-ring":
        def vertices(path):
            return [tuple(path[:2]), *zip(path[3::2], path[4::2], strict=True)]

        assert vertices(after[0]["path"][0]) == vertices(before[0]["path"][0])[::-1]
    else:
        assert after[0]["path"] == before[0]["path"][::-1]
    assert g01_copper.regions() == before  # Fresh input for the next variant.


@pytest.mark.parametrize("compact", (False, True), ids=("witness", "source"))
def test_g01_copper_decimal_controls_distinguish_equal_spelling_and_hidden_value_change(compact):
    original = b'{"strokeWidth":1.5,"other":3}' if compact else b'{"strokeWidth": 1.5, "other": 3}'
    equivalent = g01_copper.spell_stroke(original, "equivalent-decimal", compact=compact)
    hidden = g01_copper.spell_stroke(original, "hidden-decimal", compact=compact)
    assert len({original, equivalent, hidden}) == 3
    assert json.loads(original) == json.loads(equivalent) == json.loads(hidden)

    def exact(data):
        return json.loads(data, parse_float=Decimal)["strokeWidth"]

    assert exact(original) == exact(equivalent) != exact(hidden)
    with pytest.raises(g01_copper.FixtureError, match="one canonical stroke token"):
        g01_copper.spell_stroke(b"{}" + original * 2, "hidden-decimal", compact=compact)


def test_g01_copper_argument_refusal_rejects_values_partial_rows_or_changed_usage(
    golden_g01_delta_test_double,
):
    usage = (
        "usage: check_g01_history.py [-h] --digest-scope {pcb-bytes}\n"
        " --b0 FORM FORM_SHA256 CAPTURE_DIR MANIFEST_SHA256\n"
        " --wrong FORM FORM_SHA256 CAPTURE_DIR MANIFEST_SHA256\n"
        " --b1 FORM FORM_SHA256 CAPTURE_DIR MANIFEST_SHA256 [--show-g01-deltas-nm]\n"
        " [--b0-copper-pcb FILE] [--wrong-copper-pcb FILE] [--b1-copper-pcb FILE]\n"
        "INVALID_ARGUMENTS: see --help.\n"
    )

    def verify(output, stderr):
        g01_history._check_result(CompletedProcess([], 2, output, stderr), "fixture", argument_refusal=True)

    verify("", usage)
    for stderr in (
        usage.replace("FILE]", "local/copied-data.bin]", 1),
        usage.replace("[-h]", "[-h] [-h]"),
        usage.replace("INVALID_ARGUMENTS", "UNKNOWN_PLANE"),
        usage + "leaked after summary\n",
    ):
        with pytest.raises(g01_history._pad.PadHistoryError, match="unexpected or unredacted"):
            verify("", stderr)
    with pytest.raises(g01_history._pad.PadHistoryError, match="output when redacted"):
        verify(golden_g01_delta_test_double.splitlines()[0], usage)


def test_g01_history_rejects_every_changed_sign_and_mutated_row(golden_g01_delta_test_double):
    expected = golden_g01_delta_test_double
    result = CompletedProcess([], 2, expected, g01_history._BLOCKED + "\n")

    def verify(actual):
        observed = CompletedProcess([], result.returncode, actual, result.stderr)
        g01_history._check_result(observed, "fixture", stdout=expected)

    verify(expected)
    signs = tuple(re.finditer(r"(?<=raw_minus_manual=)[+-]", expected))
    assert len(signs) == 33
    for match in signs:
        pos = match.start()
        altered = expected[:pos] + ("+" if expected[pos] == "-" else "-") + expected[pos + 1:]
        with pytest.raises(g01_history._pad.PadHistoryError, match="wrong directed nm rows"):
            verify(altered)
    rows = expected.splitlines(keepends=True)
    for altered in (
        "".join(rows[1:]), "".join((rows[1], rows[0], *rows[2:])), "".join((rows[0], *rows)),
        expected.replace("G01_DELTA_NM", "G01_DELTA_UM", 1), expected.replace("Bwrong", "B1", 1),
        expected.replace("P_s1_width", "N_s1_width", 1), expected.replace("N_length", "P_length", 1),
        expected.replace("+0.000254", "+0.00025", 1), expected.replace("-0.123456789", "-1.23456789e-1", 1),
        expected.replace("manual=+0 limit", "manual=+0.0 limit", 1),
        expected.replace("limit_nm=100000", "limit_nm=10000", 1),
        expected.replace("WITHIN_LIMIT", "OVER_LIMIT", 1), expected.replace("OVER_LIMIT", "WITHIN_LIMIT", 1),
    ):
        assert altered != expected
        with pytest.raises(g01_history._pad.PadHistoryError, match="wrong directed nm rows"):
            verify(altered)


def test_g01_history_verifier_rejects_leaks_unrelated_refusals_and_missing_diagnostics(golden_g01_delta_test_double):
    required = ("B1:36 P_s2_width CAPTURE_WIDTH_MISMATCH", "B-history - G01_DELTAS_UNAVAILABLE")
    final = g01_history._BLOCKED
    clean = "\n".join((*required, final, ""))
    first = golden_g01_delta_test_double.splitlines(keepends=True)[0]
    g01_history._check_result(CompletedProcess([], 2, "", clean), "fixture", required=required)
    for output, error, status, message in (
        (first, clean, 2, "output when redacted"),
        ("", first + clean, 2, "unredacted"),
        ("", clean.replace(required[0] + "\n", ""), 2, "diagnostic missing"),
        ("", clean.replace(required[0], "B1:36 P_s2_width FROZEN_VALUE_CONFLICT"), 2, "diagnostic missing"),
        ("", clean.replace(required[0], required[0] + "\n" + required[0]), 2, "duplicate"),
        ("", clean.replace(final, "B1 C:/invented-local-source 123456\n" + final), 2, "unredacted"),
        ("", clean, 0, "wrong B02 exit"),
    ):
        with pytest.raises(g01_history._pad.PadHistoryError, match=message):
            g01_history._check_result(CompletedProcess([], status, output, error), "fixture", required=required)


@pytest.fixture
def pinned_g01_history_test_double(tmp_path, monkeypatch):
    inputs = {name: f"TEST_DOUBLE:{name}\n".encode() for name in g01_history._PINS}
    pins = {name: sha256(data).hexdigest() for name, data in inputs.items()}
    for name, data in inputs.items():
        (tmp_path / name).write_bytes(data)
    monkeypatch.setattr(g01_history, "_PINS", pins)
    return tmp_path


@pytest.mark.parametrize("filename", tuple(g01_history._PINS))
def test_g01_history_pins_legacy_inputs_and_new_checker_before_execution(
    filename, pinned_g01_history_test_double, monkeypatch, capsys,
):
    directory = pinned_g01_history_test_double
    target = directory / filename
    target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n"))
    monkeypatch.setattr(g01_history, "_exercise", lambda *_: pytest.fail("changed pin reached execution"))
    assert g01_history.main(["--b-dir", str(directory)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"{g01_history.TEST_DOUBLE}: fixed-input-pin/pin-rejected: {filename}: unexpected B02 input SHA-256\n"
    )


def test_g01_history_refuses_duplicate_b_dir_without_echoing_args(monkeypatch, capsys):
    monkeypatch.setattr(g01_history, "_read_pins", lambda *_: pytest.fail("ambiguous directory reached pin check"))
    with pytest.raises(SystemExit) as failure:
        g01_history.main(["--b-dir", "private-input-TEST_DOUBLE", "--b-dir", "second-input"])
    captured = capsys.readouterr()
    assert failure.value.code == 1 and captured.out == ""
    assert "invalid arguments" in captured.err and "private-input-TEST_DOUBLE" not in captured.err


def test_g01_history_refuses_link_before_resolving_archive_directory(tmp_path, monkeypatch, capsys):
    linked = tmp_path / "unresolved-link-TEST_DOUBLE"
    original_lstat, original_resolve = Path.lstat, Path.resolve

    class LinkMetadataTestDouble:
        st_mode = S_IFLNK

    def lstat_test_double(path):
        return LinkMetadataTestDouble() if path == linked else original_lstat(path)

    def resolve_test_double(path, *args, **kwargs):
        if path == linked:
            pytest.fail("linked path was followed before its metadata was validated")
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", lstat_test_double)
    monkeypatch.setattr(Path, "resolve", resolve_test_double)
    assert g01_history.main(["--b-dir", str(linked)]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "unlinked B02 review directory" in captured.err
    assert str(linked) not in captured.err


@pytest.mark.parametrize("copper_controls", (False, True), ids=("legacy", "with-copper"))
@pytest.mark.parametrize("fault", ("timeout", "mtime-only", "bytes-only", "unexpected-stdout", "external-mtime-only"))
def test_g01_history_failures_are_redacted_no_retry_and_remove_temporary_files(
    fault, copper_controls, pinned_g01_history_test_double, monkeypatch, capsys,
):
    directory = pinned_g01_history_test_double
    calls, roots = [], []
    poison = b"C:/fixture-only-private/do-not-copy.txt"

    def change_mtime(path):
        info = path.stat()
        utime(path, ns=(info.st_atime_ns, info.st_mtime_ns - 2_000_000_000))

    def fake_process(command, **kwargs):
        calls.append(command)
        assert len(calls) == 1 and kwargs["capture_output"] and kwargs["timeout"] == 45
        assert command[1:5] == ["-I", "-B", "-X", "utf8"]
        assert command[6:8] == ["--digest-scope", "pcb-bytes"]
        assert command[8::5][:3] == ["--b0", "--wrong", "--b1"]
        assert command[-1] == "--show-g01-deltas-nm"
        flags = [option for option in command if option.endswith("-copper-pcb")]
        assert flags == (["--b0-copper-pcb", "--wrong-copper-pcb", "--b1-copper-pcb"] if copper_controls else [])
        if fault == "timeout":
            raise TimeoutExpired(command, 45, output=poison, stderr=poison)
        input_path = roots[0] / ("journal-TEST_DOUBLE.bin" if copper_controls else "input-TEST_DOUBLE.bin")
        if fault == "mtime-only":
            change_mtime(input_path)
        if fault == "bytes-only":
            info = input_path.stat()
            input_path.write_bytes(b"edited test input")
            utime(input_path, ns=(info.st_atime_ns, info.st_mtime_ns))
        if fault == "external-mtime-only":
            change_mtime(directory / "check_g01_history.py")
        output = poison if fault == "unexpected-stdout" else b""
        return CompletedProcess(command, 2, output, (g01_history._BLOCKED + "\r\n").encode())

    def exercise_test_double(root, _inputs):
        roots.append(root)
        script = root / "input-TEST_DOUBLE.bin"
        script.write_bytes(b"explicit fixture")
        archive = g01_history._Archive(script, "a" * 64, root, "b" * 64, "revision", "c" * 64, "d" * 64)
        copper_paths = None
        if copper_controls:
            journal = root / "journal-TEST_DOUBLE.bin"
            journal.write_bytes(b"explicit fixture journal")
            copper_paths = (journal,) * 3
        return g01_history._run_check(root, "fixture", script, (archive,) * 3, show=True, copper_pcbs=copper_paths)

    monkeypatch.setattr(g01_history, "_exercise_copper" if copper_controls else "_exercise", exercise_test_double)
    monkeypatch.setattr(g01_history.subprocess, "run", fake_process)
    args = ["--b-dir", str(directory)]
    if copper_controls:
        args.append("--copper-controls")
    assert g01_history.main(args) == 1
    captured = capsys.readouterr()
    reason = {
        "timeout": "checker/timeout-45s [fixture]",
        "mtime-only": "inventory-after/changed [fixture]: temporary input bytes or modification time changed",
        "bytes-only": "inventory-after/changed [fixture]: temporary input bytes or modification time changed",
        "unexpected-stdout": "result-check/mismatch [fixture]: wrong directed nm rows or output when redacted",
        "external-mtime-only": "external-input-recheck/changed: pinned B02 input bytes or mtime changed",
    }[fault]
    assert captured.err == f"{g01_history.TEST_DOUBLE}: {reason}\n"
    assert captured.out == "" and len(calls) == len(roots) == 1 and not roots[0].exists()


@pytest.mark.parametrize("changed", tuple(pad_history._PINS))
def test_pad_history_byte_checks_all_inputs_before_executing_any(tmp_path, capsys, monkeypatch, changed):
    inputs = {name: f"unpinned-script-or-data-TEST_DOUBLE:{name}\n".encode() for name in pad_history._PINS}
    pins = {name: sha256(data).hexdigest() for name, data in inputs.items()}
    monkeypatch.setattr(pad_history, "_PINS", pins)
    monkeypatch.setattr(pad_history, "_exercise", lambda *_: pytest.fail("unverified B02 directory reached execution"))
    for name, data in inputs.items():
        (tmp_path / name).write_bytes(data if name != changed else data.replace(b"\n", b"\r\n"))
    assert pad_history.main(["--b-dir", str(tmp_path)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{pad_history.TEST_DOUBLE}: {changed}: unexpected B02 input SHA-256\n"


_REDACTED_TEST_DOUBLE = r"C:\fixture-only-private\do-not-copy.txt " + "3" * 64


@pytest.fixture
def pinned_pad_history_test_double(tmp_path, monkeypatch):
    b_dir = tmp_path / "pinned-input-TEST_DOUBLE"
    b_dir.mkdir()
    inputs = dict.fromkeys(pad_history._PINS, b"fixed bytes TEST_DOUBLE\n")
    inputs["design.v1.json"] = b'{"mode":"TEST_DOUBLE"}\n'
    for name, data in inputs.items():
        (b_dir / name).write_bytes(data)
    monkeypatch.setattr(pad_history, "_PINS", {name: sha256(data).hexdigest() for name, data in inputs.items()})
    return b_dir


def check_pad_history_failure(b_dir, capsys, *messages):
    assert pad_history.main(["--b-dir", str(b_dir)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "".join(f"{pad_history.TEST_DOUBLE}: {message}\n" for message in messages)


@pytest.mark.parametrize(("fault", "messages", "steps"), (
    ("create", ("temp-create/io-failed",), ["create"]),
    ("body", ("fixture-manifest/operation-failed",), ["create", "body", "cleanup"]),
    ("cleanup", ("temp-cleanup/io-failed",), ["create", "body", "cleanup"]),
    ("body-and-cleanup", ("fixture-manifest/operation-failed", "temp-cleanup/io-failed"),
     ["create", "body", "cleanup"]),
))
def test_pad_history_temp_lifecycle_reports_each_failure_once(
    fault, messages, steps, pinned_pad_history_test_double, tmp_path, monkeypatch, capsys,
):
    observed, created = [], []
    real_directory = pad_history.TemporaryDirectory

    class UnformattableBodyFailureTestDouble(RuntimeError):
        def __str__(self):
            pytest.fail("read a raw exception message instead of emitting a fixed category")

    class TemporaryDirectoryFailureTestDouble:
        def __init__(self, *, prefix):
            observed.append("create")
            if fault == "create":
                raise PermissionError(_REDACTED_TEST_DOUBLE)
            self.real = real_directory(prefix=prefix, dir=tmp_path)
            self.name = self.real.name
            created.append(Path(self.name))

        def cleanup(self):
            observed.append("cleanup")
            self.real.cleanup()
            if fault in {"cleanup", "body-and-cleanup"}:
                # Inject a failure after real cleanup so the test leaves no residue.
                raise PermissionError(_REDACTED_TEST_DOUBLE)

    def exercise_failure_test_double(root, _inputs):
        observed.append("body")
        (root / "fixture-only.bin").write_bytes(b"TEST_DOUBLE")
        if fault in {"body", "body-and-cleanup"}:
            raise UnformattableBodyFailureTestDouble(_REDACTED_TEST_DOUBLE)
        return {"not_a_real_summary": True}

    monkeypatch.setattr(pad_history, "TemporaryDirectory", TemporaryDirectoryFailureTestDouble)
    monkeypatch.setattr(pad_history, "_exercise", exercise_failure_test_double)
    check_pad_history_failure(pinned_pad_history_test_double, capsys, *messages)
    assert observed == steps
    assert all(not directory.exists() for directory in created)


@pytest.mark.parametrize(("fault", "message"), (
    ("dependency", "dependencies/missing-dependency"),
    ("archive", "fixture-manifest/io-failed [B0]"),
))
def test_pad_history_distinguishes_missing_dependency_from_fixture_io(
    fault, message, pinned_pad_history_test_double, monkeypatch, capsys,
):
    real_import = builtins.__import__
    calls = []

    def missing_dependency_test_double(name, *args, **kwargs):
        if name == "jlceda_sipi.adapters.jlceda._project":
            calls.append("dependency")
            raise ModuleNotFoundError(_REDACTED_TEST_DOUBLE, name=_REDACTED_TEST_DOUBLE)
        return real_import(name, *args, **kwargs)

    def fixture_io_failure_test_double(_root, _design, _form, case, *, variant):
        assert (case, variant) == ("B0", None)
        calls.append("archive")
        raise OSError(5, _REDACTED_TEST_DOUBLE, _REDACTED_TEST_DOUBLE)

    if fault == "dependency":
        monkeypatch.setattr(builtins, "__import__", missing_dependency_test_double)
    else:
        # The V03 checkout need not contain the later pad witness contract.
        # The injected I/O fault must stop before this unused stand-in is called.
        pad_centers_import_only_test_double = object()
        monkeypatch.setattr(contracts, "pad_centers", pad_centers_import_only_test_double, raising=False)
    monkeypatch.setattr(pad_history, "_archive", fixture_io_failure_test_double)
    check_pad_history_failure(pinned_pad_history_test_double, capsys, message)
    assert calls == [fault]


@pytest.mark.parametrize(("fault", "message", "calls"), (
    ("inventory-before", "inventory-before/io-failed [legacy-redacted]", ["inventory"]),
    ("start", "checker/start-failed [legacy-redacted]", ["inventory", "checker"]),
    ("timeout", "checker/timeout-45s [legacy-redacted]", ["inventory", "checker"]),
    ("stdout-decode", "checker/decode-failed [legacy-redacted]", ["inventory", "checker"]),
    ("stderr-decode", "checker/decode-failed [legacy-redacted]", ["inventory", "checker"]),
    ("inventory-after", "inventory-after/io-failed [legacy-redacted]", ["inventory", "checker", "inventory"]),
    ("inventory-changed", "inventory-after/changed [legacy-redacted]: temporary input data or modification time changed",
     ["inventory", "checker", "inventory"]),
    ("result", "result-check/mismatch [legacy-redacted]: incorrect directed nm rows or output when redacted",
     ["inventory", "checker", "inventory"]),
))
def test_pad_history_checker_failure_is_fixed_and_never_retried(
    fault, message, calls, pinned_pad_history_test_double, monkeypatch, capsys,
):
    observed, roots = [], []
    real_inventory = pad_history._inventory
    poison = _REDACTED_TEST_DOUBLE.encode("ascii")

    def inventory_failure_test_double(root):
        observed.append("inventory")
        requested = "inventory-before" if observed.count("inventory") == 1 else "inventory-after"
        if fault == requested:
            raise OSError(5, _REDACTED_TEST_DOUBLE, _REDACTED_TEST_DOUBLE)
        return real_inventory(root)

    def checker_process_failure_test_double(command, **kwargs):
        observed.append("checker")
        assert kwargs["timeout"] == 45 and kwargs["capture_output"] and not kwargs["check"]
        assert not {"encoding", "text", "universal_newlines"} & kwargs.keys()
        if fault == "start":
            raise FileNotFoundError(2, _REDACTED_TEST_DOUBLE, _REDACTED_TEST_DOUBLE)
        if fault == "timeout":
            raise TimeoutExpired(command, 45, output=poison, stderr=poison)
        if fault == "inventory-changed":
            (kwargs["cwd"] / "new-TEST_DOUBLE.bin").write_bytes(poison)
        output = poison if fault == "result" else b""
        if fault == "stdout-decode":
            output = b"\xff" + poison
        errors = b"\xff" + poison if fault == "stderr-decode" else (pad_history._BLOCKED + "\r\n").encode("ascii")
        return CompletedProcess(command, 2, output, errors)

    def check_once_test_double(root, _inputs):
        roots.append(root)
        script = root / "unexecuted-TEST_DOUBLE.py"
        archive = pad_history._Archive(script, script, script, script, "fixture", "fixture", "fixture", "fixture")
        return pad_history._run_check(root, "legacy-redacted", script, (archive,) * 3,
                                      stdout="", required=(), binding=False)

    monkeypatch.setattr(pad_history, "_inventory", inventory_failure_test_double)
    monkeypatch.setattr(pad_history.subprocess, "run", checker_process_failure_test_double)
    monkeypatch.setattr(pad_history, "_exercise", check_once_test_double)
    check_pad_history_failure(pinned_pad_history_test_double, capsys, message)
    assert observed == calls and len(roots) == 1 and not roots[0].exists()


@pytest.mark.parametrize(("fault", "message"), (
    ("read", "external-input-recheck/pin-rejected: check_capture_history.py: cannot read pinned B02 input"),
    ("bytes", "external-input-recheck/pin-rejected: check_capture_history.py: unexpected B02 input SHA-256"),
    ("mtime", "external-input-recheck/changed: pinned B02 input modification time changed"),
))
def test_pad_history_external_pin_recheck_is_distinct_from_initial_pin(
    fault, message, pinned_pad_history_test_double, monkeypatch, capsys,
):
    target = pinned_pad_history_test_double / "check_capture_history.py"
    roots, reads = [], []
    original_open = Path.open

    def source_read_failure_test_double(path, mode="r", *args, **kwargs):
        if path == target and mode == "rb":
            reads.append(path)
            if roots and fault == "read":
                raise PermissionError(13, _REDACTED_TEST_DOUBLE, _REDACTED_TEST_DOUBLE)
        return original_open(path, mode, *args, **kwargs)

    def source_change_test_double(root, _inputs):
        roots.append(root)
        if fault == "bytes":
            target.write_bytes(b"changed TEST_DOUBLE")
        if fault == "mtime":
            info = target.stat()
            utime(target, ns=(info.st_atime_ns, info.st_mtime_ns - 2_000_000_000))
        return {"not_a_real_summary": True}

    monkeypatch.setattr(Path, "open", source_read_failure_test_double)
    monkeypatch.setattr(pad_history, "_exercise", source_change_test_double)
    check_pad_history_failure(pinned_pad_history_test_double, capsys, message)
    assert len(reads) == 2 and len(roots) == 1 and not roots[0].exists()


@pytest.fixture
def golden_pad_delta_test_double():
    # Decimal pencil checks of the authored synthetic placements and the
    # independently specified manual offsets. No B02 executable or product result.
    return (
        "PAD_DELTA_NM B0 P_from api_minus_manual=(+1260,+1260) saved_minus_manual=(+117,+117) saved_minus_api=(-1143,-1143)\n"
        "PAD_DELTA_NM B0 P_to api_minus_manual=(+1143,+950) saved_minus_manual=(+0,+315) saved_minus_api=(-1143,-635)\n"
        "PAD_DELTA_NM B0 N_from api_minus_manual=(+635,+1510) saved_minus_manual=(-254,+367) saved_minus_api=(-889,-1143)\n"
        "PAD_DELTA_NM B0 N_to api_minus_manual=(+763,+635) saved_minus_manual=(-126,+0) saved_minus_api=(-889,-635)\n"
        "PAD_DELTA_NM Bwrong P_from api_minus_manual=(+940,+760) saved_minus_manual=(+305.0254,+252) saved_minus_api=(-634.9746,-508)\n"
        "PAD_DELTA_NM Bwrong P_to api_minus_manual=(+1360,+1760) saved_minus_manual=(+1487,+2014) saved_minus_api=(+127,+254)\n"
        "PAD_DELTA_NM Bwrong N_from api_minus_manual=(+2210,+360) saved_minus_manual=(+1829.0254,-148) saved_minus_api=(-380.9746,-508)\n"
        "PAD_DELTA_NM Bwrong N_to api_minus_manual=(+1940,+2210) saved_minus_manual=(+2321,+2464) saved_minus_api=(+381,+254)\n"
        "PAD_DELTA_NM B1 P_from api_minus_manual=(+460,+2125) saved_minus_manual=(+587,+2125) saved_minus_api=(+127,+0)\n"
        "PAD_DELTA_NM B1 P_to api_minus_manual=(+810,+625) saved_minus_manual=(-206,+371) saved_minus_api=(-1016,-254)\n"
        "PAD_DELTA_NM B1 N_from api_minus_manual=(+510,+1806) saved_minus_manual=(+891,+1806) saved_minus_api=(+381,+0)\n"
        "PAD_DELTA_NM B1 N_to api_minus_manual=(+1139.99999,+1514) saved_minus_manual=(+377.99999,+1260) saved_minus_api=(-762,-254)\n"
    )


def test_pad_history_expected_decimal_rows_match_independent_pencil_checks(golden_pad_delta_test_double):
    design_centers_test_double = {"centerlines": {
        "x_breakpoints_nm": [5_000_000, 25_000_000, 35_000_000, 65_000_000],
        "p": {"y_nm": 5_127_000}, "n": {"y_nm": 4_873_000},
    }}
    assert pad_history._expected_output(design_centers_test_double) == golden_pad_delta_test_double


def test_pad_history_checker_rejects_every_swapped_sign_and_invalid_row(golden_pad_delta_test_double):
    expected = golden_pad_delta_test_double
    result = CompletedProcess([], 2, expected, pad_history._BLOCKED + "\n")
    pad_history._check_output(result, "fixture-test-double", expected, ())
    fields = list(re.finditer(r"[+-][0-9]+(?:\.[0-9]+)?", expected))
    assert len(fields) == 72
    for item in fields:
        i = item.start()
        altered = expected[:i] + ("+" if expected[i] == "-" else "-") + expected[i + 1:]
        with pytest.raises(pad_history.PadHistoryError, match="incorrect directed nm rows"):
            pad_history._check_output(CompletedProcess([], 2, altered, result.stderr), "fixture-test-double", expected, ())
    rows = expected.splitlines(keepends=True)
    mutants = (
        "".join(rows[:-1]), "".join((rows[1], rows[0], *rows[2:])), "".join((rows[0], *rows)),
        expected.replace("Bwrong", "B0", 1), expected.replace("P_from", "P_to", 1),
        expected.replace("PAD_DELTA_NM", "PAD_DELTA_UM", 1),
        expected.replace("+305.0254", "+305", 1), expected.replace("+0,+315", "+0.0,+315", 1),
    )
    for altered in mutants:
        with pytest.raises(pad_history.PadHistoryError, match="incorrect directed nm rows"):
            pad_history._check_output(CompletedProcess([], 2, altered, result.stderr), "fixture-test-double", expected, ())


def test_pad_history_checker_rejects_redaction_or_blocker_regressions(golden_pad_delta_test_double):
    final = pad_history._BLOCKED + "\n"
    one_line = golden_pad_delta_test_double.splitlines(keepends=True)[0]
    need_plane = ("B1 - UNKNOWN_PLANE",)
    pad_history._check_output(CompletedProcess([], 2, "", "B1 - UNKNOWN_PLANE\n" + final), "fixture", "", need_plane)
    for result, message in (
        (CompletedProcess([], 0, "", final), "expected a blocked B02 invocation"),
        (CompletedProcess([], 2, "", final), "expected B02 blocker missing"),
        (CompletedProcess([], 2, one_line, "B1 - UNKNOWN_PLANE\n" + final), "output when redacted"),
        (CompletedProcess([], 2, "", "B1 - UNKNOWN_PLANE\n" + one_line + final), "unredacted"),
        (CompletedProcess([], 2, "", "B1 - UNKNOWN_PLANE\nB1 C:/invented-private-source LEAKED\n" + final), "unredacted"),
    ):
        with pytest.raises(pad_history.PadHistoryError, match=message):
            pad_history._check_output(result, "fixture", "", need_plane)


def test_pad_history_checker_rejects_missing_extra_or_duplicate_candidate_blockers():
    first = "B0:12 P_from_pad_center CAPTURE_SAVED_PAD_CENTER_MISMATCH"
    second = "B1:19 N_to_pad_center CAPTURE_SAVED_PAD_CENTER_MISMATCH"
    unrelated = "B0:19 N_to_pad_center CAPTURE_SAVED_PAD_CENTER_MISMATCH"

    def check(lines):
        result = CompletedProcess([], 2, "", "\n".join((*lines, pad_history._BLOCKED, "")))
        pad_history._check_output(result, "fixture", "", (first, second))

    check((first, second))
    with pytest.raises(pad_history.PadHistoryError, match="expected B02 blocker missing"):
        check((first,))
    for extra in (unrelated, second):
        with pytest.raises(pad_history.PadHistoryError, match="unexpected or unredacted"):
            check((first, second, extra))


def test_pad_history_inventory_detects_metadata_only_and_byte_only_writes(tmp_path):
    entry = tmp_path / "input-TEST_DOUBLE.bin"
    entry.write_bytes(b"fixture only")
    original = pad_history._inventory(tmp_path)
    info = entry.stat()
    utime(entry, ns=(info.st_atime_ns, info.st_mtime_ns - 2_000_000_000))
    assert pad_history._inventory(tmp_path) != original
    entry.write_bytes(b"edited fixture")
    utime(entry, ns=(info.st_atime_ns, info.st_mtime_ns))
    state = pad_history._inventory(tmp_path)
    assert state[entry.name][0] == original[entry.name][0]
    assert state[entry.name][1] != original[entry.name][1]


def test_pad_history_off_grid_fixture_has_matching_manual_and_rectangle_without_nominal_centers():
    for center, extent, manual in pad_history._OFF_GRID_PADS:
        x, y = map(lambda value: Fraction(str(value)), center)
        x0, y0, x1, y1 = map(lambda value: Fraction(str(value)), extent)
        assert (x, y) == ((x0 + x1) / 2, (y0 + y1) / 2)
        assert (x1 - x0, y1 - y0) == (Fraction("19.68"), Fraction("5.9"))
        assert tuple(v * 25400 for v in (x, y)) == tuple(Fraction(v) * 1_000_000 for v in manual.split(";"))
        assert x * 10 % 1 and y * 10 % 1
        assert all(v not in {5_000_000, 65_000_000, 5_127_000, 4_873_000} for v in (x * 25400, y * 25400))


@pytest.mark.parametrize("leak", ("incomplete-route", "off-grid-raw-only"))
def test_pad_history_checker_detects_old_B02_partial_disclosure(leak, golden_pad_delta_test_double):
    required = (("B1 - CAPTURE_ROUTE_SHAPE_MISMATCH",) if leak == "incomplete-route" else
                ("B1 - PAD_SOURCE_WITNESS_FILE_INVALID", "B1 - UNKNOWN_PLANE"))
    clean = "\n".join((*required, pad_history._BLOCKED, ""))
    pad_history._check_output(CompletedProcess([], 2, "", clean), "fixture-test-double", "", required)
    if leak == "incomplete-route":
        invalid = CompletedProcess([], 2, golden_pad_delta_test_double, clean)
        reason = "output when redacted"
    else:
        invalid = CompletedProcess([], 2, "", clean.replace(pad_history._BLOCKED,
                                                            pad_history._B1_RAW_ONLY + "\n" + pad_history._BLOCKED))
        reason = "unexpected or unredacted"
    with pytest.raises(pad_history.PadHistoryError, match=reason):
        pad_history._check_output(invalid, "fixture-test-double", "", required)


def test_preflight_never_reserves_existing_or_input_directories(tmp_path):
    inputs = tmp_path / "source"
    inputs.mkdir()
    existing = tmp_path / "previous"
    existing.mkdir()
    sentinel = existing / "report.html"
    sentinel.write_bytes(b"old")
    for target, error in (
        (existing, "new directory"),
        (inputs / "child", "outside all input directories"),
        (tmp_path / "missing-parent" / "child", "parent directory"),
    ):
        with pytest.raises(replay.ReplayError, match=error):
            replay.new_output(target, (inputs,))
    proposed = tmp_path / "new"
    assert replay.new_output(proposed, (inputs,)) == proposed
    assert not proposed.exists() and sentinel.read_bytes() == b"old"


def test_pin_verifies_input_bytes_without_normalizing_newlines(tmp_path):
    source = tmp_path / "sample.json"
    frozen = b'{"shape": "v03 preflight test double"}\n'
    pin = sha256(frozen).hexdigest()
    source.write_bytes(frozen)
    assert replay.pinned(source, pin, "sample") == frozen
    source.write_bytes(frozen.replace(b"\n", b"\r\n"))
    with pytest.raises(replay.ReplayError, match="sample: unexpected input SHA-256"):
        replay.pinned(source, pin, "sample")


def test_wrong_manifest_fails_before_creating_any_output(tmp_path, capsys):
    source = tmp_path / "source"
    source.mkdir()
    (source / "fixture-inputs.json").write_bytes(b"{}")
    target = tmp_path / "new"
    assert replay.main(["--fixtures", str(source), "--raw-a", str(source / "raw.json"), "--out", str(target)]) == 1
    assert "fixture-inputs.json: unexpected input SHA-256" in capsys.readouterr().err
    assert not target.exists()


def diagnostic_test_double(code, path, message, ids=()):
    return Diagnostic(Stage.NORMALIZE, code, path, message, primitive_ids=ids)


def open_slot_test_double():
    all_traces = ("B-P-S1", "B-N-S1", "B-P-S2", "B-N-S2", "B-P-S3", "B-N-S3")
    slot = "B-SYNTHETIC-L2-FILL"
    return tuple(diagnostic_test_double("PLANE_GAP", "/pours/0/fills", message, ids) for message, ids in (
        ("declared board return rectangle has a hole", (*all_traces, slot)),
        ("s2: hole", ("B-P-S2", "B-N-S2", slot)),
    ))


def test_a_requires_two_distinct_blocked_return_checks():
    ids = ("aaddcabf4ddb2e20", "b47df379c1f5d6b7", "8ae04fdd0c579834")
    line = diagnostic_test_double("UNKNOWN_PLANE", "/pours/0/fill_status", "s1: unknown", ids)
    band = replace(line, message="declared board return rectangle is unknown")
    capture_notice = replace(line, stage=Stage.CAPTURE, path="/pours", blocking=False)
    replay.check_diagnostics("A", (capture_notice, line, band))
    for items in ((line, line), (line, replace(band, blocking=False)), (line, replace(band, primitive_ids=ids[:2]))):
        with pytest.raises(replay.ReplayError, match="wrong blocking diagnostics"):
            replay.check_diagnostics("A", items)


@pytest.mark.parametrize("case, items", (
    ("C-missing-thickness", (diagnostic_test_double("MISSING_THICKNESS", "/layers/1/thickness", "layer 'D1'"),)),
    ("C-t-branch", (diagnostic_test_double("BRANCH", "/lines/0", "branch", ("B-P-S1", "B-P-S2", "C-P-T1")),)),
    ("C-plane-slot", open_slot_test_double()),
))
def test_c_requires_specific_field_or_primitive_diagnostics(case, items):
    replay.check_diagnostics(case, items)
    for fault in (replace(items[0], path="/wrong-field"), replace(items[0], code="UNKNOWN_PLANE")):
        with pytest.raises(replay.ReplayError, match="wrong blocking diagnostics"):
            replay.check_diagnostics(case, (fault, *items[1:]))


@pytest.mark.parametrize("index", (0, 1))
def test_slot_prohibits_spurious_or_out_of_scope_primitive(index):
    items = list(open_slot_test_double())
    items[index] = replace(items[index], primitive_ids=(*items[index].primitive_ids, "unrelated-primitive"))
    with pytest.raises(replay.ReplayError, match="wrong blocking diagnostics"):
        replay.check_diagnostics("C-plane-slot", items)


def decision_test_double(has_room):
    """Only the verifier is under test; not product scores or the choice algorithm."""
    codes = {"W": "WIDTH_OUT_OF_RANGE", "C": "FIXED_CENTERLINES:s2", "T": "TOTAL_WIDTH_EXCEEDED"}
    # Hand-tabulated reason keys in width/gap order, independent of the verifier formula.
    b = ("WC", "WC", "W", "WC", "W", "WC", "", "TC", "TC")
    c = ("WC", "WTC", "WT", "WTC", "WT", "WTC", "T", "TC", "TC")
    rows = tuple(Candidate(w * 25400, g * 25400, CandidateStatus.REJECTED if keys else CandidateStatus.FEASIBLE,
                           tuple(codes[k] for k in keys))
                 for (w, g), keys in zip(product((3, 4, 5), (5, 6, 7)), b if has_room else c, strict=True))
    return Decision(DecisionStatus.CHANGE if has_room else DecisionStatus.INFEASIBLE,
                    rows, True, 6 if has_room else None)


def test_b0_accepts_only_frozen_preferred_size_and_unique_grid():
    decision = decision_test_double(has_room=True)
    replay.check_decision("B0", decision)
    with pytest.raises(replay.ReplayError, match="preferred dimensions"):
        replay.check_decision("B0", replace(decision, preferred_index=4))
    with pytest.raises(replay.ReplayError, match="incomplete candidate grid"):
        replay.check_decision("B0", replace(decision, candidates=(*decision.candidates, decision.candidates[0])))


def test_b1_keep_does_not_claim_candidate_enumeration():
    keep = Decision(DecisionStatus.KEEP, (), False)
    replay.check_decision("B1", keep)
    with pytest.raises(replay.ReplayError, match="should not enumerate changes"):
        replay.check_decision("B1", replace(keep, complete=True))


def test_infeasible_does_not_mask_uncomputed_candidate():
    decision = decision_test_double(has_room=False)
    replay.check_decision("C-no-room", decision)
    row = replace(decision.candidates[0], status=CandidateStatus.UNKNOWN)
    with pytest.raises(replay.ReplayError, match="unexpected feasibility"):
        replay.check_decision("C-no-room", replace(decision, candidates=(row, *decision.candidates[1:])))


def test_infeasible_rejects_total_width_reasons_swapped_with_same_count():
    decision = decision_test_double(has_room=False)
    first, second, *others = decision.candidates
    mutated = (replace(first, reasons=second.reasons), replace(second, reasons=first.reasons), *others)
    assert sum("TOTAL_WIDTH_EXCEEDED" in c.reasons for c in mutated) == 8
    with pytest.raises(replay.ReplayError, match="76200/127000 nm: wrong rejection reasons"):
        replay.check_decision("C-no-room", replace(decision, candidates=mutated))


@pytest.mark.parametrize("case, has_room", (("B0", True), ("Bwrong", True), ("C-no-room", False)))
def test_candidate_cannot_omit_center_distance_even_if_other_reasons_are_unchanged(case, has_room):
    decision = decision_test_double(has_room)
    first, *others = decision.candidates
    mutated = replace(first, reasons=("WIDTH_OUT_OF_RANGE",))
    with pytest.raises(replay.ReplayError, match="76200/127000 nm: wrong rejection reasons"):
        replay.check_decision(case, replace(decision, candidates=(mutated, *others)))


def test_eye_counts_intervals_and_checks_published_phase_grid():
    ui = 125e-12
    step = ui / 128
    phase = tuple(i * step for i in range(129))
    assert replay.check_eye_phase(phase, step, ui, 128) == 128
    short_grid = tuple(i * (ui / 127) for i in range(128))
    for bad_phase, dt in ((short_grid, ui / 127), (phase, 0.99 * step),
                          ((*phase[:50], phase[50] + 0.1 * step, *phase[51:]), step)):
        with pytest.raises(replay.ReplayError, match="eye phase does not span one UI"):
            replay.check_eye_phase(bad_phase, dt, ui, 128)


def path_test_double(revision="B0", middle=(76200, 177800)):
    template = loads(Snapshot, (replay.ROOT / "examples/design/neck.snapshot.json").read_bytes())
    positions = (0.005, 0.025, 0.035, 0.065)
    segments = []
    for i, (old, (w, gap)) in enumerate(zip(
        template.segments, ((127000, 127000), middle, (127000, 127000)), strict=True,
    )):
        p = replace(old.p, ids=(f"B-P-S{i + 1}",), start_m=(positions[i], 0.005127), end_m=(positions[i + 1], 0.005127))
        n = replace(old.n, ids=(f"B-N-S{i + 1}",), start_m=(positions[i], 0.004873), end_m=(positions[i + 1], 0.004873))
        segments.append(replace(old, id=f"s{i + 1}", p=p, n=n, width_m=w / 1e9, gap_m=gap / 1e9))
    source = replace(template.source, board_id="synthetic:B02-board-B", revision=revision)
    stack = replace(template.stack, provenance="B02 frozen synthetic design (test double)")
    return replace(template, source=source, stack=stack, segments=tuple(segments))


def test_snapshot_rejects_sub_nm_dimension_change_or_other_stack():
    snapshot = path_test_double()
    segments = snapshot.segments
    selection = Selection(snapshot.pair)
    replay.check_snapshot(snapshot, selection, "B0", (76200, 177800))
    changed = replace(segments[1], width_m=segments[1].width_m + 0.25e-9, gap_m=segments[1].gap_m - 0.25e-9)
    with pytest.raises(replay.ReplayError, match="s2 has wrong dimensions"):
        replay.check_snapshot(replace(snapshot, segments=(segments[0], changed, segments[2])),
                              selection, "B0", (76200, 177800))
    with pytest.raises(replay.ReplayError, match="snapshot stack or coating source"):
        replay.check_snapshot(replace(snapshot, stack=replace(snapshot.stack, coat_m=0)),
                              selection, "B0", (76200, 177800))


@pytest.fixture(scope="module")
def path_evidence_test_doubles():
    staged = {name: (replay.TEMPLATES / template).read_bytes() for name, template in (
        ("setup.json", "setup.v1.json"), ("mesh.json", "mesh-policy.v1.json"),
    )}
    setup = loads(Setup, staged["setup.json"])
    mesh = loads(MeshPolicy, staged["mesh.json"])
    bundles = {}
    for label, revision, middle, mid_z in (
        ("base", "B0", (76200, 177800), 130),
        ("alternate", "Bwrong", (101600, 152400), 115),
        ("preferred", "B0", (127000, 127000), 100),
    ):
        snapshot = path_test_double(revision, middle)
        sections = {}
        for sid, seg in enumerate(snapshot.segments, start=1):
            section, key = replay.section_expectation(snapshot.stack, seg)
            z, delay = (mid_z if sid == 2 else 100), 6e-9
            cap, ind = 2 * delay / z, z * delay / 2
            c = ((cap, 0.0), (0.0, cap))
            sections[seg.id] = SectionResult(
                key, "fv2d-n04-v1", section, mesh, SectionStatus.CONVERGED,
                (MeshLevel(0, "base", 1e-6, 50, 1, 0, 0, z, delay),
                 MeshLevel(1, "base", 5e-7, 100, 1, 0, 0, z, delay)),
                ("Prescribed ideal line test double; not a field result",),
                SectionValues(c, c, ((ind, 0.0), (0.0, ind)), z, delay),
            )
        response = evaluate_eye(snapshot, sections, setup, include_tdr=True)
        bundles[label] = (snapshot, middle, sections, response)
    return staged, setup, bundles


def publish_path_test_double(directory, staged, setup, bundle, *, response=None, fault=None):
    snapshot, _, sections, original = bundle
    response = original if response is None else response
    writer = RunWriter(directory)
    for name, data in staged.items():
        writer.write_bytes(name, data)
        writer.write_bytes("inputs/" + name, data)
    writer.write_json("snapshot.json", snapshot)
    rows, written = [], set()
    for sid, record in sections.items():
        path = f"sections/{record.section_key}.json"
        rows.append({"segment_id": sid, "section_path": path})
        if path not in written:
            if fault == "wrong-stack" and sid == "s2":
                record = replace(record, section=replace(record.section, er=4.4, lower_m=0.0002032))
            if fault == "wrong-mesh" and sid == "s2":
                record = replace(record, mesh=replace(record.mesh, far_extent_factor=9))
            if fault == "wrong-section-key" and sid == "s2":
                record = replace(record, section_key="7" * 64)
            writer.write_json(path, record)
            written.add(path)
    writer.write_json("section-index.json", {"version": "1.0", "segments": rows})
    writer.write_json("response.json", response)
    for name, columns, rows in replay.curve_tables(response):
        if fault == "wrong-loaded-csv" and name == "sdd.csv":
            first, *rest = rows
            rows = [(*first[:5], 0.123, *first[6:]), *rest]  # change only load_over_open_re
        writer.write_bytes(name, replay.csv_bytes(columns, rows))
    z_by_segment = {sid: result.values.zdiff_ohm for sid, result in sections.items()}
    deviation = {sid: abs(z - 100) / 100 for sid, z in z_by_segment.items()}
    worst = max(deviation, key=deviation.get)
    seg = next(s for s in snapshot.segments if s.id == worst)
    point = WorstPoint(worst, seg.p.ids + seg.n.ids, z_by_segment[worst], deviation[worst])
    writer.finish(Run("path-evidence-test-double", RunStatus.COMPLETE, "selected-path", "v03-test-double", (),
                      selection=setup.selection, worst_point=point,
                      comparison_key=comparison_key({"scope": "v03-test-double", "revision": snapshot.source.revision})))
    return load_run(directory)  # Prove K03 accepts both the trusted and the misleading publication.


@pytest.mark.parametrize("fault, message", (
    ("stale-case", "independent waves do not match"),
    ("stale-time", "time-domain evidence does not match"),
    ("wrong-stack", "indexed section does not match"),
    ("wrong-mesh", "indexed section does not match"),
    ("wrong-section-key", "indexed section does not match"),
    ("wrong-loaded-csv", "sdd.csv: CSV differs"),
))
def test_checked_path_rejects_resealed_foreign_evidence(tmp_path, path_evidence_test_doubles, fault, message):
    staged, setup, bundles = path_evidence_test_doubles
    bundle = bundles["preferred" if fault == "stale-time" else "base"]
    snapshot, middle, _, response = bundle
    ok = publish_path_test_double(tmp_path / "valid", staged, setup, bundle)
    assert replay.path_evidence(ok, staged, snapshot.source.revision, middle)["frequency_points"] == 1191
    if fault == "stale-case":
        response = bundles["preferred"][-1]
    if fault == "stale-time":
        wrong = bundles["alternate"][-1]
        response = replace(response, timebase=wrong.timebase, tdr=wrong.tdr, eye=wrong.eye)  # frequency unchanged
    mixed = publish_path_test_double(tmp_path / "misleading", staged, setup, bundle, response=response, fault=fault)
    with pytest.raises(replay.ReplayError, match=message):
        replay.path_evidence(mixed, staged, snapshot.source.revision, middle)


def test_report_links_cannot_target_other_svg_segment():
    snapshot = path_test_double()
    html = f'<section id="layout">{_BoardLinks(snapshot).render()}</section>'
    replay.check_report_graphics(html, snapshot)
    for leg in ("p", "n"):
        source, target = f'id="trace-1-{leg}"', f'id="trace-0-{leg}"'
        html = html.replace(source, 'id="temporary"').replace(target, source).replace('id="temporary"', target)
    with pytest.raises(replay.ReplayError, match="wrong or duplicate SVG target"):
        replay.check_report_graphics(html, snapshot)


@pytest.mark.parametrize("graphic", (
    '<svg><g id="segment-0"><g id="trace-0-p"><line x1="0" y1="1" x2="2" y2="1"/></g></g></svg>',
    '<figure><svg><polyline points="0,0 1,1"/></svg></figure>',
))
def test_blocked_report_allows_no_reused_board_or_curve(graphic):
    html = '<body><section id="layout">缺少快照</section><section id="curves">无曲线</section></body>'
    replay.check_report_graphics(html)
    with pytest.raises(replay.ReplayError, match="blocked report contains a board graphic or result curve"):
        replay.check_report_graphics(html.replace("</body>", graphic + "</body>"))


def publish_failed_report_test_double(directory, source, html):
    """Use real K03 publication for known H01 HTML and mutations of only that HTML."""
    writer = RunWriter(directory)
    writer.write_json("report.json", {
        "version": "1.0", "source_id": source.run.id, "source_status": source.run.status,
        "source_manifest_sha256": source.manifest_sha256, "source_evidence_directory": "evidence",
    })
    for name in sorted(replay.files(source) | {"run.json", "manifest.json"}):
        writer.write_bytes(f"evidence/{name}", (source.directory / name).read_bytes())
    writer.write_bytes("report.html", html.encode("utf-8"))
    writer.finish(replace(source.run, id=f"report-{directory.name}-test-double", artifacts=(), parents=()))
    return load_run(writer.directory, allow_incomplete=True)


def test_resealed_failure_report_requires_each_blocking_row(tmp_path):
    raw = Run("slot-diagnostic-test", RunStatus.PARTIAL, "selected-path", "v03-test-double", (),
              diagnostics=Diagnostics(open_slot_test_double()))
    analysis = RunWriter(tmp_path / "source").finish(raw)
    html = render(analysis)

    replay.check_report(analysis, publish_failed_report_test_double(tmp_path / "valid", analysis, html))
    pointer = "diagnostics.json#/items/1"
    i = html.index(f"<code>{pointer}</code>")
    local_row = html[html.rindex("<tr>", 0, i):html.index("</tr>", i) + len("</tr>")]
    for name, changed in (
        ("missing", ""), ("duplicate", local_row * 2),
        ("wrong-field", local_row.replace("/pours/0/fills", "/pours/1/fills")),
        ("wrong-code", local_row.replace("PLANE_GAP", "UNKNOWN_PLANE")),
        ("wrong-ids", local_row.replace("B-P-S2（未绘制）", "B-P-S1（未绘制）")),
    ):
        report = publish_failed_report_test_double(tmp_path / name, analysis, html.replace(local_row, changed, 1))
        with pytest.raises(replay.ReplayError, match=r"diagnostics\.json#/items/1:"):
            replay.check_report(analysis, report)


def test_published_failure_cannot_pass_with_stale_success_artifact(tmp_path):
    raw = Run("diagnostic-test", RunStatus.PARTIAL, "selected-path", "v03-test-double", (),
              diagnostics=Diagnostics((diagnostic_test_double("MISSING_THICKNESS", "/layers/1/thickness", "D1"),)))
    clean = tmp_path / "clean"
    RunWriter(clean).finish(raw)
    replay.check_blocked_run(load_run(clean, allow_incomplete=True))
    mixed = tmp_path / "mixed"
    writer = RunWriter(mixed)
    writer.write_bytes("sdd.csv", b"stale-success-test-double")
    writer.finish(raw)
    with pytest.raises(replay.ReplayError, match="success artifact"):
        replay.check_blocked_run(load_run(mixed, allow_incomplete=True))


def comparison_test_double():
    """Only the evidence verifier is under test; these are not G05 product results."""
    keys = tuple(RunRef(f"{role}-test-double", sha256(role.encode()).hexdigest(), "a" * 64)
                 for role in ("before", "prediction", "after"))
    items = tuple(Diagnostic(
        Stage.COMPARE, "ACTUAL_DIMENSION_DIFFERS_FROM_PLAN", f"/after/segments/1/{field}_mm",
        f"s2 vs s2 over 20–30 mm: expected 0.127 mm, read {observed} mm",
        blocking=False, primitive_ids=("B-P-S2", "B-N-S2"),
    ) for field, observed in (("width", "0.1016"), ("gap", "0.1524")))
    return Diff(DiffStatus.PLAN_MISMATCH, *keys, (), 0.25, 0.125, 0.125, 0.5, 0.5, diagnostics=Diagnostics(items))


@pytest.mark.parametrize("mode", ((), ("--identity-controls",)))
def test_g05_requires_fixed_index_before_entering_any_test_double(tmp_path, capsys, monkeypatch, mode):
    fixtures = tmp_path / "not-b02"
    fixtures.mkdir()
    (fixtures / "fixture-inputs.json").write_bytes(b"{}")
    monkeypatch.setattr(g05, "_joint_api", lambda: None)  # No backend code should be reached.
    monkeypatch.setattr(g05, "_exercise", lambda *args: pytest.fail("unpinned fixture reached the control"))
    monkeypatch.setattr(g05, "_exercise_identity", lambda *args: pytest.fail("unpinned fixture reached the control"))
    assert g05.main(["--fixtures", str(fixtures), *mode]) == 1
    messages = capsys.readouterr()
    assert messages.out == "" and "fixture-inputs.json: unexpected input SHA-256" in messages.err
    assert str(fixtures) not in messages.err


@pytest.mark.parametrize("mode", ((), ("--identity-controls",)))
def test_g05_rejects_missing_joint_dependencies_without_cli_execution(tmp_path, capsys, monkeypatch, mode):
    def unavailable(name):
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(g05, "import_module", unavailable)
    assert g05.main(["--fixtures", str(tmp_path), *mode]) == 1
    messages = capsys.readouterr()
    assert messages.out == "" and g05.JOINT_REQUIRED in messages.err and str(tmp_path) not in messages.err


@pytest.mark.parametrize("field, value, recipe", (
    (None, None, b'["project","pcb/\\u677f.epcb2","document"]'),
    ("project_uuid", "other-project", b'["other-project","pcb/\\u677f.epcb2","document"]'),
    ("relative_pcb_path", "pcb/renamed.epcb2", b'["project","pcb/renamed.epcb2","document"]'),
    ("pcb_document_uuid", "other-document", b'["project","pcb/\\u677f.epcb2","other-document"]'),
))
def test_g05_identity_double_uses_all_three_d01_inputs_without_native_sources(tmp_path, field, value, recipe):
    frozen_bytes = (replay.TEMPLATES / "raw-board.v1.json").read_bytes()
    index = tmp_path / "not-a-project" / "ignored-index.eprj3"
    baseline = g05._BoardIdentity("project", "pcb/板.epcb2", "document")
    board0, raw0 = g05._identity_observation(d01_project, index, baseline, frozen_bytes)
    identity = baseline if field is None else baseline._replace(**{field: value})
    board, raw = g05._identity_observation(d01_project, index, identity, frozen_bytes)
    assert raw.board_id == sha256(recipe).hexdigest()
    assert (board.index, board.relative_path, board.document.uuid) == (
        index, identity.relative_pcb_path, identity.pcb_document_uuid,
    )
    assert board.document.title == board0.document.title
    assert (board.index_sha256, board.file_sha256, board.document.state_sha256) == (
        board0.index_sha256, board0.file_sha256, board0.document.state_sha256,
    )
    assert (raw.board_id == raw0.board_id) == (raw.input_sha256 == raw0.input_sha256) == (field is None)
    assert replace(raw, board_id=raw0.board_id, input_sha256=raw0.input_sha256) == raw0
    assert raw.editor_version == g05.IDENTITY_TEST_DOUBLE and list(tmp_path.iterdir()) == []


def test_g05_same_logical_revision_control_has_different_projection_and_pcb_byte_markers(tmp_path):
    frozen = json.loads((replay.TEMPLATES / "raw-board.v1.json").read_bytes())
    index = tmp_path / "not-a-project" / "ignored-index.eprj3"
    board0, raw0 = g05._identity_observation(d01_project, index, g05._IDENTITY, replay.json_bytes(frozen))
    frozen["lines"][0]["width"] *= 1.25
    altered = replay.json_bytes(frozen)
    board1, raw1 = g05._identity_observation(d01_project, index, g05._IDENTITY, altered)
    stale, stale_raw = g05._identity_observation(
        d01_project, index, g05._IDENTITY, altered, reused_revision=raw0.revision,
    )
    assert loads(RawBoard, altered).lines == stale_raw.lines == raw1.lines != raw0.lines
    assert stale_raw.board_id == raw1.board_id == raw0.board_id
    assert stale.document.state_sha256 == stale_raw.revision == raw0.revision != raw1.revision
    assert len({stale_raw.input_sha256, raw1.input_sha256, raw0.input_sha256}) == 3
    assert stale.file_sha256 == board1.file_sha256 != board0.file_sha256
    assert list(tmp_path.iterdir()) == []


def test_g05_snapshot_requires_the_exact_stub_revision_and_cannot_pass_offline_verifier():
    source = SnapshotSource("jlceda-cli", "b" * 64, "c" * 64, "mm", g05.TEST_DOUBLE, "d" * 64)
    snapshot = replace(path_test_double(), source=source)
    selection = Selection(snapshot.pair)
    middle = (76200, 177800)
    replay.check_snapshot(snapshot, selection, "B0", middle, captured_source=source)
    for wrong_source in (None, replace(source, revision="e" * 64)):
        with pytest.raises(replay.ReplayError, match="board identity"):
            replay.check_snapshot(snapshot, selection, "B0", middle, captured_source=wrong_source)


def test_g05_tied_scores_cannot_mask_both_size_differences():
    diff = comparison_test_double()
    width, gap = diff.diagnostics.items
    wrong = (101600, 152400)
    g05.check_size_diagnostics(diff, wrong)
    ok = replace(diff, status=DiffStatus.COMPARABLE, diagnostics=Diagnostics())
    g05.check_size_diagnostics(ok)
    for wrong_items in (
        (width, width), (gap,), (replace(width, message=gap.message), gap),
        (replace(width, primitive_ids=("B-P-S2", "B-N-S1")), gap),
    ):
        with pytest.raises(g05.replay.ReplayError, match="width|gap"):
            g05.check_size_diagnostics(replace(diff, diagnostics=Diagnostics(wrong_items)), wrong)
    with pytest.raises(g05.replay.ReplayError, match="mismatch"):
        g05.check_size_diagnostics(ok, wrong)


def comparison_panel_test_double(diff):
    return f'<section id="comparison"><h2>原版、预测与实改</h2>{_comparison(diff, False)}</section>'


def test_g05_report_roles_are_not_interchangeable_even_with_equal_metrics():
    diff = comparison_test_double()
    html = comparison_panel_test_double(diff)
    g05.check_comparison_panel(html, diff)
    for stale in (
        html.replace(diff.after.id, diff.prediction.id), html.replace(diff.after.manifest_sha256, diff.before.manifest_sha256),
        html.replace("diff.json#/after", "diff.json#/prediction"),
    ):
        with pytest.raises(g05.replay.ReplayError, match="after: report row"):
            g05.check_comparison_panel(stale, diff)
    extra_row = html.replace("</tbody>", "<tr><td>其他结论</td><td>75%</td></tr></tbody>", 1)
    with pytest.raises(g05.replay.ReplayError, match="extra content|incorrect row count"):
        g05.check_comparison_panel(extra_row, diff)


def test_g05_report_matches_bind_each_index_and_ordered_segment_values():
    diff = replace(comparison_test_double(), matches=(
        SegmentMatch(("base-s1", "base-s2"), ("revised-s1",)),
        SegmentMatch(("base-s3",), ("revised-s2", "revised-s3")),
    ))
    html = comparison_panel_test_double(diff)
    g05.check_comparison_panel(html, diff)
    for changed in (
        html.replace("diff.json#/matches/0", "diff.json#/matches/1", 1),
        html.replace("<td>base-s1、base-s2</td><td>revised-s1</td>", "<td>revised-s1</td><td>base-s1、base-s2</td>", 1),
        html.replace("base-s1、base-s2", "base-s2、base-s1", 1),
    ):
        assert changed != html
        with pytest.raises(g05.replay.ReplayError, match="matches/0: report row"):
            g05.check_comparison_panel(changed, diff)


@pytest.mark.parametrize("blocker", ("SETUP_CHANGED", "INVALID_PARENT_RUN"))
def test_g05_resealed_refusal_report_never_inherits_an_old_rate(tmp_path, blocker):
    has_diff = blocker == "SETUP_CHANGED"
    stage, path, status = ((Stage.COMPARE, "/after/setup", RunStatus.PARTIAL) if has_diff else
                           (Stage.STORAGE, "/actual-capture", RunStatus.FAILED))
    diagnostics = Diagnostics((Diagnostic(
        stage, blocker, path, "G05 report verifier test double: seed metadata 33%, 1.25 recorded",
        primitive_ids=("B-P-S2", "B-N-S2"), hint="Use the fixed Setup",
    ),))
    selection = loads(Setup, (replay.TEMPLATES / "setup.v1.json").read_bytes()).selection if has_diff else None
    source_run = Run("g05-failure-test-double", status, "selected-path", "0.1.0", (),
                     adapter_version="d01-read-v1" if has_diff else None, selection=selection, diagnostics=diagnostics)
    writer = RunWriter(tmp_path / "rejected-compare-test-double")
    diff = None
    if has_diff:
        prior = comparison_test_double()
        diff = Diff(DiffStatus.INCOMPARABLE, prior.before, prior.prediction,
                    replace(prior.after, comparison_key="b" * 64),
                    (SegmentMatch(("s1",), ("s1",)),), diagnostics=diagnostics)
        writer.write_json("diff.json", diff)
        source_run = replace(source_run, parents=(diff.before, diff.prediction, diff.after))
    source = writer.finish(source_run)
    html = render(source)

    def report_with(body, label):
        sealed = publish_failed_report_test_double(tmp_path / label, source, body)
        assert sealed.read_bytes("report.html") == body.encode("utf-8")

        def named_invoke_test_double(name, command, code, status, *, run):
            assert (name, command, code, status, run) == (label, "report", 3, source.run.status, source.directory)
            return sealed, {}

        return g05._report(named_invoke_test_double, label, source, diff)

    assert report_with(html, "pristine") == 3
    marker = '<section id="comparison"><h2>原版、预测与实改</h2>'
    conditions = '<section id="conditions"><h2>工况与模型边界</h2>'
    diagnostic_sha = next(item.sha256 for item in source.run.artifacts if item.path == "diagnostics.json")
    stale = '<p class="comparison-summary">实改改善率：67.809824%</p>'
    integer_rate = "实改改善率（比例）：1"
    mutants = (
        ("old-rate-in-panel", html.replace(marker, marker + stale, 1), "comparison panel|without a Diff"),
        ("old-rate-outside-panel", html.replace("</body>", stale + "</body>", 1), "unsupported comparison"),
        ("old-encoded-rate-in-conditions",
         html.replace(conditions, conditions + "<p>实改<span>改善</span>率：67.809824&#37;</p>", 1),
         "conditions: expected only missing-evidence"),
        ("old-fraction-in-conditions", html.replace(conditions, conditions + "<p>0.6780982394664956</p>", 1),
         "conditions: expected only missing-evidence"),
        ("old-integer-in-conditions", html.replace(conditions, conditions + f"<p>{integer_rate}</p>", 1),
         "conditions: expected only missing-evidence"),
        ("old-integer-instead-of-missing-text", html.replace("未提供已校验的叠层或工况。", integer_rate, 1),
         "conditions: expected only missing-evidence"),
        ("wrong-version", html.replace("0.1.0 /", "9.1.0 /", 1), "identity differs"),
        ("wrong-artifact-sha", html.replace(diagnostic_sha, "f" * 64, 1), "diagnostics.json: report row"),
        ("unscoped-report-tail", html + stale, "single failed report document"),
    )
    if has_diff:
        mutants += (
            ("wrong-directed-pad", html.replace("J2.1", "J1.1", 1), "identity differs"),
            ("wrong-diff-note-pointer", html.replace("diff.json#/diagnostics/items/0", "diff.json#/diagnostics/items/1", 1),
             "diff.json#/diagnostics/items/0: report row"),
            ("wrong-inventory-parent", html.replace("run.json#/parents/0", "run.json#/parents/1", 1), "parent/0: report row"),
        )
    else:
        mutants += (("old-roles-without-diff", html.replace(marker, marker + _comparison(comparison_test_double(), False), 1),
                     "without a Diff"),)
    for label, changed, message in mutants:
        assert html != changed
        with pytest.raises(g05.replay.ReplayError, match=message):
            report_with(changed, label)


def test_g05_both_gains_recomputed_and_refused_results_never_have_rates():
    diff = comparison_test_double()
    g05.check_diff_metrics(diff, (0.25, 0.125, 0.125))
    with pytest.raises(g05.replay.ReplayError, match="underlying section records"):
        g05.check_diff_metrics(replace(diff, actual_improvement_frac=0.75), (0.25, 0.125, 0.125))
    blocked = replace(diff, status=DiffStatus.INCOMPARABLE, baseline_worst_rel_error=None,
                      predicted_worst_rel_error=None, actual_worst_rel_error=None,
                      predicted_improvement_frac=None, actual_improvement_frac=None)
    g05.check_no_improvement(blocked)
    for stale in (replace(blocked, actual_improvement_frac=0.0), replace(blocked, predicted_improvement_frac=0.5),
                  replace(blocked, improvement_unavailable_reason="夹入旧改善率：67.809824%")):
        with pytest.raises(g05.replay.ReplayError, match="rejected comparison"):
            g05.check_no_improvement(stale)


def test_g05_wrong_parent_cannot_carry_a_diff_even_under_a_valid_manifest(tmp_path):
    run = Run("wrong-capture-parent-test-double", RunStatus.FAILED, "selected-path", "v03-test-double", (),
              diagnostics=Diagnostics((Diagnostic(Stage.STORAGE, "INVALID_PARENT_RUN", "/actual-capture", "test double"),)))
    clean = RunWriter(tmp_path / "clean").finish(run)
    g05.check_refusal(clean, "INVALID_PARENT_RUN", "/actual-capture", has_diff=False)
    writer = RunWriter(tmp_path / "stale")
    writer.write_json("diff.json", comparison_test_double())
    stale = writer.finish(run)
    with pytest.raises(g05.replay.ReplayError, match="unrelated success artifacts"):
        g05.check_refusal(stale, "INVALID_PARENT_RUN", "/actual-capture", has_diff=False)
