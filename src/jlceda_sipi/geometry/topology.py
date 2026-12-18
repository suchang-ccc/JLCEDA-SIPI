"""Recover directed signal routes from RawBoard v1 without assuming plane copper."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from itertools import pairwise
import math
from typing import Literal

from jlceda_sipi.contracts import (
    Diagnostic, Diagnostics, Pair, PortLeg, RawBoard, Stage, validate_business,
)


# TDD §3.2: node quantization only. Do not use it to grow pad copper.
POSITION_TOLERANCE_M = 1e-6
_ROUND = 32 * math.ulp(1.0)
_Point = tuple[float, float]


def _add(a: _Point, b: _Point) -> _Point:
    return a[0] + b[0], a[1] + b[1]


def _sub(a: _Point, b: _Point) -> _Point:
    return a[0] - b[0], a[1] - b[1]


def _mul(a: _Point, scale: float) -> _Point:
    return a[0] * scale, a[1] * scale


def _dot(a: _Point, b: _Point) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _cross(a: _Point, b: _Point) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _issue(code: str, path: str, message: str, *ids: str) -> Diagnostic:
    return Diagnostic(Stage.NORMALIZE, code, path, message, primitive_ids=tuple(dict.fromkeys(ids)))


@dataclass(frozen=True, slots=True)
class _BoardCoordinates:
    scale: float
    x_sign: int
    y_sign: int

    def length(self, value: float) -> float:
        result = value * self.scale
        if not math.isfinite(result) or (result == 0 and value != 0):
            raise ValueError("Dimension cannot be represented in metres")
        return result

    def point(self, point: _Point) -> _Point:
        return self.x_sign * self.length(point[0]), self.y_sign * self.length(point[1])


def board_coordinates(raw: RawBoard) -> _BoardCoordinates:
    """Use the same x-right/y-up SI transform for traces, pads and reference fills.

    Stack thickness has its own unit; no stack distances are taken from this transform.
    """
    scale = {"mm": 1e-3, "mil": 25.4e-6}.get(raw.coordinates_unit)
    x_sign = {"right": 1, "left": -1}.get(raw.x_positive)
    y_sign = {"up": 1, "down": -1}.get(raw.y_positive)
    if scale is None or x_sign is None or y_sign is None:
        raise ValueError("Expected calibrated RawBoard coordinate units and axis directions")
    return _BoardCoordinates(scale, x_sign, y_sign)


@dataclass(frozen=True, slots=True)
class _Curve:
    id: str
    path: str
    layer: str
    start: _Point
    end: _Point
    width: float
    locked: bool
    length: float
    center: _Point | None = None
    radius: float = 0.0
    sweep: float = 0.0

    def point(self, t: float) -> _Point:
        # Keep original endpoints; a within-tolerance radial residual is not a new pad.
        if t == 0:
            return self.start
        if t == 1:
            return self.end
        if self.center is None:
            return _add(self.start, _mul(_sub(self.end, self.start), t))
        x, y = _sub(self.start, self.center)
        angle = self.sweep * t
        c, s = math.cos(angle), math.sin(angle)
        return _add(self.center, (x * c - y * s, x * s + y * c))

    def arc_fraction(self, point: _Point) -> float | None:
        a, b = _sub(self.start, self.center), _sub(point, self.center)
        size = math.hypot(*b)
        if size == 0:
            return None
        a, b = (a[0] / self.radius, a[1] / self.radius), (b[0] / size, b[1] / size)
        angle = math.atan2(_cross(a, b), _dot(a, b))
        turn = (angle if self.sweep > 0 else -angle) % math.tau
        if turn >= math.tau - _ROUND:
            turn = 0.0
        if turn <= abs(self.sweep) + _ROUND:
            return min(1.0, turn / abs(self.sweep))
        return None

    def nearest(self, point: _Point) -> float:
        if self.center is None:
            x, y = _sub(self.end, self.start)
            axis = (x / self.length, y / self.length)
            return min(1.0, max(0.0, _dot(_sub(point, self.start), axis) / self.length))
        fraction = self.arc_fraction(point)
        if fraction is not None:
            return fraction
        return 0.0 if math.dist(point, self.start) <= math.dist(point, self.end) else 1.0

    def bounds(self, margin: float):
        points = [self.start, self.end]
        if self.center is not None:
            for x, y in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                extreme = _add(self.center, _mul((x, y), self.radius))
                if self.arc_fraction(extreme) is not None:
                    points.append(extreme)
        x, y = zip(*points, strict=True)
        return min(x) - margin, min(y) - margin, max(x) + margin, max(y) + margin


def _curve(raw, path, axes, *, arc) -> _Curve:
    start, end = axes.point(raw.start), axes.point(raw.end)
    width, chord = axes.length(raw.width), math.dist(start, end)
    if width <= 0 or not 0 < chord < math.inf:
        raise ValueError("Expected positive trace width and a nonzero finite chord")
    if not arc:
        return _Curve(raw.id, path, raw.layer, start, end, width, raw.locked, chord)
    center = axes.point(raw.center)
    a, b = _sub(start, center), _sub(end, center)
    r0, r1 = math.hypot(*a), math.hypot(*b)
    if not 0 < r0 < math.inf or not 0 < r1 < math.inf:
        raise ValueError("Arc radius is zero or nonfinite")
    radial_roundoff = 64 * max(math.ulp(v) for v in (*start, *end, *center, r0, r1))
    if abs(r0 - r1) > min(POSITION_TOLERANCE_M, radial_roundoff):
        raise ValueError("Arc endpoints do not share a radius about the captured center")
    a, b = (a[0] / r0, a[1] / r0), (b[0] / r1, b[1] / r1)
    counterclockwise = math.atan2(_cross(a, b), _dot(a, b))
    sign = (-1 if raw.clockwise else 1) * axes.x_sign * axes.y_sign
    angle = (counterclockwise * sign) % math.tau
    if not _ROUND < angle < math.tau - _ROUND:
        raise ValueError("Zero sweep or indistinguishable full revolution")
    # With the verified center, r*theta is c*theta/(2*sin(theta/2))
    # without the small denominator of a nearly full circle.
    length = (0.5 * r0 + 0.5 * r1) * angle
    if not 0 < length < math.inf:
        raise ValueError("Arc length is not representable")
    return _Curve(raw.id, path, raw.layer, start, end, width, raw.locked, length,
                  center, r0, angle * sign)


def _circle_line(center, radius, start, end):
    """Finite segment/circle intersections; no polyline approximation of the sweep."""
    d = _sub(end, start)
    length = math.hypot(*d)
    if not length:
        return
    axis = (d[0] / length, d[1] / length)
    rel = _sub(center, start)
    offset, along = abs(_cross(axis, rel)), _dot(axis, rel)
    ratio = offset / radius
    if ratio > 1 + _ROUND:
        return
    # Ratio form avoids squaring SI dimensions and cancellation near tangency.
    step = 0.0 if ratio >= 1 - _ROUND else radius * math.sqrt((1 - ratio) * (1 + ratio))
    for x in {along - step, along + step}:
        if -_ROUND * length <= x <= (1 + _ROUND) * length:
            t = min(1.0, max(0.0, x / length))
            yield t, _add(start, _mul(d, t))


def _circle_circle(a, ra, b, rb):
    d = math.dist(a, b)
    if not d or d > (ra + rb) * (1 + _ROUND) or d < abs(ra - rb) * (1 - _ROUND):
        return
    delta = _sub(b, a)
    u = (delta[0] / d, delta[1] / d)
    along = (d + ((ra - rb) / d) * (ra + rb)) / 2
    q = along / ra
    height = 0.0 if abs(q) >= 1 - _ROUND else ra * math.sqrt((1 - q) * (1 + q))
    base = _add(a, _mul(u, along))
    for h in {height, -height}:
        yield _add(base, (-h * u[1], h * u[0]))


def _intersections(a, b, shp):
    if a.center is None and b.center is None:
        intersection = shp.LineString((a.start, a.end)).intersection(shp.LineString((b.start, b.end)))
        for point in intersection.coords:
            yield a.nearest(point), b.nearest(point)
    elif a.center is None:
        for t, point in _circle_line(b.center, b.radius, a.start, a.end):
            u = b.arc_fraction(point)
            if u is not None:
                yield t, u
    elif b.center is None:
        for u, t in _intersections(b, a, shp):
            yield t, u
    else:
        for point in _circle_circle(a.center, a.radius, b.center, b.radius):
            t, u = a.arc_fraction(point), b.arc_fraction(point)
            if t is not None and u is not None:
                yield t, u


def _joins(a, b, shp):
    found = set(_intersections(a, b, shp))
    # Quantized endpoints may land just short of a vertex or centerline.
    found.update((t, b.nearest(a.point(t))) for t in (0.0, 1.0))
    found.update((a.nearest(b.point(u)), u) for u in (0.0, 1.0))
    exact_ends = sorted(
        (math.dist(a.point(t), b.point(u)), t, u) for t in (0., 1.) for u in (0., 1.)
        if math.dist(a.point(t), b.point(u)) <= POSITION_TOLERANCE_M
    )
    for t, u in sorted(found):
        if math.dist(a.point(t), b.point(u)) > POSITION_TOLERANCE_M:
            continue
        # A sub-quantization overlap at a common endpoint is a single junction.
        candidates = [(t0, u0) for _, t0, u0 in exact_ends
                      if abs(t - t0) * a.length <= POSITION_TOLERANCE_M
                      and abs(u - u0) * b.length <= POSITION_TOLERANCE_M]
        if len(candidates) == 1:
            yield candidates[0]
        else:
            yield t, u


@dataclass(frozen=True, slots=True)
class _StraightContact:
    fraction: float
    spans_ends: bool


def _straight_pad_contacts(curve, triangles, shp):
    """Connected components of the pad's intersection with the true trace capsule."""
    from shapely.ops import nearest_points

    line = shp.LineString((curve.start, curve.end))
    radius = curve.width / 2
    # Each triangle's intersection with a straight round-capped trace is
    # convex. It is nonempty iff the centerline comes within one radius.
    # Merge two such sets only if their shared edge or vertex also contacts
    # the capsule. This keeps copper holes and needs no approximation of caps.
    hits = [(triangle, d) for triangle in triangles if (d := triangle.distance(line)) <= radius]
    shared = defaultdict(list)
    for i, (triangle, _) in enumerate(hits):
        ring = tuple(triangle.exterior.coords)
        for a, b in pairwise(ring):
            shared[(a,)].append(i)
            shared[tuple(sorted((a, b)))].append(i)
    adjacent = [set() for _ in hits]
    for facet, owners in shared.items():
        if len(owners) < 2:
            continue
        boundary = shp.Point(facet[0]) if len(facet) == 1 else shp.LineString(facet)
        if boundary.distance(line) <= radius:
            first, *rest = owners
            adjacent[first].update(rest)
            for other in rest:
                adjacent[other].add(first)

    endpoints = tuple(shp.Point(xy) for xy in (curve.start, curve.end))
    seen = set()
    for i in range(len(hits)):
        if i in seen:
            continue
        connected = [i]
        seen.add(i)
        for node in connected:
            for other in sorted(adjacent[node] - seen):
                connected.append(other)
                seen.add(other)
        ends = [j for j, point in enumerate(endpoints)
                if any(hits[k][0].distance(point) <= radius for k in connected)]
        if ends:
            # One continuous contact gets a single representative, even if
            # it surrounds both original ends of this primitive.
            t = min(ends, key=curve.point)
        else:
            nearest = min(connected, key=lambda k: (hits[k][1], k))
            point, _ = nearest_points(line, hits[nearest][0])
            t = curve.nearest((point.x, point.y))
        yield _StraightContact(float(t), len(ends) == 2)


