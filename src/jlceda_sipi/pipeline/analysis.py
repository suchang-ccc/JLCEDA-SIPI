"""Build one local capture or analysis run from explicitly selected evidence."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from inspect import Parameter, signature
import json
from math import isfinite
from ntpath import isreserved
from pathlib import Path
import re
from typing import BinaryIO, NoReturn
from uuid import uuid4
from warnings import catch_warnings

from .. import __version__, channel
from ..adapters.jlceda import (
    Board, Session, capture as read_editor, capture_with_copper as read_editor_with_copper, discover,
)
from ..contracts import (
    ContractError, Diagnostic, Diagnostics, MeshPolicy, RawBoard, Response, Run, RunRef, RunStatus,
    Section, SectionResult, SectionStatus, Selection, Setup, Snapshot, SnapshotSource, Stage,
    WorstPoint, copper, dumps, from_document, loads, to_document, validate_business,
)
from ..geometry import normalize
from ..storage import LoadedRun, RunWriter, StorageError, comparison_key, load_run


# Same numerical policy as examples/contracts/mesh-policy.v1.json. Not a
# material or electrical default; the actual policy always goes in mesh.json.
_DEFAULT_MESH = MeshPolicy(
    initial_step_m=8.89e-6, far_extent_factor=8, max_expansion_ratio=1.25,
    max_levels=4, max_dof=100_000, max_memory_bytes=536_870_912, max_elapsed_s=30,
    residual_tolerance=1e-9, refinement_rtol=0.01, far_boundary_rtol=0.005,
)
_ADAPTER_VERSION = "d01-read-v1"
# Exact allowlist for successful capture parents; a native witness never qualifies.
_CAPTURE_RAW_FILES = frozenset({
    "capture.json", "raw.json", "diagnostics.json",
    "inputs/raw.json", "inputs/selection.json", "inputs/overrides.json",
})
_CAPTURE_FILES = _CAPTURE_RAW_FILES | {"snapshot.json"}
_COPPER_WITNESS = "copper-witness.json"
_UNVERIFIED_COPPER = Diagnostic(
    Stage.NORMALIZE, "COPPER_COVERAGE_UNVERIFIED", "/pours",
    "Native copper evidence does not certify reference-plane coverage; no snapshot was saved",
)
_INSPECT_BOARD_MAX = 16 * 1024**2
_INSPECT_EXPECTED_MAX = 64 * 1024
_INSPECT_EVIDENCE_MAX = 16 * 1024**2
_INSPECT_METADATA_MAX = 256 * 1024
_INSPECT_METADATA = {"manifest.json", "capture.json", "inputs/selection.json", "inputs/overrides.json"}
_INSPECT_FILES = _CAPTURE_FILES | {_COPPER_WITNESS, "manifest.json", "run.json"}
_INSPECT_REPLAY_REJECT = {
    "INVALID_PLANE_CONFIRMATION", "INVALID_RETURN_BAND", "MISSING_GEOMETRY_EXTRA", "OVERRIDE_CONFLICT",
}
_CAPTURE_IO_CODES = frozenset({
    "PROJECT_IO", "CLI_UNAVAILABLE", "CLI_FAILED", "TIMEOUT", "INVALID_RESPONSE", "EMPTY_RESULT",
})
_CHANNEL_INPUT_CODES = frozenset({
    "UNSUPPORTED_CHANNEL_MODEL", "TDR_SOURCE_NOT_MATCHED", "EYE_EDGE_EXCEEDS_UI",
    "FREQUENCY_BUDGET", "INVALID_FREQUENCY_AXIS", "UNORDERED_FREQUENCY_AXIS",
})


@dataclass(frozen=True, slots=True)
class OperationResult:
    exit_code: int
    diagnostics: Diagnostics
    run: LoadedRun | None = None


@dataclass(slots=True)
class _State:
    writer: RunWriter
    diagnostics: list[Diagnostic] = field(default_factory=list)
    selection: Selection | None = None
    adapter_version: str | None = None
    parents: tuple[RunRef, ...] = ()
    comparison: str | None = None
    worst: WorstPoint | None = None
    partial: bool = False


class _Failure(Exception):
    def __init__(self, exit_code: int, diagnostics: Diagnostics):
        self.exit_code = exit_code
        self.diagnostics = diagnostics


def _fail(code: int, stage: Stage, label: str, path: str, message: str) -> NoReturn:
    raise _Failure(code, Diagnostics((Diagnostic(stage, label, path, message),)))


def _unpublished(code: int, label: str, message: str) -> OperationResult:
    return OperationResult(code, Diagnostics((Diagnostic(Stage.STORAGE, label, "", message),)))


def _execute(
    out: Path, roots: Iterable[Path], operation: Callable[[_State], None],
) -> OperationResult:
    try:
        state = _State(RunWriter(out, source_roots=roots))
    except FileExistsError:
        return _unpublished(2, "OUTPUT_EXISTS", "Choose a new run directory")
    except StorageError:
        return _unpublished(2, "UNSAFE_OUTPUT", "Use an unlinked output directory outside the source roots")
    except (OSError, RuntimeError, ValueError):
        return _unpublished(3, "OUTPUT_IO", "Cannot reserve a new run directory")

    code = 0
    try:
        try:
            operation(state)
        except ContractError as exc:
            code = 2
            state.diagnostics.extend(exc.diagnostics.items)
        except RecursionError:
            code = 2
            state.diagnostics.append(Diagnostic(
                Stage.STRUCTURE, "EXCESSIVE_JSON_NESTING", "", "Input exceeds the supported JSON nesting depth",
            ))
        except _Failure as exc:
            code = exc.exit_code
            state.diagnostics.extend(exc.diagnostics.items)
        diagnostics = Diagnostics(tuple(dict.fromkeys(state.diagnostics)))
        status = (RunStatus.COMPLETE if code == 0 else
                  RunStatus.PARTIAL if state.partial else RunStatus.FAILED)
        published = state.writer.finish(Run(
            id=uuid4().hex, status=status, scope="selected-path", program_version=__version__,
            adapter_version=state.adapter_version, artifacts=(), parents=state.parents,
            selection=state.selection, comparison_key=state.comparison, worst_point=state.worst,
            diagnostics=diagnostics,
        ))
    except (OSError, StorageError, ContractError):
        # The directory may contain useful files, but K03 has not published it.
        return _unpublished(3, "OUTPUT_PUBLICATION_FAILED", "Could not publish this run; retry in a new directory")
    return OperationResult(code, diagnostics, published)


def _input(state: _State, name: str, path: Path) -> bytes:
    try:
        data = path.read_bytes()
    except (OSError, ValueError):
        _fail(3, Stage.STORAGE, "INPUT_IO", f"/inputs/{name}", "Cannot read the selected input file")
    state.writer.write_bytes(f"inputs/{name}", data)
    return data


def _object(
    data: bytes, pointer: str, *, code: int = 2, exact_numbers: bool = False, native_integers: bool = False,
) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate member")
            result[key] = value
        return result

    def number(text):
        value = float(text)
        if not isfinite(value) or (
            value == 0.0 and any(c in "123456789" for c in text.lower().partition("e")[0])
        ) or (
            exact_numbers and Decimal(text) != Decimal(str(value))
        ):
            raise ValueError("nonrepresentable number")
        return value

    def integer(text):
        value = int(text)
        if not isfinite(value) or (
            exact_numbers and not native_integers
            and (value != float(value) or Decimal(value) != Decimal(str(float(value))))
        ):
            raise ValueError("nonrepresentable number")
        return value

    try:
        doc = json.loads(data.decode("utf-8"), object_pairs_hook=pairs,
                         parse_float=number, parse_int=integer, parse_constant=number)
        if not isinstance(doc, dict):
            raise ValueError("expected object")
        # json.loads accepts lone surrogates in escaped strings; they are not
        # safe in evidence (including keys that would enter a JSON Pointer).
        json.dumps(doc, ensure_ascii=False).encode("utf-8")
    except (ValueError, OverflowError, InvalidOperation, RecursionError):
        _fail(code, Stage.STRUCTURE, "INVALID_JSON_OBJECT", pointer,
              "Expected a UTF-8 JSON object without repeated members or nonrepresentable numbers")
    return doc


def _overrides(data: bytes) -> dict:
    options = _object(data, "/overrides")
    # D04 uses immutable coordinate and identifier tuples in its Python mapping.
    if isinstance(options.get("return_band_m"), list):
        options["return_band_m"] = tuple(options["return_band_m"])
    planes = options.get("confirmed_planes")
    if isinstance(planes, dict):
        for plane in planes.values():
            if isinstance(plane, dict) and isinstance(plane.get("parent_ids"), list):
                plane["parent_ids"] = tuple(plane["parent_ids"])
    return options


def replay_normalization(raw: RawBoard, override_bytes: bytes) -> Snapshot | Diagnostics:
    """Re-run D04 from original option bytes, without a live read or files."""
    try:
        options = _overrides(override_bytes)
    except _Failure as exc:
        return exc.diagnostics
    return normalize(raw, options)


def _normalized(result: Snapshot | Diagnostics, *, rejected_code: int = 2) -> Snapshot:
    if isinstance(result, Diagnostics):
        if not result.blocking:
            _fail(3, Stage.NORMALIZE, "MISSING_SNAPSHOT", "", "Normalization did not return a supported path")
        code = 3 if any(item.code == "MISSING_GEOMETRY_EXTRA" for item in result.items) else rejected_code
        raise _Failure(code, result)
    to_document(result)
    diagnostics = validate_business(result)
    if diagnostics.blocking:
        raise _Failure(rejected_code, diagnostics)
    return result


def _capture_call(operation, *args, portable_discovery=False):
    try:
        return operation(*args)
    except ContractError as exc:
        code = 3 if any(item.code in _CAPTURE_IO_CODES for item in exc.diagnostics.items) else 2
        if portable_discovery:
            # D01 discovery uses fixed reason codes, but its local text can name files.
            _fail(code, Stage.CAPTURE, exc.diagnostics.items[0].code, "",
                  "Cannot verify the selected PCB project; check the saved project locally")
        raise _Failure(code, exc.diagnostics) from exc


def _witness_bytes(raw: RawBoard, witness: copper.CopperWitness, board: Board) -> bytes:
    try:
        copper.validate_binding(witness, raw, pcb_uuid=board.document.uuid, pcb_sha256=board.file_sha256)
        return copper.dumps(witness).encode("utf-8")
    except ContractError as exc:
        reason = exc.diagnostics.items[0].code
    # K02 may include primitive IDs or input-controlled keys in its diagnostics.
    _fail(2, Stage.CAPTURE, reason, "/copper-witness",
          "Native copper evidence is invalid or does not match this PCB capture")


def _board_file(path: object) -> bool:
    return (isinstance(path, str)
            and re.fullmatch(r"pcb/[^/\\:\x00-\x1f]+[.]epcb2", path, re.IGNORECASE) is not None
            and not isreserved(path.split("/", 1)[1]))


def _file_hashes(board: Board) -> dict:
    return {"index_sha256": board.index_sha256, "board_sha256": board.file_sha256}


def _capture_key(marker: dict, snapshot_document: dict) -> str:
    return comparison_key({
        "scope": "selected-path-capture-v1", "capture": marker, "snapshot": snapshot_document,
    })


def capture_run(
    *, session: str, project: Path, board_uuid: str, board_file: str, selection: Path,
    overrides: Path, out: Path, source_root: Iterable[Path] = (),
    with_copper_witness: bool = False,
) -> OperationResult:
    """Read a specific open board; publish raw evidence even if D04 blocks it."""
    # Protect the explicit index's parent as well as a possible link's actual
    # project root. Reserve the output before contacting any live session.
    try:
        resolved = project.resolve()
    except (OSError, RuntimeError, ValueError):
        return _unpublished(3, "PROJECT_IO", "Cannot resolve the selected project")
    roots = (project, resolved)
    if project.suffix.casefold() == ".eprj3":
        roots += (project.parent,)
    if resolved.suffix.casefold() == ".eprj3":
        roots += (resolved.parent,)

    def operation(state: _State) -> None:
        selected = loads(Selection, _input(state, "selection.json", selection))
        state.selection = selected
        options = _overrides(_input(state, "overrides.json", overrides))
        if not board_uuid.strip() or not _board_file(board_file):
            _fail(2, Stage.CAPTURE, "BOARD_REQUIRED", "", "Select both a PCB document UUID and its relative PCB path")
        inventory = _capture_call(discover, project, portable_discovery=with_copper_witness)
        matches = [item for item in inventory
                   if item.document.uuid == board_uuid and item.relative_path == board_file]
        if len(matches) != 1:
            _fail(2, Stage.CAPTURE, "BOARD_MISMATCH", "", "The explicit PCB UUID and relative path do not identify one board")
        board, = matches
        if with_copper_witness:
            captured = _capture_call(read_editor_with_copper, Session(session, board), selected)
            if type(captured) is not tuple or len(captured) != 2 or type(captured[0]) is not RawBoard:
                _fail(2, Stage.CAPTURE, "INVALID_COPPER_WITNESS", "/copper-witness",
                      "Expected raw board and native copper evidence from the same capture")
            raw, witness = captured
        else:
            raw = _capture_call(read_editor, Session(session, board), selected)
        after = _capture_call(discover, board.index, portable_discovery=with_copper_witness)
        if inventory != after or raw.revision != board.document.state_sha256:
            _fail(2, Stage.CAPTURE, "SOURCE_CHANGED", "", "The project changed around capture; discard this read")
        witness_bytes = _witness_bytes(raw, witness, board) if with_copper_witness else None
        to_document(raw)
        diagnostics = validate_business(raw)
        if (raw.selection != selected or raw.kind != "jlceda-cli" or diagnostics.blocking
                or not all(_hash_string(value) for value in (raw.board_id, raw.revision, raw.input_sha256))):
            _fail(3, Stage.CAPTURE, "INVALID_CAPTURE_RESULT", "", "The adapter did not return the requested raw capture")
        marker = {
            "version": "1.0", "mode": "live", "board_uuid": board.document.uuid,
            "board_file": board.relative_path, "board_id": raw.board_id, "revision": raw.revision,
            "editor_version": raw.editor_version, "input_sha256": raw.input_sha256,
            "before": _file_hashes(board), "after": _file_hashes(after[after.index(board)]),
        }
        data = dumps(raw).encode("utf-8")
        state.writer.write_bytes("inputs/raw.json", data)
        state.writer.write_bytes("raw.json", data)
        state.writer.write_json("capture.json", marker)
        if witness_bytes is not None:
            state.writer.write_bytes(_COPPER_WITNESS, witness_bytes)
        state.partial = True
        state.adapter_version = _ADAPTER_VERSION
        state.diagnostics.extend(raw.diagnostics.items)
        result = normalize(raw, options)
        if with_copper_witness and not isinstance(result, Diagnostics):
            raise _Failure(2, Diagnostics((_UNVERIFIED_COPPER,)))
        snapshot = _normalized(result)
        snapshot_document = to_document(snapshot)
        state.writer.write_json("snapshot.json", snapshot_document)
        state.comparison = _capture_key(marker, snapshot_document)

    return _execute(out, (*source_root, *roots, selection, overrides), operation)


def _hash_string(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _reject_capture_parent() -> NoReturn:
    _fail(3, Stage.STORAGE, "INVALID_CAPTURE_PARENT", "",
          "Expected a verified, complete K04 live capture with matching original inputs and snapshot")


def _capture_inputs(parent: LoadedRun, *, for_inspection: bool = False) -> tuple[dict, RawBoard, bytes]:
    record = parent.run
    paths = {a.path for a in record.artifacts}
    if (record.parents or record.adapter_version != _ADAPTER_VERSION or record.scope != "selected-path"
            or record.worst_point is not None or record.decision is not None
            or for_inspection and record.program_version != __version__):
        _reject_capture_parent()
    if record.status == RunStatus.COMPLETE:
        if paths != _CAPTURE_FILES:
            _reject_capture_parent()
    elif (not for_inspection or record.status != RunStatus.PARTIAL or record.comparison_key is not None
          or paths not in (_CAPTURE_RAW_FILES, _CAPTURE_RAW_FILES | {_COPPER_WITNESS})):
        _reject_capture_parent()
    try:
        marker = _object(parent.read_bytes("capture.json"), "/capture", code=3)
        raw_bytes = parent.read_bytes("inputs/raw.json")
        if raw_bytes != parent.read_bytes("raw.json"):
            _reject_capture_parent()
        # A v1 float must preserve the archive's observed decimal value, not
        # silently turn a more precise off-grid coordinate into one on the grid.
        raw = (from_document(RawBoard, _object(raw_bytes, "/raw", exact_numbers=True))
               if for_inspection else loads(RawBoard, raw_bytes))
        selected = loads(Selection, parent.read_bytes("inputs/selection.json"))
        override_bytes = parent.read_bytes("inputs/overrides.json")
        if for_inspection:
            _object(override_bytes, "/overrides", exact_numbers=True)
    except (StorageError, OSError, ContractError, RecursionError):
        _reject_capture_parent()
    hashes = marker.get("before")
    if (raw.kind != "jlceda-cli" or selected != raw.selection or selected != record.selection
            or not all(_hash_string(value) for value in (raw.board_id, raw.revision, raw.input_sha256))
            or set(marker) != {"version", "mode", "board_uuid", "board_file", "board_id", "revision",
                               "editor_version", "input_sha256", "before", "after"}
            or marker["version"] != "1.0" or marker["mode"] != "live"
            or not isinstance(marker["board_uuid"], str) or not marker["board_uuid"].strip()
            or not _board_file(marker["board_file"])
            or (marker["board_id"], marker["revision"], marker["editor_version"], marker["input_sha256"])
            != (raw.board_id, raw.revision, raw.editor_version, raw.input_sha256)
            or not isinstance(hashes, dict) or set(hashes) != {"index_sha256", "board_sha256"}
            or not all(_hash_string(value) for value in hashes.values()) or marker["after"] != hashes):
        _reject_capture_parent()
    return marker, raw, override_bytes


def _complete_capture_snapshot(
    parent: LoadedRun, marker: dict, raw: RawBoard, override_bytes: bytes, *, for_inspection: bool = False,
) -> tuple[Snapshot, bytes]:
    try:
        snapshot_bytes = parent.read_bytes("snapshot.json")
        snapshot = loads(Snapshot, snapshot_bytes)
    except (StorageError, OSError, ContractError, RecursionError):
        _reject_capture_parent()
    if (parent.run.diagnostics.items != tuple(dict.fromkeys(raw.diagnostics.items))
            or raw.selection.pair != snapshot.pair
            or snapshot.source != SnapshotSource(raw.kind, raw.board_id, raw.revision, raw.coordinates_unit,
                                                 raw.editor_version, raw.input_sha256)):
        _reject_capture_parent()
    document = _object(snapshot_bytes, "/snapshot", code=3, exact_numbers=for_inspection)
    if parent.run.comparison_key != _capture_key(marker, document):
        _reject_capture_parent()
    # K03 hashes establish file integrity, not that a snapshot was derived
    # from those raw inputs. Recheck D04 offline; analysis compares after the
    # v1 SI/mm round trip, and inspection also disallows changes hidden by it.
    # This never touches the project or calls the editor.
    reconstructed = _normalized(replay_normalization(raw, override_bytes), rejected_code=3)
    if (loads(Snapshot, dumps(reconstructed)) != snapshot
            or for_inspection and to_document(reconstructed) != document):
        _reject_capture_parent()
    return snapshot, snapshot_bytes


def _capture_parent(state: _State, path: Path) -> Snapshot:
    try:
        parent = load_run(path)
    except (StorageError, OSError, ContractError, RecursionError):
        _reject_capture_parent()
    snapshot, snapshot_bytes = _complete_capture_snapshot(parent, *_capture_inputs(parent))
    state.parents = (parent.ref,)
    state.adapter_version = parent.run.adapter_version
    state.diagnostics.extend(parent.run.diagnostics.items)
    state.writer.write_bytes("snapshot.json", snapshot_bytes)
    return snapshot


def _inspect_local(path: Path) -> None:
    if path.drive.startswith("\\\\") or path.is_symlink() or path.is_junction():
        raise ValueError("Expected local, unlinked evidence")


def _inspect_file(path: Path, limit: int) -> None:
    _inspect_local(path)
    if not path.is_file():
        raise ValueError("Expected a regular evidence file")
    info = path.stat()
    if info.st_nlink != 1 or not 0 < info.st_size <= limit:
        raise ValueError("Unexpected evidence link or size")


def _inspect_layout(directory: Path) -> Path:
    # Constrain reads before calling K03; it does the actual integrity checks.
    # Empty or unexpected directories also do not belong in this K04 role.
    _inspect_local(directory)
    directory = directory.resolve(strict=True)
    _inspect_local(directory)
    inputs = directory / "inputs"
    _inspect_local(inputs)
    for folder in (directory, inputs):
        for path in folder.iterdir():
            if path == inputs:
                continue
            name = path.relative_to(directory).as_posix()
            if name not in _INSPECT_FILES:
                raise ValueError("Unexpected capture entry")
            _inspect_file(path, _INSPECT_METADATA_MAX if name in _INSPECT_METADATA else _INSPECT_EVIDENCE_MAX)
    return directory


def _inspect_partial(
    capture: LoadedRun, marker: dict, raw: RawBoard, override_bytes: bytes,
) -> copper.CopperWitness | None:
    witness = None
    if any(a.path == _COPPER_WITNESS for a in capture.run.artifacts):
        # This K02 format retains integers instead of binding them to float
        # as RawBoard does. Reject hidden rounding of edited decimal tokens
        # in the attachment, not equivalent spelling (e.g. 1.50 for 1.5).
        document = _object(capture.read_bytes(_COPPER_WITNESS), "/copper-witness",
                           exact_numbers=True, native_integers=True)
        witness = copper.from_document(document)
        copper.validate_binding(
            witness, raw, pcb_uuid=marker["board_uuid"], pcb_sha256=marker["before"]["board_sha256"],
        )
    recomputed = replay_normalization(raw, override_bytes)
    if isinstance(recomputed, Diagnostics):
        if not recomputed.blocking or any(
            item.path == "/overrides" or item.path.startswith("/overrides/") or item.code in _INSPECT_REPLAY_REJECT
            for item in recomputed.items
        ):
            _reject_capture_parent()
        issues = recomputed.items
    elif witness is not None and isinstance(recomputed, Snapshot):
        # Same no-snapshot guard used at capture; it does not certify coverage.
        issues = (_UNVERIFIED_COPPER,)
    else:
        _reject_capture_parent()
    if capture.run.diagnostics.items != tuple(dict.fromkeys((*raw.diagnostics.items, *issues))):
        _reject_capture_parent()
    return witness


def _inspect_copper_source(
    verifier: Callable[..., copper.CopperWitness], source: bytes, raw: RawBoard,
    expected: copper.CopperWitness, **pins: str,
) -> None:
    unavailable = "COPPER_SOURCE_PRECISION_UNAVAILABLE"
    reason = unavailable
    options = dict(pins, expected=expected, require_exact_numbers=True)
    # Record warnings regardless of the caller's warning settings; they can
    # contain evidence. Never let a warning accompany a candidate or diagnosis.
    with catch_warnings(record=True, action="always") as notices:
        try:
            installed = signature(verifier, follow_wrapped=False)
            option = installed.parameters.get("require_exact_numbers")
            # A legacy verifier or generic **kwargs shim can omit the recheck.
            if not notices and option is not None and option.kind is Parameter.KEYWORD_ONLY:
                installed.bind(source, raw, **options)
                if not notices:
                    try:
                        verified = verifier(source, raw, **options)
                    except ContractError as exc:
                        issue = next(iter(exc.diagnostics.items), None)
                        reason = issue.code if issue is not None else "INVALID_COPPER_SOURCE"
                    else:
                        if verified is expected:
                            reason = None
        except Exception:
            # Mixed installations may fail before or during the call. Do not
            # expose their exceptions; interrupts still reach the caller.
            reason = unavailable
    if not notices:
        if reason is None:
            return
        if reason == "COPPER_SOURCE_PRECISION_LOSS":
            _fail(2, Stage.CAPTURE, reason, "",
                  "Native copper source contains a number that cannot round-trip without loss")
        if reason != unavailable:
            _fail(2, Stage.CAPTURE, "INVALID_COPPER_SOURCE", "",
                  "Native copper witness does not match the locked PCB")
    _fail(3, Stage.CAPTURE, "PAD_INSPECTION_UNAVAILABLE", "",
          "Offline pad inspection requires the exact-number D01 copper verifier")


def inspect_pads(
    *, capture: Path, manifest_sha256: str, pcb_input: BinaryIO | None, expected: Path | None = None,
) -> bytes:
    """Return only candidate JSON from one independently pinned offline capture."""
    try:
        return _inspect_pads(capture, manifest_sha256, pcb_input, expected)
    except _Failure as exc:
        exit_code, diagnostics = exc.exit_code, exc.diagnostics
    # Raise outside the handler: even ``from None`` leaves readable context.
    raise _Failure(exit_code, diagnostics)


def _inspect_pads(
    capture: Path, manifest_sha256: str, pcb_input: BinaryIO | None, expected: Path | None,
) -> bytes:
    if not _hash_string(manifest_sha256):
        _fail(2, Stage.STRUCTURE, "INVALID_MANIFEST_PIN", "",
              "Supply a lowercase manifest SHA-256 obtained independently")
    try:
        from ..adapters.jlceda import verify_copper_source, verify_pad_center_source
        from ..contracts import pad_centers
    except ImportError:
        _fail(3, Stage.CAPTURE, "PAD_INSPECTION_UNAVAILABLE", "",
              "Offline pad inspection requires the installed D01 verifier and K02 pad-center contract")

    try:
        capture = _inspect_layout(capture)
        with (capture / "manifest.json").open("rb") as stream:
            manifest = stream.read(_INSPECT_METADATA_MAX + 1)
        pin_matches = (len(manifest) <= _INSPECT_METADATA_MAX
                       and sha256(manifest).hexdigest() == manifest_sha256)
    except (OSError, ValueError, RuntimeError):
        _fail(3, Stage.STORAGE, "INVALID_CAPTURE_ARCHIVE", "",
              "Capture archive must be a published local K04 run of supported layout and size")
    if not pin_matches:
        _fail(2, Stage.STORAGE, "MANIFEST_PIN_MISMATCH", "",
              "Capture manifest does not match the independently obtained SHA-256")
    try:
        archived = load_run(capture, allow_incomplete=True)
        if archived.manifest_sha256 != manifest_sha256:
            _reject_capture_parent()
        marker, raw, options = _capture_inputs(archived, for_inspection=True)
        copper_witness = None
        if archived.run.status == RunStatus.COMPLETE:
            _complete_capture_snapshot(archived, marker, raw, options, for_inspection=True)
        else:
            copper_witness = _inspect_partial(archived, marker, raw, options)
        raw_sha256 = copper.raw_sha256(raw)
    except (_Failure, ValueError, OSError, RuntimeError, OverflowError):
        _fail(3, Stage.STORAGE, "INVALID_CAPTURE_ARCHIVE", "",
              "Capture archive failed K03 integrity or K04 provenance and replay checks")

    if pcb_input is None or pcb_input.isatty():
        _fail(2, Stage.CAPTURE, "BINARY_PCB_REQUIRED", "", "Pipe original PCB bytes to binary stdin")
    try:
        pcb_bytes = pcb_input.read(_INSPECT_BOARD_MAX + 1)
    except (OSError, ValueError):
        _fail(3, Stage.CAPTURE, "PCB_INPUT_IO", "", "Cannot read original PCB bytes from stdin")
    if type(pcb_bytes) is not bytes or not 0 < len(pcb_bytes) <= _INSPECT_BOARD_MAX:
        _fail(2, Stage.CAPTURE, "INVALID_PCB_INPUT_SIZE", "",
              "Expected nonempty original PCB bytes of at most 16 MiB on stdin")
    pcb_uuid, pcb_sha256 = marker["board_uuid"], marker["before"]["board_sha256"]
    if sha256(pcb_bytes).hexdigest() != pcb_sha256:
        _fail(2, Stage.CAPTURE, "PCB_BINDING_MISMATCH", "",
              "Original PCB bytes do not match the locked capture")
    pins = {"pcb_uuid": pcb_uuid, "pcb_sha256": pcb_sha256, "raw_sha256": raw_sha256}
    if copper_witness is not None:
        # Match the live native cache without losing decimal digits. This is
        # still only a source check, not effective reference-plane evidence.
        _inspect_copper_source(verify_copper_source, pcb_bytes, raw, copper_witness, **pins)

    expected_witness = None
    if expected is not None:
        try:
            _inspect_file(expected, _INSPECT_EXPECTED_MAX)
            with expected.open("rb") as stream:
                expected_bytes = stream.read(_INSPECT_EXPECTED_MAX + 1)
            if not 0 < len(expected_bytes) <= _INSPECT_EXPECTED_MAX:
                raise ValueError("Unexpected expected witness size")
            expected_witness = pad_centers.loads(expected_bytes)
        except (OSError, ValueError, RuntimeError):
            _fail(2, Stage.STRUCTURE, "INVALID_EXPECTED_WITNESS", "",
                  "Expected a local pad-center witness JSON file of at most 64 KiB")
    try:
        witness = verify_pad_center_source(pcb_bytes, raw, **pins, expected=expected_witness)
        pad_centers.validate_binding(witness, raw, pcb_uuid=pcb_uuid, pcb_sha256=pcb_sha256)
        return (pad_centers.dumps(witness) + "\n").encode("utf-8")
    except ContractError:
        _fail(2, Stage.CAPTURE, "INVALID_PAD_CENTER_SOURCE", "",
              "Independent pad-center source verification rejected the PCB or expected witness")


def solve(section: Section, mesh: MeshPolicy, **kwargs) -> SectionResult:
    # Keep solver imports out of capture and pad inspection.
    from ..field import solve as solve_section

    return solve_section(section, mesh, **kwargs)


def _solve_path(state: _State, snapshot: Snapshot, mesh: MeshPolicy) -> dict[str, SectionResult]:
    from ..field.cache import SectionCache

    stack = snapshot.stack
    cache = SectionCache()
    unique: dict[Section, SectionResult] = {}
    sections = {}
    index = []
    known_keys: set[str] = set()
    blocked = False
    for number, segment in enumerate(snapshot.segments):
        section = Section(stack.kind, segment.width_m, segment.gap_m, stack.trace_m, stack.lower_m,
                          stack.er, stack.upper_m, stack.coat_m)
        if section not in unique:
            try:
                result = solve(section, mesh, refine=True, cache=cache)
            except ContractError as exc:
                code = 2 if all(
                    item.stage in (Stage.STRUCTURE, Stage.BUSINESS)
                    or item.code == "CONVERGENCE_TOLERANCE_OUT_OF_POLICY" for item in exc.diagnostics.items
                ) else 3
                raise _Failure(code, exc.diagnostics) from exc
            except (ArithmeticError, MemoryError):
                _fail(3, Stage.FIELD, "FIELD_CALCULATION_FAILED", f"/segments/{number}",
                      "Field solve could not complete within numerical or memory limits")
            try:
                to_document(result)
                diagnostics = validate_business(result)
            except (TypeError, ContractError):
                _fail(3, Stage.FIELD, "INVALID_SECTION_RESULT", f"/segments/{number}",
                      "Field solver did not produce valid section evidence")
            if (not isinstance(result, SectionResult) or result.section != section or result.mesh != mesh
                    or diagnostics.blocking or result.section_key in known_keys):
                _fail(3, Stage.FIELD, "INVALID_SECTION_RESULT", f"/segments/{number}",
                      "Section result does not match the requested section and mesh")
            unique[section] = result
            known_keys.add(result.section_key)
            state.writer.write_json(f"sections/{result.section_key}.json", result)
        result = unique[section]
        sections[segment.id] = result
        index.append({"segment_id": segment.id, "section_path": f"sections/{result.section_key}.json"})
        if result.status != SectionStatus.CONVERGED:
            blocked = True
            ids = segment.p.ids + segment.n.ids
            state.diagnostics.extend(replace(item, primitive_ids=ids) for item in result.diagnostics.items)
            state.diagnostics.append(Diagnostic(
                Stage.FIELD, "SECTION_NOT_CONVERGED", f"/segments/{number}",
                "This segment has no qualified final section values", primitive_ids=ids,
                hint=index[-1]["section_path"],
            ))
        else:
            state.diagnostics.extend(result.diagnostics.items)
    state.writer.write_json("section-index.json", {"version": "1.0", "segments": index})
    if blocked:
        raise _Failure(3, Diagnostics())
    return sections


def _response(snapshot: Snapshot, sections: dict[str, SectionResult], setup: Setup) -> Response:
    try:
        result = channel.evaluate(snapshot, sections, setup)
    except ContractError as exc:
        code = 2 if all(item.code in _CHANNEL_INPUT_CODES for item in exc.diagnostics.items) else 3
        raise _Failure(code, exc.diagnostics) from exc
    except (ArithmeticError, MemoryError):
        _fail(3, Stage.CHANNEL, "CHANNEL_CALCULATION_FAILED", "",
              "Channel evaluation could not complete within numerical or memory limits")
    try:
        to_document(result)
        diagnostics = validate_business(result)
    except (TypeError, ContractError):
        _fail(3, Stage.CHANNEL, "INVALID_CHANNEL_RESPONSE", "", "Channel returned invalid response evidence")
    if (not isinstance(result, Response) or result.model != setup.model
            or result.timebase is None or result.tdr is None or result.eye is None):
        _fail(3, Stage.CHANNEL, "INCOMPLETE_CHANNEL_RESPONSE", "", "SDD, TDR and eye are required")
    if result.diagnostics.blocking or diagnostics.blocking:
        raise _Failure(3, Diagnostics(result.diagnostics.items + diagnostics.items))
    return result


def _curves(writer: RunWriter, result: Response) -> None:
    f, tdr, eye = result.frequency, result.tdr, result.eye
    writer.write_csv(
        "sdd.csv", ("frequency_hz", "sdd11_re", "sdd11_im", "sdd21_re", "sdd21_im",
                    "load_over_open_re", "load_over_open_im", "gamma_in_re", "gamma_in_im",
                    "insertion_loss_db", "return_loss_db", "infinite_return_loss"),
        ((hz, s11.real, s11.imag, s21.real, s21.imag, transfer.real, transfer.imag, gamma.real, gamma.imag,
          il, rl, infinite)
         for hz, s11, s21, transfer, gamma, il, rl, infinite in zip(
             f.frequency_hz, f.sdd11, f.sdd21, f.load_over_open, f.gamma_in,
             f.insertion_loss_db, f.return_loss_db, f.infinite_return_loss, strict=True)),
    )
    writer.write_csv("tdr.csv", ("time_s", "rho", "impedance_ohm"),
                     zip(tdr.time_s, tdr.rho, tdr.impedance_ohm, strict=True))
    writer.write_csv("eye.csv", ("ui_index", "phase_s", "differential_v"),
                     ((index, phase, sample) for index, trace in enumerate(eye.traces_v)
                      for phase, sample in zip(eye.phase_s, trace, strict=True)))


def _worst_point(snapshot: Snapshot, sections: dict[str, SectionResult], setup: Setup) -> WorstPoint:
    worst = None
    for segment in snapshot.segments:
        impedance = sections[segment.id].values.zdiff_ohm
        deviation = abs(impedance - setup.reference_ohm) / setup.reference_ohm
        if not isfinite(deviation):
            _fail(3, Stage.FIELD, "UNREPRESENTABLE_DEVIATION", "/reference_ohm",
                  "The impedance deviation from the setup reference exceeds float64 range")
        if worst is None or deviation > worst.deviation_rel:
            worst = WorstPoint(segment.id, segment.p.ids + segment.n.ids, impedance, deviation)
    return worst


def _conditions(snapshot: Snapshot, setup: Setup, mesh: MeshPolicy, solver_version: str, response: Response) -> dict:
    data = to_document(snapshot)
    return {
        "scope": "selected-path-analysis-v1", "board_id": snapshot.source.board_id,
        "setup": to_document(setup), "mesh": to_document(mesh), "stack": data["stack"],
        "algorithms": {"program": __version__, "analysis": "k04-full-channel-v1",
                       "section_solver": solver_version, "channel": "c01-c03-v1"},
        "criteria": {"impedance_reference_ohm": setup.reference_ohm, "eye_threshold_v": response.eye.threshold_v},
        # The analysis key has no edit permission. Reconciliation must use a
        # separate key over its own explicitly aligned, immutable geometry.
        "geometry": [
            {**{side: {key: row[side][key] for key in ("start_mm", "end_mm")} for side in ("p", "n")},
             **{key: row[key] for key in ("width_mm", "gap_mm", "locked", "plane")}}
            for row in data["segments"]
        ],
    }


def analyze_run(
    *, setup: Path, out: Path, mesh: Path | None = None, snapshot: Path | None = None,
    raw: Path | None = None, capture: Path | None = None, overrides: Path | None = None,
    source_root: Iterable[Path] = (),
) -> OperationResult:
    """Compute one new run; a saved export never claims to be a live read."""
    sources = (snapshot, raw, capture)
    if sum(path is not None for path in sources) != 1 or (raw is None) != (overrides is None):
        return OperationResult(2, Diagnostics((Diagnostic(
            Stage.STRUCTURE, "ANALYSIS_SOURCE_REQUIRED", "",
            "Select one snapshot, raw plus overrides, or complete capture run",
        ),)))
    mode = "capture-parent" if capture is not None else "raw" if raw is not None else "snapshot"

    def operation(state: _State) -> None:
        state.writer.write_json("analysis.json", {
            "version": "1.0", "mode": mode, "mesh_source": "file" if mesh is not None else "default",
        })
        electrical = loads(Setup, _input(state, "setup.json", setup))
        state.writer.write_json("setup.json", electrical)
        policy = _DEFAULT_MESH if mesh is None else loads(MeshPolicy, _input(state, "mesh.json", mesh))
        state.writer.write_json("mesh.json", policy)
        if capture is not None:
            route = _capture_parent(state, capture)
        elif raw is not None:
            data = _input(state, "raw.json", raw)
            state.writer.write_bytes("raw.json", data)
            options = _input(state, "overrides.json", overrides)
            board = loads(RawBoard, data, check_business=False)
            state.partial = True
            state.diagnostics.extend(board.diagnostics.items)
            normalized = dumps(_normalized(replay_normalization(board, options))).encode("utf-8")
            state.writer.write_bytes("snapshot.json", normalized)
            # Solve what the evidence can replay after the v1 mm conversion.
            route = loads(Snapshot, normalized)
        else:
            data = _input(state, "snapshot.json", snapshot)
            route = loads(Snapshot, data, check_business=False)
            state.writer.write_bytes("snapshot.json", data)
        diagnostics = validate_business(route)
        if diagnostics.blocking:
            raise _Failure(2, diagnostics)
        state.partial = True
        state.selection = Selection(route.pair)
        if state.selection != electrical.selection:
            _fail(2, Stage.BUSINESS, "CHANNEL_PORT_MISMATCH", "/selection/pair",
                  "Setup must use the same directed P/N ports as the snapshot")

        sections = _solve_path(state, route, policy)
        solver_versions = {result.solver_version for result in sections.values()}
        if len(solver_versions) != 1:
            _fail(3, Stage.FIELD, "MIXED_SECTION_SOLVERS", "", "The selected path needs one section solver version")
        response = _response(route, sections, electrical)
        worst = _worst_point(route, sections, electrical)
        conditions = _conditions(route, electrical, policy, solver_versions.pop(), response)
        state.writer.write_json("conditions.json", conditions)
        state.writer.write_json("response.json", response)
        _curves(state.writer, response)
        state.diagnostics.extend(response.diagnostics.items)
        state.diagnostics.append(Diagnostic(
            Stage.CHANNEL, "ANALYSIS_REFERENCE_ONLY", "/reference_ohm",
            "Worst impedance deviation is relative to the setup reference; no electrical limits were applied",
            blocking=False,
        ))
        state.comparison = comparison_key(conditions)
        state.worst = worst

    protected = tuple(path for path in (*sources, overrides, setup, mesh) if path is not None)
    return _execute(out, (*source_root, *protected), operation)
