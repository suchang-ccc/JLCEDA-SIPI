"""Convert P/N/ground charge columns to a symmetric odd-mode line model."""

from math import isclose, isfinite, sqrt

import numpy as np
from numpy.typing import NDArray
from scipy.constants import c as SPEED_OF_LIGHT

from ..contracts import SectionValues


_ODD = np.array([1.0, -1.0]) / sqrt(2.0)
# Checks of the discrete field equations, not estimates of discretization error.
_CHECK_RTOL = 1e-9


class ModeError(ValueError):
    """Integrated field data cannot support a physical odd-mode result."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _symmetric_positive(matrix: NDArray[np.float64], name: str) -> NDArray[np.float64]:
    scale = float(np.max(np.abs(matrix)))
    if not isfinite(scale) or scale == 0.0:
        raise ModeError("INVALID_MODAL_MATRIX", f"{name}: expected a finite, nonzero matrix")
    scaled = matrix / scale
    if abs(scaled[0, 1] - scaled[1, 0]) > _CHECK_RTOL:
        raise ModeError("NONRECIPROCAL_MATRIX", f"{name}: off-diagonal entries violate reciprocity")
    # Correct only roundoff-level nonreciprocity, after checking the raw data.
    scaled = (scaled + scaled.T) * 0.5
    try:
        np.linalg.cholesky(scaled)
    except np.linalg.LinAlgError as exc:
        raise ModeError("NON_POSITIVE_DEFINITE", f"{name}: matrix is not positive definite") from exc
    return scaled * scale


def _capacitance(charges: NDArray[np.float64], name: str) -> NDArray[np.float64]:
    try:
        raw = np.asarray(charges)
    except ValueError as exc:
        raise ModeError("INVALID_CHARGE_TABLE", f"{name}: expected a rectangular charge table") from exc
    if raw.shape != (3, 2) or raw.dtype.kind not in "fiu":
        raise ModeError("INVALID_CHARGE_TABLE", f"{name}: expected real P/N/ground charges for two unit drives")
    with np.errstate(over="ignore"):
        q = raw.astype(np.float64, copy=False)
    if not np.all(np.isfinite(q)):
        raise ModeError("INVALID_CHARGE_TABLE", f"{name}: integrated charges must be finite")
    if np.any(np.all(q == 0, axis=1)) or np.any(np.all(q == 0, axis=0)):
        raise ModeError("MISSING_ELECTRODE", f"{name}: a P, N or ground electrode, or a drive, has no charge")
    # A missing drive could have zero residual in N02. Check the actual charge,
    # including positive self capacitance and the signed Maxwell mutual entries.
    matrix = q[:2]
    if np.any(np.diag(matrix) <= 0.0) or matrix[0, 1] > 0.0 or matrix[1, 0] > 0.0:
        raise ModeError("INVALID_MAXWELL_SIGN", f"{name}: self entries must be positive and mutual entries nonpositive")
    reciprocal = _symmetric_positive(matrix, name)
    scale = float(np.max(np.abs(matrix)))
    if abs(matrix[0, 0] - matrix[1, 1]) > _CHECK_RTOL * scale:
        raise ModeError("ASYMMETRIC_PAIR", f"{name}: the odd mode requires P/N mirror symmetry")
    if np.any(q[2] >= 0.0):
        raise ModeError("INVALID_GROUND_CHARGE", f"{name}: ground must collect negative charge for both drives")
    # Normalize before summing so neither very large nor small charges mask imbalance.
    normalized = q / np.max(np.abs(q), axis=0)
    if np.any(np.abs(normalized.sum(axis=0)) > _CHECK_RTOL * np.abs(normalized).sum(axis=0)):
        raise ModeError("CHARGE_IMBALANCE", f"{name}: P + N + ground charge does not cancel by drive")
    return reciprocal


def _matrix_tuple(matrix: NDArray[np.float64]) -> tuple[tuple[float, float], tuple[float, float]]:
    return ((float(matrix[0, 0]), float(matrix[0, 1])),
            (float(matrix[1, 0]), float(matrix[1, 1])))


def extract_modes(
    dielectric_charge_c_per_m: NDArray[np.float64],
    vacuum_charge_c_per_m: NDArray[np.float64],
    *,
    uniform_er: float | None = None,
) -> SectionValues:
    """Return one level's matrices and modal scalars in SI, with no convergence claim.

    The rows are P, N, and ground, and the columns are the (1, 0) and
    (0, 1) volt drives. Hence the first two charge rows are numerically C
    and C0 in F/m, not charge differences or single-ended impedances.
    """
    capacitance = _capacitance(dielectric_charge_c_per_m, "C")
    vacuum = _capacitance(vacuum_charge_c_per_m, "C0")
    try:
        # C0 L = μ0 ε0 I = I / c², with the scale in the RHS before solving.
        inductance = np.linalg.solve(vacuum, np.eye(2) / SPEED_OF_LIGHT**2)
    except np.linalg.LinAlgError as exc:
        raise ModeError("INDUCTANCE_SOLVE_FAILED", "C0: cannot solve for external inductance") from exc
    inductance = _symmetric_positive(inductance, "L")

    with np.errstate(over="ignore", invalid="ignore"):
        co = float(_ODD @ capacitance @ _ODD)
        lo = float(_ODD @ inductance @ _ODD)
    if not all(isfinite(value) and value > 0.0 for value in (co, lo)):
        raise ModeError("INVALID_ODD_MODE", "Odd-mode capacitance and inductance must be finite and positive")
    zdiff = 2.0 * (sqrt(lo) / sqrt(co))
    delay = sqrt(lo) * sqrt(co)
    if not all(isfinite(value) and value > 0.0 for value in (zdiff, delay)):
        raise ModeError("INVALID_ODD_MODE", "Differential impedance and delay must be finite and positive")

    if uniform_er is not None:
        # In a uniform dielectric C / εr = C0; this also fixes the TEM delay
        # and requires the magnitudes of the normalized L and C couplings to agree.
        cap_coupling = -capacitance[0, 1] / sqrt(capacitance[0, 0]) / sqrt(capacitance[1, 1])
        ind_coupling = inductance[0, 1] / sqrt(inductance[0, 0]) / sqrt(inductance[1, 1])
        if (np.max(np.abs(capacitance / uniform_er - vacuum)) > _CHECK_RTOL * np.max(np.abs(vacuum))
                or not isclose(delay, sqrt(uniform_er) / SPEED_OF_LIGHT, rel_tol=_CHECK_RTOL)
                or abs(cap_coupling - ind_coupling) > _CHECK_RTOL):
            raise ModeError("UNIFORM_DIELECTRIC_MISMATCH", "C, C0, L and delay are inconsistent for uniform εr")

    return SectionValues(
        c_f_per_m=_matrix_tuple(capacitance),
        c0_f_per_m=_matrix_tuple(vacuum),
        l_h_per_m=_matrix_tuple(inductance),
        zdiff_ohm=zdiff,
        delay_s_per_m=delay,
    )
