"""N04 dev evidence: ``python -m pytest -q -s tests/field/test_convergence.py``."""

import csv
from dataclasses import replace
from importlib import import_module
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jlceda_sipi.contracts import (
    ContractError, MeshLevel, MeshPolicy, Section, SectionResult, SectionStatus, SectionValues, dumps, loads,
)
from jlceda_sipi.field import convergence, solve
from jlceda_sipi.field.cache import SectionCache
from jlceda_sipi.field.electrostatic import ElectrostaticError
from jlceda_sipi.field.mesh import build_mesh


_SOLVER = import_module("jlceda_sipi.field.solve")
_BENCHMARKS = Path(__file__).resolve().parents[2] / "benchmarks"
_DEV_IDS = ("M01", "M02", "M03", "M04", "S01", "S02", "S03", "S04")
_SYNTHETIC = Section(
    kind="microstrip", width_m=50e-6, gap_m=100e-6, trace_m=50e-6,
    lower_m=50e-6, coat_m=0.0, er=4,
)


def _policy(initial_step_m=12.5e-6):
    return MeshPolicy(
        initial_step_m=initial_step_m, far_extent_factor=8.0, max_expansion_ratio=1.25,
        max_levels=4, max_dof=100_000, max_memory_bytes=512 * 1024**2, max_elapsed_s=90.0,
        residual_tolerance=1e-9, refinement_rtol=0.01, far_boundary_rtol=0.005,
    )


@pytest.fixture(scope="module")
def dev_inputs():
    with (_BENCHMARKS / "sections-v1.csv").open(newline="", encoding="utf-8") as stream:
        rows = {row["id"]: row for row in csv.DictReader(stream) if row["split"] == "dev"}
    with (_BENCHMARKS / "protocol/sections-v1.dev-reference.csv").open(newline="", encoding="utf-8") as stream:
        refs = {row["id"]: row for row in csv.DictReader(stream)}
    criteria = json.loads((_BENCHMARKS / "protocol/tolerances-v1.json").read_text("utf-8"))
    assert set(rows) == set(refs) == set(_DEV_IDS)
    return rows, refs, criteria


@pytest.mark.parametrize("sample", _DEV_IDS)
def test_all_dev_sections_against_v01(sample, dev_inputs):
    rows, refs, criteria = dev_inputs
    row, ref = rows[sample], refs[sample]
    dimensions = {f"{key}_m": float(row[f"{key}_mm"]) * 1e-3 if row[f"{key}_mm"] else None
                  for key in ("width", "gap", "trace", "lower", "upper", "coat")}
    if row["kind"] == "stripline":
        assert dimensions["coat_m"] == 0.0  # CSV spelling; v1 omits it on stripline.
        dimensions["coat_m"] = None
    section = Section(kind=row["kind"], er=float(row["er"]), **dimensions)
    mesh = _policy(min(value for value in dimensions.values() if value) / 4)
    result = solve(section, mesh, refine=True)
    print(f"\n{sample} {result.status}: {'; '.join(result.assumptions[5:])}")
    for level in result.levels:
        print(f"  {level.boundary} {level.level}: min_step_m={level.min_step_m:.8g}; "
              f"DOF={level.dof}; iterations={level.iterations}; elapsed_s={level.elapsed_s:.5f}; "
              f"worst_residual={level.residual}; Zdiff_ohm={level.zdiff_ohm}; "
              f"odd_delay_s_per_m={level.delay_s_per_m}")
    assert loads(SectionResult, dumps(result)) == result
    assert result.status is SectionStatus.CONVERGED, result.diagnostics
    assert result.values is not None and not result.diagnostics.blocking
    assert result.solver_version == "fv2d-n04-v1"
    assert len(result.levels) <= mesh.max_levels + 1
    *base, expanded = result.levels
    assert 2 <= len(base) <= mesh.max_levels and all(level.boundary == "base" for level in base)
    assert (expanded.boundary, expanded.level) == ("expanded", base[-1].level)
    for previous, fine in zip(base, base[1:]):
        assert fine.min_step_m < previous.min_step_m
        assert fine.dof > previous.dof
    for level in result.levels:
        assert level.dof <= mesh.max_dof
        assert 0 <= level.residual <= criteria["N02"]["residual_l2_relative_max"]
    assert sum(level.elapsed_s for level in result.levels) <= mesh.max_elapsed_s

    coarse, fine = base[-2:]
    grid_z = abs(coarse.zdiff_ohm - fine.zdiff_ohm) / fine.zdiff_ohm
    grid_delay = abs(coarse.delay_s_per_m - fine.delay_s_per_m) / fine.delay_s_per_m
    far_z = abs(expanded.zdiff_ohm - fine.zdiff_ohm) / fine.zdiff_ohm
    far_delay = abs(expanded.delay_s_per_m - fine.delay_s_per_m) / fine.delay_s_per_m
    z, delay_ps_mm = result.values.zdiff_ohm, result.values.delay_s_per_m * 1e9
    z_ref, delay_ref = float(ref["zdiff_ohm"]), float(ref["odd_delay_ps_mm"])
    z_error, delay_error = abs(z - z_ref) / z_ref, abs(delay_ps_mm - delay_ref) / delay_ref
    print(f"  Zdiff={z:.10f} vs {z_ref:.10f} Ω (error {z_error:.6%}); "
          f"odd delay={delay_ps_mm:.10f} vs {delay_ref:.10f} ps/mm (error {delay_error:.6%}); "
          f"grid Z/delay={grid_z:.6%}/{grid_delay:.6%}; open boundary Z/delay={far_z:.6%}/{far_delay:.6%}")
    assert (result.values.zdiff_ohm, result.values.delay_s_per_m) == (fine.zdiff_ohm, fine.delay_s_per_m)
    assert z_error <= criteria["G02"]["per_case_zdiff_relative_error_max"]
    assert delay_error <= criteria["G02"]["per_case_odd_delay_relative_error_max"]
    assert max(grid_z, grid_delay) <= criteria["G02"]["last_two_grids_relative_change_max"]
    assert max(far_z, far_delay) <= criteria["N04"]["open_boundary_doubling_relative_change_max"]


