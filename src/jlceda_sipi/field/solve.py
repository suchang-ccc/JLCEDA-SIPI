"""Validate public v1 inputs and solve a cross-section."""

from hashlib import sha256
import json
from time import perf_counter
from typing import Literal

from ..contracts import (
    ContractError, Diagnostic, Diagnostics, MeshLevel, MeshPolicy, Section,
    SectionResult, SectionStatus, SectionValues, Stage, to_document, validate_business,
)
from .assembly import AssemblyError
from .cache import SectionCache
from .convergence import _grid_bounds, _solve_converged, _validate_tolerances
from .electrostatic import ElectrostaticError, solve_electrostatic
from .geometry import Geometry, GeometryError, make_geometry
from .mesh import Grid, MeshBudgetError, MeshError, build_mesh
from .modes import ModeError, extract_modes


_SOLVER_VERSION = "fv2d-n03-v1"
_CONVERGENCE_VERSION = "fv2d-n04-v1"


def _section_key(document: dict) -> str:
    # V1 allows JSON integer spellings for real fields; none are integer quantities.
    canonical = {k: (float(v) or 0.0) if type(v) in (float, int) else v for k, v in document.items()}
    return sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _section_geometry(section: Section) -> Geometry:
    # V1 forbids coat_m on stripline, while the internal N01 model expects zero there.
    return make_geometry(
        section.kind, width_m=section.width_m, gap_m=section.gap_m,
        trace_m=section.trace_m, lower_m=section.lower_m, upper_m=section.upper_m,
        coat_m=0.0 if section.kind == "stripline" else section.coat_m, er=section.er,
    )


def _model_assumptions(section: Section) -> tuple[str, ...]:
    common = (
        "2-D quasi-static, lossless, nonmagnetic and nondispersive; equal rectangular P/N perfect conductors.",
        "External inductance only; the vacuum pass uses the same conductors, grid and boundaries.",
        "Open sides are truncated at zero normal flux (Neumann). The lower ideal plane is grounded (0 V).",
    )
    if section.kind == "stripline":
        medium = f"Uniform dielectric εr={section.er:g}; the upper ideal plane is also grounded (0 V)."
    else:
        medium = (f"Substrate, copper gap and equivalent coating use εr={section.er:g}; "
                  f"coating thickness {section.coat_m:g} m. Air above, with an open zero-flux top.")
    return (*common, medium)


def _assumptions(section: Section, grid: Grid | None) -> tuple[str, ...]:
    boundary = () if grid is None else (_grid_bounds(grid),)
    return (*_model_assumptions(section), *boundary,
            "Prototype: no refinement, expanded-boundary check, or time/memory budget enforcement.")


def _solve_level(
    grid: Grid,
    mesh: MeshPolicy,
    *,
    level: int = 1,
    boundary: Literal["base", "expanded"] = "base",
) -> tuple[MeshLevel, SectionValues]:
    """Evaluate a built grid; return its history record and internal provisional matrices."""
    started = perf_counter()
    expansion = max(max(a, b) / min(a, b) for axis in (grid.dx_m, grid.dy_m)
                    for a, b in zip(axis, axis[1:]))
    if expansion > mesh.max_expansion_ratio:
        raise MeshError("MESH_RATIO_OUT_OF_POLICY", "max_expansion_ratio",
                        f"grid ratio {expansion:.6g} exceeds {mesh.max_expansion_ratio:.6g}")
    pair = solve_electrostatic(grid)
    field, vacuum = pair.dielectric, pair.vacuum
    residual = max(*field.relative_residual_l2, *vacuum.relative_residual_l2)
    if residual > mesh.residual_tolerance:
        raise ElectrostaticError("RESIDUAL_OUT_OF_POLICY",
                                 f"relative residual {residual:.3e} exceeds {mesh.residual_tolerance:.3e}")
    uniform = grid.geometry.er if grid.geometry.kind == "stripline" or grid.geometry.er == 1.0 else None
    values = extract_modes(field.charge_c_per_m, vacuum.charge_c_per_m, uniform_er=uniform)
    history = MeshLevel(
        level=level, boundary=boundary, min_step_m=min(min(grid.dx_m), min(grid.dy_m)),
        dof=grid.dof, iterations=field.stats.iterations + vacuum.stats.iterations,
        elapsed_s=perf_counter() - started, residual=residual,
        zdiff_ohm=values.zdiff_ohm, delay_s_per_m=values.delay_s_per_m,
    )
    return history, values


