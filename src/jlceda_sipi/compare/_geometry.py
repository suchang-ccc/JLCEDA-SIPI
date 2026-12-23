"""Align the two directed traces on the same observed straight board corridor."""

from dataclasses import dataclass, replace
from math import dist, hypot, isfinite, ulp
from typing import NoReturn

from jlceda_sipi.contracts import (
    ContractError, Diagnostic, Diagnostics, Limits, Segment, SegmentMatch, Snapshot, Stage,
    to_document, validate_business,
)


Point = tuple[float, float]


def fail(code: str, path: str, message: str, *ids: str) -> NoReturn:
    raise ContractError(Diagnostics((Diagnostic(
        Stage.COMPARE, code, path, message, primitive_ids=tuple(dict.fromkeys(ids)),
    ),)))


def checked(record, path: str) -> dict:
    try:
        document = to_document(record)
        diagnostics = validate_business(record)
    except ContractError as exc:
        diagnostics = exc.diagnostics
    except (TypeError, AttributeError, ArithmeticError) as exc:
        fail("INVALID_COMPARE_EVIDENCE", path, f"Invalid v1 evidence: {type(exc).__name__}")
    if diagnostics.blocking:
        raise ContractError(Diagnostics(tuple(
            replace(item, path=path + item.path) for item in diagnostics.items
        )))
    return document


def ids(segment: Segment) -> tuple[str, ...]:
    return segment.p.ids + segment.n.ids


def same_dimension(left: float, right: float) -> bool:
    # Only suppress float serialization roundoff, not fabrication or alignment tolerance.
    return abs(left - right) <= 32 * max(ulp(left), ulp(right))


def _middle(a: Point, b: Point) -> Point:
    return (a[0] / 2 + b[0] / 2, a[1] / 2 + b[1] / 2)


def _origin(snapshot: Snapshot) -> Point:
    first = snapshot.segments[0]
    return _middle(first.p.start_m, first.n.start_m)


def _destination(snapshot: Snapshot) -> Point:
    last = snapshot.segments[-1]
    return _middle(last.p.end_m, last.n.end_m)


@dataclass(frozen=True, slots=True)
class Frame:
    origin: Point
    end: Point
    axis: Point
    length: float
    epsilon: float

    def project(self, point: Point) -> tuple[float, float]:
        x, y = point[0] - self.origin[0], point[1] - self.origin[1]
        u, v = self.axis
        return u * x + v * y, u * y - v * x


def _frame(base: Snapshot, observed: Snapshot, path: str) -> Frame:
    origin, end = _origin(base), _destination(base)
    dx, dy = end[0] - origin[0], end[1] - origin[1]
    length = hypot(dx, dy)
    if not 0 < length < float("inf"):
        fail("AMBIGUOUS_ROUTE", path, "The selected path has no unique forward direction")
    # The 1 µm topology snap is not a license to bridge copper gaps. As in D03,
    # absorb only arithmetic noise in the positive-overlap test.
    epsilon = min(1e-8, 64 * max(
        ulp(length), max(
            ulp(v)
            for snap in (base, observed) for seg in snap.segments for trace in (seg.p, seg.n)
            for point in (trace.start_m, trace.end_m) for v in point
        ),
    ))
    return Frame(origin, end, (dx / length, dy / length), length, epsilon)


@dataclass(frozen=True, slots=True)
class Span:
    lo: float
    hi: float
    p_offset: float
    n_offset: float
    segment: Segment


