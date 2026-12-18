"""N01 geometry regressions and sample evidence (``pytest -q -s tests/field/test_mesh.py``)."""

import csv
from math import fsum, isfinite
from pathlib import Path

import pytest

from jlceda_sipi.field.geometry import GeometryError, Material, make_geometry
from jlceda_sipi.field.mesh import Boundary, MeshBudgetError, MeshError, _AxisPlan, build_mesh


MATRIX = Path(__file__).resolve().parents[2] / "benchmarks" / "sections-v1.csv"
DEV_IDS = ("M01", "M02", "M03", "M04", "S01", "S02", "S03", "S04")


@pytest.fixture(scope="module")
def dev_rows():
    with MATRIX.open(newline="", encoding="utf-8") as stream:
        return {row["id"]: row for row in csv.DictReader(stream) if row["split"] == "dev"}


def from_row(row, **replacements):
    params = {"kind": row["kind"], "er": float(row["er"])}
    for name in ("width", "gap", "trace", "lower", "upper", "coat"):
        value = row[f"{name}_mm"]
        params[f"{name}_m"] = float(value) * 1e-3 if value else None
    return make_geometry(**(params | replacements))


def max_ratio(widths):
    return max(max(a, b) / min(a, b) for a, b in zip(widths, widths[1:]))


def test_frozen_dev_cases_selected(dev_rows):
    assert tuple(sorted(dev_rows)) == DEV_IDS


