"""Publish explicit optimization, reconciliation and reporting evidence with K03."""

from collections.abc import Callable, Iterable
import csv
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from importlib import import_module
from io import StringIO
from math import dist
from os.path import abspath
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from typing import NoReturn, TypeVar
from uuid import uuid4

from .. import __version__, channel
from ..contracts import (
    ContractError, Decision, DecisionStatus, Diagnostic, Diagnostics, Diff, DiffStatus, Limits,
    MeshPolicy, RawBoard, Response, Run, RunRef, RunStatus, Section, SectionResult, SectionStatus, Setup,
    Snapshot, Stage, WorstPoint, dumps, loads, to_document, validate_business,
)
from ..contracts._validation import POSITION_TOLERANCE_M
from ..optimize import PathEvidence, search_with_evidence
from ..optimize.constraints import _interval, normalize_limits
from ..storage import LoadedRun, RunWriter, StorageError, comparison_key, load_run
from . import analysis


_Record = TypeVar("_Record")
_BusinessStatus = DecisionStatus | DiffStatus
_DISPLAY_FILES = frozenset({
    "snapshot.json", "setup.json", "mesh.json", "section-index.json", "response.json",
    "sdd.csv", "tdr.csv", "eye.csv",
})
_PLAN_FILES = frozenset({"inputs/limits.json", "limits.json", "candidates.json"})
_DIFF_FILES = frozenset({"diff.json"})
_DERIVED_REPORT_FILES = _DISPLAY_FILES | _PLAN_FILES | _DIFF_FILES | frozenset({
    "sections.json", "analysis.json", "conditions.json", "analysis-artifacts.json",
    "optimization.json", "comparison.json",
})
_PREDICTION_ONLY = Diagnostic(
    Stage.OPTIMIZE, "PREDICTION_ONLY", "/optimization.json/path_role",
    "本页快照、最坏点和曲线是首选方案的计算预测；板版本字段属于原版，不代表已改板或实测。",
    blocking=False,
)
_ACTUAL_PATH_ONLY = Diagnostic(
    Stage.COMPARE, "ACTUAL_PATH_ONLY", "/comparison.json/path_role",
    "本页图元、截面、曲线和最坏点来自实改单独重读的分析；原版与预测的指标另列，均非硬件测量。",
    blocking=False,
)
_ROLE_CODES = {_PREDICTION_ONLY.code, _ACTUAL_PATH_ONLY.code}
_ROLE_PATHS = {_PREDICTION_ONLY.path, _ACTUAL_PATH_ONLY.path}


@dataclass(frozen=True, slots=True)
class _Result(analysis.OperationResult):
    business_status: _BusinessStatus | None = None


@dataclass(slots=True)
class _Publication:
    writer: RunWriter
    basis: Run | None = None
    parents: tuple[RunRef, ...] = ()
    key: str | None = None
    decision: Decision | None = None
    worst: WorstPoint | None = None
    diagnostics: list[Diagnostic] = field(default_factory=list)
    partial: bool = False
    business_status: _BusinessStatus | None = None


def _unpublished(code: int, label: str, message: str) -> _Result:
    return _Result(code, Diagnostics((Diagnostic(Stage.STORAGE, label, "", message),)))


def _publish(
    out: Path, roots: Iterable[Path], work: Callable[[_Publication], None],
) -> _Result:
    try:
        roots = tuple(roots)
        # Protect both spellings: RunWriter checks resolved targets, while the
        # lexical check also rejects output below a source via a link out of it.
        if any(Path(abspath(out)).is_relative_to(Path(abspath(root))) for root in roots):
            raise StorageError("Output overlaps source")
        state = _Publication(RunWriter(out, source_roots=roots))
    except FileExistsError:
        return _unpublished(2, "OUTPUT_EXISTS", "Choose a new run directory")
    except StorageError:
        return _unpublished(2, "UNSAFE_OUTPUT", "Use a new output directory outside all source roots")
    except (OSError, RuntimeError, ValueError):
        return _unpublished(3, "OUTPUT_IO", "Cannot reserve a new run directory")

    try:
        code = 0
        try:
            work(state)
        except analysis._Failure as exc:
            code = exc.exit_code
            state.diagnostics.extend(exc.diagnostics.items)
            if code == 4:
                state.business_status = DiffStatus.INCOMPARABLE
        except ContractError as exc:
            code = 3  # Declared input errors are classified at their read boundary.
            state.diagnostics.extend(exc.diagnostics.items)
        except (ArithmeticError, MemoryError, RecursionError):
            code = 3
            state.diagnostics.append(Diagnostic(
                Stage.STORAGE, "DECISION_RESOURCE_FAILURE", "", "The command exceeded a numerical or resource limit",
            ))
        status = (RunStatus.COMPLETE if code == 0 else RunStatus.PARTIAL if state.partial else RunStatus.FAILED)
        diagnostics = Diagnostics(tuple(dict.fromkeys(state.diagnostics)))
        basis = state.basis
        record = Run(
            id=uuid4().hex, status=status, scope=basis.scope if basis else "selected-path",
            program_version=basis.program_version if basis else __version__,
            adapter_version=basis.adapter_version if basis else None,
            artifacts=(), parents=state.parents, selection=basis.selection if basis else None,
            comparison_key=state.key, worst_point=state.worst, decision=state.decision, diagnostics=diagnostics,
        )
        return _Result(code, diagnostics, state.writer.finish(record), state.business_status)
    except KeyboardInterrupt:
        return _unpublished(3, "INTERRUPTED", "Run interrupted; retry in a new directory")
    except (OSError, StorageError, ContractError):
        return _unpublished(3, "OUTPUT_PUBLICATION_FAILED", "Could not publish this run; retry in a new directory")


def _open(
    directory: Path, field: str, *, expected: RunRef | None = None, allow_incomplete: bool = False,
) -> LoadedRun:
    try:
        return load_run(directory, expected=expected, allow_incomplete=allow_incomplete)
    except (OSError, RuntimeError, ValueError):
        analysis._fail(
            3, Stage.STORAGE, "INVALID_PARENT_RUN" if expected else "INVALID_INPUT_RUN", field,
            "Cannot verify the explicitly provided run against its required manifest and identity",
        )