def solve(
    section: Section,
    mesh: MeshPolicy,
    *,
    refine: bool = False,
    cache: SectionCache | None = None,
) -> SectionResult:
    """Solve a v1 ``Section``; invalid inputs raise ``ContractError``.

    The original two-argument call solves one base grid and never publishes
    final values. Use ``refine=True`` for production: the result exposes
    ``values`` only after spatial/boundary checks and resource budgets pass.
    Pass a caller-owned ``SectionCache`` only in this mode to reuse qualified
    results. Both modes record impedance in Ω and odd-mode delay in s/m.
    """
    if type(section) is not Section or type(mesh) is not MeshPolicy:
        raise TypeError("solve expects a v1 Section and MeshPolicy")
    if type(refine) is not bool:
        raise TypeError("refine must be a bool")
    if cache is not None:
        if not isinstance(cache, SectionCache):
            raise TypeError("cache must be a SectionCache")
        if not refine:
            raise ValueError("cache requires refine=True")
    document = to_document(section)
    to_document(mesh)
    for record in (section, mesh):
        diagnostics = validate_business(record)
        if diagnostics.blocking:
            raise ContractError(diagnostics)
    if refine:
        _validate_tolerances(mesh)
        key = _section_key(document)
        if cache is not None:
            hit = cache._get(key, mesh, _CONVERGENCE_VERSION)
            if hit is not None:
                return hit
        result = _solve_converged(
            section, mesh, section_key=key, solver_version=_CONVERGENCE_VERSION,
            assumptions=_model_assumptions(section), make_geometry=_section_geometry,
            build_mesh=build_mesh, solve_level=_solve_level,
        )
        if cache is not None:
            cache._store(result)
        return result

    status = SectionStatus.NOT_CONVERGED
    levels = ()
    grid = None
    try:
        geometry = _section_geometry(section)
        grid = build_mesh(geometry, step_m=mesh.initial_step_m, far_factor=mesh.far_extent_factor,
                          max_dof=mesh.max_dof)
        history, _ = _solve_level(grid, mesh)
    except MeshBudgetError as exc:
        diagnostic = Diagnostic(Stage.FIELD, exc.code, "/mesh/max_dof", str(exc))
    except GeometryError as exc:
        status = SectionStatus.FAILED
        path = "/section" if exc.field == "dimensions" else f"/section/{exc.field}"
        diagnostic = Diagnostic(Stage.FIELD, exc.code, path, str(exc))
    except MeshError as exc:
        status = SectionStatus.FAILED
        field = {"step_m": "initial_step_m", "far_factor": "far_extent_factor",
                 "max_expansion_ratio": "max_expansion_ratio", "max_dof": "max_dof"}.get(exc.field)
        path = "/levels" if field is None else f"/mesh/{field}"
        diagnostic = Diagnostic(Stage.FIELD, exc.code, path, str(exc))
    except (AssemblyError, ElectrostaticError, ModeError) as exc:
        status = SectionStatus.FAILED
        path = "/mesh/residual_tolerance" if exc.code == "RESIDUAL_OUT_OF_POLICY" else "/levels"
        diagnostic = Diagnostic(Stage.FIELD, exc.code, path, str(exc))
    else:
        levels = (history,)
        diagnostic = Diagnostic(Stage.FIELD, "CONVERGENCE_NOT_CHECKED", "/levels",
                                "One base grid only; refinement and expanded-boundary verification are pending.")

    return SectionResult(
        section_key=_section_key(document), solver_version=_SOLVER_VERSION, section=section, mesh=mesh,
        status=status, levels=levels, assumptions=_assumptions(section, grid),
        diagnostics=Diagnostics((diagnostic,)),
    )
