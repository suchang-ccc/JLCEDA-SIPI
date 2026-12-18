"""N02 evidence: ``python -m pytest -q -s tests/field/test_electrostatic.py``."""

import csv
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from scipy.sparse import csc_matrix, isspmatrix_csc

from jlceda_sipi.field import electrostatic
from jlceda_sipi.field.assembly import AssemblyError, assemble
from jlceda_sipi.field.electrostatic import ElectrostaticError, solve_electrostatic
from jlceda_sipi.field.geometry import Geometry, Material, Rectangle, make_geometry
from jlceda_sipi.field.mesh import Boundary, Grid, build_mesh


_EPS0_F_PER_M = 8.8541878188e-12
_WIDTH_M = 2.2e-3
_GROUND_GAP_M = 0.30e-3
_METAL_M = 0.06e-3
_D1_M, _D2_M = 0.24e-3, 0.30e-3
_ER = 4.0


def _edges(spans):
    edges = [0.0]
    for stop, count in spans:
        start = edges[-1]
        edges.extend(start + (stop - start) * (k / count) for k in range(1, count))
        edges.append(stop)
    return tuple(edges)


def _plate_test_grid(n, layered):
    """Synthetic no-fringe cell labels with open sides, not an N01 PCB geometry."""
    n_top = _GROUND_GAP_M + _METAL_M
    interface = n_top + _D1_M
    p_bottom = interface + _D2_M
    p_top = p_bottom + _METAL_M
    x = _edges(((1.0e-3, n), (_WIDTH_M, n)))
    spans = (
        (_GROUND_GAP_M, n, Material.DIELECTRIC),
        (n_top, 1, Material.N),
        (interface, n, Material.DIELECTRIC),
        (p_bottom, n, Material.AIR if layered else Material.DIELECTRIC),
        (p_top, 1, Material.P),
    )
    y = _edges((stop, count) for stop, count, _ in spans)
    geometry = Geometry(
        kind="microstrip", er=_ER,
        p=Rectangle(0.0, _WIDTH_M, p_bottom, p_top),
        n=Rectangle(0.0, _WIDTH_M, _GROUND_GAP_M, n_top),
        lower_plane_m=0.0, upper_plane_m=None, air_interface_m=interface if layered else p_top,
        scale_m=_WIDTH_M, suggested_step_m=min(np.diff(y)),
    )
    return Grid(
        geometry, x, y, tuple(np.diff(x)), tuple(np.diff(y)),
        tuple((label,) * (len(x) - 1) for _, count, label in spans for _ in range(count)),
        dof=3 * n * (len(x) - 1), fine_step_limit_m=geometry.suggested_step_m, far_clearance_m=0.0,
    )


def _plate_oracle(grid, er1, er2):
    """Independent series-capacitor law and piecewise-linear potential."""
    weighted_gap = _D1_M / er1 + _D2_M / er2
    c_pn = _EPS0_F_PER_M * _WIDTH_M / weighted_gap
    c_ng = _EPS0_F_PER_M * er1 * _WIDTH_M / _GROUND_GAP_M
    expected_q = np.array(((c_pn, -c_pn), (-c_pn, c_pn + c_ng), (0.0, -c_ng)))
    expected_v = []
    for a, b in zip(grid.y_edges_m, grid.y_edges_m[1:]):
        y = (a + b) / 2
        if y < _GROUND_GAP_M:
            expected_v.append((0.0, y / _GROUND_GAP_M))
        elif y < grid.geometry.n.y_max_m:
            expected_v.append((0.0, 1.0))
        elif y < grid.geometry.p.y_min_m:
            d = y - grid.geometry.n.y_max_m
            f = (min(d, _D1_M) / er1 + max(0.0, d - _D1_M) / er2) / weighted_gap
            expected_v.append((f, 1.0 - f))
        else:
            expected_v.append((1.0, 0.0))
    return expected_q, np.broadcast_to(np.array(expected_v)[:, None, :], (*grid.shape, 2))


def _check_reciprocity_and_balance(solution):
    assert max(solution.relative_residual_l2) <= 1e-9
    q = solution.charge_c_per_m
    assert q.shape == (3, 2)
    np.testing.assert_allclose(q[:2], q[:2].T, rtol=1e-9, atol=0)
    imbalance = max(abs(solution.net_charge_c_per_m) / abs(q).sum(axis=0))
    assert imbalance <= 1e-9
    return imbalance