def _read(run: LoadedRun, file: str) -> bytes:
    try:
        return run.read_bytes(file)
    except (StorageError, OSError):
        analysis._fail(3, Stage.STORAGE, "RUN_ARTIFACT_UNAVAILABLE", f"/{file}",
                       "Required run artifact is missing, changed or unreadable")


def _decode(contract: type[_Record], data: bytes, field: str, *, code: int = 3) -> _Record:
    try:
        return loads(contract, data)
    except ContractError as exc:
        raise analysis._Failure(code, Diagnostics(tuple(
            replace(item, path=field + item.path) for item in exc.diagnostics.items
        ))) from exc


def _record(run: LoadedRun, file: str, contract: type[_Record]) -> _Record:
    return _decode(contract, _read(run, file), f"/{file}")


def _json(run: LoadedRun, file: str) -> dict:
    return analysis._object(_read(run, file), f"/{file}", code=3)


def _paths(run: LoadedRun) -> set[str]:
    return {item.path for item in run.run.artifacts}


def _has_copper_witness(files: Iterable[str]) -> bool:
    # The K04 attachment is failure evidence only, even when re-sealed,
    # nested or spelled with different case. Its contents need not be read.
    return any(name.rsplit("/", 1)[-1].casefold() == "copper-witness.json" for name in files)


def _has_report_outputs(files: Iterable[str]) -> bool:
    basenames = (name.rsplit("/", 1)[-1].casefold() for name in files)
    return any(name == "report.json" or name.endswith((".html", ".htm")) for name in basenames)


def _display_hashes(run: LoadedRun) -> dict[str, str]:
    return {item.path: item.sha256 for item in run.run.artifacts
            if item.path in _DISPLAY_FILES or item.path.startswith("sections/")}


def _hashes(run: LoadedRun, files: frozenset[str]) -> dict[str, str]:
    return {item.path: item.sha256 for item in run.run.artifacts if item.path in files}


def _role_notes(diagnostics: Diagnostics) -> tuple[Diagnostic, ...]:
    return tuple(item for item in diagnostics.items
                 if item.code in _ROLE_CODES or item.path in _ROLE_PATHS)


def _witness_failure_is_mixed(run: Run, files: set[str]) -> bool:
    if not _has_copper_witness(files):
        return False
    if (run.parents or run.comparison_key is not None or run.worst_point is not None
            or run.decision is not None or _role_notes(run.diagnostics)):
        return True
    for path in files:
        *folders, name = path.casefold().split("/")
        if (name in _DERIVED_REPORT_FILES or "roles" in folders
                or (folders[-1:] == ["sections"] and name.endswith(".json"))):
            return True
    return False


def _claims(run: LoadedRun, files: set[str]) -> tuple[bool, bool]:
    plan = run.run.decision is not None or bool({"optimization.json", "candidates.json"} & files)
    diff = bool({"comparison.json", "diff.json"} & files) or any(name.startswith("roles/") for name in files)
    return plan, diff


def _analysis_marker(run: LoadedRun, path: str) -> dict:
    files = _paths(run)
    if ("analysis.json" not in files or "report.json" in files or any(_claims(run, files))
            or _has_copper_witness(files) or _role_notes(run.run.diagnostics)
            or run.run.scope != "selected-path" or run.run.program_version != __version__):
        analysis._fail(2, Stage.BUSINESS, "K04_ANALYSIS_REQUIRED", path,
                       "Expected a K04 analysis from this program version, not a capture, plan or report")
    marker = _json(run, "analysis.json")
    if (set(marker) != {"version", "mode", "mesh_source"} or marker["version"] != "1.0"
            or marker["mode"] not in ("capture-parent", "snapshot", "raw")
            or marker["mesh_source"] not in ("file", "default")):
        analysis._fail(3, Stage.STORAGE, "INVALID_ANALYSIS_MARKER", path, "Unrecognized K04 input evidence layout")
    captured = marker["mode"] == "capture-parent"
    if len(run.run.parents) != int(captured) or (run.run.adapter_version is not None) != captured:
        analysis._fail(3, Stage.STORAGE, "INVALID_ANALYSIS_PARENTS", path,
                       "Only capture-backed analysis binds one captured parent and an adapter version")
    return marker


def _capture_chain(
    run: LoadedRun, marker: dict, capture: Path | None, path: str, *, comparing: bool = False,
) -> LoadedRun | None:
    if marker["mode"] != "capture-parent":
        if comparing:
            analysis._fail(4, Stage.COMPARE, "LIVE_CAPTURE_REQUIRED", path,
                           "Offline analysis is not an independently captured board revision")
        if capture is not None:
            analysis._fail(2, Stage.OPTIMIZE, "UNEXPECTED_CAPTURE_PARENT", path,
                           "Offline analysis does not accept a capture parent")
        return None
    if capture is None:
        analysis._fail(4 if comparing else 2, Stage.COMPARE if comparing else Stage.OPTIMIZE,
                       "CAPTURE_PARENT_REQUIRED", path, "Provide the exact capture parent directory explicitly")
    parent = _open(capture, path, expected=run.run.parents[0])
    if _has_copper_witness(_paths(parent)):
        analysis._fail(3, Stage.STORAGE, "INVALID_CAPTURE_PARENT", path,
                       "A native copper witness is failure evidence, not a complete capture parent")
    if (parent.run.parents or run.run.adapter_version != parent.run.adapter_version
            or run.run.scope != parent.run.scope or run.run.selection != parent.run.selection
            or _read(run, "snapshot.json") != _read(parent, "snapshot.json")):
        analysis._fail(3, Stage.STORAGE, "CAPTURE_PARENT_MISMATCH", path,
                       "The analysis and pinned capture disagree about the source, selection or snapshot")
    return parent


@dataclass(frozen=True, slots=True)
class _Analysis:
    snapshot: Snapshot
    setup: Setup
    mesh: MeshPolicy
    sections: dict[str, SectionResult]
    response: Response
    normalization_inputs: tuple[RawBoard, bytes] | None = None