def _arc_pad_fractions(curve, copper, shp):
    width = curve.width / 2
    endpoints = tuple(t for t in (0.0, 1.0) if copper.distance(shp.Point(curve.point(t))) <= width)
    if endpoints:
        return endpoints
    # The minimum to a polygon boundary is at an edge crossing, a vertex, or a
    # circle extremum along an edge normal. This locates a landing on the
    # actual swept arc; ARC already prevents modeling the transition.
    candidates = set()
    for ring in (copper.exterior, *copper.interiors):
        for a, b in pairwise(ring.coords):
            candidates.add(curve.nearest(a))
            d = _sub(b, a)
            length = math.hypot(*d)
            if not length:
                continue
            for normal in ((-d[1] / length, d[0] / length), (d[1] / length, -d[0] / length)):
                f = curve.arc_fraction(_add(curve.center, _mul(normal, curve.radius)))
                if f is not None:
                    candidates.add(f)
            for _, point in _circle_line(curve.center, curve.radius, a, b):
                f = curve.arc_fraction(point)
                if f is not None:
                    candidates.add(f)
    if not candidates:
        return ()
    distance, fraction = min((copper.distance(shp.Point(curve.point(f))), f) for f in candidates)
    return (fraction,) if distance <= width else ()


def _via_fractions(curve, center, inner, outer):
    # Use the captured annulus, not only a coincident center or the drill void.
    t = curve.nearest(center)
    distance = math.dist(curve.point(t), center)
    ends = [math.dist(curve.point(end), center) for end in (0.0, 1.0)]
    limit = curve.width / 2
    farthest = max(ends)
    if curve.center is not None:
        away = _sub(curve.center, center)
        far = curve.arc_fraction(_add(curve.center, away))
        if far is not None:
            farthest = max(farthest, math.dist(curve.point(far), center))
    if distance - limit > outer or farthest + limit < inner:
        return ()
    # Keep a captured trace endpoint inside the landing, provided some part of
    # its swept copper reaches the annulus. A middle-of-trace hit is split.
    return tuple(i for i, d in enumerate(ends) if d - limit <= outer) or (t,)


