"""N03 evidence: ``python -m pytest -q -s tests/field/test_modes.py``."""

import csv
from dataclasses import replace
from importlib import import_module
import json
from math import sqrt
from pathlib import Path

import numpy as np
import pytest

from jlceda_sipi.contracts import (
    ContractError, MeshPolicy, Section, SectionResult, SectionStatus, Stage, dumps, loads,
)
from jlceda_sipi.field import solve
from jlceda_sipi.field.geometry import Material
from jlceda_sipi.field.modes import ModeError, extract_modes


_BENCHMARKS = Path(__file__).resolve().parents[2] / "benchmarks"
_C_M_PER_S = 299_792_458
_SYNTHETIC_MICROSTRIP = Section(
    kind="microstrip", width_m=0.1e-3, gap_m=0.1e-3, trace_m=0.025e-3,
    lower_m=0.1e-3, coat_m=0.0, er=3.2,
)


def _synthetic_mesh_policy(initial_step_m=5e-6):
    return MeshPolicy(
        initial_step_m=initial_step_m, far_extent_factor=8.0, max_expansion_ratio=1.25,
        max_levels=4, max_dof=100_000, max_memory_bytes=512 * 1024**2, max_elapsed_s=30.0,
        residual_tolerance=1e-9, refinement_rtol=0.01, far_boundary_rtol=0.005,
    )


def _synthetic_charges():
    """P and N self/mutual charge under unit drives, then ground."""
    dielectric = np.array([[12., -2.], [-2., 12.], [-10., -10.]]) * 1e-11
    vacuum = np.array([[4., -1.], [-1., 4.], [-3., -3.]]) * 1e-11
    return dielectric, vacuum


def test_modal_quantities_follow_the_unit_drive_convention():
    dielectric, vacuum = _synthetic_charges()
    result = extract_modes(dielectric, vacuum)
    expected_l = np.array([[4., 1.], [1., 4.]]) * (1e11 / (15 * _C_M_PER_S**2))
    # The eigenvalue of [[a,-b],[-b,a]] for an odd drive is a+b.
    co, co0 = 14e-11, 5e-11
    np.testing.assert_allclose(result.c_f_per_m, dielectric[:2], rtol=1e-13, atol=0)
    np.testing.assert_allclose(result.c0_f_per_m, vacuum[:2], rtol=1e-13, atol=0)
    np.testing.assert_allclose(result.l_h_per_m, expected_l, rtol=1e-13, atol=0)
    assert result.zdiff_ohm == pytest.approx(2 / (_C_M_PER_S * sqrt(co * co0)), rel=1e-13)
    assert result.delay_s_per_m * 1e9 == pytest.approx(1e9 * sqrt(co / co0) / _C_M_PER_S, rel=1e-13)


def test_swapping_both_p_n_axes_preserves_odd_mode_scalars():
    dielectric, vacuum = _synthetic_charges()
    # Break exact equality at roundoff scale so this test checks simultaneous
    # column/row relabeling rather than just comparing identical input arrays.
    for charges in (dielectric, vacuum):
        charges[0, 0] *= 1 + 2e-12
        charges[1, 0] *= 1 + 1e-12
        charges[2] = -charges[:2].sum(axis=0)
    original = extract_modes(dielectric, vacuum)
    swapped = extract_modes(dielectric[[1, 0, 2]][:, [1, 0]], vacuum[[1, 0, 2]][:, [1, 0]])
    for attr in ("c_f_per_m", "c0_f_per_m", "l_h_per_m"):
        np.testing.assert_allclose(getattr(swapped, attr), np.asarray(getattr(original, attr))[::-1, ::-1],
                                   rtol=1e-13, atol=0)
    assert swapped.zdiff_ohm == pytest.approx(original.zdiff_ohm, rel=1e-13)
    assert swapped.delay_s_per_m == pytest.approx(original.delay_s_per_m, rel=1e-13)


def test_uniform_dielectric_delay_and_coupling():
    _, vacuum = _synthetic_charges()
    er = 3.4
    result = extract_modes(er * vacuum, vacuum, uniform_er=er)
    cap, ind = np.asarray(result.c_f_per_m), np.asarray(result.l_h_per_m)
    assert result.delay_s_per_m == pytest.approx(sqrt(er) / _C_M_PER_S, rel=1e-13)
    assert ind[0, 1] / sqrt(ind[0, 0] * ind[1, 1]) == pytest.approx(
        -cap[0, 1] / sqrt(cap[0, 0] * cap[1, 1]), rel=1e-13
    )
    with pytest.raises(ModeError) as info:
        extract_modes(4.0 * vacuum, vacuum, uniform_er=er)
    assert info.value.code == "UNIFORM_DIELECTRIC_MISMATCH"