def _sections(run: LoadedRun, snapshot: Snapshot, mesh: MeshPolicy) -> dict[str, SectionResult]:
    index = _json(run, "section-index.json")
    rows = index.get("segments")
    if (set(index) != {"version", "segments"} or index["version"] != "1.0"
            or type(rows) is not list or len(rows) != len(snapshot.segments)):
        analysis._fail(3, Stage.FIELD, "INVALID_SECTION_INDEX", "/section-index",
                       "The section index must cover every modeled segment")
    results = {}
    files: dict[str, SectionResult] = {}
    stack = snapshot.stack
    for i, (segment, row) in enumerate(zip(snapshot.segments, rows, strict=True)):
        path = f"/section-index/segments/{i}"
        if (type(row) is not dict or set(row) != {"segment_id", "section_path"}
                or row["segment_id"] != segment.id or type(row["section_path"]) is not str):
            analysis._fail(3, Stage.FIELD, "INVALID_SECTION_INDEX", path,
                           "Section references must follow the full TX-to-RX route")
        name = row["section_path"]
        if name not in files:
            files[name] = _record(run, name, SectionResult)
        value = files[name]
        expected = Section(stack.kind, segment.width_m, segment.gap_m, stack.trace_m, stack.lower_m,
                           stack.er, stack.upper_m, stack.coat_m)
        if (name != f"sections/{value.section_key}.json" or value.mesh != mesh
                or value.section != expected or value.status != SectionStatus.CONVERGED):
            analysis._fail(3, Stage.FIELD, "SECTION_CONDITIONS_MISMATCH", path,
                           "Expected the converged section for the indexed digest and mesh")
        results[segment.id] = value
    if set(files) != {name for name in _paths(run) if name.startswith("sections/")}:
        analysis._fail(3, Stage.FIELD, "UNREFERENCED_SECTION", "/section-index",
                       "Each recorded section must belong to this analyzed path")
    return results


def _replay(snapshot: Snapshot, sections: dict[str, SectionResult], setup: Setup) -> Response:
    try:
        return analysis._response(snapshot, sections, setup)
    except analysis._Failure as exc:
        raise analysis._Failure(3, exc.diagnostics) from exc  # Replaying existing computation, not parsing user input.


def _verify_csv(run: LoadedRun, response: Response) -> None:
    def check(name, columns, rows):
        buffer = StringIO(newline="")
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(rows)
        if buffer.getvalue().encode("utf-8") != _read(run, name):
            analysis._fail(3, Stage.CHANNEL, "CURVE_CSV_MISMATCH", f"/{name}",
                           "The archived CSV does not match its checked v1 response")

    # Reuse K04's column conventions and every curve's projection.
    analysis._curves(SimpleNamespace(write_csv=check), response)


def _read_analysis(run: LoadedRun, marker: dict) -> _Analysis:
    """Read and cross-bind K04 input and plot files; no geometry or solver replay."""
    files = _paths(run)
    inputs = {"inputs/setup.json"}
    snapshot_bytes = _read(run, "snapshot.json")
    snapshot = _decode(Snapshot, snapshot_bytes, "/snapshot.json")
    setup = _record(run, "setup.json", Setup)
    mesh = _record(run, "mesh.json", MeshPolicy)
    if marker["mesh_source"] == "file":
        inputs.add("inputs/mesh.json")
        expected_mesh = _record(run, "inputs/mesh.json", MeshPolicy)
    else:
        expected_mesh = analysis._DEFAULT_MESH
    if (mesh != expected_mesh or setup != _record(run, "inputs/setup.json", Setup)
            or setup.selection != run.run.selection or setup.selection.pair != snapshot.pair):
        analysis._fail(3, Stage.STORAGE, "ANALYSIS_INPUT_MISMATCH", "/analysis",
                       "Recorded setup, mesh and directed ports must match the original analysis inputs")
    mode = marker["mode"]
    normalization_inputs = None
    if mode == "snapshot":
        inputs.add("inputs/snapshot.json")
        if snapshot_bytes != _read(run, "inputs/snapshot.json"):
            analysis._fail(3, Stage.STORAGE, "ANALYSIS_INPUT_MISMATCH", "/snapshot.json",
                           "Offline snapshot differs from the original input bytes")
    elif mode == "raw":
        inputs.update(("inputs/raw.json", "inputs/overrides.json"))
        raw = _read(run, "inputs/raw.json")
        if _read(run, "raw.json") != raw:
            analysis._fail(3, Stage.STORAGE, "ANALYSIS_INPUT_MISMATCH", "/raw.json",
                           "Offline raw board differs from the original input bytes")
        raw_board = _decode(RawBoard, raw, "/inputs/raw.json")
        options = _read(run, "inputs/overrides.json")
        analysis._object(options, "/inputs/overrides.json", code=3)
        if raw_board.selection != setup.selection:
            analysis._fail(3, Stage.STORAGE, "ANALYSIS_INPUT_MISMATCH", "/inputs/raw.json",
                           "Offline raw board selection differs from the analyzed ports")
        normalization_inputs = raw_board, options
    if {name for name in files if name.startswith("inputs/")} != inputs:
        analysis._fail(3, Stage.STORAGE, "ANALYSIS_INPUT_MISMATCH", "/inputs",
                       "Original inputs do not correspond to the declared analysis mode")

    sections = _sections(run, snapshot, mesh)
    solver = {value.solver_version for value in sections.values()}
    response = _record(run, "response.json", Response)
    if (len(solver) != 1 or response.diagnostics.blocking or response.model != setup.model
            or response.eye is None or response.tdr is None or response.timebase is None):
        analysis._fail(3, Stage.CHANNEL, "INCOMPLETE_ANALYSIS_EVIDENCE", "/analysis",
                       "Expected one section solver version and complete SDD, TDR and eye evidence")
    conditions = analysis._conditions(snapshot, setup, mesh, solver.pop(), response)
    if (_json(run, "conditions.json") != conditions or run.ref.comparison_key != comparison_key(conditions)
            or run.run.worst_point != analysis._worst_point(snapshot, sections, setup)):
        analysis._fail(3, Stage.STORAGE, "ANALYSIS_CONDITIONS_MISMATCH", "/conditions.json",
                       "The analysis key and worst point must bind the exact modeled conditions")
    _verify_csv(run, response)
    return _Analysis(snapshot, setup, mesh, sections, response, normalization_inputs)


