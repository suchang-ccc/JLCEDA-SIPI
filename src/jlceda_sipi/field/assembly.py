"""Cell-centered finite volumes on the N01 grid (internal field interface)."""

from dataclasses import dataclass
from math import isfinite

import numpy as np
from numpy.typing import NDArray
from scipy.constants import epsilon_0
from scipy.sparse import csc_matrix
from scipy.sparse.csgraph import connected_components

from .geometry import Material
from .mesh import Boundary, Grid


class AssemblyError(ValueError):
    """The grid cannot yield an anchored, finite electrostatic system."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class LinearSystem:
    """A φ = b, with row-major free-cell numbering and eliminated copper.

    ``cell_dof`` has grid shape [y, x] and is -1 on copper. Each row of
    ``dirichlet_f_per_m`` sums that cell's face admittances to (P, N, ground).
    """

    matrix_f_per_m: csc_matrix
    dirichlet_f_per_m: NDArray[np.float64]
    cell_dof: NDArray[np.intp]

    @property
    def rhs_c_per_m(self) -> NDArray[np.float64]:
        """Sources for (1, 0) V and (0, 1) V, with ground at zero."""
        return self.dirichlet_f_per_m[:, :2]


def assemble(grid: Grid, *, vacuum: bool = False) -> LinearSystem:
    """Assemble symmetric CSC coefficients using ``Grid.faces``.

    The vacuum pass changes only permittivity, not unknowns, conductors or
    boundary conditions. Exterior open faces supply zero normal flux.
    """
    try:
        labels = np.asarray(grid.materials)
    except ValueError as exc:
        raise AssemblyError("INVALID_GRID", "material rows must be rectangular") from exc
    if labels.shape != grid.shape or labels.dtype.kind not in ("i", "u"):
        raise AssemblyError("INVALID_GRID", "material labels must match the grid shape")
    free = (labels == Material.DIELECTRIC) | (labels == Material.AIR)
    if not np.all(free | (labels == Material.P) | (labels == Material.N)):
        raise AssemblyError("INVALID_GRID", "unknown material label")
    cells = np.argwhere(free)
    n = len(cells)
    if n == 0 or n != grid.dof:
        raise AssemblyError("INVALID_GRID", "expected a nonempty, consistent free-cell count")
    if any(not isfinite(w) or w / 2 <= 0 for axis in (grid.dx_m, grid.dy_m) for w in axis):
        raise AssemblyError("INVALID_GRID", "cell widths and heights must have positive finite halves")

    er = 1.0 if vacuum else grid.geometry.er
    if not isfinite(er) or er < 1:
        raise AssemblyError("INVALID_PERMITTIVITY", "relative permittivity must be finite and >= 1")
    permittivity = {Material.DIELECTRIC: epsilon_0 * er, Material.AIR: epsilon_0}
    cell_dof = np.full(grid.shape, -1, dtype=np.intp)
    cell_dof[free] = np.arange(n)
    dirichlet = np.zeros((n, 3), order="F")

    # At most four off-diagonal entries per cell; reserve space without
    # accumulating Python objects for every sparse coefficient.
    rows = np.empty(5 * n, dtype=np.intp)
    cols = np.empty_like(rows)
    values = np.empty(5 * n)
    rows[:n] = cols[:n] = np.arange(n)
    diagonal = values[:n]
    diagonal.fill(0)
    used = n

    with np.errstate(over="ignore"):
        for i, (iy, ix) in enumerate(cells):
            eps_i = permittivity[labels[iy, ix]]
            for face in grid.faces(iy, ix):
                j = -1
                resistance = face.center_distance_m / eps_i
                if face.neighbor is None:
                    if face.boundary == Boundary.OPEN:
                        continue
                    if face.boundary != Boundary.GROUND:
                        raise AssemblyError("INVALID_GRID", f"missing boundary at cell [{iy}, {ix}]")
                    electrode = 2
                else:
                    j = int(cell_dof[face.neighbor])
                    material_j = labels[face.neighbor]
                    if j < 0:
                        electrode = 0 if material_j == Material.P else 1
                    elif i < j:
                        # Resistances of the two (possibly unequal) half cells in series.
                        resistance += face.neighbor_distance_m / permittivity[material_j]
                    else:
                        continue  # The other free cell already assembled this face.

                g = face.length_m / resistance if resistance > 0 else 0.0
                if not isfinite(g) or g <= 0:
                    raise AssemblyError("INVALID_CONDUCTANCE", f"unrepresentable face at cell [{iy}, {ix}]")
                if j < 0:
                    dirichlet[i, electrode] += g
                else:
                    diagonal[i] += g
                    diagonal[j] += g
                    rows[used], cols[used], values[used] = i, j, -g
                    rows[used + 1], cols[used + 1], values[used + 1] = j, i, -g
                    used += 2

        diagonal += dirichlet.sum(axis=1)
    if not np.all(np.isfinite(diagonal)):
        raise AssemblyError("INVALID_CONDUCTANCE", "overflow summing face admittances")
    isolated = np.flatnonzero(diagonal == 0)
    if isolated.size:
        iy, ix = cells[isolated[0]]
        raise AssemblyError("ISOLATED_DOF", f"cell [{iy}, {ix}] has no coupled or Dirichlet face")

    matrix = csc_matrix((values[:used], (rows[:used], cols[:used])), shape=(n, n))
    # A component without any Dirichlet face has an arbitrary additive
    # constant, even if roundoff lets a numerical factorization finish.
    count, component = connected_components(matrix, directed=False)
    anchored = np.zeros(count, dtype=bool)
    anchored[component[np.any(dirichlet > 0, axis=1)]] = True
    floating = np.flatnonzero(~anchored[component])
    if floating.size:
        iy, ix = cells[floating[0]]
        raise AssemblyError("SINGULAR_SYSTEM", f"component at cell [{iy}, {ix}] has no Dirichlet anchor")
    return LinearSystem(matrix, dirichlet, cell_dof)
