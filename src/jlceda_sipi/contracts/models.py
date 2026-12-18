"""Immutable v1 records. Geometry and electrical quantities use SI unless marked raw or nm."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal


Id = Annotated[str, ("pattern", r"\S")]
Hash = Annotated[str, ("pattern", r"^[a-f0-9]{64}$"), ("minLength", 64), ("maxLength", 64)]
Pointer = Annotated[str, ("pattern", r"^(?:/(?:[^~/]|~[01])*)*$")]
Positive = Annotated[float, ("exclusiveMinimum", 0)]
Nonnegative = Annotated[float, ("minimum", 0)]
PositiveInt = Annotated[int, ("minimum", 1)]
NonnegativeInt = Annotated[int, ("minimum", 0)]
Permittivity = Annotated[float, ("minimum", 1)]
Point = tuple[float, float]
Matrix2 = tuple[Point, Point]
Ring = Annotated[tuple[Point, ...], ("minItems", 3)]
LengthUnit = Literal["mm", "mil"]
SectionKind = Literal["microstrip", "stripline"]
SourceKind = Literal["synthetic", "jlceda-cli"]
PlaneState = Literal["verified", "user-confirmed", "gap", "unknown"]
CoverageCode = Literal[
    "BRANCH", "ARC", "VIA", "GAP", "UNKNOWN_PLANE", "UNPAIRED",
    "UNSUPPORTED", "AMBIGUOUS",
]


class Stage(StrEnum):
    STRUCTURE = "structure"
    BUSINESS = "business"
    CAPTURE = "capture"
    NORMALIZE = "normalize"
    FIELD = "field"
    CHANNEL = "channel"
    OPTIMIZE = "optimize"
    COMPARE = "compare"
    STORAGE = "storage"
    REPORT = "report"


class SectionStatus(StrEnum):
    CONVERGED = "CONVERGED"
    NOT_CONVERGED = "NOT_CONVERGED"
    FAILED = "FAILED"


class CandidateStatus(StrEnum):
    FEASIBLE = "feasible"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


class DecisionStatus(StrEnum):
    KEEP = "KEEP"
    CHANGE = "CHANGE"
    INFEASIBLE = "INFEASIBLE"
    INSUFFICIENT = "INSUFFICIENT"


class DiffStatus(StrEnum):
    COMPARABLE = "COMPARABLE"
    PLAN_MISMATCH = "PLAN_MISMATCH"
    INCOMPARABLE = "INCOMPARABLE"


class RunStatus(StrEnum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True, kw_only=True)
class _V1:
    version: Literal["1.0"] = "1.0"


@dataclass(frozen=True, slots=True)
class Diagnostic:
    stage: Stage
    code: Id
    path: Pointer
    message: Id
    blocking: bool = True
    primitive_ids: tuple[Id, ...] = ()
    hint: Id | None = None


@dataclass(frozen=True, slots=True)
class Diagnostics(_V1):
    items: tuple[Diagnostic, ...] = ()

    @property
    def blocking(self) -> bool:
        return any(item.blocking for item in self.items)


@dataclass(frozen=True, slots=True)
class PortLeg:
    net: Id
    from_pad: Id
    to_pad: Id


@dataclass(frozen=True, slots=True)
class Pair:
    p: PortLeg
    n: PortLeg


@dataclass(frozen=True, slots=True)
class Selection(_V1):
    pair: Pair


@dataclass(frozen=True, slots=True)
class RawLayer:
    id: Id
    kind: Literal["copper", "dielectric"]
    thickness: Nonnegative | None = None
    material: Id | None = None
    er: Nonnegative | None = None  # Raw observation, including editor placeholders.
    df: Nonnegative | None = None


@dataclass(frozen=True, slots=True)
class Polygon:
    outline: Ring
    holes: tuple[Ring, ...] = ()


@dataclass(frozen=True, slots=True)
class RawPad:
    id: Id
    endpoint: Id
    net: Id | None
    layers: tuple[Id, ...]
    center: Point
    copper: tuple[Polygon, ...] = ()


@dataclass(frozen=True, slots=True)
class RawLine:
    id: Id
    net: Id
    layer: Id
    start: Point
    end: Point
    width: Positive
    locked: bool


@dataclass(frozen=True, slots=True)
class RawArc:
    id: Id
    net: Id
    layer: Id
    start: Point
    end: Point
    center: Point
    clockwise: bool
    width: Positive
    locked: bool


@dataclass(frozen=True, slots=True)
class RawVia:
    id: Id
    net: Id
    start_layer: Id
    end_layer: Id
    center: Point
    drill: Positive
    diameter: Positive
    locked: bool


@dataclass(frozen=True, slots=True)
class RawPour:
    id: Id
    parent_id: Id
    layer: Id
    net: Id
    fill_status: Literal["known", "unknown"]
    fills: tuple[Polygon, ...]
    outline: tuple[Point, ...] = ()


@dataclass(frozen=True, slots=True)
class RawBoard(_V1):
    kind: SourceKind
    board_id: Id
    revision: Id
    coordinates_unit: LengthUnit
    stack_unit: LengthUnit
    x_positive: Literal["right", "left"]
    y_positive: Literal["up", "down"]
    selection: Selection
    layers: tuple[RawLayer, ...]
    pads: tuple[RawPad, ...]
    lines: tuple[RawLine, ...]
    arcs: tuple[RawArc, ...]
    vias: tuple[RawVia, ...]
    pours: tuple[RawPour, ...]
    editor_version: Id | None = None
    input_sha256: Hash | None = None
    diagnostics: Diagnostics = Diagnostics()


@dataclass(frozen=True, slots=True)
class SnapshotSource:
    kind: SourceKind
    board_id: Id
    revision: Id
    original_unit: LengthUnit
    editor_version: Id | None = None
    input_sha256: Hash | None = None


@dataclass(frozen=True, slots=True)
class Stack:
    kind: SectionKind
    signal: Id
    lower_plane: Id
    lower_m: Positive
    trace_m: Positive
    er: Permittivity
    provenance: Id
    upper_plane: Id | None = None
    upper_m: Positive | None = None
    coat_m: Nonnegative | None = None


@dataclass(frozen=True, slots=True)
class Trace:
    ids: tuple[Id, ...]
    start_m: Point
    end_m: Point


@dataclass(frozen=True, slots=True)
class Segment:
    id: Id
    p: Trace
    n: Trace
    width_m: Positive
    gap_m: Positive
    locked: bool
    plane: PlaneState
    evidence: Id


@dataclass(frozen=True, slots=True)
class CoverageIssue:
    code: CoverageCode
    primitive_ids: tuple[Id, ...]
    message: Id


@dataclass(frozen=True, slots=True)
class Snapshot(_V1):
    source: SnapshotSource
    pair: Pair
    stack: Stack
    segments: tuple[Segment, ...]
    issues: tuple[CoverageIssue, ...]


@dataclass(frozen=True, slots=True)
class Section(_V1):
    kind: SectionKind
    width_m: Positive
    gap_m: Positive
    trace_m: Positive
    lower_m: Positive
    er: Permittivity
    upper_m: Positive | None = None
    coat_m: Nonnegative | None = None


@dataclass(frozen=True, slots=True)
class MeshPolicy(_V1):
    initial_step_m: Positive
    far_extent_factor: Positive
    max_expansion_ratio: Positive
    max_levels: Annotated[int, ("minimum", 2), ("maximum", 4)]
    max_dof: PositiveInt
    max_memory_bytes: PositiveInt
    max_elapsed_s: Positive
    residual_tolerance: Positive
    refinement_rtol: Positive
    far_boundary_rtol: Positive


@dataclass(frozen=True, slots=True)
class MeshLevel:
    level: NonnegativeInt
    boundary: Literal["base", "expanded"]
    min_step_m: Positive
    dof: PositiveInt
    iterations: NonnegativeInt
    elapsed_s: Nonnegative
    residual: Nonnegative | None = None
    zdiff_ohm: Positive | None = None
    delay_s_per_m: Positive | None = None


@dataclass(frozen=True, slots=True)
class SectionValues:
    c_f_per_m: Matrix2
    c0_f_per_m: Matrix2
    l_h_per_m: Matrix2
    zdiff_ohm: Positive
    delay_s_per_m: Positive


@dataclass(frozen=True, slots=True)
class SectionResult(_V1):
    section_key: Hash
    solver_version: Id
    section: Section
    mesh: MeshPolicy
    status: SectionStatus
    levels: tuple[MeshLevel, ...]
    assumptions: tuple[Id, ...]
    values: SectionValues | None = None
    diagnostics: Diagnostics = Diagnostics()


@dataclass(frozen=True, slots=True)
class FrequencySweep:
    start_hz: Nonnegative
    stop_hz: Nonnegative
    step_hz: Positive


@dataclass(frozen=True, slots=True)
class Stimulus:
    bit_rate_bps: Positive
    pattern: Literal["prbs7"]
    seed: Annotated[int, ("minimum", 1), ("maximum", 127)]
    edge: Literal["linear-full-swing"]
    edge_s: Positive
    open_peak_v: Positive


@dataclass(frozen=True, slots=True)
class Sampling:
    samples_per_ui: Annotated[int, ("minimum", 128)]
    retained_ui: PositiveInt
    guard_s: Nonnegative


@dataclass(frozen=True, slots=True)
class ChannelModel:
    kind: Literal["lossless-mismatch"]
    version: Id


@dataclass(frozen=True, slots=True)
class Setup(_V1):
    selection: Selection
    reference_ohm: Positive
    source_ohm: Positive
    load_ohm: Positive
    frequency: FrequencySweep
    stimulus: Stimulus
    sampling: Sampling
    model: ChannelModel


@dataclass(frozen=True, slots=True)
class BandLimit:
    start_hz: Nonnegative
    stop_hz: Nonnegative
    min_return_loss_db: Nonnegative | None = None
    max_insertion_loss_db: Nonnegative | None = None


@dataclass(frozen=True, slots=True)
class Limits(_V1):
    segment_ids: tuple[Id, ...]
    width_nm: tuple[PositiveInt, ...]
    gap_nm: tuple[PositiveInt, ...]
    min_width_nm: PositiveInt
    max_width_nm: PositiveInt
    min_gap_nm: PositiveInt
    max_gap_nm: PositiveInt
    max_total_width_nm: PositiveInt
    target_ohm: Positive
    max_impedance_rel_error: Nonnegative
    move_centerlines: bool
    max_candidates: PositiveInt
    band: BandLimit | None = None


@dataclass(frozen=True, slots=True)
class FrequencyResponse:
    frequency_hz: tuple[Nonnegative, ...]
    sdd11: tuple[complex, ...]
    sdd21: tuple[complex, ...]
    load_over_open: tuple[complex, ...]
    gamma_in: tuple[complex, ...]
    insertion_loss_db: tuple[float | None, ...]
    return_loss_db: tuple[float | None, ...]
    infinite_return_loss: tuple[bool, ...]


@dataclass(frozen=True, slots=True)
class Timebase:
    step_s: Positive
    fft_size: PositiveInt


@dataclass(frozen=True, slots=True)
class ReflectionWindow:
    start_s: float
    end_s: float
    segment_ids: tuple[Id, ...]


@dataclass(frozen=True, slots=True)
class Tdr:
    time_s: tuple[float, ...]
    rho: tuple[float, ...]
    impedance_ohm: tuple[float | None, ...]
    windows: tuple[ReflectionWindow, ...]


@dataclass(frozen=True, slots=True)
class Eye:
    phase_s: tuple[Nonnegative, ...]
    traces_v: tuple[tuple[float, ...], ...]
    threshold_v: Positive
    height_v: float
    width_s: Nonnegative
    phase_reference_s: float
    closed_reason: Id | None = None


@dataclass(frozen=True, slots=True)
class Response(_V1):
    model: ChannelModel
    frequency: FrequencyResponse
    timebase: Timebase | None = None
    tdr: Tdr | None = None
    eye: Eye | None = None
    diagnostics: Diagnostics = Diagnostics()


@dataclass(frozen=True, slots=True)
class Score:
    worst_impedance_rel_error: Nonnegative
    worst_sdd11_abs: Nonnegative
    changed_segments: NonnegativeInt
    total_delta_nm: NonnegativeInt


@dataclass(frozen=True, slots=True)
class Candidate:
    width_nm: PositiveInt
    gap_nm: PositiveInt
    status: CandidateStatus
    reasons: tuple[Id, ...]
    score: Score | None = None


@dataclass(frozen=True, slots=True)
class Decision(_V1):
    status: DecisionStatus
    candidates: tuple[Candidate, ...]
    complete: bool
    preferred_index: NonnegativeInt | None = None
    diagnostics: Diagnostics = Diagnostics()


@dataclass(frozen=True, slots=True)
class RunRef:
    id: Id
    manifest_sha256: Hash
    comparison_key: Hash


@dataclass(frozen=True, slots=True)
class SegmentMatch:
    before_ids: tuple[Id, ...]
    after_ids: tuple[Id, ...]


@dataclass(frozen=True, slots=True)
class Diff(_V1):
    status: DiffStatus
    before: RunRef
    prediction: RunRef
    after: RunRef
    matches: tuple[SegmentMatch, ...]
    baseline_worst_rel_error: Nonnegative | None = None
    predicted_worst_rel_error: Nonnegative | None = None
    actual_worst_rel_error: Nonnegative | None = None
    predicted_improvement_frac: float | None = None
    actual_improvement_frac: float | None = None
    improvement_unavailable_reason: Id | None = None
    diagnostics: Diagnostics = Diagnostics()


@dataclass(frozen=True, slots=True)
class Artifact:
    path: Id
    sha256: Hash


@dataclass(frozen=True, slots=True)
class WorstPoint:
    segment_id: Id
    primitive_ids: tuple[Id, ...]
    impedance_ohm: Positive
    deviation_rel: Nonnegative


@dataclass(frozen=True, slots=True)
class Run(_V1):
    id: Id
    status: RunStatus
    scope: Literal["selected-path", "local-segment"]
    program_version: Id
    artifacts: tuple[Artifact, ...]
    parents: tuple[RunRef, ...] = ()
    adapter_version: Id | None = None
    comparison_key: Hash | None = None
    selection: Selection | None = None
    worst_point: WorstPoint | None = None
    decision: Decision | None = None
    diagnostics: Diagnostics = Diagnostics()