def _verify_analysis(run: LoadedRun, marker: dict) -> _Analysis:
    source = _read_analysis(run, marker)
    if source.normalization_inputs is not None:
        replayed = analysis._normalized(analysis.replay_normalization(*source.normalization_inputs), rejected_code=3)
        if _decode(Snapshot, dumps(replayed).encode(), "/snapshot.json") != source.snapshot:
            analysis._fail(3, Stage.NORMALIZE, "ANALYSIS_NORMALIZATION_MISMATCH", "/snapshot.json",
                           "Replaying the exact offline raw inputs did not reproduce the analyzed snapshot")
    if source.response != _replay(source.snapshot, source.sections, source.setup):
        analysis._fail(3, Stage.CHANNEL, "ANALYSIS_RESPONSE_MISMATCH", "/response.json",
                       "Stored response differs from replay of the indexed sections and original setup")
    return source


def _r01() -> ModuleType:
    try:
        return import_module("..compare", __package__)
    except ImportError:
        analysis._fail(3, Stage.COMPARE, "R01_UNAVAILABLE", "/compare",
                       "R01 reconciliation is unavailable in this installation; use the integrated build")


def _validate_solution(source: _Analysis, evidence: PathEvidence) -> dict[str, SectionResult]:
    sections = {
        entry.segment.id: entry.section
        for entry in evidence.segments
        if entry.section is not None and entry.section.status == SectionStatus.CONVERGED
    }
    if (tuple(sections) != tuple(segment.id for segment in source.snapshot.segments)
            or len(sections) != len(evidence.segments)
            or evidence.band is None or evidence.worst_segment is None or evidence.diagnostics.blocking
            or any(item.mesh != source.mesh or item.solver_version != source.sections[key].solver_version
                   for key, item in sections.items())):
        analysis._fail(3, Stage.OPTIMIZE, "INCOMPLETE_SEARCH_PATH", "/optimization",
                       "O02 must provide complete, ordered path evidence under the original analysis conditions")
    return sections


def _point(evidence: PathEvidence) -> WorstPoint:
    item = evidence.worst_segment
    return WorstPoint(item.segment.id, item.segment.p.ids + item.segment.n.ids,
                      item.section.values.zdiff_ohm, item.impedance_rel_error)


def _write_path(
    writer: RunWriter, snapshot_bytes: bytes, source: _Analysis,
    sections: dict[str, SectionResult], response: Response,
) -> dict[str, str]:
    artifacts = [
        writer.write_bytes("snapshot.json", snapshot_bytes),
        writer.write_json("setup.json", source.setup), writer.write_json("mesh.json", source.mesh),
    ]
    written = {}
    rows = []
    for segment_id, section in sections.items():
        name = f"sections/{section.section_key}.json"
        if name in written and written[name] != section:
            analysis._fail(3, Stage.FIELD, "SECTION_DIGEST_CONFLICT", "/section-index",
                           "One section digest cannot identify two distinct solve records")
        if name not in written:
            artifacts.append(writer.write_json(name, section))
            written[name] = section
        rows.append({"segment_id": segment_id, "section_path": name})
    artifacts.append(writer.write_json("section-index.json", {"version": "1.0", "segments": rows}))
    artifacts.append(writer.write_json("response.json", response))

    def store_csv(name, columns, rows):
        artifacts.append(writer.write_csv(name, columns, rows))

    analysis._curves(SimpleNamespace(write_csv=store_csv), response)
    return {item.path: item.sha256 for item in artifacts}


def _prediction_notes(
    state: _Publication, source: _Analysis, chosen: Snapshot, target: float,
    baseline: PathEvidence, prediction: PathEvidence,
) -> list[dict]:
    old_point, new_point = _point(baseline), _point(prediction)
    state.diagnostics.extend((
        _PREDICTION_ONLY,
        Diagnostic(
            Stage.OPTIMIZE, "PREDICTION_VS_BASELINE", "/optimization.json/baseline/worst_point",
            (f"目标 {target:.12g} Ω；原版最坏区段 {old_point.segment_id}（{old_point.impedance_ohm:.12g} Ω，"
             f"相对偏差 {old_point.deviation_rel:.12g}）；预测最坏区段 {new_point.segment_id}"
             f"（{new_point.impedance_ohm:.12g} Ω，相对偏差 {new_point.deviation_rel:.12g}）。"),
            blocking=False, primitive_ids=old_point.primitive_ids,
        ),
    ))
    edits = []
    for old, new in zip(source.snapshot.segments, chosen.segments, strict=True):
        if (old.width_m, old.gap_m) != (new.width_m, new.gap_m):
            state.diagnostics.append(Diagnostic(
                Stage.OPTIMIZE, "PREDICTED_SEGMENT_DIMENSIONS", f"/optimization.json/edits/{len(edits)}",
                (f"{old.id}：线宽 {old.width_m * 1e3:.12g} → {new.width_m * 1e3:.12g} mm，"
                 f"边间距 {old.gap_m * 1e3:.12g} → {new.gap_m * 1e3:.12g} mm（原版 → 首选预测）。"),
                blocking=False, primitive_ids=old.p.ids + old.n.ids,
            ))
            edits.append({
                "segment_id": old.id, "before_width_m": old.width_m, "before_gap_m": old.gap_m,
                "predicted_width_m": new.width_m, "predicted_gap_m": new.gap_m,
            })
    return edits