@pytest.mark.parametrize("n", [2, 4], ids=["L1", "L2"])
@pytest.mark.parametrize("layered", [False, True], ids=["parallel-plate", "dielectric-air-series"])
def test_closed_form_plates_on_two_meshes(n, layered):
    grid = _plate_test_grid(n, layered)
    result = solve_electrostatic(grid)
    case = "dielectric-air-series" if layered else "parallel-plate"
    for vacuum, solution, er1, er2 in (
        (False, result.dielectric, _ER, 1.0 if layered else _ER),
        (True, result.vacuum, 1.0, 1.0),
    ):
        expected_q, expected_v = _plate_oracle(grid, er1, er2)
        q = solution.charge_c_per_m
        c_ref, c_calc = expected_q[0, 0], q[0, 0]
        error = abs(c_calc - c_ref) / c_ref
        assert error <= 0.01
        np.testing.assert_allclose(q, expected_q, rtol=0.01, atol=1e-12 * c_ref)
        np.testing.assert_allclose(solution.potential_v, expected_v, rtol=1e-10, atol=1e-12)

        system = assemble(grid, vacuum=vacuum)
        a = system.matrix_f_per_m
        assert isspmatrix_csc(a)
        assert a.shape == (grid.dof, grid.dof)
        assert (a - a.T).nnz == 0
        assert np.all(a.diagonal() > 0)
        total_g = system.dirichlet_f_per_m.sum(axis=1)
        np.testing.assert_allclose(a @ np.ones(grid.dof), total_g, atol=1e-14 * a.diagonal().max())
        residual = a @ solution.potential_v[system.cell_dof >= 0] - system.rhs_c_per_m
        independent_residuals = (
            np.linalg.norm(residual, axis=0) / np.linalg.norm(system.rhs_c_per_m, axis=0)
        )
        np.testing.assert_allclose(solution.relative_residual_l2, independent_residuals, atol=1e-22)
        assert (solution.stats.dof, solution.stats.matrix_nnz) == (grid.dof, a.nnz)
        assert solution.stats.factor_nnz >= a.nnz
        assert solution.stats.iterations == 0
        imbalance = _check_reciprocity_and_balance(solution)
        ny, nx = grid.shape
        print(f"{case} L{n // 2} {'vacuum' if vacuum else 'dielectric'}: {nx}x{ny}, "
              f"dof={grid.dof}, nnz={a.nnz}, LU_nnz={solution.stats.factor_nnz}, "
              f"C={c_calc:.12e} F/m, ref={c_ref:.12e} F/m, err={error:.3e}, "
              f"residual={max(solution.relative_residual_l2):.3e}, charge_balance={imbalance:.3e}")


@pytest.mark.parametrize("sample", ["S01", "M01"])
def test_n01_dev_grids_keep_p_n_order_in_both_media(sample):
    matrix = Path(__file__).resolve().parents[2] / "benchmarks" / "sections-v1.csv"
    with matrix.open(newline="", encoding="utf-8") as stream:
        row = next(r for r in csv.DictReader(stream) if r["split"] == "dev" and r["id"] == sample)
    dims = {f"{k}_m": float(row[f"{k}_mm"]) * 1e-3 if row[f"{k}_mm"] else None
            for k in ("width", "gap", "trace", "lower", "upper", "coat")}
    geometry = make_geometry(row["kind"], er=float(row["er"]), **dims)
    coarse = build_mesh(geometry)
    fine = build_mesh(geometry, step_m=coarse.fine_step_limit_m / 2)
    assert fine.dof > coarse.dof
    for level, grid in enumerate((coarse, fine), start=1):
        result = solve_electrostatic(grid)
        labels = np.asarray(grid.materials)
        for medium, solution in (("dielectric", result.dielectric), ("vacuum", result.vacuum)):
            v = solution.potential_v
            assert v.shape == (*grid.shape, 2)
            assert np.all(v[labels == Material.P] == [1.0, 0.0])
            assert np.all(v[labels == Material.N] == [0.0, 1.0])
            np.testing.assert_allclose(v[..., 0], v[:, ::-1, 1], rtol=1e-9, atol=1e-12)
            q = solution.charge_c_per_m
            assert np.all(np.diag(q[:2]) > 0)
            assert q[0, 1] < 0 and q[1, 0] < 0 and np.all(q[2] < 0)
            balance = _check_reciprocity_and_balance(solution)
            ny, nx = grid.shape
            print(f"{sample} L{level} {medium}: {nx}x{ny}, step={grid.fine_step_limit_m:.6e} m, "
                  f"dof={grid.dof}, nnz={solution.stats.matrix_nnz}, LU_nnz={solution.stats.factor_nnz}, "
                  f"residual={max(solution.relative_residual_l2):.3e}, charge_balance={balance:.3e}")
        q, q0 = result.dielectric.charge_c_per_m, result.vacuum.charge_c_per_m
        if sample == "S01":
            np.testing.assert_allclose(q, geometry.er * q0, rtol=1e-9, atol=0)
        else:
            assert q0[0, 0] < q[0, 0] < geometry.er * q0[0, 0]