def _synthetic_level_result(grid, level, boundary, z=100.0, delay=6e-9):
    """Test double data for orchestration only; deliberately not a physical reference."""
    scale = (level + (0.1 if boundary == "expanded" else 0.0)) * 1e-10
    matrix = ((scale, -scale / 4), (-scale / 4, scale))
    values = SectionValues(matrix, matrix, ((scale, 0.0), (0.0, scale)), z, delay)
    record = MeshLevel(level, boundary, min(min(grid.dx_m), min(grid.dy_m)),
                       grid.dof, 0, 0.0, 1e-14, z, delay)
    return record, values


def _install_level_test_double(monkeypatch, metrics=lambda level, boundary: (100.0, 6e-9)):
    attempts = []

    def solve_level_test_double(grid, mesh, *, level, boundary):
        record, values = _synthetic_level_result(grid, level, boundary, *metrics(level, boundary))
        attempts.append((grid, record, values))
        return record, values

    monkeypatch.setattr(_SOLVER, "_solve_level", solve_level_test_double)
    return attempts


def _assert_stopped(result, cache, code, *, status=SectionStatus.NOT_CONVERGED):
    assert result.status is status and result.values is None
    assert result.diagnostics.blocking and result.diagnostics.items[0].code == code
    assert loads(SectionResult, dumps(result)) == result
    assert not len(cache)


@pytest.mark.parametrize("kind", ["microstrip", "stripline"])
def test_halves_effective_step_and_doubles_only_open_boundaries(monkeypatch, kind):
    attempts = _install_level_test_double(
        monkeypatch, lambda level, boundary: (100.1, 6.01e-9) if boundary == "expanded" else (100.0, 6e-9),
    )
    section = (_SYNTHETIC if kind == "microstrip"
               else replace(_SYNTHETIC, kind=kind, coat_m=None, upper_m=50e-6))
    mesh = _policy(1e-3)  # deliberately coarser than N01's mandatory-boundary step cap
    result = solve(section, mesh, refine=True)
    assert result.status is SectionStatus.CONVERGED
    (coarse, _, _), (fine, _, fine_values), (expanded, _, expanded_values) = attempts
    assert coarse.fine_step_limit_m < mesh.initial_step_m
    assert fine.fine_step_limit_m == coarse.fine_step_limit_m / 2 == expanded.fine_step_limit_m
    assert fine.far_clearance_m == coarse.far_clearance_m
    assert expanded.far_clearance_m == 2 * fine.far_clearance_m
    assert expanded.x_edges_m[-1] - expanded.geometry.n.x_max_m == pytest.approx(expanded.far_clearance_m)
    assert expanded.y_edges_m[0] == fine.y_edges_m[0]
    if kind == "stripline":
        assert expanded.y_edges_m == fine.y_edges_m  # neither grounded plane moves
    else:
        assert expanded.y_edges_m[-1] - expanded.geometry.air_interface_m == pytest.approx(expanded.far_clearance_m)
    assert result.values == fine_values != expanded_values