def optimize_run(
    *, run: Path, limits: Path, out: Path, capture: Path | None = None, source_root: Iterable[Path] = (),
) -> _Result:
    """Search one verified K04 path, retaining O02's whole candidate set and selected evidence."""
    def work(state: _Publication) -> None:
        original = _open(run, "/run")
        marker = _analysis_marker(original, "/run")
        parent = _capture_chain(original, marker, capture, "/capture")
        source = _verify_analysis(original, marker)
        try:
            data = limits.read_bytes()
        except (OSError, ValueError):
            analysis._fail(3, Stage.STORAGE, "LIMITS_IO", "/limits", "Cannot read the specified limits file")
        input_artifact = state.writer.write_bytes("inputs/limits.json", data)
        restrictions = _decode(Limits, data, "/inputs/limits.json", code=2)
        limits_artifact = state.writer.write_json("limits.json", restrictions)
        state.basis, state.parents = original.run, (original.ref,)
        if parent is not None:
            # Check the user-controlled search domain before R01 classifies
            # capture/alignment evidence, then require offline D04 replay
            # before O02 is allowed to start any new field solves.
            try:
                _interval(source.snapshot, normalize_limits(restrictions))
            except ContractError as exc:
                insufficient = Decision(DecisionStatus.INSUFFICIENT, (), False, diagnostics=exc.diagnostics)
                state.writer.write_json("candidates.json", insufficient)
                state.partial, state.decision, state.business_status = True, insufficient, insufficient.status
                raise analysis._Failure(2, exc.diagnostics) from exc
            state.key = _r01().comparison_key(
                original, parent, restrictions, normalize=analysis.replay_normalization,
            )
        result = search_with_evidence(source.snapshot, source.setup, restrictions,
                                      mesh=source.mesh, channel=channel.evaluate)
        decision = result.decision
        if validate_business(decision).blocking or _role_notes(decision.diagnostics):
            analysis._fail(3, Stage.OPTIMIZE, "INVALID_OPTIMIZER_RESULT", "/candidates", "O02 decision is inconsistent")
        baseline = result.baseline
        if baseline is not None and not baseline.diagnostics.blocking:
            replayed = _validate_solution(source, baseline)
            if any(
                (value.section_key, value.values) != (prior.section_key, prior.values)
                for value, prior in zip(replayed.values(), source.sections.values(), strict=True)
            ):
                analysis._fail(3, Stage.OPTIMIZE, "BASELINE_REPLAY_MISMATCH", "/optimization/baseline",
                               "The independently recomputed O02 baseline differs from the pinned K04 analysis")
        preferred = decision.status == DecisionStatus.CHANGE
        path = result.candidate_evidence[decision.preferred_index].path if preferred else baseline
        qualified = path is not None and path.band is not None and not path.diagnostics.blocking
        if decision.status != DecisionStatus.INSUFFICIENT and not qualified:
            analysis._fail(3, Stage.OPTIMIZE, "INCOMPLETE_SEARCH_PATH", "/optimization",
                           "A completed decision requires qualified path evidence")
        if decision.status != DecisionStatus.INSUFFICIENT and parent is None:
            state.key = comparison_key({
                "scope": "k05-offline-optimization-v1", "analysis_key": original.ref.comparison_key,
                "limits": to_document(restrictions),
            })
        edits, display = [], {}
        if qualified:
            sections = _validate_solution(source, path)
            snapshot = replace(source.snapshot, segments=tuple(entry.segment for entry in path.segments))
            if preferred:
                snapshot_bytes = dumps(snapshot).encode("utf-8")
                if _decode(Snapshot, snapshot_bytes, "/snapshot.json") != snapshot:
                    analysis._fail(3, Stage.OPTIMIZE, "PREDICTION_ROUNDTRIP_MISMATCH", "/snapshot.json",
                                   "The preferred path could not be represented exactly by the v1 snapshot")
                response = _replay(snapshot, sections, source.setup)
                edits = _prediction_notes(state, source, snapshot, restrictions.target_ohm, baseline, path)
            else:
                snapshot_bytes, response = _read(original, "snapshot.json"), source.response
            display = _write_path(state.writer, snapshot_bytes, source, sections, response)
            state.worst = _point(path)
        decision_artifact = state.writer.write_json("candidates.json", decision)
        state.writer.write_json("optimization.json", {
            "version": "1.0", "input_mode": marker["mode"],
            "path_role": ("prediction" if preferred else "baseline") if qualified else None,
            "selected_segment_ids": list(result.selected_segment_ids), "edits": edits, "display_artifacts": display,
            "business_artifacts": {
                art.path: art.sha256 for art in (input_artifact, limits_artifact, decision_artifact)
            },
            "rejected_by_reason": dict(result.rejection_counts),
            "baseline": None if baseline is None else {
                "reasons": list(baseline.reasons),
                "band": asdict(baseline.band) if baseline.band is not None else None,
                "worst_point": asdict(_point(baseline)) if baseline.band is not None else None,
            },
            "path_band": asdict(path.band) if qualified else None,
        })
        if decision.status == DecisionStatus.INSUFFICIENT:
            state.partial = True
            state.decision = decision
            state.business_status = decision.status
            raise analysis._Failure(2 if baseline is None else 3, decision.diagnostics)

        if decision.status == DecisionStatus.KEEP:
            state.diagnostics.append(Diagnostic(
                Stage.OPTIMIZE, "KEEP_NO_ENUMERATION", "/candidates.json",
                "原版已满足声明限值，无须遍历改动方案；本页快照和曲线来自基线。",
                blocking=False,
            ))
        state.diagnostics.extend(decision.diagnostics.items)
        state.decision = decision
        state.business_status = decision.status

    roots = (run, limits) if capture is None else (run, limits, capture)
    return _publish(out, (*source_root, *roots), work)


def _comparison_role(directory: Path, parent: LoadedRun, key: str) -> LoadedRun:
    writer = RunWriter(directory)
    writer.write_bytes("snapshot.json", _read(parent, "snapshot.json"))
    writer.write_json("analysis-artifacts.json", _display_hashes(parent))
    record = writer.finish(replace(
        parent.run, id=uuid4().hex, artifacts=(), parents=(parent.ref,),
        comparison_key=key, worst_point=None, decision=None, diagnostics=Diagnostics(),
    ))
    return _open(directory, "/roles", expected=record.ref)


def _embed(writer: RunWriter, prefix: str, source: LoadedRun) -> None:
    """Embed the byte-for-byte K03 publication, not another version of its metadata."""
    manifest = (source.directory / "manifest.json").read_bytes()
    metadata = (source.directory / "run.json").read_bytes()
    if sha256(manifest).hexdigest() != source.manifest_sha256:
        raise StorageError("Cannot embed changed manifest")
    inventory = analysis._object(manifest, "/manifest.json", code=3)
    if sha256(metadata).hexdigest() != inventory["artifacts"]["run.json"]:
        raise StorageError("Cannot embed changed run metadata")
    for name in sorted(_paths(source)):
        writer.write_bytes(f"{prefix}/{name}", _read(source, name))
    writer.write_bytes(f"{prefix}/run.json", metadata)
    writer.write_bytes(f"{prefix}/manifest.json", manifest)


