"""Boundary-aligned rectilinear finite-volume mesh; no field equations are solved here."""

from dataclasses import dataclass
from enum import StrEnum
from itertools import accumulate
from math import ceil, isfinite
from numbers import Real

from .geometry import Geometry, Material


MAX_NEIGHBOR_RATIO = 1.25
# Leave a rounding margin below the hard bound. At least k initial steps fit
# in each anchor/clearance span. This keeps its first/last step compatible
# with adjacent spans, even when the number of cells changes at a boundary.
_GROWTH = 1.24
_MIN_SPAN_STEPS = ceil(1 / (_GROWTH - 1))
_DEFAULT_DOF = 250_000


class Boundary(StrEnum):
    GROUND = "ground-dirichlet"
    OPEN = "open-neumann"


class MeshError(ValueError):
    def __init__(self, code: str, field: str, message: str):
        self.code = code
        self.field = field
        super().__init__(f"{field}: {message}")


class MeshBudgetError(MeshError):
    def __init__(self, max_dof: int, minimum_dof: int):
        self.max_dof = max_dof
        self.minimum_dof = minimum_dof
        super().__init__("DOF_BUDGET_EXCEEDED", "max_dof",
                         f"needs at least {minimum_dof} free cells; budget is {max_dof}")


@dataclass(frozen=True, slots=True)
class Face:
    """A cell face; ``neighbor`` indexes [y][x]. Distances are normal to the face."""

    length_m: float
    center_distance_m: float
    neighbor: tuple[int, int] | None
    neighbor_distance_m: float | None
    boundary: Boundary | None


@dataclass(frozen=True, slots=True)
class Grid:
    """Coordinates are ascending in +x/+y; materials are immutable rows [y][x].

    P and N label eliminated Dirichlet cells, not field unknowns. An adjacent
    copper cell is a neighbor with that label; only exterior faces carry a
    ``boundary``. N02 can assemble from ``faces(iy, ix)`` without inferring
    face lengths or ghost coordinates.
    """

    geometry: Geometry
    x_edges_m: tuple[float, ...]
    y_edges_m: tuple[float, ...]
    dx_m: tuple[float, ...]
    dy_m: tuple[float, ...]
    materials: tuple[tuple[Material, ...], ...]
    dof: int
    fine_step_limit_m: float
    far_clearance_m: float

    @property
    def shape(self) -> tuple[int, int]:
        return (len(self.dy_m), len(self.dx_m))

    def faces(self, iy: int, ix: int) -> tuple[Face, Face, Face, Face]:
        """Return faces in west, east, south, north order."""
        ny, nx = self.shape
        if not (0 <= iy < ny and 0 <= ix < nx):
            raise IndexError("cell outside grid")
        dx, dy = self.dx_m[ix], self.dy_m[iy]

        def x_face(other: int) -> Face:
            if 0 <= other < nx:
                return Face(dy, dx / 2, (iy, other), self.dx_m[other] / 2, None)
            return Face(dy, dx / 2, None, None, Boundary.OPEN)

        def y_face(other: int) -> Face:
            if 0 <= other < ny:
                return Face(dx, dy / 2, (other, ix), self.dy_m[other] / 2, None)
            ground = other < 0 or self.geometry.upper_plane_m is not None
            return Face(dx, dy / 2, None, None, Boundary.GROUND if ground else Boundary.OPEN)

        return x_face(ix - 1), x_face(ix + 1), y_face(iy - 1), y_face(iy + 1)


@dataclass(frozen=True, slots=True)
class _Span:
    start: float
    stop: float
    count: int


@dataclass(frozen=True, slots=True)
class _AxisPlan:
    spans: tuple[_Span, ...]
    # Relative cumulative widths in the open tail, before normalization.
    tail: tuple[float, ...]
    tail_stop: float | None

    @property
    def cells(self):
        return sum(span.count for span in self.spans) + len(self.tail)

    def edges(self) -> tuple[float, ...]:
        points = [self.spans[0].start]
        for span in self.spans:
            length = span.stop - span.start
            points.extend(span.start + length * (i / span.count) for i in range(1, span.count))
            points.append(span.stop)
        if self.tail_stop is not None:
            origin = points[-1]
            length = self.tail_stop - origin
            points.extend(origin + length * (s / self.tail[-1]) for s in self.tail[:-1])
            points.append(self.tail_stop)
        return tuple(points)


