"""Public JLCEDA-SIPI v1 data interfaces and JSON boundary."""

from ._codec import ContractError, dumps, from_document, loads, to_document, validate_structure
from ._schema import schema_for
from ._validation import validate_business, validate_normalization_dk
from .models import (
    Artifact, BandLimit, Candidate, CandidateStatus, ChannelModel, CoverageIssue,
    Decision, DecisionStatus, Diagnostic, Diagnostics, Diff, DiffStatus, Eye,
    FrequencyResponse, FrequencySweep, Limits, MeshLevel, MeshPolicy, Pair, Polygon,
    PortLeg, RawArc, RawBoard, RawLayer, RawLine, RawPad, RawPour, RawVia,
    ReflectionWindow, Response, Run, RunRef, RunStatus, Sampling, Score, Section,
    SectionResult, SectionStatus, SectionValues, Segment, SegmentMatch, Selection,
    Setup, Snapshot, SnapshotSource, Stack, Stage, Stimulus, Tdr, Timebase, Trace,
    WorstPoint,
)

__all__ = [
    "Artifact", "BandLimit", "Candidate", "CandidateStatus", "ChannelModel", "ContractError",
    "CoverageIssue", "Decision", "DecisionStatus", "Diagnostic", "Diagnostics", "Diff",
    "DiffStatus", "Eye", "FrequencyResponse", "FrequencySweep", "Limits", "MeshLevel",
    "MeshPolicy", "Pair", "Polygon", "PortLeg", "RawArc", "RawBoard", "RawLayer", "RawLine",
    "RawPad", "RawPour", "RawVia", "ReflectionWindow", "Response", "Run", "RunRef",
    "RunStatus", "Sampling", "Score", "Section", "SectionResult", "SectionStatus",
    "SectionValues", "Segment", "SegmentMatch", "Selection", "Setup", "Snapshot",
    "SnapshotSource", "Stack", "Stage", "Stimulus", "Tdr", "Timebase", "Trace", "WorstPoint",
    "dumps", "from_document", "loads", "schema_for", "to_document", "validate_business",
    "validate_normalization_dk", "validate_structure",
]