@dataclass(frozen=True, slots=True)
class _Lengths:
    line_length_m: float = 0.0
    arc_length_m: float = 0.0
    line_count: int = 0
    arc_count: int = 0
    via_count: int = 0

    @property
    def planar_length_m(self) -> float:
        return self.line_length_m + self.arc_length_m


@dataclass(frozen=True, slots=True)
class _Piece:
    kind: Literal["line", "arc", "via", "pad"]
    primitive_id: str
    path: str
    layer: str | None
    start_m: _Point
    end_m: _Point
    length_m: float
    width_m: float | None
    locked: bool
    sweep_rad: float = 0.0
    join_from_previous: bool = True


@dataclass(frozen=True, slots=True)
class _LegTopology:
    port: PortLeg
    endpoint_ids: tuple[str, ...] = ()
    pieces: tuple[_Piece, ...] = ()
    # Inventory is valid original geometry on the selected net, including any
    # detached/branch pieces. Invalid omissions have diagnostics. Path lengths
    # are given only for a unique directed route, before any pair projection.
    inventory: _Lengths = _Lengths()
    path_lengths: _Lengths | None = None


@dataclass(frozen=True, slots=True)
class _Topology:
    pair: Pair
    p: _LegTopology
    n: _LegTopology
    diagnostics: Diagnostics