@pytest.mark.parametrize(("entries", "code"), [
    (((0, 0, -1),), "INVALID_MAXWELL_SIGN"),
    (((0, 1, 1),), "INVALID_MAXWELL_SIGN"),
    (((0, 1, -13), (1, 0, -13)), "NON_POSITIVE_DEFINITE"),
    (((0, 1, -12), (1, 0, -12)), "NON_POSITIVE_DEFINITE"),
    (((0, 1, -3),), "NONRECIPROCAL_MATRIX"),
    (((0, 0, 13),), "ASYMMETRIC_PAIR"),
    (((2, 0, -9),), "CHARGE_IMBALANCE"),
    (((0, 0, float("nan")),), "INVALID_CHARGE_TABLE"),
])
@pytest.mark.parametrize("damage_vacuum", [False, True], ids=["C", "C0"])
def test_invalid_charges_never_produce_modal_values(entries, code, damage_vacuum):
    dielectric, vacuum = _synthetic_charges()
    if damage_vacuum:
        # Use the same starting Maxwell matrix in the damaged medium so the
        # negative cases exercise both the dielectric and vacuum path.
        vacuum = dielectric.copy()
    charges = vacuum if damage_vacuum else dielectric
    for row, column, value in entries:
        charges[row, column] = value * 1e-11
    with pytest.raises(ModeError, match="^C0:" if damage_vacuum else "^C:") as info:
        extract_modes(dielectric, vacuum)
    assert info.value.code == code


def test_rejects_a_complex_table_and_missing_ground_electrode():
    dielectric, vacuum = _synthetic_charges()
    with pytest.raises(ModeError) as info:
        extract_modes(dielectric + 1j, vacuum)
    assert info.value.code == "INVALID_CHARGE_TABLE"
    vacuum[2] = 0.0
    with pytest.raises(ModeError) as info:
        extract_modes(dielectric, vacuum)
    assert info.value.code == "MISSING_ELECTRODE"


def _read_dev_fixture(sample):
    with (_BENCHMARKS / "sections-v1.csv").open(newline="", encoding="utf-8") as stream:
        row = next(row for row in csv.DictReader(stream) if row["id"] == sample and row["split"] == "dev")
    with (_BENCHMARKS / "protocol" / "sections-v1.dev-reference.csv").open(
        newline="", encoding="utf-8"
    ) as stream:
        reference = next(row for row in csv.DictReader(stream) if row["id"] == sample)
    dimensions = {f"{name}_m": float(row[f"{name}_mm"]) * 1e-3 if row[f"{name}_mm"] else None
                  for name in ("width", "gap", "trace", "lower", "upper", "coat")}
    if row["kind"] == "stripline":
        # The CSV's exact zero means no separate coating. K02 v1 omits the field.
        assert dimensions["coat_m"] == 0.0
        dimensions["coat_m"] = None
    step = min(value for value in dimensions.values() if value) / 4
    return Section(kind=row["kind"], er=float(row["er"]), **dimensions), step, reference


@pytest.mark.parametrize("sample", ["S01", "M01"])
def test_initial_grid_against_v01_public_dev_reference(sample):
    section, step, ref = _read_dev_fixture(sample)
    mesh = _synthetic_mesh_policy(step)
    result = solve(section, mesh)
    assert loads(SectionResult, dumps(result)) == result
    assert result.status is SectionStatus.NOT_CONVERGED and result.values is None
    assert result.diagnostics.blocking
    assert result.diagnostics.items[0].code == "CONVERGENCE_NOT_CHECKED"
    level, = result.levels
    assert (level.level, level.boundary, level.iterations) == (1, "base", 0)
    assert 0 < level.dof <= mesh.max_dof
    assert 0 < level.min_step_m <= step
    assert 0 <= level.residual <= mesh.residual_tolerance
    assumptions = " ".join(result.assumptions)
    assert "Neumann" in assumptions and "Grid bounds:" in assumptions
    if sample == "S01":
        assert "upper ideal plane is also grounded" in assumptions
        assert level.delay_s_per_m == pytest.approx(sqrt(section.er) / _C_M_PER_S, rel=1e-9)
        error_context = "uniform dielectric TEM delay; distinct FV face-charge vs Q1-FEM energy discretizations"
    else:
        assert "Air above, with an open zero-flux top" in assumptions
        error_context = "inhomogeneous ε; distinct FV/FE discretizations and open vs grounded far truncation"

    zdiff, ps_per_mm = level.zdiff_ohm, level.delay_s_per_m * 1e9
    z_ref, delay_ref = float(ref["zdiff_ohm"]), float(ref["odd_delay_ps_mm"])
    z_err, delay_err = abs(zdiff - z_ref) / z_ref, abs(ps_per_mm - delay_ref) / delay_ref
    print(f"{sample} {result.status}: {level.dof} DOF, min step {level.min_step_m:.6g} m, "
          f"residual {level.residual:.3e}; Zdiff {zdiff:.10f} vs {z_ref:.10f} Ω ({z_err:.6%}); "
          f"odd delay {ps_per_mm:.10f} vs {delay_ref:.10f} ps/mm ({delay_err:.6%}); {error_context}")
    criteria = json.loads((_BENCHMARKS / "protocol" / "tolerances-v1.json").read_text("utf-8"))["G02"]
    # Only the two prototype cases and error limits are exercised, not G02 acceptance.
    assert z_err <= criteria["per_case_zdiff_relative_error_max"]
    assert delay_err <= criteria["per_case_odd_delay_relative_error_max"]


