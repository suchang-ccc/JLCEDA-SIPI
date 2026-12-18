"""Static P/N unit drives in dielectric and in vacuum, before modal extraction."""

from dataclasses import dataclass
from math import isfinite

import numpy as np
from numpy.typing import NDArray
from scipy.linalg import norm
from scipy.sparse.linalg import splu

from .assembly import assemble
from .geometry import Material
from .mesh import Grid


RESIDUAL_LIMIT = 1e-9
_BOUNDARY_V = ((1.0, 0.0), (0.0, 1.0), (0.0, 0.0))


class ElectrostaticError(RuntimeError):
    """Factorization, back-substitution, or validation of a solve failed."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class SolveStats:
    dof: int
    matrix_nnz: int
    factor_nnz: int
    iterations: int = 0  # Direct solve; no iterative steps.


@dataclass(frozen=True, slots=True)
class ElectrostaticSolution:
    """One medium, with columns for the P drive and the N drive respectively.

    ``potential_v`` is indexed [y, x, drive] and includes the prescribed
    copper potentials. ``charge_c_per_m`` integrates charge over the faces
    of P, N and all grounded planes, one row for each in that order.
    """

    potential_v: NDArray[np.float64]
    charge_c_per_m: NDArray[np.float64]
    relative_residual_l2: tuple[float, float]
    stats: SolveStats

    @property
    def net_charge_c_per_m(self) -> NDArray[np.float64]:
        return self.charge_c_per_m.sum(axis=0)


@dataclass(frozen=True, slots=True)
class ElectrostaticPair:
    dielectric: ElectrostaticSolution
    vacuum: ElectrostaticSolution


def _relative_residual(residual: NDArray[np.float64], rhs: NDArray[np.float64]) -> float:
    # Use a common scale so even an unrepresentable ||b||₂ cannot hide a bad residual.
    scale = max(abs(residual).max(), abs(rhs).max())
    if scale == 0:
        return 0.0
    r, b = norm(residual / scale), norm(rhs / scale)
    if b == 0:
        return float("inf")
    return r / b


def _solve_medium(grid: Grid, *, vacuum: bool) -> ElectrostaticSolution:
    medium = "vacuum" if vacuum else "dielectric"
    system = assemble(grid, vacuum=vacuum)
    matrix, rhs = system.matrix_f_per_m, system.rhs_c_per_m
    try:
        factor = splu(matrix)
    except RuntimeError as exc:
        raise ElectrostaticError("FACTORIZATION_FAILED", f"{medium}: {exc}") from exc
    try:
        free_v = factor.solve(rhs)  # Both excitations share this factorization.
    except RuntimeError as exc:
        raise ElectrostaticError("SOLVE_FAILED", f"{medium}: {exc}") from exc

    with np.errstate(over="ignore", invalid="ignore"):
        residual = matrix @ free_v - rhs
    if not (np.all(np.isfinite(free_v)) and np.all(np.isfinite(residual))):
        raise ElectrostaticError("NONFINITE_SOLUTION", f"{medium}: nonfinite potential or residual")
    p_res, n_res = (_relative_residual(residual[:, col], rhs[:, col]) for col in range(2))
    if any(not isfinite(r) or r > RESIDUAL_LIMIT for r in (p_res, n_res)):
        raise ElectrostaticError(
            "RESIDUAL_TOO_LARGE", f"{medium}: P={p_res:.3e}, N={n_res:.3e} > limit {RESIDUAL_LIMIT:.1e}"
        )

    with np.errstate(over="ignore", invalid="ignore"):
        charges = np.stack([
            weights @ (voltage - free_v)
            for weights, voltage in zip(system.dirichlet_f_per_m.T, _BOUNDARY_V, strict=True)
        ])
    if not np.all(np.isfinite(charges)):
        raise ElectrostaticError("NONFINITE_CHARGE", f"{medium}: nonfinite integrated charge")

    labels = np.asarray(grid.materials)
    potential = np.empty((*grid.shape, 2))
    potential[system.cell_dof >= 0] = free_v
    potential[labels == Material.P] = _BOUNDARY_V[0]
    potential[labels == Material.N] = _BOUNDARY_V[1]
    potential.flags.writeable = charges.flags.writeable = False
    stats = SolveStats(grid.dof, matrix.nnz, factor.nnz)
    return ElectrostaticSolution(potential, charges, (p_res, n_res), stats)


def solve_electrostatic(grid: Grid) -> ElectrostaticPair:
    """Solve both media on the identical grid, or raise without a partial result.

    N03 can take ``dielectric.charge_c_per_m[:2, :]`` and the matching
    vacuum slice as the unsymmetrized Maxwell C and C0 in F/m.
    """
    return ElectrostaticPair(
        dielectric=_solve_medium(grid, vacuum=False),
        vacuum=_solve_medium(grid, vacuum=True),
    )