@dataclass(frozen=True, slots=True)
class _Edge:
    a: int
    b: int
    piece: _Piece


class _Graph:
    def __init__(self, curves, issues):
        self.curves, self.issues = curves, issues
        self.cuts = [[] for _ in curves]
        self.nodes = {}
        self.roots = []
        self.members = []
        self.edges = []
        self.pending = []
        self.adj = []
        for i in range(len(curves)):
            self.anchor(i, 0.0)
            self.anchor(i, 1.0)

    def node(self, point, provenance=None):
        index = len(self.roots)
        self.roots.append(index)
        self.members.append([(point, provenance)])
        self.adj.append([])
        return index

    def anchor(self, index, t):
        cuts = self.cuts[index]
        at = bisect_left(cuts, t)
        for close in cuts[max(0, at - 1):at + 1]:
            if abs(t - close) <= _ROUND:
                return self.nodes[index, close]
        cuts.insert(at, t)
        node = self.node(self.curves[index].point(t), self.curves[index])
        self.nodes[index, t] = node
        return node

    def root(self, node):
        while self.roots[node] != node:
            self.roots[node] = self.roots[self.roots[node]]
            node = self.roots[node]
        return node

    def join(self, a, b):
        a, b = self.root(a), self.root(b)
        if a == b:
            return
        left, right = self.members[a], self.members[b]
        if any(math.dist(p, q) > POSITION_TOLERANCE_M for p, _ in left for q, _ in right):
            # Do not let transitive snapping connect candidates >1 µm apart.
            curves = [curve for _, curve in left + right]
            self.issues.append(_issue("AMBIGUOUS_JUNCTION", curves[0].path,
                                      "Quantized contact has multiple distinct node candidates",
                                      *(curve.id for curve in curves)))
            return
        if len(left) < len(right):
            a, b, left, right = b, a, right, left
        self.roots[b] = a
        left.extend(right)

    def add_edge(self, a, b, piece):
        a, b = self.root(a), self.root(b)
        index = len(self.edges)
        self.edges.append(_Edge(a, b, piece))
        self.adj[a].append((b, index))
        self.adj[b].append((a, index))

    def finish(self):
        for i, curve in enumerate(self.curves):
            for t, u in pairwise(self.cuts[i]):
                piece = _Piece("arc" if curve.center is not None else "line", curve.id, curve.path,
                               curve.layer, curve.point(t), curve.point(u), (u - t) * curve.length,
                               curve.width, curve.locked, (u - t) * curve.sweep)
                self.add_edge(self.nodes[i, t], self.nodes[i, u], piece)
        # De-duplicate copper hits at a shared junction; they are one connection.
        added = set()
        for a, b, piece in self.pending:
            key = (self.root(a), self.root(b), piece.layer)
            if key not in added:
                self.add_edge(a, b, piece)
                added.add(key)

    def walk(self, start, seen=None):
        parents = {start: None}
        edges = set()
        todo = deque([start])
        while todo:
            node = todo.popleft()
            if seen is not None:
                seen.add(node)
            for neighbor, edge in self.adj[node]:
                edges.add(edge)
                if neighbor not in parents:
                    parents[neighbor] = (node, edge)
                    todo.append(neighbor)
        return parents, edges

    def cycle(self, nodes, edges):
        # Remove trees from the component so a ring diagnostic locates the
        # cyclic core, rather than unrelated TX/RX lead-ins.
        degree = {node: len(self.adj[node]) for node in nodes}
        leaves = deque(node for node in nodes if degree[node] == 1)
        core = set(edges)
        while leaves:
            node = leaves.popleft()
            for neighbor, edge in self.adj[node]:
                if edge in core:
                    core.remove(edge)
                    degree[neighbor] -= 1
                    if degree[neighbor] == 1:
                        leaves.append(neighbor)
        return [self.edges[i].piece for i in sorted(core)]

    def path(self, source, sink, parents):
        steps = []
        node = sink
        while node != source:
            prev, index = parents[node]
            steps.append((prev, index))
            node = prev
        pieces = []
        for prev, index in reversed(steps):
            edge = self.edges[index]
            piece = edge.piece
            if piece.kind == "pad" and (edge.a in (source, sink) or edge.b in (source, sink)):
                continue
            forward = prev == edge.a
            start, end = (piece.start_m, piece.end_m) if forward else (piece.end_m, piece.start_m)
            if pieces and piece.kind in ("via", "pad") and pieces[-1].primitive_id == piece.primitive_id:
                last = pieces.pop()
                start = last.start_m
            pieces.append(_Piece(
                piece.kind, piece.primitive_id, piece.path,
                piece.layer if piece.kind in ("line", "arc") else None, start, end, piece.length_m,
                piece.width_m, piece.locked, piece.sweep_rad if forward else -piece.sweep_rad,
                len(self.adj[prev]) == 2,
            ))
        return tuple(pieces)