def _spans(snapshot: Snapshot, frame: Frame, path: str) -> tuple[Span, ...]:
    if (dist(_origin(snapshot), frame.origin) > frame.epsilon
            or dist(_destination(snapshot), frame.end) > frame.epsilon):
        fail("ROUTE_RANGE_CHANGED", path, "The actual board endpoints or selected longitudinal extent differ")
    previous = 0.0
    result = []
    for i, segment in enumerate(snapshot.segments):
        (p0, py0), (p1, py1), (n0, ny0), (n1, ny1) = (
            frame.project(point) for trace in (segment.p, segment.n)
            for point in (trace.start_m, trace.end_m)
        )
        at = f"{path}/segments/{i}"
        if not all(isfinite(v) for v in (p0, p1, n0, n1, py0, py1, ny0, ny1)):
            fail("UNREPRESENTABLE_POSITION", at, "Coordinates cannot be projected on the common board axis",
                 *ids(segment))
        if min(p1 - p0, n1 - n0) <= frame.epsilon:
            fail("AMBIGUOUS_ROUTE", at, "The route backtracks or has no resolvable forward overlap",
                 *ids(segment))
        if abs(p0 - n0) > frame.epsilon or abs(p1 - n1) > frame.epsilon:
            fail("UNPAIRED_ROUTE", at, "P and N do not cover the same longitudinal interval", *ids(segment))
        if (abs(py1 - py0) > frame.epsilon or abs(ny1 - ny0) > frame.epsilon
                or abs(py0 / 2 + ny0 / 2) > frame.epsilon or abs(py1 / 2 + ny1 / 2) > frame.epsilon):
            fail("ROUTE_POSITION_CHANGED", at, "The path is not straight and centered on the original board axis",
                 *ids(segment))
        pitch = segment.width_m + segment.gap_m
        if not isfinite(pitch) or abs(abs(py0 - ny0) - pitch) > max(frame.epsilon, 32 * ulp(pitch)):
            fail("UNSUPPORTED_CROSS_SECTION", at + "/gap_mm",
                 "Declared width and edge gap must agree with the aligned P/N centerlines", *ids(segment))
        lo, hi = p0 / 2 + n0 / 2, p1 / 2 + n1 / 2
        if abs(lo - previous) > frame.epsilon or hi > frame.length + frame.epsilon:
            fail("AMBIGUOUS_ROUTE_COVERAGE", at, "Longitudinal coverage overlaps or leaves a gap", *ids(segment))
        if i == len(snapshot.segments) - 1:
            hi = frame.length
        if previous >= hi:
            fail("AMBIGUOUS_ROUTE_COVERAGE", at, "No positive unique coverage remains", *ids(segment))
        if result:
            first = result[0]
            if (abs(first.p_offset - py0) > frame.epsilon or abs(first.n_offset - ny0) > frame.epsilon
                    or abs(first.p_offset - py1) > frame.epsilon
                    or abs(first.n_offset - ny1) > frame.epsilon):
                fail("UNMODELED_ROUTE_TRANSITION", at, "The selected v1 run must stay on two continuous straights",
                     *ids(segment))
        result.append(Span(previous, hi, py0, ny0, segment))
        previous = hi
    return tuple(result)


@dataclass(frozen=True, slots=True)
class Overlap:
    before: int
    after: int
    lo: float
    hi: float


@dataclass(frozen=True, slots=True)
class Alignment:
    frame: Frame
    before: tuple[Span, ...]
    after: tuple[Span, ...]
    overlaps: tuple[Overlap, ...]

    @property
    def matches(self) -> tuple[SegmentMatch, ...]:
        # Positive-overlap edges form a bipartite graph. A common cut closes one
        # connected component; a cut in only one version keeps the group open.
        groups = []
        a, b = {}, {}
        for part in self.overlaps:
            left, right = self.before[part.before], self.after[part.after]
            a[left.segment.id] = None
            b[right.segment.id] = None
            if abs(left.hi - right.hi) <= self.frame.epsilon:
                groups.append(SegmentMatch(tuple(a), tuple(b)))
                a, b = {}, {}
        return tuple(groups)


def align(base: Snapshot, observed: Snapshot, path: str) -> Alignment:
    """Require monotone, complete, same-position longitudinal cover on both versions."""
    if base.pair != observed.pair:
        fail("PORT_SELECTION_CHANGED", path + "/pair", "TX/RX endpoints or ordered P/N nets differ")
    if base.source.board_id != observed.source.board_id:
        fail("BOARD_IDENTITY_CHANGED", path + "/source/board_id", "These snapshots do not identify the same board")
    if base.stack.signal != observed.stack.signal:
        fail("SIGNAL_LAYER_CHANGED", path + "/stack/signal", "The two paths use different signal layers")
    frame = _frame(base, observed, path)
    a, b = _spans(base, frame, "/before"), _spans(observed, frame, path)
    i = j = 0
    result = []
    while i < len(a) and j < len(b):
        left, right = a[i], b[j]
        lo, hi = max(left.lo, right.lo), min(left.hi, right.hi)
        if hi - lo <= frame.epsilon:
            fail("AMBIGUOUS_ROUTE_COVERAGE", path, "Unresolvable or empty positional overlap",
                 *ids(left.segment), *ids(right.segment))
        result.append(Overlap(i, j, lo, hi))
        gap = left.hi - right.hi
        i += gap <= frame.epsilon
        j += gap >= -frame.epsilon
    if i != len(a) or j != len(b):
        fail("INCOMPLETE_ROUTE_COVERAGE", path, "Not every directed interval has corresponding board geometry")
    return Alignment(frame, a, b, tuple(result))