def _plan_limits(plan: LoadedRun, *, code: int = 4) -> Limits:
    limits = _record(plan, "inputs/limits.json", Limits)
    if _record(plan, "limits.json", Limits) != limits or _record(plan, "candidates.json", Decision) != plan.run.decision:
        analysis._fail(code, Stage.COMPARE, "PLAN_INPUT_MISMATCH", "/plan",
                       "Plan constraints or decision differ from the published optimization evidence")
    return limits


def _verify_plan_evidence(plan: LoadedRun, *, comparing: bool = False) -> Limits:
    """Bind the same optimization artifacts and presentation role for both readers."""
    def reject(path: str) -> NoReturn:
        if comparing:
            analysis._fail(4, Stage.COMPARE, "PLAN_EVIDENCE_MISMATCH", "/plan" + path,
                           "The plan's published role, inputs or displayed evidence do not match")
        _report_evidence_mismatch(path)

    if _has_copper_witness(_paths(plan)):
        reject("/copper-witness.json")
    marker = _json(plan, "optimization.json")
    limits = _plan_limits(plan, code=4 if comparing else 3)
    decision, point = plan.run.decision, plan.run.worst_point
    mode = marker.get("input_mode")
    snapshot = _record(plan, "snapshot.json", Snapshot)
    display, inputs = _display_hashes(plan), _hashes(plan, _PLAN_FILES)
    if (marker.get("version") != "1.0" or type(decision) is not Decision
            or decision.status == DecisionStatus.INSUFFICIENT or len(plan.run.parents) != 1
            or mode not in ("snapshot", "raw", "capture-parent")
            or (mode == "capture-parent") != (plan.run.adapter_version is not None)
            or (comparing and mode != "capture-parent")
            or not _DISPLAY_FILES <= display.keys() or marker.get("display_artifacts") != display
            or inputs.keys() != _PLAN_FILES or marker.get("business_artifacts") != inputs):
        reject("/optimization.json")
    # Reconciliation independently checks the snapshot provenance against D04
    # and the live base chain. The report has only its own explicit input.
    if not comparing and mode == "capture-parent" and snapshot.source.kind != "jlceda-cli":
        reject("/snapshot.json/source")
    change = decision.status == DecisionStatus.CHANGE
    expected_notes = (_PREDICTION_ONLY,) if change else ()
    if (marker.get("path_role") != ("prediction" if change else "baseline")
            or _role_notes(plan.run.diagnostics) != expected_notes or _role_notes(decision.diagnostics)):
        reject("/optimization.json/path_role")
    if change:
        preferred = decision.candidates[decision.preferred_index]
        dimensions = (preferred.width_nm / 1e9, preferred.gap_nm / 1e9)
        edits = tuple(s for s in snapshot.segments if s.id in limits.segment_ids)
        if (point is None or point.deviation_rel != preferred.score.worst_impedance_rel_error
                or {s.id for s in edits} != set(limits.segment_ids)
                or any((s.width_m, s.gap_m) != dimensions for s in edits)):
            reject("/candidates.json")
    return limits


def _verify_plan_response(plan: LoadedRun, limits: Limits) -> None:
    snapshot = _record(plan, "snapshot.json", Snapshot)
    setup = _record(plan, "setup.json", Setup)
    mesh = _record(plan, "mesh.json", MeshPolicy)
    sections = _sections(plan, snapshot, mesh)
    response = _record(plan, "response.json", Response)
    target_setup = replace(setup, reference_ohm=limits.target_ohm)
    if (response != _replay(snapshot, sections, setup)
            or plan.run.worst_point != analysis._worst_point(snapshot, sections, target_setup)):
        analysis._fail(3, Stage.CHANNEL, "PLAN_RESPONSE_MISMATCH", "/plan/response.json",
                       "Stored plan curves or worst point do not match its selected path and impedance target")
    _verify_csv(plan, response)