def _connect_traces(graph, shp):
    boxes = [shp.box(*curve.bounds(max(POSITION_TOLERANCE_M, curve.width / 2)))
             for curve in graph.curves]
    by_layer = defaultdict(list)
    for i, curve in enumerate(graph.curves):
        by_layer[curve.layer].append(i)
    indices = {layer: (items, shp.STRtree([boxes[i] for i in items]))
               for layer, items in by_layer.items()}
    for layer, (items, tree) in indices.items():
        for i in items:
            a = graph.curves[i]
            for j in sorted(items[k] for k in tree.query(boxes[i]) if items[k] > i):
                for t, u in sorted(set(_joins(a, graph.curves[j], shp))):
                    graph.join(graph.anchor(i, t), graph.anchor(j, u))
    return indices


def _attachment(graph, hub, i, fraction, kind, id_, path, center, locked):
    curve = graph.curves[i]
    piece = _Piece(kind, id_, path, curve.layer, center, curve.point(fraction), 0.0, None, locked)
    graph.pending.append((hub, graph.anchor(i, fraction), piece))


def _connect_pad(graph, shp, indices, axes, pad, path, issues):
    if not pad.copper:
        issues.append(_issue("MISSING_PAD_COPPER", path + "/copper",
                             "No captured copper outline; pad center alone is not contact evidence", pad.id))
        return None
    if len(pad.layers) != 1:
        issues.append(_issue("UNSUPPORTED_PAD", path + "/layers",
                             "Cannot infer a plated connection or per-layer outlines for this pad", pad.id))
        return None
    try:
        polygons = [
            shp.Polygon([axes.point(p) for p in region.outline],
                        [[axes.point(p) for p in ring] for ring in region.holes])
            for region in pad.copper
        ]
        if any(p.is_empty or not p.is_valid or not 0 < p.area < math.inf for p in polygons):
            raise ValueError("Invalid or empty pad copper polygon")
        copper = shp.union_all(polygons)
        if copper.geom_type != "Polygon":
            raise ValueError("Separate copper islands do not prove one pad contact")
        triangles = tuple(shp.constrained_delaunay_triangles(copper).geoms)
        if not triangles:
            raise ValueError("Pad copper could not be decomposed into contact regions")
    except (ValueError, OverflowError, shp.errors.ShapelyError) as exc:
        issues.append(_issue("INVALID_PAD_COPPER", path + "/copper", str(exc), pad.id))
        return None
    # The representative point is only a bookkeeping position for the pad
    # hub. Contact tests use the polygon and trace geometry, never pad.center.
    p = copper.representative_point()
    hub = graph.node((p.x, p.y))
    hits = []
    group = indices.get(pad.layers[0])
    if group is not None:
        items, tree = group
        for i in sorted(items[k] for k in tree.query(shp.box(*copper.bounds))):
            curve = graph.curves[i]
            if curve.center is None:
                contacts = tuple(_straight_pad_contacts(curve, triangles, shp))
                if len(contacts) > 1:
                    issues.append(_issue("AMBIGUOUS_PAD_CONTACT", path + "/copper",
                                         "Separate copper contacts to the same trace", pad.id, curve.id))
                if any(contact.spans_ends for contact in contacts):
                    issues.append(_issue("PAD_SPANS_TRACE", path + "/copper",
                                         "One pad contact spans both ends of the trace", pad.id, curve.id))
                fractions = (contact.fraction for contact in contacts)
            else:
                fractions = _arc_pad_fractions(curve, copper, shp)
            for fraction in fractions:
                hits.append(curve.id)
                _attachment(graph, hub, i, fraction, "pad", pad.id, path, (p.x, p.y), False)
    if not hits:
        issues.append(_issue("PAD_NOT_CONNECTED", path + "/copper",
                             "No same-net, same-layer trace contacts this pad copper", pad.id))
    return hub