@pytest.mark.parametrize("field", ["residual_tolerance", "refinement_rtol", "far_boundary_rtol"])
def test_looser_than_product_limits_is_rejected(monkeypatch, field):
    monkeypatch.setattr(_SOLVER, "build_mesh", lambda *args, **kwargs: pytest.fail("invalid policy built a grid"))
    mesh = _policy()
    with pytest.raises(ContractError) as info:
        solve(_SYNTHETIC, replace(mesh, **{field: 2 * getattr(mesh, field)}), refine=True)
    diagnostic, = info.value.diagnostics.items
    assert (diagnostic.code, diagnostic.path) == ("CONVERGENCE_TOLERANCE_OUT_OF_POLICY", f"/mesh/{field}")


@pytest.mark.parametrize("metric", ["z", "delay"])
@pytest.mark.parametrize("max_levels", [2, 4])
def test_base_level_budget_without_spatial_convergence_never_expands(monkeypatch, metric, max_levels):
    def diverging_test_metrics(level, boundary):
        scale = 1.02**level
        return (100.0 * scale, 6e-9) if metric == "z" else (100.0, 6e-9 * scale)

    _install_level_test_double(monkeypatch, diverging_test_metrics)
    cache = SectionCache()
    result = solve(_SYNTHETIC, replace(_policy(), max_levels=max_levels), refine=True, cache=cache)
    _assert_stopped(result, cache, "REFINEMENT_OUT_OF_POLICY")
    assert [(row.boundary, row.level) for row in result.levels] == [("base", n) for n in range(1, max_levels + 1)]
    assert all(row.zdiff_ohm is not None for row in result.levels)


def test_fourth_base_and_threshold_equalities_still_allow_boundary_check(monkeypatch):
    attempts = _install_level_test_double(monkeypatch, lambda level, boundary: (
        100.5 if boundary == "expanded" else (90.0, 95.0, 99.0, 100.0)[level - 1], 6e-9,
    ))
    result = solve(_SYNTHETIC, _policy(), refine=True)
    assert result.status is SectionStatus.CONVERGED, result.diagnostics
    assert [(row.boundary, row.level) for row in result.levels] == [
        ("base", 1), ("base", 2), ("base", 3), ("base", 4), ("expanded", 4),
    ]
    assert result.values == attempts[-2][2]


@pytest.mark.parametrize("metric", ["z", "delay"])
def test_expanded_grid_can_disqualify_only_one_metric(monkeypatch, metric):
    def changed_far_test_metrics(level, boundary):
        if boundary == "base":
            return 100.0, 6e-9
        return (100.6, 6e-9) if metric == "z" else (100.0, 6.04e-9)

    attempts = _install_level_test_double(monkeypatch, changed_far_test_metrics)
    cache, mesh = SectionCache(), _policy()
    for _ in range(2):  # an unsuccessful run must be performed again, not reused
        result = solve(_SYNTHETIC, mesh, refine=True, cache=cache)
        _assert_stopped(result, cache, "FAR_BOUNDARY_OUT_OF_POLICY")
        assert [row.boundary for row in result.levels] == ["base", "base", "expanded"]
    assert len(attempts) == 6


def test_repeated_actual_mesh_is_not_refinement(monkeypatch):
    _install_level_test_double(monkeypatch)
    grid = build_mesh(_SOLVER._section_geometry(_SYNTHETIC))
    monkeypatch.setattr(_SOLVER, "build_mesh", lambda *args, **kwargs: grid)
    cache = SectionCache()
    result = solve(_SYNTHETIC, _policy(), refine=True, cache=cache)
    _assert_stopped(result, cache, "MESH_NOT_REFINED")
    assert len(result.levels) == 2