def compare_run(
    *, base: Path, plan: Path, actual: Path, out: Path, base_capture: Path | None = None,
    actual_capture: Path | None = None, source_root: Iterable[Path] = (),
) -> _Result:
    """Read two explicit K04 chains and retain R01's distinct comparison roles."""
    if (base_capture is None) != (actual_capture is None):
        return _Result(2, Diagnostics((Diagnostic(
            Stage.STRUCTURE, "CAPTURE_PAIR_REQUIRED", "",
            "Provide --base-capture and --actual-capture together",
        ),)))

    def work(state: _Publication) -> None:
        before = _open(base, "/base")
        after = _open(actual, "/actual")
        before_marker = _analysis_marker(before, "/base")
        after_marker = _analysis_marker(after, "/actual")
        before_cap = _capture_chain(before, before_marker, base_capture, "/base-capture", comparing=True)
        after_cap = _capture_chain(after, after_marker, actual_capture, "/actual-capture", comparing=True)
        prediction = _open(plan, "/plan")
        plan_files = _paths(prediction)
        if (prediction.run.decision is None
                or prediction.run.decision.status not in (DecisionStatus.KEEP, DecisionStatus.CHANGE)
                or len(prediction.run.parents) != 1 or "optimization.json" not in plan_files
                or _claims(prediction, plan_files)[1]):
            analysis._fail(4, Stage.COMPARE, "PLAN_NOT_COMPARABLE", "/plan",
                           "Comparison requires a complete K05 KEEP or CHANGE plan")
        # Use the plan's exact K03 parent identity, not a matching setup or
        # revision string. Do not look for a different directory on failure.
        before = _open(base, "/plan/parents/0", expected=prediction.run.parents[0])
        limits = _verify_plan_evidence(prediction, comparing=True)
        r01 = _r01()
        normalize = analysis.replay_normalization
        try:
            before_key = r01.comparison_key(before, before_cap, limits, normalize=normalize)
        except ContractError as exc:
            raise analysis._Failure(4, exc.diagnostics) from exc
        baseline = _record(before, "snapshot.json", Snapshot)
        try:
            after_key = r01.comparison_key(after, after_cap, limits, baseline=baseline, normalize=normalize)
        except ContractError:
            # Not an aligned key. Let R01 issue a reasoned INCOMPARABLE;
            # never set the actual's key to the original or candidate key.
            after_key = after.ref.comparison_key

        with TemporaryDirectory(prefix="jlcsipi-compare-") as folder:
            before_role = _comparison_role(Path(folder) / "before", before, before_key)
            after_role = _comparison_role(Path(folder) / "after", after, after_key)
            diff = r01.reconcile(
                r01.AnalysisEvidence(before_role, before, before_cap), prediction,
                r01.AnalysisEvidence(after_role, after, after_cap), normalize=normalize,
            )
            refs = before_role.ref, prediction.ref, after_role.ref
            if (not isinstance(diff, Diff) or (diff.before, diff.prediction, diff.after) != refs
                    or validate_business(diff).blocking or _role_notes(diff.diagnostics)):
                analysis._fail(3, Stage.COMPARE, "INVALID_COMPARISON_RESULT", "/diff.json",
                               "R01 did not bind the three exact comparison roles")
            comparable = diff.status != DiffStatus.INCOMPARABLE
            if comparable:
                # Only publish a comparable Diff after all plotted evidence has
                # also passed. R01 remains the authority for alignment and comparison.
                _verify_analysis(before, before_marker)
                source = _verify_analysis(after, after_marker)
                _verify_plan_response(prediction, limits)
                target_setup = replace(source.setup, reference_ohm=limits.target_ohm)
                state.worst = analysis._worst_point(source.snapshot, source.sections, target_setup)
                if state.worst.deviation_rel != diff.actual_worst_rel_error:
                    analysis._fail(3, Stage.COMPARE, "ACTUAL_METRIC_MISMATCH", "/diff.json/actual_worst_rel_error",
                                   "The actual plot evidence does not reproduce the reported worst error")
                for name in _display_hashes(after):
                    state.writer.write_bytes(name, _read(after, name))
            _embed(state.writer, "roles/before", before_role)
            _embed(state.writer, "roles/after", after_role)
        state.basis = after.run
        state.parents = refs
        diff_artifact = state.writer.write_json("diff.json", diff)
        state.writer.write_json("comparison.json", {
            "version": "1.0", "mode": "r01-reconciliation",
            "before_directory": "roles/before", "after_directory": "roles/after",
            "prediction_argument": "--plan", "path_role": "actual" if comparable else None,
            "business_artifacts": {diff_artifact.path: diff_artifact.sha256},
        })
        state.partial = True
        if not comparable:
            raise analysis._Failure(4, diff.diagnostics)
        state.key = before_key
        state.business_status = diff.status
        state.diagnostics.extend(diff.diagnostics.items)
        state.diagnostics.append(_ACTUAL_PATH_ONLY)

    roots = tuple(path for path in (base, plan, actual, base_capture, actual_capture) if path is not None)
    return _publish(out, (*source_root, *roots), work)


def _report_evidence_mismatch(path: str) -> NoReturn:
    analysis._fail(3, Stage.REPORT, "REPORT_EVIDENCE_MISMATCH", path,
                   "Expected one supported analyze, optimize or compare source with matching published evidence")


def _verify_report_diff(diff: Diff, before: Snapshot, after: Snapshot) -> None:
    # R01 groups consecutive overlap intervals and emits each segment once,
    # in its own directed route order. The group sizes can differ by revision.
    for field, snapshot in (("before_ids", before), ("after_ids", after)):
        published = tuple(id_ for match in diff.matches for id_ in getattr(match, field))
        if published != tuple(segment.id for segment in snapshot.segments):
            _report_evidence_mismatch("/diff.json/matches")

    original_segments, actual_segments = ({segment.id: segment for segment in snapshot.segments}
                                          for snapshot in (before, after))

    def midpoint(segment, endpoint):
        return tuple(p / 2 + n / 2 for p, n in
                     zip(getattr(segment.p, endpoint), getattr(segment.n, endpoint), strict=True))

    # Validate only the common edges of each archived group. Width/gap
    # changes need not preserve either individual trace's endpoint.
    for match in diff.matches:
        for index, endpoint in ((0, "start_m"), (-1, "end_m")):
            original = original_segments[match.before_ids[index]]
            actual = actual_segments[match.after_ids[index]]
            if dist(midpoint(original, endpoint), midpoint(actual, endpoint)) > POSITION_TOLERANCE_M:
                _report_evidence_mismatch("/diff.json/matches")

    mismatches = tuple(note for note in diff.diagnostics.items if note.code == "ACTUAL_DIMENSION_DIFFERS_FROM_PLAN")
    if (diff.status == DiffStatus.PLAN_MISMATCH) != bool(mismatches):
        _report_evidence_mismatch("/diff.json/diagnostics")
    if mismatches:
        # Prediction keeps the baseline primitive IDs. R01 records the first-seen
        # P/N union of one baseline segment and the pointed-to actual segment.
        # Require a candidate in the archived group, without redoing alignment.
        original = {id_: segment.p.ids + segment.n.ids for id_, segment in original_segments.items()}
        matched = {id_: match.before_ids for match in diff.matches for id_ in match.after_ids}
        dimensions = {
            f"/after/segments/{i}/{field}_mm": segment
            for i, segment in enumerate(after.segments) for field in ("width", "gap")
        }
        for note in mismatches:
            segment = dimensions.get(note.path)
            if note.stage != Stage.COMPARE or note.blocking or segment is None:
                _report_evidence_mismatch("/diff.json/diagnostics")
            observed = segment.p.ids + segment.n.ids
            if not any(note.primitive_ids == tuple(dict.fromkeys(original[id_] + observed))
                       for id_ in matched[segment.id]):
                _report_evidence_mismatch("/diff.json/diagnostics")