def _connect_via(graph, shp, indices, axes, via, path, issues):
    try:
        center = axes.point(via.center)
        inner, outer = axes.length(via.drill) / 2, axes.length(via.diameter) / 2
        if not 0 < inner < outer:
            raise ValueError("Via requires a positive drill and annular copper")
    except (ValueError, OverflowError) as exc:
        issues.append(_issue("INVALID_VIA", path, str(exc), via.id))
        return False
    issues.append(_issue("VIA", path, "Via is counted, but its transition is not modeled", via.id))
    hub = graph.node(center)
    x, y = center
    bound = shp.box(x - outer, y - outer, x + outer, y + outer)
    touched = set()
    # v1 records span ends, not intermediate-layer annular pads.
    for layer in (via.start_layer, via.end_layer):
        group = indices.get(layer)
        if group is not None:
            items, tree = group
            for i in sorted(items[k] for k in tree.query(bound)):
                for fraction in _via_fractions(graph.curves[i], center, inner, outer):
                    touched.add(layer)
                    _attachment(graph, hub, i, fraction, "via", via.id, path, center, via.locked)
    if len(touched) != 2:
        issues.append(_issue("DANGLING", path, "Via lacks trace contact on one or both span ends", via.id))
    return True


def _lengths(pieces):
    by_kind = defaultdict(list)
    for piece in pieces:
        by_kind[piece.kind].append(piece)
    return _Lengths(
        math.fsum(p.length_m for p in by_kind["line"]),
        math.fsum(p.length_m for p in by_kind["arc"]),
        *(len({p.primitive_id for p in by_kind[kind]}) for kind in ("line", "arc", "via")),
    )