def _positive(field: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise MeshError("INVALID_POLICY", field, "expected a positive finite number")
    try:
        result = float(value)
    except OverflowError:
        raise MeshError("INVALID_POLICY", field, "number is out of float64 range") from None
    if not isfinite(result) or result <= 0:
        raise MeshError("INVALID_POLICY", field, "expected a positive finite number")
    return result


def _far_end(start: float, clearance: float, field: str) -> float:
    stop = start + clearance
    if not isfinite(stop) or stop <= start:
        raise MeshError("PRECISION_LOSS", field, "open boundary collapses or overflows")
    return stop


def _graded_steps(count: int, first: float, growth: float):
    step = first
    for _ in range(count):
        yield step
        step *= growth


def _plan_open_tail(length: float, first: float, budget: int, max_dof: int) -> tuple[float, ...]:
    # Anchor the first exterior width to the last interior width. Pick the
    # fewest whole cells that reach the boundary at the maximum growth, then
    # reduce the growth to land there without shrinking the first cell.
    count = 0
    total, step = 0.0, first
    while total < length:
        if count >= budget:
            raise MeshBudgetError(max_dof, max_dof + 1)
        next_total = total + step
        if next_total <= total:
            raise MeshError("PRECISION_LOSS", "far_factor", "cannot represent open-tail steps")
        total = next_total
        count += 1
        step *= _GROWTH

    # The step cap leaves >=5 initial steps in the open span. With _GROWTH
    # this ensures the minimum count above also fits with no growth.
    if count * first > length:
        raise MeshError("PRECISION_LOSS", "far_factor", "cannot fit nondecreasing open-tail steps")
    lo, hi = 1.0, _GROWTH
    for _ in range(48):
        mid = (lo + hi) / 2
        if sum(_graded_steps(count, first, mid)) < length:
            lo = mid
        else:
            hi = mid
    tail = tuple(accumulate(_graded_steps(count, first, (lo + hi) / 2)))
    if not isfinite(tail[-1]):
        raise MeshError("PRECISION_LOSS", "far_factor", "cannot represent open-tail steps")
    return tail


def _plan_axis(
    anchors: tuple[float, ...],
    tail_stop: float | None,
    step: float,
    axis_budget: int,
    max_dof: int,
) -> _AxisPlan:
    spans = []
    remaining = axis_budget
    for start, stop in zip(anchors, anchors[1:]):
        needed = (stop - start) / step
        # No rounding to an unbounded integer or allocating coordinate arrays before the budget.
        if not isfinite(needed) or needed > remaining:
            raise MeshBudgetError(max_dof, max_dof + 1)
        count = ceil(needed)
        spans.append(_Span(start, stop, count))
        remaining -= count

    tail = ()
    if tail_stop is not None:
        span = spans[-1]
        length = tail_stop - span.stop
        width = (span.stop - span.start) / span.count
        tail = _plan_open_tail(length, width, remaining, max_dof)
    return _AxisPlan(tuple(spans), tail, tail_stop)


def _widths(edges: tuple[float, ...], axis: str) -> tuple[float, ...]:
    widths = tuple(b - a for a, b in zip(edges, edges[1:]))
    if any(not isfinite(w) or w / 2 <= 0 for w in widths):
        raise MeshError("PRECISION_LOSS", axis, "rounded edges no longer define positive cells")
    if any(max(a, b) / min(a, b) > MAX_NEIGHBOR_RATIO for a, b in zip(widths, widths[1:])):
        raise MeshError("PRECISION_LOSS", axis, "rounded steps violate the maximum neighbor ratio")
    return widths


def build_mesh(
    geometry: Geometry,
    *,
    step_m: float | None = None,
    far_factor: float = 8.0,
    max_dof: int = _DEFAULT_DOF,
) -> Grid:
    """Build a symmetric graded grid with exact edges and a free-cell budget.

    The default near-field step is the smallest nonzero feature / 4,
    tightened if needed to align mandatory coordinates within the step ratio.
    Open sides (and the microstrip top) extend ``far_factor * geometry.scale_m``
    beyond the trace outer edge or the dielectric/air interface respectively.
    The plane locations never move when the open clearance changes.
    """
    if type(max_dof) is not int or max_dof < 1:
        raise MeshError("INVALID_POLICY", "max_dof", "expected a positive integer")
    requested_step = geometry.suggested_step_m if step_m is None else _positive("step_m", step_m)
    clearance = _positive("far_factor", far_factor) * geometry.scale_m
    x_anchors = (0.0, geometry.n.x_min_m, geometry.n.x_max_m)
    x_tail = _far_end(x_anchors[-1], clearance, "far_factor")
    y_anchors = (geometry.lower_plane_m, geometry.n.y_min_m, geometry.n.y_max_m)
    y_tail = None
    if geometry.upper_plane_m is not None:
        y_anchors += (geometry.upper_plane_m,)
    else:
        assert geometry.air_interface_m is not None
        if geometry.air_interface_m > y_anchors[-1]:
            y_anchors += (geometry.air_interface_m,)
        y_tail = _far_end(y_anchors[-1], clearance, "far_factor")

    x_spans = x_anchors + (x_tail,)
    y_spans = y_anchors if y_tail is None else y_anchors + (y_tail,)
    area = (2 * x_tail) * (y_spans[-1] - y_spans[0])
    if not isfinite(area) or area <= 0:
        raise MeshError("PRECISION_LOSS", "far_factor", "domain area is out of float64 range")
    shortest = min(b - a for line in (x_spans, y_spans) for a, b in zip(line, line[1:]))
    step = min(requested_step, shortest / _MIN_SPAN_STEPS)
    if step <= 0.0:
        raise MeshError("PRECISION_LOSS", "step_m", "cannot resolve mandatory boundaries")

    # At least one whole row and one whole column are free, so exceeding the
    # DOF budget on either single axis is already sufficient for early rejection.
    x = _plan_axis(x_anchors, x_tail, step, max_dof // 2, max_dof)
    y = _plan_axis(y_anchors, y_tail, step, max_dof, max_dof)
    nx, ny = 2 * x.cells, y.cells
    trace_cols, trace_rows = x.spans[1].count, y.spans[1].count
    dof = nx * ny - 2 * trace_cols * trace_rows
    if dof > max_dof:
        raise MeshBudgetError(max_dof, dof)

    right = x.edges()
    x_edges = tuple(-edge for edge in reversed(right[1:])) + right
    y_edges = y.edges()
    dx, dy = _widths(x_edges, "x"), _widths(y_edges, "y")
    if min(dx) * min(dy) == 0:
        raise MeshError("PRECISION_LOSS", "step_m", "smallest cell area rounds to zero")

    left_start = x.cells - x.spans[0].count - trace_cols
    right_start = x.cells + x.spans[0].count
    trace_start = y.spans[0].count
    dielectric_end = sum(span.count for span in y.spans)
    dielectric = (Material.DIELECTRIC,) * nx
    air = (Material.AIR,) * nx
    copper = (dielectric[:left_start] + (Material.P,) * trace_cols
              + dielectric[left_start + trace_cols:right_start] + (Material.N,) * trace_cols
              + dielectric[right_start + trace_cols:])
    # Rows share only immutable tuples. Face records are generated on demand.
    labels = tuple(copper if trace_start <= j < trace_start + trace_rows
                   else dielectric if j < dielectric_end else air for j in range(ny))
    return Grid(geometry, x_edges, y_edges, dx, dy, labels, dof, step, clearance)