def test_one_real_factorization_and_two_rhs_columns_per_medium(monkeypatch):
    factorizations, solve_shapes = [], []
    real_splu = electrostatic.splu

    class FactorizationSpy:
        def __init__(self, matrix):
            self.factor = real_splu(matrix)
            self.nnz = self.factor.nnz

        def solve(self, rhs):
            solve_shapes.append(rhs.shape)
            return self.factor.solve(rhs)

    def record_splu(matrix):
        factorizations.append(matrix)
        return FactorizationSpy(matrix)

    monkeypatch.setattr(electrostatic, "splu", record_splu)
    grid = _plate_test_grid(2, True)
    solve_electrostatic(grid)
    dielectric, vacuum = factorizations
    assert solve_shapes == [(grid.dof, 2), (grid.dof, 2)]
    np.testing.assert_array_equal(dielectric.indptr, vacuum.indptr)
    np.testing.assert_array_equal(dielectric.indices, vacuum.indices)
    assert not np.array_equal(dielectric.data, vacuum.data)


class _AllOpenTestGrid(Grid):
    def faces(self, iy, ix):
        return tuple(replace(face, boundary=Boundary.OPEN) if face.neighbor is None else face
                     for face in super().faces(iy, ix))


@pytest.mark.parametrize(("nx", "code"), [(1, "ISOLATED_DOF"), (2, "SINGULAR_SYSTEM")])
def test_unanchored_grid_fails_before_factorization(nx, code):
    grid = _AllOpenTestGrid(
        _plate_test_grid(2, False).geometry, tuple(k * 1e-3 for k in range(nx + 1)), (0.0, 1e-3),
        (1e-3,) * nx, (1e-3,), ((Material.DIELECTRIC,) * nx,),
        dof=nx, fine_step_limit_m=1e-3, far_clearance_m=0.0,
    )
    with pytest.raises(AssemblyError, match=r"cell \[0, 0\]") as info:
        solve_electrostatic(grid)
    assert info.value.code == code


def test_numerical_factorization_failure_is_reported(monkeypatch):
    grid = _plate_test_grid(2, False)
    system = assemble(grid)
    # Bypass assembly's topology check with a deliberately singular test matrix.
    singular = replace(system, matrix_f_per_m=csc_matrix(system.matrix_f_per_m.shape))
    monkeypatch.setattr(electrostatic, "assemble", lambda *_a, **_kw: singular)
    with pytest.raises(ElectrostaticError, match="dielectric: .*singular") as info:
        solve_electrostatic(grid)
    assert info.value.code == "FACTORIZATION_FAILED"


@pytest.mark.parametrize(("value", "code"), [(0.0, "RESIDUAL_TOO_LARGE"), (np.nan, "NONFINITE_SOLUTION")])
def test_bad_backsolve_cannot_return_a_result(monkeypatch, value, code):
    real_splu = electrostatic.splu

    class BadNDriveTestDouble:
        def __init__(self, matrix):
            self.factor = real_splu(matrix)

        def solve(self, rhs):
            solved = self.factor.solve(rhs)
            solved[:, 1] = value
            return solved

    monkeypatch.setattr(electrostatic, "splu", BadNDriveTestDouble)
    with pytest.raises(ElectrostaticError, match="dielectric:") as info:
        solve_electrostatic(_plate_test_grid(2, False))
    assert info.value.code == code


def test_absent_drive_on_synthetic_grid_has_exact_zero_residual():
    grid = _plate_test_grid(2, False)
    labels = tuple(tuple(Material.DIELECTRIC if label == Material.N else label for label in row)
                   for row in grid.materials)
    one_drive = replace(grid, materials=labels, dof=grid.dof + grid.shape[1])
    result = solve_electrostatic(one_drive)
    for solution in (result.dielectric, result.vacuum):
        assert solution.relative_residual_l2[1] == 0
        assert not np.any(solution.potential_v[..., 1])
        assert not np.any(solution.charge_c_per_m[:, 1])


@pytest.mark.parametrize("magnitude", [1e308, 1e-308])
def test_relative_residual_keeps_its_scale_for_finite_extreme_inputs(magnitude):
    rhs = np.full(4, magnitude)
    assert electrostatic._relative_residual(0.1 * rhs, rhs) == pytest.approx(0.1)
