"""Read K03-bound evidence; do not infer acquisition from a snapshot's source label."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from math import isfinite
from ntpath import isreserved
import re

from jlceda_sipi.channel.network import evaluate
from jlceda_sipi.contracts import (
    ContractError, Diagnostic, Diagnostics, FrequencyResponse, MeshPolicy, RawBoard, Response,
    Section, SectionResult, SectionStatus, Selection, Setup, Snapshot, Stage, from_document, loads,
    to_document,
)
from jlceda_sipi.geometry.topology import board_coordinates
from jlceda_sipi.storage import LoadedRun, StorageError, comparison_key as storage_key

from ._geometry import checked, fail, ids


_HEX = re.compile(r"[0-9a-f]{64}")
# The successful K04 v1 capture profile, not the generic K03 run format.
# K03 binds bytes but would also accept newly sealed, unqualified attachments.
_CAPTURE_FILES = frozenset({
    "capture.json", "raw.json", "snapshot.json", "diagnostics.json",
    "inputs/raw.json", "inputs/selection.json", "inputs/overrides.json",
})
_CAPTURE_FIELDS = frozenset({
    "version", "mode", "board_uuid", "board_file", "board_id", "revision",
    "editor_version", "input_sha256", "before", "after",
})
_SOURCE_HASH_FIELDS = frozenset({"index_sha256", "board_sha256"})
_PCB_PATH = re.compile(r"pcb/[^/\\:\x00-\x1f]+[.]epcb2", re.IGNORECASE)
NormalizationReplay = Callable[[RawBoard, bytes], Snapshot | Diagnostics]


@dataclass(frozen=True, slots=True)
class AnalysisEvidence:
    """The compared role, its analysis parent and that analysis's capture parent.

    Use only ``LoadedRun`` objects from K03's writer/loader. The role has the
    R01 key; its K04 parents retain their original manifests and keys.
    """

    role: LoadedRun
    analysis: LoadedRun
    capture: LoadedRun


def read(run: LoadedRun, name: str, path: str) -> bytes:
    try:
        return run.read_bytes(name)
    except (StorageError, OSError):
        fail("MISSING_OR_CHANGED_EVIDENCE", path, f"Cannot verify run artifact {name}")


def record(run: LoadedRun, name: str, contract, path: str):
    data = read(run, name, path)
    try:
        return loads(contract, data)
    except ContractError as exc:
        # RFC 6901 paths are relative to the corresponding role and artifact.
        raise ContractError(Diagnostics(tuple(
            replace(item, path=path + item.path) for item in exc.diagnostics.items
        ))) from exc


def _object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate member")
        obj[key] = value
    return obj


def _finite(text: str) -> float:
    value = float(text)
    if not isfinite(value) or (
        value == 0.0 and any(digit in "123456789" for digit in text.lower().partition("e")[0])
    ):
        raise ValueError("Nonrepresentable number")
    return value


def _integer(text: str) -> int:
    value = int(text)
    if not isfinite(value):
        raise ValueError("Nonrepresentable number")
    return value


def document(run: LoadedRun, name: str, path: str, *, versioned: bool = True) -> dict:
    value = _decode(read(run, name, path), path)
    if versioned and value.get("version") != "1.0":
        fail("INVALID_EVIDENCE_DOCUMENT", path, f"Expected a supported JSON object in {name}")
    return value


def _decode(content: bytes, path: str) -> dict:
    try:
        value = json.loads(content.decode("utf-8"), object_pairs_hook=_object,
                           parse_float=_finite, parse_int=_integer, parse_constant=_finite)
        if type(value) is not dict:
            raise ValueError("Expected object")
        # Like K04, reject escaped lone surrogates in both keys and values
        # before they can reach a UTF-8 comparison key or diagnostic.
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    except (ValueError, OverflowError, RecursionError):
        fail("INVALID_EVIDENCE_DOCUMENT", path,
             "Expected a UTF-8 JSON evidence object without duplicate keys or nonrepresentable numbers")
    return value


def present(run: LoadedRun, name: str) -> bool:
    return any(a.path == name for a in run.run.artifacts)


def is_sha(value) -> bool:
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


def _normalization_policy(options: dict, path: str) -> dict:
    # D04 replay validates override types and physical coverage. Here hash the
    # fixed interpretation of the inputs, not the per-capture confirmation token.
    margin, net = options.get("return_margin_m"), options.get("reference_net")
    if (type(margin) not in (int, float) or margin < 0
            or not isinstance(net, str) or not net.strip()):
        fail("NORMALIZATION_POLICY_UNBOUND", path, "Expected the explicit reference net and return-check margin")
    confirmations = options.get("confirmed_planes", {})
    if type(confirmations) is not dict or any(type(item) is not dict for item in confirmations.values()):
        fail("NORMALIZATION_POLICY_UNBOUND", path, "Expected per-layer confirmation provenance")
    return {
        **options,
        "return_band_m": options.get("return_band_m"),
        "layer_overrides": options.get("layer_overrides", {}),
        "coat": options.get("coat"),
        "confirmed_planes": {
            layer: {field: val for field, val in evidence.items()
                    if field not in ("board_id", "revision", "input_sha256", "raw_sha256", "parent_ids")}
            for layer, evidence in confirmations.items()
        },
    }


@dataclass(frozen=True, slots=True)
class Capture:
    raw: RawBoard
    raw_bytes_sha256: str
    board_file: str
    board_uuid: str
    board_sha256: str
    policy: dict

    def physical_conditions(self) -> dict:
        axes = board_coordinates(self.raw)
        pads = {p.endpoint: p for p in self.raw.pads}
        ports = [pads[pad] for leg in (self.raw.selection.pair.p, self.raw.selection.pair.n)
                 for pad in (leg.from_pad, leg.to_pad)]
        layer_scale = {"mil": 25.4e-6, "mm": 1e-3}[self.raw.stack_unit]

        def ring(points):
            return tuple(axes.point(p) for p in points)

        return {
            "board_file": self.board_file,
            "board_uuid": self.board_uuid,
            "editor_version": self.raw.editor_version,
            "axes": (self.raw.x_positive, self.raw.y_positive),
            "pads_p_then_n_tx_then_rx": [
                (p.endpoint, p.net, tuple(sorted(p.layers)), axes.point(p.center),
                 tuple((ring(poly.outline), tuple(ring(hole) for hole in poly.holes)) for poly in p.copper))
                for p in ports
            ],
            "raw_layers": [
                (layer.id, layer.kind, None if layer.thickness is None else layer.thickness * layer_scale,
                 layer.material, layer.er, layer.df)
                for layer in self.raw.layers
            ],
        }


def _capture(
    run: LoadedRun, snapshot: Snapshot, snapshot_bytes: bytes, path: str,
    normalize: NormalizationReplay | None,
) -> Capture:
    at = path + "/capture"
    meta = run.run
    if (meta.parents or meta.scope != "selected-path" or meta.adapter_version != "d01-read-v1"
            or meta.worst_point is not None or meta.decision is not None):
        fail("LIVE_CAPTURE_REQUIRED", at, "Expected a completed independent K04 v1 live capture")
    if {item.path for item in meta.artifacts} != _CAPTURE_FILES:
        fail("CAPTURE_ARTIFACTS_MISMATCH", at, "Expected exactly the successful K04 v1 capture artifacts")
    data = document(run, "capture.json", at)
    if data.keys() != _CAPTURE_FIELDS or data["mode"] != "live":
        fail("LIVE_CAPTURE_REQUIRED", at, "Expected a K04 v1 live capture marker")
    raw_bytes = read(run, "inputs/raw.json", path + "/capture/inputs/raw")
    if raw_bytes != read(run, "raw.json", path + "/capture/raw"):
        fail("CAPTURE_INPUT_MISMATCH", path + "/capture/raw", "Capture raw output differs from its input bytes")
    raw = record(run, "inputs/raw.json", RawBoard, path + "/capture/inputs/raw")
    selection = record(run, "inputs/selection.json", Selection, path + "/capture/inputs/selection")
    overrides = read(run, "inputs/overrides.json", path + "/capture/inputs/overrides")
    if meta.diagnostics.items != tuple(dict.fromkeys(raw.diagnostics.items)):
        fail("CAPTURE_DIAGNOSTICS_MISMATCH", at + "/diagnostics",
             "Capture diagnostics must match the deduplicated raw diagnostics")
    if (raw.kind != "jlceda-cli" or snapshot.source.kind != "jlceda-cli"
            or selection != raw.selection or selection != meta.selection
            or selection.pair != snapshot.pair):
        fail("CAPTURE_PROVENANCE_MISMATCH", path + "/capture",
             "Synthetic inputs and unbound P/N selections are not evidence of live acquisition")
    if raw.coordinates_unit != snapshot.source.original_unit:
        fail("CAPTURE_PROVENANCE_MISMATCH", path + "/snapshot/source", "Original coordinate unit differs")
    # D01's input_sha256 hashes its projected data *before* v1 serialization;
    # it is intentionally not expected to equal the K03 artifact byte digest.
    for field in ("board_id", "revision", "editor_version", "input_sha256"):
        value = getattr(raw, field)
        if value is None or value != getattr(snapshot.source, field) or value != data.get(field):
            fail("CAPTURE_PROVENANCE_MISMATCH", f"{path}/capture/{field}",
                 "Capture metadata, raw input and snapshot source do not identify the same observation")
    if not all(is_sha(getattr(raw, field)) for field in ("board_id", "revision", "input_sha256")):
        fail("CAPTURE_PROVENANCE_MISMATCH", path + "/capture", "Expected D01 board, revision and projection digests")
    if read(run, "snapshot.json", path + "/capture/snapshot") != snapshot_bytes:
        fail("ANALYSIS_CAPTURE_MISMATCH", path + "/snapshot", "Analysis must retain the capture snapshot bytes")
    source, after = data.get("before"), data.get("after")
    if (type(source) is not dict or source.keys() != _SOURCE_HASH_FIELDS or source != after
            or not all(is_sha(value) for value in source.values())):
        fail("CAPTURE_SOURCE_UNSTABLE", path + "/capture/before", "Expected identical source hashes before and after capture")
    board, uuid = data.get("board_file"), data.get("board_uuid")
    if (not isinstance(board, str) or _PCB_PATH.fullmatch(board) is None or isreserved(board.split("/", 1)[1])
            or not isinstance(uuid, str) or not uuid.strip()):
        fail("CAPTURE_BOARD_UNBOUND", path + "/capture", "Expected a relative PCB path and its document identity")
    # Capture hashes the on-wire v1 document; don't re-encode its mm values
    # through SI a second time merely to verify that older domain key.
    if run.ref.comparison_key != storage_key({
        "scope": "selected-path-capture-v1", "capture": data, "snapshot": json.loads(snapshot_bytes),
    }):
        fail("CAPTURE_CONDITIONS_MISMATCH", path + "/capture", "The capture key does not bind its provenance and snapshot")
    if normalize is None:
        fail("NORMALIZATION_REPLAY_REQUIRED", path + "/capture",
             "Provide the verified offline D04 normalization adapter; a snapshot plane label alone is not sufficient")
    options_path = path + "/capture/inputs/overrides"
    options = _decode(overrides, options_path)
    # Recheck actual reference copper and material qualification without
    # duplicating D04 or importing a draft module. The same adapter is used for
    # both observed revisions and receives the exact K03-bound options bytes.
    at = path + "/capture/normalize"
    try:
        replayed = normalize(raw, overrides)
    except ContractError as exc:
        replayed = exc.diagnostics
    except (OSError, TypeError, ValueError, ArithmeticError) as exc:
        fail("NORMALIZATION_REPLAY_FAILED", at, f"Offline normalization rejected the captured inputs: {type(exc).__name__}")
    if isinstance(replayed, Diagnostics):
        items = tuple(
            replace(item, path=at + item.path) for item in replayed.items
        )
        if not replayed.blocking:
            items += (Diagnostic(Stage.COMPARE, "NORMALIZATION_NO_SNAPSHOT", at,
                                 "Offline normalization did not produce a comparable snapshot"),)
        raise ContractError(Diagnostics(items))
    if (type(replayed) is not Snapshot
            or from_document(Snapshot, checked(replayed, at)) != snapshot):
        fail("CAPTURE_NORMALIZATION_MISMATCH", at, "Re-normalizing the original inputs does not reproduce the snapshot")
    return Capture(raw, sha256(raw_bytes).hexdigest(), board, uuid, source["board_sha256"],
                   _normalization_policy(options, options_path))


def sections(run: LoadedRun, snapshot: Snapshot, mesh: MeshPolicy, solver: str, path: str) -> tuple[SectionResult, ...]:
    index = document(run, "section-index.json", path + "/section-index")
    entries = index.get("segments")
    if type(entries) is not list or len(entries) != len(snapshot.segments):
        fail("INCOMPLETE_SECTION_INDEX", path + "/section-index", "Expected one converged section for every segment")
    cached = {}
    results = []
    for i, (entry, segment) in enumerate(zip(entries, snapshot.segments, strict=True)):
        at = f"{path}/section-index/segments/{i}"
        if type(entry) is not dict or entry.get("segment_id") != segment.id:
            fail("INVALID_SECTION_INDEX", at, "Section references must follow the full TX-to-RX route", *ids(segment))
        name = entry.get("section_path")
        if not isinstance(name, str) or not re.fullmatch(r"sections/[0-9a-f]{64}\.json", name):
            fail("INVALID_SECTION_INDEX", at, "Expected a run-relative section digest path", *ids(segment))
        if name not in cached:
            cached[name] = record(run, name, SectionResult, f"{path}/{name}")
        result = cached[name]
        if result.status != SectionStatus.CONVERGED or result.values is None:
            fail("SECTION_NOT_CONVERGED", at, "No qualified impedance for this interval", *ids(segment))
        stack = snapshot.stack
        expected = Section(
            kind=stack.kind, width_m=segment.width_m, gap_m=segment.gap_m, trace_m=stack.trace_m,
            lower_m=stack.lower_m, er=stack.er, upper_m=stack.upper_m, coat_m=stack.coat_m,
        )
        if (result.section != expected or result.mesh != mesh or result.solver_version != solver
                or name != f"sections/{result.section_key}.json"):
            fail("SECTION_CONDITIONS_MISMATCH", at, "Section geometry, mesh, algorithm or digest differs", *ids(segment))
        results.append(result)
    return tuple(results)


@dataclass(frozen=True, slots=True)
class Analysis:
    run: LoadedRun
    snapshot: Snapshot
    setup: Setup
    mesh: MeshPolicy
    solver: str
    sections: tuple[SectionResult, ...]
    capture: Capture
    algorithms: dict
    criteria: dict
    frequency: FrequencyResponse


def replay_frequency(
    snapshot: Snapshot, results: tuple[SectionResult, ...], setup: Setup, path: str,
) -> FrequencyResponse:
    """Recompute the unrounded display sweep from these converged records using C01."""
    indexed = {s.id: r for s, r in zip(snapshot.segments, results, strict=True)}
    try:
        return evaluate(snapshot, indexed, setup).frequency
    except ContractError as exc:
        raise ContractError(Diagnostics(tuple(
            replace(item, path=path + item.path) for item in exc.diagnostics.items
        ))) from exc


def _bind_frequency(stored: FrequencyResponse, replayed: FrequencyResponse, path: str) -> None:
    # C03's display sweep is C01, not the FFT grid. Compare decoded float64
    # components (not JSON spellings, dB or magnitudes); a rounded or stale
    # response must not qualify different indexed section values.
    for column in ("frequency_hz", "sdd11", "sdd21", "load_over_open", "gamma_in"):
        published, expected = getattr(stored, column), getattr(replayed, column)
        at = f"{path}/frequency/{column}"
        if len(published) != len(expected):
            fail("ANALYSIS_RESPONSE_MISMATCH", at,
                 "The stored display sweep does not contain every C01 sample")
        if published != expected:
            i = next(i for i, (a, b) in enumerate(zip(published, expected, strict=True)) if a != b)
            fail("ANALYSIS_RESPONSE_MISMATCH", f"{at}/{i}",
                 "The unrounded display sample does not match C01 replay of this analysis")


def _modeled_geometry(snapshot_doc: dict) -> list:
    return [
        {k: {k2: value for k2, value in v.items() if k2 != "ids"} if k in ("p", "n") else v
         for k, v in row.items() if k not in ("id", "evidence")}
        for row in snapshot_doc["segments"]
    ]


def analysis(run: LoadedRun, capture: LoadedRun, path: str, normalize: NormalizationReplay | None) -> Analysis:
    mode = document(run, "analysis.json", path + "/analysis")
    if (mode.get("mode") != "capture-parent" or run.run.parents != (capture.ref,)
            or run.run.scope != capture.run.scope or run.run.adapter_version != capture.run.adapter_version):
        fail("ANALYSIS_CAPTURE_REQUIRED", path + "/analysis", "Analysis must bind its verified live capture parent")
    snapshot_bytes = read(run, "snapshot.json", path + "/snapshot")
    snapshot = record(run, "snapshot.json", Snapshot, path + "/snapshot")
    setup = record(run, "setup.json", Setup, path + "/setup")
    mesh = record(run, "mesh.json", MeshPolicy, path + "/mesh")
    if setup != record(run, "inputs/setup.json", Setup, path + "/inputs/setup"):
        fail("ANALYSIS_SETUP_MISMATCH", path + "/setup", "Setup differs from the original analysis input")
    explicit_mesh = present(run, "inputs/mesh.json")
    if (mode.get("mesh_source") != ("file" if explicit_mesh else "default")
            or (explicit_mesh and mesh != record(run, "inputs/mesh.json", MeshPolicy, path + "/inputs/mesh"))):
        fail("ANALYSIS_MESH_MISMATCH", path + "/mesh", "Mesh policy differs from the declared analysis input")
    if setup.selection != run.run.selection or snapshot.pair != setup.selection.pair:
        fail("ANALYSIS_SELECTION_MISMATCH", path + "/setup/selection", "Analysis must bind the same ordered P/N ports")
    capture_proof = _capture(capture, snapshot, snapshot_bytes, path, normalize)
    physical = document(run, "conditions.json", path + "/conditions", versioned=False)
    algorithms, criteria = physical.get("algorithms"), physical.get("criteria")
    # A v1 mm-to-SI-to-mm round trip can change the last decimal digit.
    # Accept the captured document or its v1 re-encoding, not arbitrary
    # coordinate tolerances in the K04 metadata.
    recorded_geometry = physical.get("stack"), physical.get("geometry")
    geometry_bound = any(
        recorded_geometry == (snapshot_doc["stack"], _modeled_geometry(snapshot_doc))
        for snapshot_doc in (json.loads(snapshot_bytes), to_document(snapshot))
    )
    if (physical.get("scope") != "selected-path-analysis-v1"
            or not geometry_bound
            or physical.get("board_id") != snapshot.source.board_id
            or physical.get("setup") != to_document(setup)
            or physical.get("mesh") != to_document(mesh)
            or type(algorithms) is not dict or type(criteria) is not dict
            or algorithms.get("program") != run.run.program_version
            or not all(isinstance(algorithms.get(k), str) and algorithms[k].strip()
                       for k in ("analysis", "section_solver", "channel"))):
        fail("ANALYSIS_CONDITIONS_MISMATCH", path + "/conditions", "Analysis conditions must match its verified inputs")
    try:
        expected = storage_key(physical)
    except (ValueError, TypeError, RecursionError):
        fail("ANALYSIS_CONDITIONS_MISMATCH", path + "/conditions", "Invalid analysis condition metadata")
    if expected != run.ref.comparison_key:
        fail("ANALYSIS_CONDITIONS_MISMATCH", path + "/conditions", "The analysis key does not bind its stored conditions")
    response = record(run, "response.json", Response, path + "/response")
    if (response.diagnostics.blocking or response.model != setup.model or response.eye is None
            or response.tdr is None or criteria.get("eye_threshold_v") != response.eye.threshold_v
            or criteria.get("impedance_reference_ohm") != setup.reference_ohm):
        fail("ANALYSIS_RESPONSE_MISMATCH", path + "/response", "The analyzed response does not match its model and criteria")
    solver = algorithms["section_solver"]
    indexed = sections(run, snapshot, mesh, solver, path)
    frequency = replay_frequency(snapshot, indexed, setup, path + "/response")
    _bind_frequency(response.frequency, frequency, path + "/response")
    return Analysis(run, snapshot, setup, mesh, solver, indexed, capture_proof, algorithms, criteria, frequency)


def error_by_segment(analysis_sections: tuple[SectionResult, ...], target: float, path: str) -> tuple[float, ...]:
    deviations = tuple(abs(result.values.zdiff_ohm - target) / target for result in analysis_sections)
    if not all(isfinite(v) for v in deviations):
        fail("IMPEDANCE_DEVIATION_UNREPRESENTABLE", path, "Worst relative impedance error is not finite")
    return deviations
