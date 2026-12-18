"""V01 quasi-static cross-section reference: conforming Q1 finite elements on a half-domain."""

import math
from dataclasses import dataclass

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import spsolve

from analytic import C_VACUUM_M_S, EPSILON_0_F_M


# Reference quality checks only. These do not set or change product acceptance.
LEVELS = ((1, 8), (2, 8), (4, 8), (4, 16))
GRID_REL_MAX = 0.002
BOUNDARY_REL_MAX = 0.0005
RESIDUAL_REL_MAX = 1e-9


@dataclass(frozen=True)
class Geometry:
    width_m: float
    gap_m: float
    trace_m: float
    lower_m: float
    upper_m: float | None
    coat_m: float
    er: float

    @classmethod
    def from_csv(cls, row):
        width, gap, trace, lower, coat = (
            1e-3 * float(row[f"{name}_mm"]) for name in ("width", "gap", "trace", "lower", "coat")
        )
        upper = 1e-3 * float(row["upper_mm"]) if row["upper_mm"] else None
        er = float(row["er"])
        positive = (width, gap, trace, lower) + (() if upper is None else (upper,))
        if not all(math.isfinite(v) and v > 0 for v in positive):
            raise ValueError("trace and reference-plane dimensions must be finite and positive")
        if not (math.isfinite(coat) and coat >= 0 and math.isfinite(er) and er >= 1):
            raise ValueError("nonnegative coating and finite relative permittivity >= 1 required")
        kind = row["kind"]
        if not ((kind == "stripline" and upper is not None and coat == 0)
                or (kind == "microstrip" and upper is None)):
            raise ValueError("stack must be homogeneous stripline or coated open microstrip")
        return cls(width, gap, trace, lower, upper, coat, er)


def _axis(breaks, step, refinement, far_m=0.0):
    # Keep exact geometry anchors and split nested intervals. Stretch only outside the core.
    spans = [(a, b, math.ceil((b - a) / step)) for a, b in zip(breaks, breaks[1:]) if a < b]
    if far_m > 0:
        distances = [0.0]
        extension = step
        while distances[-1] < far_m:
            distances.append(distances[-1] + extension)
            extension *= 1.4
        end = breaks[-1]
        far_breaks = [end + d * far_m / distances[-1] for d in distances]
        spans.extend((a, b, 1) for a, b in zip(far_breaks, far_breaks[1:]))
    return np.concatenate([
        *(np.linspace(a, b, n * refinement, endpoint=False) for a, b, n in spans),
        np.array([spans[-1][1]]),
    ])


def _mesh(geom, refinement, boundary_scale):
    inner = geom.gap_m / 2
    outer = inner + geom.width_m
    height = geom.trace_m + (geom.upper_m if geom.upper_m is not None else geom.coat_m)
    scale = max(2 * outer, geom.lower_m + height)
    step = min(v for v in (
        geom.width_m, geom.gap_m, geom.trace_m, geom.lower_m, geom.upper_m, geom.coat_m
    ) if v is not None and v > 0) / 2

    # In the outward x direction use a near-field strip outside the copper, then graded space.
    x = _axis((0.0, inner, outer, outer + scale / 2), step, refinement,
              (boundary_scale - 0.5) * scale)
    vertical = (-geom.lower_m, 0.0, geom.trace_m, height)
    if geom.upper_m is None:
        y = _axis((*vertical, height + scale / 2), step, refinement, (boundary_scale - 0.5) * scale)
    else:
        y = _axis(vertical, step, refinement)
    return x, y, inner, outer, height


_MASS = np.array([[2.0, 1.0], [1.0, 2.0]]) / 6
_GRAD = np.array([[1.0, -1.0], [-1.0, 1.0]])
_XX = np.kron(_MASS, _GRAD)
_YY = np.kron(_GRAD, _MASS)


