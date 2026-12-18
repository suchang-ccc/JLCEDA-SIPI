"""N04 spatial convergence, far-boundary checks, and resource admission."""

from collections.abc import Callable
from dataclasses import replace
from math import isclose
from time import perf_counter
from typing import Literal, Protocol

from ..contracts import (
    ContractError, Diagnostic, Diagnostics, MeshLevel, MeshPolicy, Section,
    SectionResult, SectionStatus, SectionValues, Stage,
)
from .assembly import AssemblyError
from .electrostatic import RESIDUAL_LIMIT, ElectrostaticError
from .geometry import Geometry, GeometryError
from .mesh import Grid, MeshBudgetError, MeshError
from .modes import ModeError


# Product limits, not case-specific calibration. A caller may require less error.
_MAX_REFINEMENT_RTOL = 0.01
_MAX_FAR_BOUNDARY_RTOL = 0.005
_FIXED_WORK_BYTES = 64 * 1024
_BASE_WORK_BYTES_PER_DOF = 512


class _LevelSolver(Protocol):
    def __call__(
        self, grid: Grid, mesh: MeshPolicy, *,
        level: int, boundary: Literal["base", "expanded"],
    ) -> tuple[MeshLevel, SectionValues]: ...


class _StopConvergence(Exception):
    def __init__(self, code: str, path: str, message: str):
        super().__init__(message)
        self.diagnostic = Diagnostic(Stage.FIELD, code, path, message)


def _validate_tolerances(mesh: MeshPolicy) -> None:
    problems = []
    for field, limit in (
        ("residual_tolerance", RESIDUAL_LIMIT),
        ("refinement_rtol", _MAX_REFINEMENT_RTOL),
        ("far_boundary_rtol", _MAX_FAR_BOUNDARY_RTOL),
    ):
        if getattr(mesh, field) > limit:
            problems.append(Diagnostic(
                Stage.FIELD, "CONVERGENCE_TOLERANCE_OUT_OF_POLICY", f"/mesh/{field}",
                f"Convergence qualification requires {field} <= {limit:g}.",
            ))
    if problems:
        raise ContractError(Diagnostics(tuple(problems)))


def _grid_bounds(grid: Grid) -> str:
    return (
        f"Grid bounds: x=[{grid.x_edges_m[0]:.9g}, {grid.x_edges_m[-1]:.9g}] m, "
        f"y=[{grid.y_edges_m[0]:.9g}, {grid.y_edges_m[-1]:.9g}] m; "
        f"open clearance {grid.far_clearance_m:.9g} m."
    )


def _estimated_peak_bytes(grid: Grid) -> int:
    # Reserve fixed overhead, full rectangular work arrays, per-free-cell
    # sparse assembly/solution data and LU fill/workspace. The latter uses a
    # band-style estimate with three 16-byte coefficient/index slots per
    # narrow-axis cell (the two media factor sequentially). Actual SuperLU
    # fill depends on ordering; this is a working-set budget, not an RSS cap.
    ny, nx = grid.shape
    return _FIXED_WORK_BYTES + 64 * nx * ny + grid.dof * (
        _BASE_WORK_BYTES_PER_DOF + 48 * min(nx, ny)
    )


def _changes(reference: MeshLevel, other: MeshLevel) -> tuple[float, float]:
    # Only complete levels from the shared N03 solver enter this check.
    assert reference.zdiff_ohm is not None and reference.delay_s_per_m is not None
    assert other.zdiff_ohm is not None and other.delay_s_per_m is not None
    return (
        abs(other.zdiff_ohm - reference.zdiff_ohm) / reference.zdiff_ohm,
        abs(other.delay_s_per_m - reference.delay_s_per_m) / reference.delay_s_per_m,
    )