@pytest.mark.parametrize(("medium", "drive"), [
    ("dielectric", 0), ("dielectric", 1), ("vacuum", 0), ("vacuum", 1),
])
def test_each_residual_column_can_block_values(monkeypatch, medium, drive):
    def bad_residual_test_double(grid):
        columns = [1e-14, 1e-14]
        bad_columns = columns.copy()
        bad_columns[drive] = 2e-9
        return SimpleNamespace(**{
            name: SimpleNamespace(relative_residual_l2=tuple(bad_columns if name == medium else columns))
            for name in ("dielectric", "vacuum")
        })

    monkeypatch.setattr(_SOLVER, "solve_electrostatic", bad_residual_test_double)
    cache = SectionCache()
    result = solve(_SYNTHETIC, _policy(), refine=True, cache=cache)
    _assert_stopped(result, cache, "RESIDUAL_OUT_OF_POLICY")
    level, = result.levels
    assert level.zdiff_ohm is None


@pytest.mark.parametrize("resource", ["dof", "memory"])
def test_expanded_grid_uses_same_budget_as_base(monkeypatch, resource):
    attempts = _install_level_test_double(monkeypatch)
    geometry = _SOLVER._section_geometry(_SYNTHETIC)
    mesh = _policy()
    coarse = build_mesh(geometry, step_m=mesh.initial_step_m, far_factor=mesh.far_extent_factor)
    fine = build_mesh(geometry, step_m=coarse.fine_step_limit_m / 2, far_factor=mesh.far_extent_factor)
    if resource == "dof":
        mesh = replace(mesh, max_dof=fine.dof)  # equality admits the finest base only
    else:
        mesh = replace(mesh, max_memory_bytes=convergence._estimated_peak_bytes(fine))
    cache = SectionCache()
    result = solve(_SYNTHETIC, mesh, refine=True, cache=cache)
    _assert_stopped(result, cache, f"{resource.upper()}_BUDGET_EXCEEDED")
    assert len(attempts) == 2 and [row.boundary for row in result.levels[:2]] == ["base", "base"]
    assert "expanded level 2" in result.diagnostics.items[0].message
    if resource == "memory":
        assert result.levels[-1].boundary == "expanded" and result.levels[-1].residual is None


def test_memory_preflight_rejects_before_grid(monkeypatch):
    monkeypatch.setattr(_SOLVER, "build_mesh", lambda *args, **kwargs: pytest.fail("started unaffordable grid"))
    cache = SectionCache()
    result = solve(_SYNTHETIC, replace(_policy(), max_memory_bytes=1), refine=True, cache=cache)
    _assert_stopped(result, cache, "MEMORY_BUDGET_EXCEEDED")
    assert result.levels == ()


@pytest.mark.parametrize("stage", ["grid", "solve"])
def test_memory_allocation_failure_retains_prior_history(monkeypatch, stage):
    attempts = _install_level_test_double(monkeypatch)
    level_test_double = _SOLVER._solve_level

    def build_mesh_test_double(*args, **kwargs):
        if stage == "grid" and attempts:
            raise MemoryError
        return build_mesh(*args, **kwargs)

    def solve_level_test_double(grid, mesh, *, level, boundary):
        if stage == "solve" and level == 2:
            raise MemoryError
        return level_test_double(grid, mesh, level=level, boundary=boundary)

    monkeypatch.setattr(_SOLVER, "build_mesh", build_mesh_test_double)
    monkeypatch.setattr(_SOLVER, "_solve_level", solve_level_test_double)
    cache = SectionCache()
    result = solve(_SYNTHETIC, _policy(), refine=True, cache=cache)
    _assert_stopped(result, cache, "MEMORY_BUDGET_EXCEEDED")
    assert len(attempts) == 1 and result.levels[0].zdiff_ohm is not None
    assert len(result.levels) == (1 if stage == "grid" else 2)


