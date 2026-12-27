"""Synthetic K03 evidence only; no solver or board access."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
import hashlib
import json
from pathlib import Path, PureWindowsPath

import numpy as np
import pytest

from jlceda_sipi.contracts import Artifact, ContractError, Run, RunRef, RunStatus, Setup, dumps, loads, to_document
from jlceda_sipi.storage import (
    RunWriter, StorageError, cache_key, comparison_key, file_sha256, load_run,
)


SAMPLES = Path(__file__).resolve().parents[2] / "examples" / "contracts"


def _run():
    setup = loads(Setup, (SAMPLES / "setup.v1.json").read_bytes())
    return Run(
        id="example", status=RunStatus.COMPLETE, scope="selected-path",
        program_version="test-only", adapter_version="fixture", artifacts=(),
        selection=setup.selection, comparison_key=comparison_key(to_document(setup)),
    )


def _publish(folder):
    writer = RunWriter(folder)
    writer.copy_input("setup.json", SAMPLES / "setup.v1.json")
    writer.write_json("response.json", {"return_loss_db": None})
    return writer.finish(_run())


def test_round_trip_parent_source_and_nulls(tmp_path):
    source = tmp_path / "project"
    source.mkdir()
    raw = source / "original.json"
    original = b'{ "x": null }\r\n'
    raw.write_bytes(original)
    with pytest.raises(StorageError, match="inside source"):
        RunWriter(source / "out" / "bad", source_roots=[source])
    parent = _publish(tmp_path / "parent")
    folder = tmp_path / "child"
    writer = RunWriter(folder, source_roots=[source])
    item = writer.copy_input("original.json", raw)
    writer.write_csv("curves/sdd.csv", ["freq_hz", "rl_db"], [(0, None), (1, 0)])
    writer.write_json("setup.json", loads(Setup, (SAMPLES / "setup.v1.json").read_bytes()))
    assert not (folder / "manifest.json").exists()
    published = writer.finish(replace(_run(), id="child", parents=(parent.ref,)))
    loaded = load_run(folder)
    assert published == loaded
    assert load_run(parent.directory, expected=loaded.run.parents[0]) == parent
    with pytest.raises(StorageError, match="Wrong parent"):
        load_run(folder, expected=parent.ref)
    assert loaded.read_bytes(item.path) == original
    assert loaded.read_bytes("curves/sdd.csv") == b"freq_hz,rl_db\n0,\n1,0\n"
    assert json.loads(parent.read_bytes("response.json"))["return_loss_db"] is None
    manifest = json.loads((folder / "manifest.json").read_bytes())
    assert manifest["parents"][0]["manifest_sha256"] == file_sha256(parent.directory / "manifest.json")
    assert manifest["inputs"] == {"inputs/original.json": hashlib.sha256(original).hexdigest()}
    assert manifest["artifacts"]["run.json"] == file_sha256(folder / "run.json")
    assert manifest["program_version"] == "test-only"
    assert manifest["adapter_version"] == "fixture"
    assert list(source.iterdir()) == [raw]
    assert raw.read_bytes() == original
    with pytest.raises(StorageError):
        writer.write_bytes("late", b"")


def test_only_one_directory_owner(tmp_path):
    folder = tmp_path / "run"

    def reserve(_):
        try:
            return RunWriter(folder)
        except FileExistsError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(w is not None for w in pool.map(reserve, range(8))) == 1
    with pytest.raises(FileExistsError):
        RunWriter(folder)
    with pytest.raises(StorageError):
        load_run(folder, allow_incomplete=True)


def test_interrupt_before_publish(tmp_path, monkeypatch):
    folder = tmp_path / "run"

    def interrupt(*_):
        assert (folder / "run.json").exists()
        raise OSError("interrupted")

    monkeypatch.setattr(Path, "replace", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        _publish(folder)
    assert not (folder / "manifest.json").exists()
    with pytest.raises(StorageError):
        load_run(folder, allow_incomplete=True)


@pytest.mark.parametrize("status", [RunStatus.FAILED, RunStatus.PARTIAL])
def test_failure_evidence_not_reusable(tmp_path, status):
    failed = loads(Run, (SAMPLES / "run.failed.v1.json").read_bytes())
    folder = tmp_path / "failure"
    RunWriter(folder).finish(replace(failed, status=status, artifacts=()))
    with pytest.raises(StorageError, match="not complete"):
        load_run(folder)
    report = load_run(folder, allow_incomplete=True)
    assert report.run.status == status
    assert json.loads(report.read_bytes("diagnostics.json"))["items"][0]["code"] == "MISSING_DK"
    with pytest.raises(StorageError):
        _ = report.ref


@pytest.mark.parametrize("name", [
    "run.json", "manifest.json", "diagnostics.json", "response.json", "old-report.html",
])
def test_tampering_or_stale_files(tmp_path, name):
    folder = tmp_path / "run"
    saved = _publish(folder)
    with (folder / name).open("ab") as stream:
        stream.write(b" ")
    with pytest.raises(StorageError):
        load_run(folder, allow_incomplete=True)
    if name == "response.json":
        with pytest.raises(StorageError):
            saved.read_bytes(name)


@pytest.mark.parametrize("name", [
    "../escape", "/root", "D:/drive", "a\\b", "a//b", "a/./b", "con", "a:stream",
    "Manifest.json", "run.json", "diagnostics.json", ".manifest.tmp",
])
def test_invalid_paths(tmp_path, name):
    writer = RunWriter(tmp_path / "run")
    with pytest.raises(StorageError):
        writer.write_bytes(name, b"")
    assert not list(writer.directory.iterdir())


@pytest.mark.parametrize("name", [
    "D:", "D:file.txt", "d:/file.txt", "nested/D:file.txt", "nested/D:/file.txt",
    "E:file.txt", "E:/file.txt", "dir/report.txt:stream", "//server/share/file.txt",
    r"\\server\share\file.txt", r"\\?\D:\file.txt",
])
def test_foreign_path_syntax_rejected_before_any_filesystem_work(tmp_path, monkeypatch, name):
    writer = RunWriter(tmp_path / "run")

    def unexpected_io(*_args, **_kwargs):
        pytest.fail("nonportable artifact reached a filesystem path operation")

    # Do not actually probe or write to a drive, UNC device or external path.
    with monkeypatch.context() as patch:
        for check in ("is_symlink", "is_junction", "resolve", "mkdir", "open"):
            patch.setattr(Path, check, unexpected_io)
        with pytest.raises(StorageError, match="Invalid run-relative path"):
            writer.write_bytes(name, b"")
    assert list(writer.directory.iterdir()) == []


def _drive(tmp_path):
    # On Windows this is the drive of the test directory, not an assumed C: or D:.
    return PureWindowsPath(tmp_path).drive or "D:"


@pytest.mark.parametrize("form", ["{drive}/response.json", "{drive}response.json",
                                  "curves/{drive}result.csv", "curves/{drive}/result.csv"])
def test_real_same_drive_paths_do_not_alias_run_files(tmp_path, form):
    writer = RunWriter(tmp_path / "run")
    name = form.format(drive=_drive(tmp_path))
    with pytest.raises(StorageError, match="Invalid run-relative path"):
        writer.write_bytes(name, b"should not be created")
    assert list(writer.directory.iterdir()) == []


def test_read_rejects_same_drive_alias_even_with_correct_artifact_hash(tmp_path):
    saved = _publish(tmp_path / "run")
    item = next(a for a in saved.run.artifacts if a.path == "response.json")
    drive_path = _drive(tmp_path) + "/response.json"
    improper = replace(saved, run=replace(saved.run, artifacts=tuple(
        replace(a, path=drive_path) if a == item else a for a in saved.run.artifacts
    )))
    with pytest.raises(StorageError, match="Invalid run-relative path"):
        improper.read_bytes(drive_path)
    assert saved.read_bytes("response.json") == b'{\n  "return_loss_db": null\n}\n'


def test_loading_checks_path_syntax_even_if_manifest_and_hash_match(tmp_path):
    saved = _publish(tmp_path / "run")
    directory = saved.directory
    drive_path = _drive(tmp_path) + "/response.json"
    run = replace(saved.run, artifacts=tuple(
        Artifact(drive_path, a.sha256) if a.path == "response.json" else a
        for a in saved.run.artifacts
    ))
    data = dumps(run).encode()
    manifest = json.loads((directory / "manifest.json").read_bytes())
    manifest["artifacts"]["run.json"] = hashlib.sha256(data).hexdigest()
    manifest["artifacts"] = {
        drive_path if k == "response.json" else k: v for k, v in manifest["artifacts"].items()
    }
    (directory / "run.json").write_bytes(data)
    (directory / "manifest.json").write_bytes((json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
    with pytest.raises(StorageError, match="Invalid run-relative path|Invalid run.json"):
        load_run(directory)
    assert (directory / "response.json").read_bytes() == b'{\n  "return_loss_db": null\n}\n'


def test_nested_unicode_relative_paths_round_trip(tmp_path):
    writer = RunWriter(tmp_path / "run")
    writer.copy_input("source/校准.json", SAMPLES / "setup.v1.json")
    name = "曲线 01/SDD21_v1.0.csv"
    writer.write_csv(name, ["frequency_hz", "s21_db"], [(1, 0)])
    saved = writer.finish(_run())
    opened = load_run(writer.directory, expected=saved.ref)
    assert opened.read_bytes(name) == b"frequency_hz,s21_db\n1,0\n"
    assert json.loads((writer.directory / "manifest.json").read_bytes())["artifacts"][name] == file_sha256(
        writer.directory / name
    )


def test_distinct_key_domains_and_explicit_nulls():
    cfg = {"z": 100, "ports": ["P", "N"], "sub": {"x": None, "y": 0}}
    reordered = {"sub": {"y": -0.0, "x": None}, "ports": ["P", "N"], "z": 100.0}
    assert comparison_key(cfg) == comparison_key(reordered)
    assert cache_key(cfg) == cache_key(reordered)
    assert comparison_key(cfg) != comparison_key({**cfg, "ports": ["N", "P"]})
    assert comparison_key(cfg) != comparison_key({**cfg, "sub": {"y": 0}})
    raw = hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert len({raw, comparison_key(cfg), cache_key(cfg)}) == 3
    for invalid in ({}, {"x": float("nan")}, {1: "ambiguous"}):
        with pytest.raises(ValueError):
            comparison_key(invalid)


def test_changed_or_missing_input_blocks_reuse(tmp_path):
    folder = tmp_path / "run"
    writer = RunWriter(folder)
    item = writer.copy_input("setup.json", SAMPLES / "setup.v1.json")
    writer.write_bytes("output", b"result")
    writer.finish(_run())
    path = folder / item.path
    path.write_bytes(path.read_bytes() + b"\n")  # same JSON, different input hash
    with pytest.raises(StorageError, match="setup.json"):
        load_run(folder)
    path.unlink()
    with pytest.raises(StorageError, match="setup.json"):
        load_run(folder)


@pytest.mark.parametrize("filename", ["old.html", "result.csv", "manifest.json"])
def test_changes_before_publication(tmp_path, filename):
    folder = tmp_path / "run"
    writer = RunWriter(folder)
    writer.copy_input("setup.json", SAMPLES / "setup.v1.json")
    writer.write_csv("result.csv", ["time_s"], [(0,)])
    (folder / filename).write_bytes(b"changed")
    pattern = "Missing or changed evidence" if filename == "result.csv" else "Unexpected file"
    with pytest.raises(StorageError, match=pattern):
        writer.finish(_run())
    assert (folder / filename).read_bytes() == b"changed"
    with pytest.raises(StorageError):
        load_run(folder)


def test_hardlinked_source_not_accepted_even_with_identical_content(tmp_path):
    folder = tmp_path / "run"
    saved = _publish(folder)
    external = tmp_path / "source.json"
    path = folder / "response.json"
    path.rename(external)
    path.hardlink_to(external)
    with pytest.raises(StorageError, match="linked"):
        load_run(folder)
    with pytest.raises(StorageError, match="linked"):
        saved.read_bytes("response.json")


def test_directory_link_rejected(tmp_path):
    source = tmp_path / "project"
    source.mkdir()
    writer = RunWriter(tmp_path / "run")
    link = writer.directory / "redirect"
    try:
        link.symlink_to(source, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        # Directory junctions do not require the Windows symlink privilege.
        import _winapi
        _winapi.CreateJunction(str(source), str(link))
    with pytest.raises(StorageError, match="Linked"):
        writer.write_bytes("redirect/report.html", b"result")
    with pytest.raises(StorageError, match="source project"):
        RunWriter(link / "out", source_roots=[source])
    assert not list(source.iterdir())


def test_invalid_or_incomplete_output(tmp_path):
    writer = RunWriter(tmp_path / "run")
    for columns, rows in [
        (["a", "a"], []), (["  "], []), (["a"], [(0, 1)]), (["a"], [(float("inf"),)]),
    ]:
        with pytest.raises(StorageError):
            writer.write_csv("invalid.csv", columns, rows)
    with pytest.raises(ValueError):
        writer.write_json("invalid.json", {"x": float("nan")})
    writer.copy_input("setup.json", SAMPLES / "setup.v1.json")
    with pytest.raises(StorageError, match="require output"):
        writer.finish(_run())
    assert not (writer.directory / "manifest.json").exists()


@pytest.mark.parametrize("value", [
    np.float16("-inf"), np.float32("nan"), np.longdouble("inf"),
    complex(float("inf"), 0), complex(0, float("nan")),
    np.complex64(complex(float("nan"), 0)), np.complex128(complex(0, float("-inf"))),
    Decimal("sNaN"), Decimal("-Infinity"),
])
def test_nonfinite_numeric_csv_values_rejected(tmp_path, value):
    writer = RunWriter(tmp_path / "run")
    with pytest.raises(StorageError, match="Nonfinite CSV value"):
        writer.write_csv("result.csv", ["value"], [(0,), (value,)])
    assert not (writer.directory / "result.csv").exists()


def test_finite_numeric_csv_values_and_empty_cells(tmp_path):
    writer = RunWriter(tmp_path / "run")
    large_int = 10**400
    writer.write_csv("result.csv", ["value", "tag"], [
        (np.float32(0.25), None), (np.int64(0), "zero"),
        (Decimal("1e999"), None), (Fraction(1, 3), None),
        (large_int, None), (np.complex64(1 + 2j), None),
    ])
    assert (writer.directory / "result.csv").read_text(encoding="utf-8").splitlines() == [
        "value,tag", "0.25,", "0,zero", "1E+999,", "1/3,", f"{large_int},", "(1+2j),",
    ]


def test_output_only_complete_run_cannot_be_published(tmp_path):
    writer = RunWriter(tmp_path / "run")
    writer.write_csv("result.csv", ["time_s"], [(0,)])
    with pytest.raises(StorageError, match="require input evidence or a parent"):
        writer.finish(_run())
    assert not (writer.directory / "manifest.json").exists()


@pytest.mark.parametrize("allow_incomplete", [False, True])
def test_output_only_legacy_complete_run_cannot_be_loaded(tmp_path, allow_incomplete):
    folder = tmp_path / "run"
    existing = _publish(folder)
    inputs = folder / "inputs" / "setup.json"
    inputs.unlink()
    run = replace(existing.run, artifacts=tuple(
        a for a in existing.run.artifacts if a.path != "inputs/setup.json"
    ))
    data = dumps(run).encode()
    (folder / "run.json").write_bytes(data)
    path = folder / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["inputs"] = {}
    manifest["artifacts"]["run.json"] = hashlib.sha256(data).hexdigest()
    path.write_bytes((json.dumps(manifest, indent=2) + "\n").encode())
    with pytest.raises(StorageError, match="require input evidence or a parent"):
        load_run(folder, allow_incomplete=allow_incomplete)


def test_verified_parent_is_sufficient_provenance_for_child(tmp_path):
    parent = _publish(tmp_path / "parent")
    writer = RunWriter(tmp_path / "child")
    writer.write_bytes("report.html", b"<p>test report</p>")
    child = writer.finish(replace(_run(), id="child", parents=(parent.ref,)))
    loaded = load_run(child.directory)
    assert loaded == child
    assert load_run(parent.directory, expected=loaded.run.parents[0]) == parent


def test_invalid_parent_reference_is_not_provenance(tmp_path):
    writer = RunWriter(tmp_path / "child")
    writer.write_bytes("report.html", b"<p>test report</p>")
    run = _run()
    with pytest.raises(ContractError):
        writer.finish(replace(run, parents=(RunRef("parent", "not-a-hash", run.comparison_key),)))
    assert not (writer.directory / "manifest.json").exists()


def test_valid_different_parent_with_same_id_fails_pin(tmp_path):
    original = _publish(tmp_path / "base")
    other = RunWriter(tmp_path / "other")
    other.copy_input("setup.json", SAMPLES / "setup.v1.json")
    other.write_json("response.json", {"return_loss_db": 0})
    different = other.finish(_run())
    assert original.run.id == different.run.id
    assert original.run.comparison_key == different.run.comparison_key
    with pytest.raises(StorageError, match="Wrong parent"):
        load_run(different.directory, expected=original.ref)