@pytest.mark.parametrize("sample", ["S01", "M01"])
def test_exact_anchors_area_and_material_example(dev_rows, sample):
    row = dev_rows[sample]
    geometry = from_row(row)
    grid = build_mesh(geometry)
    xe, ye = grid.x_edges_m, grid.y_edges_m
    required_x = (geometry.p.x_min_m, geometry.p.x_max_m, 0.0,
                  geometry.n.x_min_m, geometry.n.x_max_m)
    top = geometry.upper_plane_m if sample == "S01" else geometry.air_interface_m
    required_y = (geometry.lower_plane_m, 0.0, geometry.p.y_max_m, top)
    assert all(coordinate in xe for coordinate in required_x)
    assert all(coordinate in ye for coordinate in required_y)
    assert xe == tuple(-x for x in reversed(xe))
    assert ye[0] == geometry.lower_plane_m
    if sample == "S01":
        assert top == ye[-1]
    else:
        assert top < ye[-1]

    areas = {}
    for material in Material:
        areas[material] = fsum(
            grid.dx_m[i] * grid.dy_m[j]
            for j, cells in enumerate(grid.materials)
            for i, label in enumerate(cells)
            if label == material
        )
    total_width = xe[-1] - xe[0]
    total_area = total_width * (ye[-1] - ye[0])
    conductor_area = float(row["width_mm"]) * float(row["trace_mm"]) * 1e-6
    assert fsum(areas.values()) == pytest.approx(total_area, rel=1e-14, abs=0)
    assert areas[Material.P] == pytest.approx(conductor_area, rel=1e-14, abs=0)
    assert areas[Material.N] == pytest.approx(conductor_area, rel=1e-14, abs=0)
    assert areas[Material.DIELECTRIC] == pytest.approx(
        total_width * (top - ye[0]) - 2 * conductor_area, rel=1e-14, abs=0
    )
    assert areas[Material.AIR] == pytest.approx(total_width * (ye[-1] - top), rel=1e-14, abs=0)
    ny, nx = grid.shape
    middle_row = grid.materials[ye.index(0.0)]
    labels = [middle_row[xe.index(geometry.p.x_min_m)].name, middle_row[nx // 2].name,
              middle_row[xe.index(geometry.n.x_min_m)].name, grid.materials[-1][nx // 2].name]
    print(f"{sample}: {nx}x{ny}, dof={grid.dof}, x_anchors_m={required_x}, "
          f"y_anchors_m={required_y}, labels P/gap/N/top={labels}, "
          f"max_ratio={max(max_ratio(grid.dx_m), max_ratio(grid.dy_m)):.6f}")


@pytest.mark.parametrize("sample", DEV_IDS)
def test_all_dev_meshes_stay_positive_symmetric_and_graded(dev_rows, sample):
    geometry = from_row(dev_rows[sample])
    grid = build_mesh(geometry)
    assert all(isfinite(w) and w > 0 for w in (*grid.dx_m, *grid.dy_m))
    assert max(max_ratio(grid.dx_m), max_ratio(grid.dy_m)) <= 1.25
    reflect = {Material.P: Material.N, Material.N: Material.P,
               Material.AIR: Material.AIR, Material.DIELECTRIC: Material.DIELECTRIC}
    assert all(row == tuple(reflect[label] for label in reversed(row)) for row in grid.materials)
    assert grid.dof == sum(label not in (Material.P, Material.N) for row in grid.materials for label in row)


@pytest.mark.parametrize("sample", ["M01", "S01"])
def test_gap_is_between_edges_not_between_centerlines(dev_rows, sample):
    row = dev_rows[sample]
    g = from_row(row)
    gap = float(row["gap_mm"]) * 1e-3
    width = float(row["width_mm"]) * 1e-3
    assert g.n.x_min_m - g.p.x_max_m == gap
    center_p = (g.p.x_min_m + g.p.x_max_m) / 2
    center_n = (g.n.x_min_m + g.n.x_max_m) / 2
    assert center_n - center_p == pytest.approx(gap + width, rel=1e-14, abs=0)


@pytest.mark.parametrize("sample", ["S01", "M01"])
def test_faces_have_reciprocal_neighbors_and_explicit_boundary_types(dev_rows, sample):
    grid = build_mesh(from_row(dev_rows[sample]))
    ny, nx = grid.shape
    assert grid.faces(0, 0)[0].boundary == Boundary.OPEN
    assert grid.faces(0, 0)[2].boundary == Boundary.GROUND
    assert grid.faces(ny - 1, nx - 1)[1].boundary == Boundary.OPEN
    assert grid.faces(ny - 1, nx - 1)[3].boundary == (
        Boundary.GROUND if sample == "S01" else Boundary.OPEN
    )
    iy = grid.y_edges_m.index(0.0)
    ix = grid.x_edges_m.index(grid.geometry.n.x_min_m) - 1
    east = grid.faces(iy, ix)[1]
    west = grid.faces(*east.neighbor)[0]
    assert east.neighbor == (iy, ix + 1)
    assert grid.materials[iy][ix + 1] == Material.N
    assert west.neighbor == (iy, ix)
    assert east.length_m == west.length_m == grid.dy_m[iy]
    assert east.center_distance_m == west.neighbor_distance_m == grid.dx_m[ix] / 2
    assert west.center_distance_m == east.neighbor_distance_m == grid.dx_m[ix + 1] / 2
    assert all(face.boundary is None for face in (east, west))
    with pytest.raises(IndexError):
        grid.faces(-1, 0)


def test_zero_coat_uses_a_single_copper_top_air_interface(dev_rows):
    geometry = from_row(dev_rows["M01"], coat_m=0.0)
    grid = build_mesh(geometry)
    top = geometry.n.y_max_m
    assert grid.y_edges_m.count(top) == 1
    assert top == geometry.air_interface_m
    at = grid.y_edges_m.index(top)
    nc = grid.shape[1] // 2
    assert grid.materials[at - 1][nc] == Material.DIELECTRIC
    assert grid.materials[at][nc] == Material.AIR


@pytest.mark.parametrize("sample", ["S01", "M01"])
def test_step_and_open_clearance_are_independent_of_reference_planes(dev_rows, sample):
    geometry = from_row(dev_rows[sample])
    base = build_mesh(geometry)
    fine = build_mesh(geometry, step_m=base.fine_step_limit_m / 2)
    wide = build_mesh(geometry, far_factor=16)
    assert fine.dof > base.dof
    assert fine.fine_step_limit_m == base.fine_step_limit_m / 2
    assert wide.far_clearance_m == 2 * base.far_clearance_m
    assert wide.x_edges_m[-1] > base.x_edges_m[-1]
    assert wide.y_edges_m[0] == base.y_edges_m[0] == geometry.lower_plane_m
    for (original, expanded), (start, end) in (
        ((base.x_edges_m, wide.x_edges_m), (geometry.p.x_min_m, geometry.n.x_max_m)),
        ((base.y_edges_m, wide.y_edges_m), (geometry.lower_plane_m,
         geometry.upper_plane_m if sample == "S01" else geometry.air_interface_m)),
    ):
        assert original[original.index(start):original.index(end) + 1] == (
            expanded[expanded.index(start):expanded.index(end) + 1]
        )
    if sample == "S01":
        assert wide.y_edges_m[-1] == base.y_edges_m[-1] == geometry.upper_plane_m
    else:
        assert wide.y_edges_m[-1] > base.y_edges_m[-1]
        assert geometry.air_interface_m in wide.y_edges_m


@pytest.mark.parametrize("far_factor", [0.03, 0.08, 1, 8, 16])
def test_open_tail_grows_outward_from_the_adjacent_cell(dev_rows, far_factor):
    geometry = from_row(dev_rows["M01"])
    grid = build_mesh(geometry, far_factor=far_factor)
    assert max(max_ratio(grid.dx_m), max_ratio(grid.dy_m)) <= 1.25
    for edges, widths, seam in (
        (grid.x_edges_m, grid.dx_m, geometry.n.x_max_m),
        (grid.y_edges_m, grid.dy_m, geometry.air_interface_m),
    ):
        # Start with the last interior cell; allow only floating-point rounding.
        tail = widths[edges.index(seam) - 1:]
        assert all(b >= a * (1 - 1e-12) for a, b in zip(tail, tail[1:]))


@pytest.mark.parametrize(
    ("sample", "field", "bad"),
    [
        ("M01", "gap_m", 0.0),
        ("M01", "width_m", float("nan")),
        ("M01", "trace_m", True),
        ("M01", "lower_m", float("inf")),
        ("M01", "coat_m", -1e-6),
        ("M01", "upper_m", 1e-4),
        ("M01", "er", 0.99),
        ("S01", "upper_m", None),
        ("S01", "coat_m", 1e-6),
        ("S01", "kind", "unsupported"),
    ],
)
def test_invalid_geometry_identifies_field(dev_rows, sample, field, bad):
    with pytest.raises(GeometryError) as info:
        from_row(dev_rows[sample], **{field: bad})
    assert (info.value.code, info.value.field) == ("INVALID_GEOMETRY", field)


def test_copper_edge_must_not_collapse_due_to_rounding(dev_rows):
    with pytest.raises(GeometryError) as info:
        from_row(dev_rows["M01"], width_m=1e-100)
    assert (info.value.code, info.value.field) == ("PRECISION_LOSS", "width_m")


@pytest.mark.parametrize(
    ("field", "bad"),
    [("step_m", 0.0), ("step_m", float("nan")), ("far_factor", -1), ("max_dof", True)],
)
def test_invalid_mesh_policy_identifies_field(dev_rows, field, bad):
    with pytest.raises(MeshError) as info:
        build_mesh(from_row(dev_rows["M01"]), **{field: bad})
    assert (info.value.code, info.value.field) == ("INVALID_POLICY", field)


def test_unrepresentable_domain_area_is_rejected(dev_rows):
    with pytest.raises(MeshError) as info:
        build_mesh(from_row(dev_rows["M01"]), far_factor=1e200)
    assert (info.value.code, info.value.field) == ("PRECISION_LOSS", "far_factor")


def test_budget_excludes_copper_and_fails_before_coordinate_allocation(dev_rows, monkeypatch):
    geometry = from_row(dev_rows["S01"])
    grid = build_mesh(geometry)
    assert build_mesh(geometry, max_dof=grid.dof) == grid

    def must_not_allocate(_):
        pytest.fail("over-budget mesh allocated edges")

    monkeypatch.setattr(_AxisPlan, "edges", must_not_allocate)
    with pytest.raises(MeshBudgetError) as info:
        build_mesh(geometry, max_dof=grid.dof - 1)
    assert info.value.code == "DOF_BUDGET_EXCEEDED"
    assert (info.value.minimum_dof, info.value.max_dof) == (grid.dof, grid.dof - 1)
    with pytest.raises(MeshBudgetError) as too_fine:
        build_mesh(geometry, max_dof=1000, step_m=1e-120)
    assert too_fine.value.minimum_dof > too_fine.value.max_dof