def _solve_converged(
    section: Section,
    mesh: MeshPolicy,
    *,
    section_key: str,
    solver_version: str,
    assumptions: tuple[str, ...],
    make_geometry: Callable[[Section], Geometry],
    build_mesh: Callable[..., Grid],
    solve_level: _LevelSolver,
) -> SectionResult:
    """Use the N03 level solver without publishing provisional results."""
    started = perf_counter()
    levels: list[MeshLevel] = []
    evidence = list(assumptions)
    evidence.append(
        "DOF and estimated peak solver working bytes are limited per grid; "
        "the memory estimate is not a process RSS cap. Elapsed time includes all grids. "
        "A synchronous field solve cannot be preempted, but its result is not qualified if late."
    )
    current = "section geometry"

    def timeout(elapsed: float) -> _StopConvergence:
        return _StopConvergence(
            "TIME_BUDGET_EXCEEDED", "/mesh/max_elapsed_s",
            f"{current}: cumulative {elapsed:.6g} s exceeds {mesh.max_elapsed_s:.6g} s.",
        )

    def check_time() -> None:
        elapsed = perf_counter() - started
        if elapsed > mesh.max_elapsed_s:
            raise timeout(elapsed)

    def attempt(
        geometry: Geometry, *, step: float, factor: float, level: int,
        boundary: Literal["base", "expanded"],
    ) -> tuple[MeshLevel, SectionValues, float, float]:
        nonlocal current
        current = f"{boundary} level {level}"
        check_time()
        before = perf_counter()
        # N01 can reject huge grids from the cell count before materializing
        # coordinates. Also impose the linear lower bound of our memory model.
        memory_dof = (mesh.max_memory_bytes - _FIXED_WORK_BYTES) // _BASE_WORK_BYTES_PER_DOF
        if memory_dof < 1:
            raise _StopConvergence(
                "MEMORY_BUDGET_EXCEEDED", "/mesh/max_memory_bytes",
                f"{current}: {mesh.max_memory_bytes} B cannot admit even one working cell.",
            )
        try:
            grid = build_mesh(geometry, step_m=step, far_factor=factor,
                              max_dof=min(mesh.max_dof, memory_dof))
        except MeshBudgetError as exc:
            if memory_dof < mesh.max_dof:
                raise _StopConvergence(
                    "MEMORY_BUDGET_EXCEEDED", "/mesh/max_memory_bytes",
                    f"{current}: needs at least {exc.minimum_dof} DOF; "
                    f"the linear memory allowance admits at most {memory_dof}.",
                ) from exc
            raise

        record = MeshLevel(level, boundary, min(min(grid.dx_m), min(grid.dy_m)), grid.dof, 0, 0.0)
        peak = _estimated_peak_bytes(grid)
        evidence.append(
            f"{current}: {_grid_bounds(grid)} Fine step limit {grid.fine_step_limit_m:.12g} m; "
            f"estimated peak working bytes {peak} B."
        )
        try:
            check_time()
            if peak > mesh.max_memory_bytes:
                raise _StopConvergence(
                    "MEMORY_BUDGET_EXCEEDED", "/mesh/max_memory_bytes",
                    f"{current}: estimated peak {peak} B exceeds {mesh.max_memory_bytes} B.",
                )
            record, values = solve_level(grid, mesh, level=level, boundary=boundary)
        finally:
            record = replace(record, elapsed_s=perf_counter() - before)
            levels.append(record)
        check_time()
        return record, values, grid.fine_step_limit_m, grid.far_clearance_m

    try:
        check_time()
        geometry = make_geometry(section)
        previous, _, limit, _ = attempt(
            geometry, step=mesh.initial_step_m, factor=mesh.far_extent_factor, level=1, boundary="base",
        )
        for level in range(2, mesh.max_levels + 1):
            step = limit / 2
            fine, values, limit, clearance = attempt(
                geometry, step=step, factor=mesh.far_extent_factor, level=level, boundary="base",
            )
            if limit != step or fine.min_step_m >= previous.min_step_m or fine.dof <= previous.dof:
                raise _StopConvergence(
                    "MESH_NOT_REFINED", f"/levels/{len(levels) - 1}",
                    f"{current}: refinement needs a halved step limit, smaller minimum cell and more DOF.",
                )
            z_change, delay_change = _changes(fine, previous)
            evidence.append(f"{current}: relative change vs previous base "
                            f"(finest as denominator): Zdiff={z_change:.8g}, delay={delay_change:.8g}.")
            if max(z_change, delay_change) <= mesh.refinement_rtol:
                break
            previous = fine
        else:
            raise _StopConvergence(
                "REFINEMENT_OUT_OF_POLICY", "/levels",
                f"{mesh.max_levels} base levels used; final relative changes are "
                f"Zdiff={z_change:.8g}, delay={delay_change:.8g} (limit {mesh.refinement_rtol:g}).",
            )

        expanded, _, expanded_limit, expanded_clearance = attempt(
            geometry, step=limit, factor=2 * mesh.far_extent_factor, level=level, boundary="expanded",
        )
        if expanded_limit != limit or not isclose(expanded_clearance, 2 * clearance, rel_tol=1e-12):
            raise _StopConvergence(
                "FAR_BOUNDARY_NOT_DOUBLED", f"/levels/{len(levels) - 1}",
                "Expanded grid must double open clearance without changing the fine step limit.",
            )
        z_change, delay_change = _changes(fine, expanded)
        evidence.append(f"{current}: relative change vs finest base "
                        f"(base as denominator): Zdiff={z_change:.8g}, delay={delay_change:.8g}.")
        if max(z_change, delay_change) > mesh.far_boundary_rtol:
            raise _StopConvergence(
                "FAR_BOUNDARY_OUT_OF_POLICY", f"/levels/{len(levels) - 1}",
                f"Doubling open clearance changed Zdiff by {z_change:.8g} and delay by "
                f"{delay_change:.8g} (limit {mesh.far_boundary_rtol:g}).",
            )
    except _StopConvergence as exc:
        status, diagnostic = SectionStatus.NOT_CONVERGED, exc.diagnostic
    except MeshBudgetError as exc:
        status = SectionStatus.NOT_CONVERGED
        diagnostic = Diagnostic(Stage.FIELD, exc.code, "/mesh/max_dof", f"{current}: {exc}")
    except MemoryError:
        status = SectionStatus.NOT_CONVERGED
        diagnostic = Diagnostic(Stage.FIELD, "MEMORY_BUDGET_EXCEEDED", "/mesh/max_memory_bytes",
                                f"{current}: working memory allocation failed.")
    except GeometryError as exc:
        status = SectionStatus.FAILED
        path = "/section" if exc.field == "dimensions" else f"/section/{exc.field}"
        diagnostic = Diagnostic(Stage.FIELD, exc.code, path, str(exc))
    except MeshError as exc:
        status = SectionStatus.FAILED
        field = {"step_m": "initial_step_m", "far_factor": "far_extent_factor",
                 "max_expansion_ratio": "max_expansion_ratio"}.get(exc.field)
        path = "/levels" if field is None else f"/mesh/{field}"
        diagnostic = Diagnostic(Stage.FIELD, exc.code, path, f"{current}: {exc}")
    except (AssemblyError, ElectrostaticError, ModeError) as exc:
        residual_failed = exc.code in ("RESIDUAL_OUT_OF_POLICY", "RESIDUAL_TOO_LARGE")
        status = SectionStatus.NOT_CONVERGED if residual_failed else SectionStatus.FAILED
        path = "/mesh/residual_tolerance" if residual_failed else "/levels"
        diagnostic = Diagnostic(Stage.FIELD, exc.code, path, f"{current}: {exc}")
    else:
        status, diagnostic = SectionStatus.CONVERGED, None

    # Even a late failure is a budget stop, without discarding its original
    # diagnostic. This also checks the final boundary comparison and overhead.
    elapsed = perf_counter() - started
    diagnostics = () if diagnostic is None else (diagnostic,)
    if elapsed > mesh.max_elapsed_s and (diagnostic is None or diagnostic.code != "TIME_BUDGET_EXCEEDED"):
        status = SectionStatus.NOT_CONVERGED
        diagnostics = (timeout(elapsed).diagnostic, *diagnostics)
    if diagnostics:
        values = None
    evidence.append(f"Cumulative solve elapsed {elapsed:.6g} s.")
    return SectionResult(
        section_key=section_key, solver_version=solver_version, section=section, mesh=mesh,
        status=status, levels=tuple(levels), assumptions=tuple(evidence), values=values,
        diagnostics=Diagnostics(diagnostics),
    )
