"""Project P/N routes into supported straight intervals; never infer return copper."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
import math

from jlceda_sipi.contracts import Diagnostics, Pair, RawBoard, RawLine, Trace

from .topology import (
    POSITION_TOLERANCE_M, _LegTopology, _Piece, _Point, _add, _cross, _dot, _issue,
    _mul, _sub, board_coordinates, reconstruct,
)


# Numerical collinearity only. An actual taper or turn is not a uniform section.
_DIRECTION_ROUNDOFF = 256 * math.ulp(1.0)


@dataclass(frozen=True, slots=True)
class _PairedSegment:
    id: str
    layer: str
    p: Trace
    n: Trace
    width_m: float
    gap_m: float
    length_m: float
    locked: bool


@dataclass(frozen=True, slots=True)
class _Pairing:
    pair: Pair
    p: _LegTopology
    n: _LegTopology
    runs: tuple[tuple[_PairedSegment, ...], ...]
    diagnostics: Diagnostics

    @property
    def full_geometry_supported(self) -> bool:
        """The selected route is geometrically supported; D04 still checks planes/stack."""
        return len(self.runs) == 1 and not self.diagnostics.blocking

    @property
    def modelable_length_m(self) -> float:
        """Straight candidate length before plane validation; not a cascaded length."""
        return math.fsum(section.length_m for run in self.runs for section in run)


def _precision(*points: _Point) -> float:
    # Only suppress numerical residues in projection; don't fill even small
    # routing gaps just because the topology can snap their nodes together.
    return min(POSITION_TOLERANCE_M / 100, 64 * max(math.ulp(v) for p in points for v in p))


@dataclass(frozen=True, slots=True)
class _Line:
    index: int
    piece: _Piece
    axis: _Point
    length: float
    precision: float

    def trace(self, lo: float, hi: float) -> Trace:
        def point(at):
            if at <= self.precision:
                return self.piece.start_m
            if self.length - at <= self.precision:
                return self.piece.end_m
            return _add(self.piece.start_m, _mul(self.axis, at))

        return Trace((self.piece.primitive_id,), point(lo), point(hi))


def _lines(leg, originals, axes):
    for i, piece in enumerate(leg.pieces):
        if piece.kind == "line":
            chord = _sub(piece.end_m, piece.start_m)
            length = math.hypot(*chord)
            if length > 0:
                source = originals[piece.primitive_id]
                dx, dy = (Fraction(str(end)) - Fraction(str(start))
                          for start, end in zip(source.start, source.end, strict=True))
                # Subtract in captured coordinates before converting to a
                # unit vector; subtraction of global SI floats can corrupt
                # the angle of a short line far from the board origin.
                size = max(abs(dx), abs(dy))
                direction = (axes.x_sign * float(dx / size), axes.y_sign * float(dy / size))
                norm = math.hypot(*direction)
                axis = (direction[0] / norm, direction[1] / norm)
                if _dot(axis, chord) < 0:
                    axis = _mul(axis, -1)
                yield _Line(i, piece, axis, length,
                            _precision(piece.start_m, piece.end_m))


@dataclass(frozen=True, slots=True)
class _Overlap:
    p: _Line
    n: _Line
    p_lo: float
    p_hi: float
    n_lo: float
    n_hi: float

    @property
    def ids(self):
        return self.p.piece.primitive_id, self.n.piece.primitive_id

    def interval(self, side):
        if side == "p":
            return self.p, self.p_lo, self.p_hi
        return self.n, self.n_lo, self.n_hi


def _project(p, n):
    """Use P's directed axis and clip to both real segments; don't extend either."""
    direction = _dot(p.axis, n.axis)
    if abs(_cross(p.axis, n.axis)) > _DIRECTION_ROUNDOFF:
        return None, None
    base = p.piece.start_m
    start = _dot(_sub(n.piece.start_m, base), p.axis)
    end = _dot(_sub(n.piece.end_m, base), p.axis)
    lo, hi = max(0.0, min(start, end)), min(p.length, max(start, end))
    if hi - lo <= max(p.precision, n.precision):
        return None, None
    if n.piece.layer != p.piece.layer:
        return None, "LAYER_MISMATCH"
    if direction <= 0:
        return None, "OPPOSED_DIRECTION"
    n_lo = min(n.length, max(0., (lo - start) / direction))
    n_hi = min(n.length, max(0., (hi - start) / direction))
    if n_hi - n_lo <= n.precision:
        return None, None
    return _Overlap(p, n, lo, hi, n_lo, n_hi), None


def _ambiguous(overlaps, issues):
    """Detect competing partners by positive overlap on either original leg."""
    conflicts = set()
    for side in ("p", "n"):
        intervals = defaultdict(list)
        for i, overlap in enumerate(overlaps):
            line, lo, hi = overlap.interval(side)
            intervals[line].append((lo, hi, i))
        other = "n" if side == "p" else "p"
        for line, ranges in intervals.items():
            farthest_end, farthest_i = -math.inf, None
            conflict_ids = set()
            for lo, hi, i in sorted(ranges):
                if farthest_end - lo > line.precision:
                    conflicts.update((farthest_i, i))
                    conflict_ids.update(getattr(overlaps[j], other).piece.primitive_id
                                        for j in (farthest_i, i))
                if hi > farthest_end:
                    farthest_end, farthest_i = hi, i
            if conflict_ids:
                issues.append(_issue("AMBIGUOUS_PAIRING", line.piece.path,
                                     "More than one P/N projection covers the same routed interval",
                                     line.piece.primitive_id, *sorted(conflict_ids)))
    return conflicts


def _rational_pitch(p: RawLine, n: RawLine) -> Fraction | None:
    """Return centerline separation in raw units only when exactly provable."""
    (px, py), (qx, qy), (nx, ny), (mx, my) = (
        tuple(Fraction(str(value)) for value in xy)
        for xy in (p.start, p.end, n.start, n.end)
    )
    dx, dy = qx - px, qy - py
    if dx * (my - ny) != dy * (mx - nx):
        return None
    square = dx * dx + dy * dy
    root_num, root_den = math.isqrt(square.numerator), math.isqrt(square.denominator)
    if not root_num or root_num**2 != square.numerator or root_den**2 != square.denominator:
        return None
    # Reflections of either coordinate axis preserve the absolute separation.
    return abs(dx * (ny - py) - dy * (nx - px)) / Fraction(root_num, root_den)


def _section(overlap, id_, issues, originals, scale):
    p, n = overlap.p, overlap.n
    p_raw, n_raw = (originals[primitive_id] for primitive_id in overlap.ids)
    if p_raw.width != n_raw.width:
        issues.append(_issue("ASYMMETRIC_WIDTH", p.piece.path + "/width",
                             "The selected symmetric model requires equal P/N widths", *overlap.ids))
        return None
    a, b = p.trace(overlap.p_lo, overlap.p_hi), n.trace(overlap.n_lo, overlap.n_hi)
    sides = tuple(_cross(p.axis, _sub(n_xy, p_xy)) for p_xy, n_xy in (
        (a.start_m, b.start_m), (a.end_m, b.end_m),
    ))
    # Form dimensions from captured decimals, not by subtracting translated
    # SI floats. A cut of a straight has the same pitch as its original line.
    # Convert once to the contract's float; never round to a manufacturing grid.
    width_raw = Fraction(str(p_raw.width))
    width = float(width_raw * scale)
    pitch = _rational_pitch(p_raw, n_raw)
    gap = (float((pitch - width_raw) * scale) if pitch is not None
           else (abs(sides[0]) + abs(sides[1])) / 2 - width)
    precision = max(p.precision, n.precision)
    if (sides[0] > 0) != (sides[1] > 0) or gap <= precision or min(map(abs, sides)) <= width:
        issues.append(_issue("NONPOSITIVE_GAP", p.piece.path,
                             "P/N copper has no positive edge-to-edge separation", *overlap.ids))
        return None
    if abs(sides[0] - sides[1]) > precision:
        issues.append(_issue("NON_PARALLEL", p.piece.path, "Projected edge spacing is not constant", *overlap.ids))
        return None
    section = _PairedSegment(
        id_, p.piece.layer, a, b, width, gap, overlap.p_hi - overlap.p_lo,
        p.piece.locked or n.piece.locked,
    )
    return section, sides[0] > 0


def _coverage(lines, ranges, side, mismatches, issues):
    spans = defaultdict(list)
    for overlap in ranges:
        line, lo, hi = overlap.interval(side)
        spans[line].append((lo, hi))
    mismatch_messages = {
        "LAYER_MISMATCH": "Projected P/N candidates are on different copper layers",
        "OPPOSED_DIRECTION": "Projected P/N candidates point in opposite TX-to-RX directions",
    }
    for line in lines:
        at = 0.0
        complete = True
        for lo, hi in sorted(spans[line]):
            complete &= lo - at <= line.precision
            at = max(at, hi)
        if not complete or line.length - at > line.precision:
            for code, ids in sorted(mismatches[line].items()):
                issues.append(_issue(code, line.piece.path, mismatch_messages[code],
                                     line.piece.primitive_id, *sorted(ids)))
            issues.append(_issue("UNPAIRED", line.piece.path,
                                 "Some of this directed straight has no supported paired projection",
                                 line.piece.primitive_id))


def _boundary(previous, current):
    old, a, old_side = previous
    new, b, new_side = current
    if old_side != new_side:
        return "PAIR_SIDE_REVERSAL", "The directed P/N relative sides change"
    if a.layer != b.layer:
        return "LAYER_CHANGE", "Local intervals are on different signal layers"
    for side in ("p", "n"):
        first, second = getattr(old, side), getattr(new, side)
        if (second.index not in (first.index, first.index + 1)
                or (second.index != first.index and not second.piece.join_from_previous)):
            return "ROUTE_BREAK", "An intervening primitive or branch separates these intervals"
        if _dot(first.axis, second.axis) <= 0 or abs(_cross(first.axis, second.axis)) > _DIRECTION_ROUNDOFF:
            return "BEND", "A change of direction separates these straight intervals"
        end, start = getattr(a, side).end_m, getattr(b, side).start_m
        if math.dist(end, start) > _precision(end, start):
            return "PROJECTION_GAP", "These intervals do not join without extending captured geometry"
    return None


def pair_routes(raw: RawBoard) -> _Pairing:
    """Return D03 geometry evidence for D04 without building a Snapshot.

    ``pair`` is the original four-pad selection (P then N, TX to RX). A run
    is a tuple of contiguous projected straight sections in that order. Each
    section has SI geometry, layer, public ``Trace`` objects with raw IDs, and
    the union of both lock flags. A primitive may appear in many sections.
    Runs on an incomplete route are local candidates only, *not* new pad
    selections. They may not be joined or used as a substitute for the
    selected 4-pad channel. D04 must check plane/material evidence even when
    ``full_geometry_supported`` is true.
    """
    topology = reconstruct(raw)
    issues = list(topology.diagnostics.items)
    p_lines, n_lines = (), ()
    if topology.p.pieces or topology.n.pieces:
        originals = {line.id: line for line in raw.lines}
        axes = board_coordinates(raw)
        p_lines, n_lines = tuple(_lines(topology.p, originals, axes)), tuple(_lines(topology.n, originals, axes))
    overlaps = []
    mismatches = defaultdict(lambda: defaultdict(set))
    for p in p_lines:
        for n in n_lines:
            overlap, reason = _project(p, n)
            if overlap is not None:
                overlaps.append(overlap)
            elif reason is not None:
                mismatches[p][reason].add(n.piece.primitive_id)
                mismatches[n][reason].add(p.piece.primitive_id)
    conflicts = _ambiguous(overlaps, issues)
    ordered = sorted((o for i, o in enumerate(overlaps) if i not in conflicts),
                     key=lambda o: (o.p.index, o.p_lo, o.n.index, o.n_lo))
    # Projected positions are not a reason to reorder/reverse the N path.
    for i in range(1, len(ordered)):
        a, b = ordered[i - 1], ordered[i]
        if (b.n.index < a.n.index
                or (b.n.index == a.n.index and b.n_lo < a.n_hi - a.n.precision)):
            issues.append(_issue("AMBIGUOUS_PAIR_ORDER", b.p.piece.path,
                                 "Projected intervals cannot retain TX-to-RX order on both legs",
                                 *a.ids, *b.ids))
            ordered = []
            break

    records = []
    if ordered:
        # Both calibrated unit factors (mm and mil) are terminating decimals.
        scale = Fraction(str(axes.scale))
        for overlap in ordered:
            section = _section(overlap, f"s{len(records) + 1}", issues, originals, scale)
            if section is not None:
                records.append((overlap, *section))
    supported = [overlap for overlap, _, _ in records]
    _coverage(p_lines, supported, "p", mismatches, issues)
    _coverage(n_lines, supported, "n", mismatches, issues)

    runs = []
    previous = None
    for record in records:
        overlap, section, _ = record
        if previous is None:
            runs.append([])
        else:
            reason = _boundary(previous, record)
            if reason is not None:
                code, message = reason
                issues.append(_issue(code, overlap.p.piece.path, message,
                                     *previous[0].ids, *overlap.ids))
                runs.append([])
        runs[-1].append(section)
        previous = record
    return _Pairing(topology.pair, topology.p, topology.n, tuple(tuple(run) for run in runs),
                    Diagnostics(tuple(dict.fromkeys(issues))))