@pytest.mark.parametrize("expired_after", ["first_grid", "final_solve", "late_failure"])
def test_time_budget_includes_grid_construction_and_the_final_operation(monkeypatch, expired_after):
    clock = 0.0
    field_attempts = []
    monkeypatch.setattr(convergence, "perf_counter", lambda: clock)

    def timed_mesh_test_double(*args, **kwargs):
        nonlocal clock
        clock += 1.0
        return build_mesh(*args, **kwargs)

    def timed_solve_test_double(grid, mesh, *, level, boundary):
        nonlocal clock
        clock += 1.0
        field_attempts.append(boundary)
        if expired_after == "late_failure" and boundary == "expanded":
            raise ElectrostaticError("FACTORIZATION_FAILED", "synthetic backend failure")
        return _synthetic_level_result(grid, level, boundary)

    monkeypatch.setattr(_SOLVER, "build_mesh", timed_mesh_test_double)
    monkeypatch.setattr(_SOLVER, "_solve_level", timed_solve_test_double)
    cache = SectionCache()
    mesh = replace(_policy(), max_elapsed_s=0.5 if expired_after == "first_grid" else 5.0)
    result = solve(_SYNTHETIC, mesh, refine=True, cache=cache)
    _assert_stopped(result, cache, "TIME_BUDGET_EXCEEDED")
    if expired_after == "first_grid":
        assert not field_attempts and len(result.levels) == 1 and result.levels[0].residual is None
    else:
        assert field_attempts == ["base", "base", "expanded"]
        assert [row.elapsed_s for row in result.levels] == [2.0, 2.0, 2.0]
        assert (result.levels[-1].zdiff_ohm is not None) == (expired_after == "final_solve")
        if expired_after == "late_failure":
            assert result.diagnostics.items[1].code == "FACTORIZATION_FAILED"


def test_physical_failure_keeps_last_good_level_without_reusing_it(monkeypatch):
    def invalid_field_test_double(grid, mesh, *, level, boundary):
        if level == 2:
            raise ElectrostaticError("FACTORIZATION_FAILED", "synthetic backend failure")
        return _synthetic_level_result(grid, level, boundary)

    monkeypatch.setattr(_SOLVER, "_solve_level", invalid_field_test_double)
    cache = SectionCache()
    result = solve(_SYNTHETIC, _policy(), refine=True, cache=cache)
    _assert_stopped(result, cache, "FACTORIZATION_FAILED", status=SectionStatus.FAILED)
    assert len(result.levels) == 2
    assert result.levels[0].zdiff_ohm is not None and result.levels[1].zdiff_ohm is None


def test_success_cache_is_scoped_by_section_policy_and_solver_version(monkeypatch):
    attempts = _install_level_test_double(monkeypatch)
    cache, mesh = SectionCache(), _policy()
    first = solve(_SYNTHETIC, mesh, refine=True, cache=cache)
    assert first.status is SectionStatus.CONVERGED and len(cache) == 1 and len(attempts) == 3
    equivalent = replace(_SYNTHETIC, er=4.0, coat_m=-0.0)
    assert solve(equivalent, mesh, refine=True, cache=cache) is first
    assert len(attempts) == 3
    for section, policy in [
        (replace(_SYNTHETIC, trace_m=54e-6), mesh),
        (replace(_SYNTHETIC, er=3.4), mesh),
        (_SYNTHETIC, replace(mesh, far_extent_factor=9.0)),
        (_SYNTHETIC, replace(mesh, refinement_rtol=0.005)),
    ]:
        result = solve(section, policy, refine=True, cache=cache)
        assert result is not first and result.status is SectionStatus.CONVERGED
        assert (result.section_key == first.section_key) == (section == _SYNTHETIC)
    assert len(cache) == 5 and len(attempts) == 15
    blocked = solve(_SYNTHETIC, replace(mesh, max_dof=1), refine=True, cache=cache)
    assert blocked.status is SectionStatus.NOT_CONVERGED and blocked.values is None
    assert len(cache) == 5 and len(attempts) == 15
    monkeypatch.setattr(_SOLVER, "_CONVERGENCE_VERSION", "synthetic-next-version")
    new = solve(_SYNTHETIC, mesh, refine=True, cache=cache)
    assert new.solver_version != first.solver_version and new.section_key == first.section_key
    assert len(cache) == 6 and len(attempts) == 18
    cache.clear()
    assert not len(cache)