def _finish_leg(graph, source, sink, pad_ids, selection_path):
    issues = graph.issues
    for node, neighbors in enumerate(graph.adj):
        if not neighbors:
            continue
        incident = [graph.edges[i].piece for _, i in neighbors]
        if len(neighbors) > 2 or (node in (source, sink) and len(neighbors) > 1):
            issues.append(_issue("BRANCH", incident[0].path,
                                 "More than one continuation at a selected-net junction",
                                 *(p.primitive_id for p in incident)))
        if len(neighbors) == 1 and node not in (source, sink):
            p = incident[0]
            issues.append(_issue("DANGLING", p.path, "Unterminated selected-net end", p.primitive_id))
    parents, main = graph.walk(source) if source is not None else ({}, set())
    seen = set()
    has_cycle = False
    for node in graph.roots:
        if node in seen or not graph.adj[node]:
            continue
        component, edges = graph.walk(node, seen)
        if len(edges) >= len(component):
            cycle = graph.cycle(component, edges)
            issues.append(_issue("LOOP", cycle[0].path, "Selected-net conductors form a loop",
                                 *(p.primitive_id for p in cycle)))
            has_cycle |= bool(main & edges)
        if not main & edges:
            detached = [graph.edges[i].piece for i in sorted(edges)]
            issues.append(_issue("DISCONNECTED", detached[0].path,
                                 "Selected-net conductors are outside the TX component",
                                 *(p.primitive_id for p in detached)))
    if sink is None or sink not in parents:
        issues.append(_issue("DISCONNECTED", selection_path,
                             "No evidenced TX-to-RX route on the selected net", *pad_ids))
        return (), None
    if has_cycle:
        return (), None
    pieces = graph.path(source, sink, parents)
    if not pieces:
        issues.append(_issue("EMPTY_ROUTE", selection_path, "No routed geometry between pads", *pad_ids))
        return (), None
    return pieces, _lengths(pieces)


