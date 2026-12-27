"""Single-writer run directories. Only a published manifest commits a run."""

import csv
from dataclasses import dataclass, replace
from decimal import Decimal
import hashlib
from io import StringIO
import json
from math import inf
from ntpath import isreserved
from numbers import Complex
import os
from pathlib import Path
from typing import Iterable

from jlceda_sipi.contracts import (
    Artifact, ContractError, Run, RunRef, RunStatus, dumps, loads, to_document,
)

from ._keys import file_sha256


_RESERVED = {"manifest.json", ".manifest.tmp", "run.json", "diagnostics.json"}


class StorageError(ValueError):
    """Missing, unsafe or inconsistent run evidence."""


def _path(root: Path, name: str) -> Path:
    parts = name.split("/")
    # isreserved() treats an initial drive prefix as path syntax, not a
    # filename component. Reject it before joining even on the same drive.
    if "\\" in name or ":" in name or any(not p.strip() or p in (".", "..") or isreserved(p) for p in parts):
        raise StorageError(f"Invalid run-relative path: {name!r}")
    path = root
    for part in parts:
        path /= part
        if path.is_symlink() or path.is_junction():
            raise StorageError(f"Linked evidence path: {name}")
    if not path.resolve().is_relative_to(root):
        raise StorageError(f"Path outside run: {name}")
    return path


def _file(root: Path, name: str) -> Path:
    path = _path(root, name)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise StorageError(f"Missing, linked or irregular file: {name}")
    return path


def _verify(root: Path, artifacts: tuple[Artifact, ...], *, published: bool) -> None:
    expected = {"run.json"}
    if published:
        expected.add("manifest.json")
    for item in artifacts:
        if item.path.casefold() in _RESERVED and item.path != "diagnostics.json":
            raise StorageError(f"Reserved evidence path: {item.path}")
        if file_sha256(_file(root, item.path)) != item.sha256:
            raise StorageError(f"Missing or changed evidence: {item.path}")
        expected.add(item.path)

    # Reject stale files, including an earlier report or a leftover staging file.
    def check_tree(folder: Path):
        for path in folder.iterdir():
            name = path.relative_to(root).as_posix()
            _path(root, name)
            if path.is_dir():
                check_tree(path)
            elif name not in expected:
                raise StorageError(f"Unexpected file: {name}")

    check_tree(root)


def _json(value: object) -> bytes:
    return (json.dumps(value, allow_nan=False, ensure_ascii=False, indent=2) + "\n").encode()


def _check_completion(run: Run) -> None:
    if run.status != RunStatus.COMPLETE:
        return
    if not run.parents and not any(a.path.startswith("inputs/") for a in run.artifacts):
        raise StorageError("Complete runs require input evidence or a parent reference")
    if not any(
        a.path != "diagnostics.json" and not a.path.startswith("inputs/") for a in run.artifacts
    ):
        raise StorageError("Complete runs require output evidence")


def _nonfinite_csv_value(value: object) -> bool:
    if isinstance(value, Decimal):
        return not value.is_finite()
    if isinstance(value, Complex):
        # Covers NumPy numeric scalars without narrowing wide reals or large integers.
        return not (-inf < value.real < inf and -inf < value.imag < inf)
    return False


def _manifest(run: Run, run_bytes: bytes) -> bytes:
    doc = to_document(run)
    fields = ("version", "id", "status", "program_version", "adapter_version",
              "parents", "comparison_key")
    return _json({
        **{key: doc[key] for key in fields},
        "inputs": {a.path: a.sha256 for a in run.artifacts if a.path.startswith("inputs/")},
        "artifacts": {
            "run.json": hashlib.sha256(run_bytes).hexdigest(),
            **{a.path: a.sha256 for a in run.artifacts if not a.path.startswith("inputs/")},
        },
    })


@dataclass(frozen=True, slots=True)
class LoadedRun:
    """Verified metadata; reads recheck bytes in case the directory changed."""

    directory: Path
    run: Run
    manifest_sha256: str

    @property
    def ref(self) -> RunRef:
        if self.run.status != RunStatus.COMPLETE:
            raise StorageError("Incomplete runs cannot be reused as parents")
        return RunRef(self.run.id, self.manifest_sha256, self.run.comparison_key)

    def read_bytes(self, name: str) -> bytes:
        for artifact in self.run.artifacts:
            if artifact.path == name:
                data = _file(self.directory, name).read_bytes()
                if hashlib.sha256(data).hexdigest() != artifact.sha256:
                    raise StorageError(f"Changed evidence: {name}")
                return data
        raise StorageError(f"Unlisted evidence: {name}")