def editable_segments(base: Snapshot, limits: Limits) -> frozenset[int]:
    positions = {segment.id: i for i, segment in enumerate(base.segments)}
    if not set(limits.segment_ids) <= positions.keys():
        fail("UNKNOWN_EDIT_SEGMENT", "/limits/segment_ids", "Edit IDs must refer to the original run")
    indices = sorted(positions[s] for s in limits.segment_ids)
    if indices[-1] - indices[0] + 1 != len(indices):
        fail("NONCONTIGUOUS_EDIT_INTERVAL", "/limits/segment_ids", "v1 permits one continuous edit interval")
    return frozenset(i for i in indices if not base.segments[i].locked)


def _plane(segment: Segment) -> str:
    # Normalization replay binds the evidence string to the captured input.
    # Across versions the stable confirmation policy is checked independently;
    # the prose may legitimately mention different capture/primitive IDs.
    return segment.plane


def check_fixed(alignment: Alignment, editable: frozenset[int], limits: Limits, path: str) -> None:
    for part in alignment.overlaps:
        left, right = alignment.before[part.before], alignment.after[part.after]
        a, b = left.segment, right.segment
        at = f"{path}/segments/{part.after}"
        if (left.p_offset > left.n_offset) != (right.p_offset > right.n_offset):
            fail("PAIR_SIDE_CHANGED", at, "P and N cannot exchange physical sides", *ids(a), *ids(b))
        if a.locked != b.locked:
            fail("LOCK_STATE_CHANGED", at + "/locked", "The captured P/N lock state differs", *ids(a), *ids(b))
        if _plane(a) != _plane(b):
            fail("REFERENCE_EVIDENCE_CHANGED", at + "/plane",
                 "Reference plane qualification changed", *ids(a), *ids(b))
        if part.before not in editable or not limits.move_centerlines:
            if (abs(left.p_offset - right.p_offset) > alignment.frame.epsilon
                    or abs(left.n_offset - right.n_offset) > alignment.frame.epsilon):
                fail("FIXED_CENTERLINE_CHANGED", at, "P/N centerline movement is not authorized here", *ids(a), *ids(b))
        if part.before not in editable and not (
            same_dimension(a.width_m, b.width_m) and same_dimension(a.gap_m, b.gap_m)
        ):
            fail("FIXED_GEOMETRY_CHANGED", at, "A locked or non-editable interval changed width or gap",
                 *ids(a), *ids(b))


def invariant_geometry(alignment: Alignment, editable: frozenset[int], limits: Limits) -> dict:
    """Encode physical conditions, not benign cuts or regenerated IDs."""
    intervals = []
    for i, span in enumerate(alignment.before):
        segment = span.segment
        mutable = i in editable
        signature = (
            segment.locked, _plane(segment), mutable,
            None if mutable else (segment.width_m, segment.gap_m),
            None if mutable and limits.move_centerlines else
            (alignment.before[0].p_offset, alignment.before[0].n_offset),
        )
        # Coalesce equivalent neighbors; offsets of a straight are taken from
        # its first span to avoid encoding projection noise at an interior cut.
        if intervals and intervals[-1][2] == signature:
            intervals[-1] = (intervals[-1][0], span.hi, signature)
        else:
            intervals.append((span.lo, span.hi, signature))
    return {
        "axis_start_m": alignment.frame.origin,
        "axis_end_m": alignment.frame.end,
        "intervals": intervals,
    }