def _leg(raw, port, side, axes, shp, issues):
    curves, inventory = [], []
    for name in ("lines", "arcs"):
        for i, primitive in enumerate(getattr(raw, name)):
            if primitive.net != port.net:
                continue
            path = f"/{name}/{i}"
            kind = "arc" if name == "arcs" else "line"
            try:
                curve = _curve(primitive, path, axes, arc=kind == "arc")
            except (ValueError, OverflowError) as exc:
                issues.append(_issue(f"INVALID_{kind.upper()}", path, str(exc), primitive.id))
                continue
            curves.append(curve)
            inventory.append(_Piece(kind, curve.id, path, curve.layer, curve.start, curve.end,
                                    curve.length, curve.width, curve.locked, curve.sweep))
            if kind == "arc":
                issues.append(_issue("ARC", path, "Real arc length retained; bend is not modeled", curve.id))
    # Sort by identity independently of capture ordering (raw paths still locate their rows).
    graph = _Graph(sorted(curves, key=lambda c: c.id), issues)
    indices = _connect_traces(graph, shp)
    pads, pad_ids = {}, []
    for i, pad in enumerate(raw.pads):
        if pad.net != port.net:
            continue
        path = f"/pads/{i}"
        hub = _connect_pad(graph, shp, indices, axes, pad, path, issues)
        if pad.endpoint in (port.from_pad, port.to_pad):
            pads[pad.endpoint] = (hub, pad.id, path)
        else:
            issues.append(_issue("BRANCH", path, "Additional pad on a selected net", pad.id))
    for i, via in enumerate(raw.vias):
        if via.net != port.net:
            continue
        path = f"/vias/{i}"
        if _connect_via(graph, shp, indices, axes, via, path, issues):
            center = axes.point(via.center)
            inventory.append(_Piece("via", via.id, path, None, center, center, 0.0, None, via.locked))
    for i, pour in enumerate(raw.pours):
        if pour.net == port.net:
            issues.append(_issue("UNSUPPORTED_SIGNAL_POUR", f"/pours/{i}",
                                 "Signal copper pours are not inferred as route connections", pour.id))
    graph.finish()
    source, sink = pads[port.from_pad], pads[port.to_pad]
    for node, id_, path in (source, sink):
        if node is not None and len(graph.adj[node]) > 1:
            issues.append(_issue("AMBIGUOUS_PAD_CONTACT", path + "/copper",
                                 "More than one distinct routed contact on the selected pad", id_,
                                 *(graph.edges[e].piece.primitive_id for _, e in graph.adj[node]),
                                 *(graph.edges[k].piece.primitive_id for neighbor, _ in graph.adj[node]
                                   for _, k in graph.adj[neighbor])))
    pad_ids = source[1], sink[1]
    pieces, lengths = _finish_leg(graph, source[0], sink[0], pad_ids, f"/selection/pair/{side}")
    return _LegTopology(port, pad_ids, pieces, _lengths(inventory), lengths)


def reconstruct(raw: RawBoard) -> _Topology:
    """Recover an evidenced, unique TX-to-RX route per leg; do not pick a loop path.

    Contract/geometry problems are returned as diagnostics. A directed path can
    still have branches, bends, or vias; it is not necessarily an analysis input.
    Same-net centerline intersections and witnessed pad/via landings make edges.
    Copper not representable by those observations cannot silently join a route.
    Requires the optional ``geometry`` extra; importing this module does not.
    """
    pair = raw.selection.pair
    p, n = _LegTopology(pair.p), _LegTopology(pair.n)
    business = validate_business(raw)
    issues = list(raw.diagnostics.items) + list(business.items)
    if business.blocking:
        endpoint_ids = defaultdict(tuple)
        for side, leg in (("p", pair.p), ("n", pair.n)):
            for field in ("from_pad", "to_pad"):
                endpoint_ids[f"/selection/pair/{side}/{field}"] = tuple(
                    pad.id for pad in raw.pads if pad.endpoint == getattr(leg, field)
                )
        issues = [replace(issue, primitive_ids=endpoint_ids[issue.path])
                  if issue.code == "INVALID_ENDPOINT" and issue.path in endpoint_ids else issue
                  for issue in issues]
        return _Topology(pair, p, n, Diagnostics(tuple(issues)))
    try:
        axes = board_coordinates(raw)
    except ValueError as exc:
        issues.append(_issue("UNKNOWN_COORDINATES", "/coordinates_unit", str(exc)))
        return _Topology(pair, p, n, Diagnostics(tuple(issues)))
    try:
        import shapely as shp
    except ImportError:
        issues.append(_issue("MISSING_GEOMETRY_EXTRA", "", "Install the optional geometry extra"))
        return _Topology(pair, p, n, Diagnostics(tuple(issues)))
    p, n = (_leg(raw, leg, side, axes, shp, issues) for side, leg in (("p", pair.p), ("n", pair.n)))
    return _Topology(pair, p, n, Diagnostics(tuple(dict.fromkeys(issues))))