def solve_energy(x, y, er_by_cell, field_cells, fixed, imposed):
    """Integrate εr|∇V|² over the field elements and return it with a free-node residual."""
    nodes = np.arange(len(x) * len(y)).reshape(len(y), len(x))
    conn = np.stack((nodes[:-1, :-1], nodes[:-1, 1:], nodes[1:, :-1], nodes[1:, 1:]), axis=-1)[
        field_cells
    ]
    aspect = (np.diff(y)[:, None] / np.diff(x)[None, :])[field_cells, None, None]
    material = er_by_cell[field_cells, None, None]
    # Exact local integral on a rectangle for the two tensor-product derivative terms.
    elements = material * (aspect * _XX + _YY / aspect)
    i = np.broadcast_to(conn[:, :, None], elements.shape)
    j = np.broadcast_to(conn[:, None, :], elements.shape)
    stiffness = coo_matrix(
        (elements.ravel(), (i.ravel(), j.ravel())), shape=(nodes.size, nodes.size)
    ).tocsr()

    free = np.flatnonzero(~fixed.ravel())
    v = imposed.ravel().copy()
    reduced = stiffness[free][:, free]
    rhs = -(stiffness @ v)[free]
    rhs_norm = float(np.linalg.norm(rhs))
    if not math.isfinite(rhs_norm) or rhs_norm <= 0:
        raise ValueError("invalid free-node excitation")
    v[free] = spsolve(reduced, rhs)
    reaction = stiffness @ v
    residual = float(np.linalg.norm(reaction[free])) / rhs_norm
    energy = float(v @ reaction)
    if not math.isfinite(residual) or residual > RESIDUAL_REL_MAX:
        raise ValueError(f"finite-element residual {residual:.3g} exceeds {RESIDUAL_REL_MAX:g}")
    if not math.isfinite(energy) or energy <= 0:
        raise ValueError("finite-element field energy is not finite and positive")
    return energy, residual, int(free.size)


def _solve_level(geom, refinement, boundary_scale):
    x, y, inner, outer, height = _mesh(geom, refinement, boundary_scale)
    xc, yc = (x[:-1] + x[1:]) / 2, (y[:-1] + y[1:]) / 2
    # Outward distance x from odd symmetry into the P half; N is the mirrored -1 V electrode.
    field = ~(
        ((yc >= 0) & (yc <= geom.trace_m))[:, None] & ((xc >= inner) & (xc <= outer))[None, :]
    )
    p = ((y >= 0) & (y <= geom.trace_m))[:, None] & ((x >= inner) & (x <= outer))[None, :]
    material = np.broadcast_to(np.where(yc[:, None] < height, geom.er, 1.0), field.shape)
    fixed = p.copy()
    fixed[[0, -1], :] = True
    fixed[:, [0, -1]] = True
    imposed = p.astype(float)
    e, residual, dof = solve_energy(x, y, material, field, fixed, imposed)
    e0, residual0, _ = solve_energy(x, y, np.ones(field.shape), field, fixed, imposed)
    # Full-domain electrostatic energy = C_odd V² for ±V, and
    # also = 2 × (ε0/2) ∫_half εr|∇V|². Here V = 1.
    co, co0 = EPSILON_0_F_M * e, EPSILON_0_F_M * e0
    return {
        "local_subdivision": refinement,
        "far_clearance_in_section_scales": boundary_scale,
        "free_nodes": dof,
        "relative_residual_max": max(residual, residual0),
        "odd_capacitance_f_per_m": co,
        "vacuum_odd_capacitance_f_per_m": co0,
        "zdiff_ohm": 2 / (C_VACUUM_M_S * math.sqrt(co * co0)),
        "odd_delay_ps_mm": math.sqrt(co / co0) / C_VACUUM_M_S * 1e9,
    }


def converged_reference(row):
    """Run fixed levels and refuse to publish a reference when the quality checks fail."""
    geom = Geometry.from_csv(row)
    levels = [_solve_level(geom, *level) for level in LEVELS]
    _, medium, fine, wide = levels
    metrics = ("zdiff_ohm", "odd_delay_ps_mm")
    grid = {m: abs(fine[m] - medium[m]) / abs(fine[m]) for m in metrics}
    boundary = {m: abs(wide[m] - fine[m]) / abs(wide[m]) for m in metrics}
    if max(grid.values()) > GRID_REL_MAX or max(boundary.values()) > BOUNDARY_REL_MAX:
        raise ValueError(f"reference not converged: grid={grid}, boundary={boundary}")
    return {
        "id": row["id"],
        "reference": {m: wide[m] for m in metrics},
        "fine_grid_relative_change": grid,
        "far_boundary_relative_change": boundary,
        "levels": levels,
    }