def load_run(
    directory: str | Path, *, expected: RunRef | None = None, allow_incomplete: bool = False,
) -> LoadedRun:
    """Verify the entire run, optionally pinning it to a child's parent reference.

    allow_incomplete permits *published* failure evidence for reporting only.
    A missing commit marker is never accepted, even in this mode.
    Verify referenced parents separately by loading their directories with expected.
    """
    root = Path(directory).resolve()
    try:
        manifest = _file(root, "manifest.json").read_bytes()
        data = _file(root, "run.json").read_bytes()
        run = loads(Run, data)
        # v1 manifests have a deterministic encoding. Rebuild from the validated
        # Run instead of trusting a second, potentially divergent list of paths.
        if manifest != _manifest(run, data):
            raise StorageError("Manifest does not match run.json")
        _check_completion(run)
        _verify(root, run.artifacts, published=True)
        result = LoadedRun(root, run, hashlib.sha256(manifest).hexdigest())
        if result.read_bytes("diagnostics.json") != dumps(run.diagnostics).encode():
            raise StorageError("Inconsistent diagnostics")
    except ContractError as exc:
        raise StorageError("Invalid run.json") from exc
    except OSError as exc:
        raise StorageError("Missing or unreadable run evidence") from exc
    if not allow_incomplete and run.status != RunStatus.COMPLETE:
        raise StorageError(f"Run not complete: {run.status}")
    if expected is not None and result.ref != expected:
        raise StorageError("Wrong parent run")
    return result


class RunWriter:
    """Reserve a fresh directory. Pass source project roots to guard against overlap."""

    def __init__(self, directory: str | Path, *, source_roots: Iterable[str | Path] = ()):
        target = Path(directory)
        if target.is_symlink() or target.is_junction():
            raise StorageError("Output directory is a link")
        self.directory = target.resolve()
        if any(self.directory.is_relative_to(Path(p).resolve()) for p in source_roots):
            raise StorageError("Output directory inside source project")
        self.directory.mkdir(parents=True, exist_ok=False)
        self._files: dict[str, Artifact] = {}
        self._closed = False

    def write_bytes(self, name: str, data: bytes) -> Artifact:
        """Store literal bytes, reserving inputs/ for original input copies."""
        if self._closed:
            raise StorageError("Run already finalized")
        first = name.split("/")[0].casefold()
        if first == "inputs" and not name.startswith("inputs/"):
            raise StorageError("Use inputs/ for input evidence")
        if first in _RESERVED or name.casefold() in self._files:
            raise StorageError(f"Reserved or duplicate path: {name}")
        path = _path(self.directory, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
        artifact = Artifact(name, hashlib.sha256(data).hexdigest())
        self._files[name.casefold()] = artifact
        return artifact

    def copy_input(self, name: str, source: str | Path) -> Artifact:
        return self.write_bytes(f"inputs/{name}", Path(source).read_bytes())

    def write_json(self, name: str, value: object) -> Artifact:
        """Write a K02 document or plain JSON object/array."""
        if not isinstance(value, (dict, list)):
            value = to_document(value)
        return self.write_bytes(name, _json(value))

    def write_csv(self, name: str, header: Iterable[str], rows: Iterable[Iterable]) -> Artifact:
        """Use unit-bearing headers, finite numeric scalars and None for empty cells."""
        columns = tuple(header)
        if (not columns or not all(isinstance(c, str) and c.strip() for c in columns)
                or len(set(columns)) != len(columns)):
            raise StorageError("Expected nonempty unique CSV columns")
        buffer = StringIO(newline="")
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(columns)
        for row in rows:
            values = tuple(row)
            if len(values) != len(columns):
                raise StorageError("Wrong CSV row width")
            if any(_nonfinite_csv_value(v) for v in values):
                raise StorageError("Nonfinite CSV value")
            writer.writerow(values)
        return self.write_bytes(name, buffer.getvalue().encode())

    def finish(self, run: Run) -> LoadedRun:
        """Pass Run(..., artifacts=()); this writer binds all evidence and diagnostics."""
        if self._closed or run.artifacts:
            raise StorageError("Expected a fresh run with writer-managed artifacts")
        self._closed = True
        diagnostics = dumps(run.diagnostics).encode()
        files = (
            *self._files.values(),
            Artifact("diagnostics.json", hashlib.sha256(diagnostics).hexdigest()),
        )
        data = dumps(replace(run, artifacts=files)).encode()
        record = loads(Run, data)
        _check_completion(record)
        for name, content in (("diagnostics.json", diagnostics), ("run.json", data)):
            with _path(self.directory, name).open("xb") as stream:
                stream.write(content)
        _verify(self.directory, files, published=False)
        if _file(self.directory, "run.json").read_bytes() != data:
            raise StorageError("Changed run.json before publication")
        manifest = _manifest(record, data)
        staging = _path(self.directory, ".manifest.tmp")
        with staging.open("xb") as stream:
            stream.write(manifest)
            stream.flush()
            os.fsync(stream.fileno())
        staging.replace(self.directory / "manifest.json")
        return LoadedRun(self.directory, record, hashlib.sha256(manifest).hexdigest())
