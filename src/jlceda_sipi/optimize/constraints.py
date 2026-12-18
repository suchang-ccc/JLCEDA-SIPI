"""Prepare one TX-to-RX interval and check its shared integer-nm geometry."""

from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction

from jlceda_sipi.contracts import (
    Candidate, CandidateStatus, ContractError, Diagnostic, Diagnostics, Limits,
    Snapshot, Stage, to_document, validate_business,
)


@dataclass(frozen=True, slots=True)
class _Geometry:
    id: str
    locked: bool
    width_nm: int
    gap_nm: int


def _error(code: str, path: str, message: str) -> ContractError:
    return ContractError(Diagnostics((Diagnostic(Stage.OPTIMIZE, code, path, message),)))


def _nm(length_m: float, path: str) -> int:
    # Use the decimal SI value, independent of the caller's Decimal context.
    # Rounding sub-nm dimensions could silently move a locked centerline.
    numerator, denominator = Decimal(str(length_m)).as_integer_ratio()
    nm, remainder = divmod(numerator * 1_000_000_000, denominator)
    if remainder:
        raise _error("OFF_NM_GRID", path, "Selected dimension is not an integer number of nm")
    return nm


def normalize_limits(limits: Limits) -> Limits:
    """Deduplicate dimension axes before business validation, never segment IDs."""
    to_document(limits)  # Check positive integers before set() can hide e.g. True == 1.
    normalized = replace(
        limits,
        width_nm=tuple(sorted(set(map(int, limits.width_nm)))),
        gap_nm=tuple(sorted(set(map(int, limits.gap_nm)))),
    )
    diagnostics = validate_business(normalized)
    if diagnostics.blocking:
        raise ContractError(diagnostics)
    count = len(normalized.width_nm) * len(normalized.gap_nm)
    if count > normalized.max_candidates:
        raise _error(
            "CANDIDATE_BUDGET_EXCEEDED", "/max_candidates",
            f"{count} unique pairs exceed budget {normalized.max_candidates}; narrow the grid",
        )
    return normalized


def _interval(snapshot: Snapshot, limits: Limits) -> tuple[_Geometry, ...]:
    to_document(snapshot)
    diagnostics = validate_business(snapshot)
    if diagnostics.blocking:
        raise ContractError(diagnostics)
    positions = {segment.id: i for i, segment in enumerate(snapshot.segments)}
    for i, name in enumerate(limits.segment_ids):
        if name not in positions:
            raise _error("UNKNOWN_SEGMENT", f"/segment_ids/{i}", f"No such segment: {name}")
    indices = sorted(positions[name] for name in limits.segment_ids)
    if indices[-1] - indices[0] + 1 != len(indices):
        raise _error("NONCONTIGUOUS_INTERVAL", "/segment_ids", "Select one continuous interval")
    selected = []
    for i in indices:
        segment = snapshot.segments[i]
        selected.append(_Geometry(
            segment.id, segment.locked,
            _nm(segment.width_m, f"/segments/{i}/width_mm"),
            _nm(segment.gap_m, f"/segments/{i}/gap_mm"),
        ))
    return tuple(selected)


def _screen(
    interval: tuple[_Geometry, ...], limits: Limits, width_nm: int, gap_nm: int,
) -> Candidate:
    violations = []
    if not limits.min_width_nm <= width_nm <= limits.max_width_nm:
        violations.append("WIDTH_OUT_OF_RANGE")
    if not limits.min_gap_nm <= gap_nm <= limits.max_gap_nm:
        violations.append("GAP_OUT_OF_RANGE")
    if 2 * width_nm + gap_nm > limits.max_total_width_nm:
        violations.append("TOTAL_WIDTH_EXCEEDED")

    reviews = []
    for segment in interval:
        if segment.locked and (width_nm, gap_nm) != (segment.width_nm, segment.gap_nm):
            violations.append(f"LOCKED:{segment.id}")
        delta_nm = width_nm + gap_nm - segment.width_nm - segment.gap_nm
        if not delta_nm:
            continue
        if not limits.move_centerlines:
            violations.append(f"FIXED_CENTERLINES:{segment.id}")
        else:
            # Positive direction is N -> P. Odd pitch changes need half-nm offsets.
            shift = Fraction(delta_nm, 2)
            reviews.append(f"MANUAL_REVIEW:P_nm={shift},N_nm={-shift}:{segment.id}")

    if violations:
        return Candidate(width_nm, gap_nm, CandidateStatus.REJECTED, tuple(violations))
    return Candidate(width_nm, gap_nm, CandidateStatus.UNKNOWN, ("PENDING_ELECTRICAL", *reviews))