@pytest.mark.parametrize(("overrides", "field", "code"), [
    ({"coat_m": None}, "/coat_m", "MISSING_FIELD"),
    ({"kind": "stripline", "upper_m": 1e-4}, "/coat_m", "ILLEGAL_FIELD"),
    ({"kind": "stripline", "coat_m": None}, "/upper_m", "MISSING_FIELD"),
    ({"er": 0.0}, "/er", "INVALID_FIELD"),
    ({"width_m": float("nan")}, "/width_m", "NON_FINITE"),
])
def test_invalid_v1_sections_are_rejected_before_mesh(overrides, field, code):
    with pytest.raises(ContractError) as info:
        solve(replace(_SYNTHETIC_MICROSTRIP, **overrides), _synthetic_mesh_policy())
    assert [(d.path, d.code) for d in info.value.diagnostics.items] == [(field, code)]


@pytest.mark.parametrize(("overrides", "status", "field", "code"), [
    ({"max_dof": 1}, SectionStatus.NOT_CONVERGED, "/mesh/max_dof", "DOF_BUDGET_EXCEEDED"),
    ({"max_expansion_ratio": 1.01}, SectionStatus.FAILED, "/mesh/max_expansion_ratio", "MESH_RATIO_OUT_OF_POLICY"),
    ({"residual_tolerance": 1e-30}, SectionStatus.FAILED, "/mesh/residual_tolerance", "RESIDUAL_OUT_OF_POLICY"),
])
def test_mesh_policy_can_block_the_provisional_level(overrides, status, field, code):
    result = solve(_SYNTHETIC_MICROSTRIP, replace(_synthetic_mesh_policy(), **overrides))
    assert loads(SectionResult, dumps(result)) == result
    assert result.status is status and result.values is None and result.levels == ()
    diagnostic, = result.diagnostics.items
    assert (diagnostic.stage, diagnostic.path, diagnostic.code) == (Stage.FIELD, field, code)
    assert diagnostic.blocking


def test_missing_n_grid_is_rejected_even_though_n_drive_has_zero_residual(monkeypatch):
    module = import_module("jlceda_sipi.field.solve")
    original_build_mesh = module.build_mesh

    def grid_without_n_test_double(*args, **kwargs):
        grid = original_build_mesh(*args, **kwargs)
        count_n = sum(row.count(Material.N) for row in grid.materials)
        labels = tuple(tuple(Material.DIELECTRIC if label == Material.N else label for label in row)
                       for row in grid.materials)
        return replace(grid, materials=labels, dof=grid.dof + count_n)

    monkeypatch.setattr(module, "build_mesh", grid_without_n_test_double)
    result = solve(_SYNTHETIC_MICROSTRIP, _synthetic_mesh_policy())
    assert result.status is SectionStatus.FAILED and result.values is None and result.levels == ()
    assert result.diagnostics.items[0].code == "MISSING_ELECTRODE"


def test_section_key_identifies_geometry_without_grid_policy():
    policy = replace(_synthetic_mesh_policy(), max_dof=1)
    section = replace(_SYNTHETIC_MICROSTRIP, er=4)
    first = solve(section, policy)
    equivalent = solve(replace(section, er=4., coat_m=-0.), replace(policy, far_extent_factor=16.))
    changed = solve(replace(section, trace_m=section.trace_m * 2), policy)
    assert first.section_key == equivalent.section_key != changed.section_key