def _report_role_snapshots(
    source: LoadedRun, before: LoadedRun, after: LoadedRun, display: dict[str, str],
) -> tuple[Snapshot, Snapshot]:
    before_bytes, after_bytes = (_read(role, "snapshot.json") for role in (before, after))
    original_index = _json(before, "analysis-artifacts.json")
    role_fields = ("scope", "program_version", "adapter_version", "selection")
    # The before archive has only digest references for setup/mesh, not bytes.
    # R01 checks their conditions at comparison time; equivalent inputs can
    # even have different K04 mesh digests (implicit versus explicit default).
    if (not _DISPLAY_FILES <= (original_index.keys() & display.keys())
            or not all(analysis._hash_string(digest) for digest in original_index.values())
            or original_index["snapshot.json"] != sha256(before_bytes).hexdigest()
            or _json(after, "analysis-artifacts.json") != display
            or _read(source, "snapshot.json") != after_bytes
            or source.run.adapter_version is None
            or any(len(role.run.parents) != 1 for role in (before, after))
            or any(getattr(role.run, field) != getattr(source.run, field)
                   for role in (before, after) for field in role_fields)):
        _report_evidence_mismatch("/roles")

    original, actual = (_decode(Snapshot, data, f"/roles/{role}/snapshot.json")
                        for role, data in (("before", before_bytes), ("after", after_bytes)))
    selected = _record(source, "setup.json", Setup).selection
    old, new = original.source, actual.source
    old_parent, new_parent = before.run.parents[0], after.run.parents[0]
    if (selected != source.run.selection or original.pair != selected.pair or actual.pair != selected.pair
            or original.stack != actual.stack
            or old.kind != "jlceda-cli" or new.kind != "jlceda-cli" or old.board_id != new.board_id
            or old.editor_version is None or old.editor_version != new.editor_version
            or old.revision == new.revision or old.input_sha256 is None or new.input_sha256 is None
            or old.input_sha256 == new.input_sha256
            or old_parent.id == new_parent.id or old_parent.manifest_sha256 == new_parent.manifest_sha256):
        _report_evidence_mismatch("/roles")
    return original, actual


def _verify_report_source(source: LoadedRun) -> None:
    """Check source roles before rendering without replaying physics."""
    files = _paths(source)
    if source.run.status != RunStatus.COMPLETE:
        if _witness_failure_is_mixed(source.run, files):
            analysis._fail(3, Stage.REPORT, "REPORT_EVIDENCE_MISMATCH", "/run",
                           "A capture failure with native copper evidence cannot contain derived results or parents")
        return  # H01 displays only the checked failure evidence in this case.
    display = _display_hashes(source)
    analysis_markers = {"analysis.json", "conditions.json"}
    analysis_claim = bool(analysis_markers & files)
    plan_claim, diff_claim = _claims(source, files)
    if (sum((analysis_claim, plan_claim, diff_claim)) != 1 or "capture.json" in files
            or _has_copper_witness(files)
            or (analysis_claim and not analysis_markers <= files)
            or (plan_claim and "optimization.json" not in files)
            or (diff_claim and "comparison.json" not in files)):
        _report_evidence_mismatch("/run")
    if plan_claim:
        _verify_plan_evidence(source)
    elif diff_claim:
        marker = _json(source, "comparison.json")
        diff = _record(source, "diff.json", Diff)
        # _publish deduplicates Run diagnostics in first-seen order. Diff
        # keeps R01's original notes; the only added note is the display role.
        expected_notes = tuple(dict.fromkeys((*diff.diagnostics.items, _ACTUAL_PATH_ONLY)))
        if (marker != {"version": "1.0", "mode": "r01-reconciliation", "path_role": "actual",
                       "before_directory": "roles/before", "after_directory": "roles/after",
                       "prediction_argument": "--plan", "business_artifacts": _hashes(source, _DIFF_FILES)}
                or source.run.diagnostics.items != expected_notes or _role_notes(diff.diagnostics)
                or diff.status == DiffStatus.INCOMPARABLE
                or source.run.parents != (diff.before, diff.prediction, diff.after)
                or source.run.comparison_key != diff.after.comparison_key
                or source.run.worst_point is None
                or source.run.worst_point.deviation_rel != diff.actual_worst_rel_error):
            _report_evidence_mismatch("/diff.json")
        before, after = (
            _open(source.directory / "roles" / name, f"/roles/{name}", expected=ref)
            for name, ref in (("before", diff.before), ("after", diff.after))
        )
        _verify_report_diff(diff, *_report_role_snapshots(source, before, after, display))
    else:  # The analysis identity requires both markers and all read-only K04 checks.
        _read_analysis(source, _analysis_marker(source, "/run"))


def report_run(*, run: Path, out: Path, source_root: Iterable[Path] = ()) -> _Result:
    """Render only the supplied verified run; do not search for its ancestors."""
    from ..report import render

    def work(state: _Publication) -> None:
        source = _open(run, "/run", allow_incomplete=True)
        files = _paths(source)
        if "report.json" in files:
            analysis._fail(2, Stage.REPORT, "REPORT_SOURCE_REQUIRED", "/run",
                           "Select the source evidence run, not an existing report package")
        complete = source.run.status == RunStatus.COMPLETE
        if not complete and _has_report_outputs(files):
            analysis._fail(3, Stage.REPORT, "REPORT_EVIDENCE_MISMATCH", "/run",
                           "Failure evidence must not include a previous report marker or HTML page")
        _verify_report_source(source)
        html = render(source)
        if not complete:
            # Verify the original byte copy before publishing any report files.
            # A failed run cannot be a K03 parent.
            _embed(state.writer, "evidence", source)
        state.basis = source.run
        state.key = source.run.comparison_key
        state.writer.write_json("report.json", {
            "version": "1.0", "source_id": source.run.id,
            "source_manifest_sha256": source.manifest_sha256, "source_status": source.run.status,
            "source_evidence_directory": None if complete else "evidence",
        })
        state.writer.write_bytes("report.html", html.encode("utf-8"))
        if complete:
            state.parents = (source.ref,)
        else:
            state.partial = source.run.status == RunStatus.PARTIAL
            raise analysis._Failure(3, source.run.diagnostics)

    return _publish(out, (*source_root, run), work)
