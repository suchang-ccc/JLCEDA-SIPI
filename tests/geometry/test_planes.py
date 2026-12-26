"""D04 synthetic evidence. Explicit v1 polygons here represent final copper, not native artwork."""

from dataclasses import replace
from hashlib import sha256
from importlib.util import find_spec
import subprocess
import sys

import pytest

from jlceda_sipi.contracts import (
    Diagnostic, Diagnostics, Pair, Polygon, PortLeg, RawArc, RawBoard, RawLayer, RawLine,
    RawPad, RawPour, RawVia, Selection, Snapshot, Stage, dumps, loads, to_document,
    validate_business,
)
from jlceda_sipi.geometry import normalize


needs_geometry = pytest.mark.skipif(find_spec("shapely") is None, reason="requires the geometry extra")
_OPTIONS = {"reference_net": "GND", "return_margin_m": 1e-4}
_SHA = "a" * 64


def _ring(x0, y0, x1, y1):
    return (x0, y0), (x1, y0), (x1, y1), (x0, y1)


_PLANE = Polygon(_ring(-1, -1, 11, 2))


def _pour(id_="copper", *, layer="ref", net="GND", parent=None, fills=(_PLANE,),
          status="known", outline=()):
    return RawPour(id_, parent or f"pour-{id_}", layer, net, status, fills, outline)


def _board(*, signal="top", layers=None, pours=(_pour(),), direction=None):
    if layers is None:
        layers = (RawLayer(signal, "copper", 0.035, er=0),
                  RawLayer("d", "dielectric", 0.1, "fixture substrate", 3.4, 0),
                  RawLayer("ref", "copper", 0.04))
    p, n = direction or (((0, 0), (10, 0)), ((0, 0.5), (10, 0.5)))
    pads = tuple(
        RawPad(f"{end.lower()}-{net}", f"{end}.{pin}", net, (signal,), xy,
               (Polygon(_ring(xy[0] - 0.1, xy[1] - 0.1, xy[0] + 0.1, xy[1] + 0.1)),))
        for pin, net, points in ((1, "P", p), (2, "N", n))
        for end, xy in zip(("TX", "RX"), points, strict=True)
    )
    return RawBoard(
        "synthetic", "d04-fixture", "fixture-rev", "mm", "mm", "right", "up",
        Selection(Pair(PortLeg("P", "TX.1", "RX.1"), PortLeg("N", "TX.2", "RX.2"))),
        layers, pads,
        (RawLine("p-line", "P", signal, *p, 0.2, False),
         RawLine("n-line", "N", signal, *reversed(n), 0.2, True)),
        (), (), pours,
    )


def _run(raw, **overrides):
    return normalize(raw, _OPTIONS | overrides)


def _snapshot(result):
    assert isinstance(result, Snapshot), result
    assert not validate_business(result).blocking
    assert loads(Snapshot, dumps(result)) == result
    return result


def _issue(result, code, *, path=None, ids=()):
    assert isinstance(result, Diagnostics), result
    assert result.blocking
    candidates = tuple(i for i in result.items if i.code == code and i.blocking
                       and (path is None or i.path == path)
                       and set(ids) <= set(i.primitive_ids))
    assert candidates, result
    return candidates[0]


def test_import_and_diagnostic_without_geometry_extra(monkeypatch):
    subprocess.run([sys.executable, "-B", "-c",
                    "import sys; sys.modules['shapely'] = None; "
                    "from jlceda_sipi.geometry import normalize; assert callable(normalize)"], check=True)
    monkeypatch.setitem(sys.modules, "shapely", None)
    _issue(_run(_board()), "MISSING_GEOMETRY_EXTRA")


@pytest.mark.parametrize(("options", "path", "code"), [
    (None, "/overrides/reference_net", "INVALID_NORMALIZATION_OPTION"),
    ({"reference_net": "GND"}, "/overrides/return_margin_m", "INVALID_NORMALIZATION_OPTION"),
    (_OPTIONS | {"return_margin_m": -1e-6}, "/overrides/return_margin_m", "INVALID_NORMALIZATION_OPTION"),
    (_OPTIONS | {"return_margin_m": float("nan")}, "/overrides/return_margin_m", "INVALID_NORMALIZATION_OPTION"),
    (_OPTIONS | {"reference_net": " \t"}, "/overrides/reference_net", "INVALID_NORMALIZATION_OPTION"),
    (_OPTIONS | {"reference_net": "P"}, "/overrides/reference_net", "INVALID_REFERENCE_NET"),
])
def test_no_silent_defaults_or_signal_as_reference(options, path, code):
    _issue(normalize(_board(), options), code, path=path)


@needs_geometry
def test_microstrip_preserves_id_order_mapping_and_lock_across_d03_cuts():
    raw = _board()
    p, n = raw.lines
    raw = replace(raw, lines=(replace(n, id="n-rx", end=(4, 0.5), locked=False),
                              p, replace(n, id="n-tx", start=(4, 0.5))))
    snap = _snapshot(_run(raw))
    assert snap.pair == raw.selection.pair
    assert snap.source.original_unit == "mm"
    assert snap.issues == ()
    assert snap.stack.kind == "microstrip"
    assert snap.stack.lower_plane == "ref:GND" and snap.stack.upper_plane is None
    assert snap.stack.trace_m == pytest.approx(35e-6)
    assert snap.stack.lower_m == pytest.approx(100e-6)
    assert snap.stack.coat_m == 0.0
    assert snap.stack.er == 3.4
    assert "top-face" in snap.stack.provenance
    assert "Df(raw)=0" in snap.stack.provenance
    assert "not proof of zero loss" in snap.stack.provenance
    assert "lossless-mismatch" in snap.stack.provenance
    first, last = snap.segments
    assert (first.p.ids, last.p.ids) == (("p-line",),) * 2
    assert (first.n.ids, last.n.ids) == (("n-tx",), ("n-rx",))
    assert first.locked and not last.locked
    assert first.p.start_m == (0, 0) and first.p.end_m == last.p.start_m == (0.004, 0)
    assert last.n.end_m == (0.01, 0.0005)
    assert first.width_m == last.width_m == 0.0002
    assert first.gap_m == last.gap_m == 0.0003
    assert all(s.plane == "verified" and "pour-copper" in s.evidence for s in snap.segments)


@needs_geometry
def test_bottom_mirrors_cross_section_not_the_reflected_trace_axes_or_units():
    layers = (RawLayer("ref", "copper", 1.8), RawLayer("base", "dielectric", 3, er=3.2, df=0.004),
              RawLayer("bottom", "copper", 1.4), RawLayer("mask", "dielectric", 0.8, er=3.2))
    raw = _board(signal="bottom", layers=layers)
    raw = replace(raw, coordinates_unit="mm", stack_unit="mil", x_positive="left", y_positive="down")
    snap = _snapshot(_run(raw))
    assert snap.stack.kind == "microstrip" and snap.stack.signal == "bottom"
    assert snap.stack.lower_plane == "ref:GND" and snap.stack.upper_m is None
    assert snap.stack.lower_m == pytest.approx(3 * 25.4e-6)
    assert snap.stack.trace_m == pytest.approx(1.4 * 25.4e-6)
    assert snap.stack.coat_m == pytest.approx(0.8 * 25.4e-6)
    assert "bottom-face" in snap.stack.provenance and "mirrored" in snap.stack.provenance
    assert "Df(raw)=0.004" in snap.stack.provenance
    assert snap.segments[0].p.end_m == (-0.01, 0)
    assert snap.segments[0].n.end_m == (-0.01, -0.0005)
    assert snap.pair == raw.selection.pair


@needs_geometry
def test_mil_coordinates_do_not_scale_mm_stack_or_change_snapshot_wire_units():
    raw = replace(_board(), coordinates_unit="mil")
    snap = _snapshot(_run(raw, return_margin_m=0))
    assert snap.source.original_unit == "mil"
    assert snap.stack.lower_m == pytest.approx(1e-4)
    assert snap.segments[0].p.end_m == pytest.approx((0.000254, 0))
    assert snap.segments[0].width_m == pytest.approx(5.08e-6)
    doc = to_document(snap)
    assert doc["segments"][0]["p"]["end_mm"] == pytest.approx([0.254, 0])


@needs_geometry
def test_sum_multiple_compatible_dielectrics_without_using_other_material_or_plane_thickness():
    raw = _board()
    layers = (raw.layers[0], raw.layers[1], RawLayer("d2", "dielectric", 0.12, er=3.4),
              replace(raw.layers[2], thickness=None), RawLayer("unused", "dielectric", None, er=0),
              RawLayer("bottom", "copper"))
    snap = _snapshot(_run(replace(raw, layers=layers)))
    assert snap.stack.lower_m == pytest.approx(0.00022)
    assert "'d2'" in snap.stack.provenance
    assert "unused" not in snap.stack.provenance


def _stripline():
    layers = (RawLayer("11", "copper", 0.018),
              RawLayer("du", "dielectric", 0.12, er=3.6),
              RawLayer("12", "copper", 0.035, er=0),
              RawLayer("dl", "dielectric", 0.26, er=3.6),
              RawLayer("13", "copper", 0.07))
    return _board(signal="12", layers=layers, pours=(
        _pour("upper", layer="11", parent='["LAYER_FILL",11]'),
        _pour("lower", layer="13", parent='["LAYER_FILL",13]'),
    ))


@needs_geometry
def test_stripline_checks_both_adjacent_plates_and_models_asymmetric_clearances():
    raw = _stripline()
    snap = _snapshot(_run(raw))
    assert snap.stack.kind == "stripline"
    assert (snap.stack.upper_plane, snap.stack.lower_plane) == ("11:GND", "13:GND")
    assert snap.stack.upper_m == pytest.approx(0.00012)
    assert snap.stack.lower_m == pytest.approx(0.00026)
    assert snap.stack.coat_m is None
    assert "LAYER_FILL 'upper'" in snap.segments[0].evidence
    assert "LAYER_FILL 'lower'" in snap.segments[0].evidence
    upper, lower = raw.pours
    unknown = replace(upper, fill_status="unknown", fills=(), outline=_PLANE.outline)
    item = _issue(_run(replace(raw, pours=(unknown, lower))), "UNKNOWN_PLANE",
                  path="/pours/0/fill_status", ids=("upper", "p-line", "n-line"))
    assert "LAYER_FILL" in item.message and "11:GND" in item.message


@needs_geometry
def test_wrong_net_and_inconsistent_native_parent_identity():
    raw = _stripline()
    upper, lower = raw.pours
    _issue(_run(replace(raw, pours=(replace(upper, net="PWR"), lower))),
           "REFERENCE_NET_MISMATCH", path="/pours/0/net", ids=("upper", "p-line"))
    _issue(_run(replace(raw, pours=(replace(upper, parent_id='["LAYER_FILL",13]'), lower))),
           "INVALID_LAYER_FILL", path="/pours/0/parent_id", ids=("upper",))


@needs_geometry
def test_does_not_skip_an_unproven_nearer_copper_layer_for_a_known_distant_plane():
    raw = _board()
    layers = (raw.layers[0], raw.layers[1], RawLayer("near", "copper", 0.02),
              RawLayer("another-d", "dielectric", 0.1, er=3.4), raw.layers[2])
    item = _issue(_run(replace(raw, layers=layers)), "UNKNOWN_PLANE", path="/layers/2/id")
    assert "near:GND" in item.message


@pytest.mark.parametrize("shape", [
    Polygon(_ring(-1, -0.04, 11, 0.54)),  # covers both centerlines but not the trace copper
    Polygon(_PLANE.outline, (_ring(4, 0.2, 6, 0.3),)),  # internal hole between the legs
    Polygon(((-1, -1), (4, -1), (4, 0.2), (6, 0.2), (6, -1), (11, -1), (11, 2), (-1, 2))),
])
@needs_geometry
def test_copper_edges_and_entire_interval_not_just_endpoints_or_centers(shape):
    raw = _board(pours=(_pour(fills=(shape,)),))
    _issue(_run(raw, return_margin_m=0), "PLANE_GAP", ids=("p-line", "n-line", "copper"))


@needs_geometry
def test_explicit_transverse_margin_reaches_beyond_copper():
    raw = _board(pours=(_pour(fills=(Polygon(_ring(-1, -0.11, 11, 0.61)),)),))
    _snapshot(_run(raw, return_margin_m=0))
    _issue(_run(raw, return_margin_m=0.00003), "PLANE_GAP")


_DECLARED_RECTANGLE = (-0.0008, -0.0005, 0.0108, 0.0014)


@needs_geometry
def test_declared_board_rectangle_supplements_and_is_bound_to_segment_evidence():
    raw = _board()
    result = _snapshot(_run(raw, return_band_m=_DECLARED_RECTANGLE))
    evidence = result.segments[0].evidence
    assert f"declared board return rectangle {_DECLARED_RECTANGLE!r} m (x-right, y-up)" in evidence
    assert "0.0001 m on each outer side" in evidence
    assert "POURED 'copper'" in evidence
    reflected = replace(raw, x_positive="left", y_positive="down")
    xmin, ymin, xmax, ymax = _DECLARED_RECTANGLE
    _snapshot(_run(reflected, return_band_m=(-xmax, -ymax, -xmin, -ymin)))


@pytest.mark.parametrize("shape", [
    Polygon(_PLANE.outline, (_ring(10.2, 0.15, 10.4, 0.28),)),
    Polygon(((-1, -1), (11, -1), (11, 0.15), (10.2, 0.15), (10.2, 0.28),
             (11, 0.28), (11, 2), (-1, 2))),
])
@needs_geometry
def test_declared_rectangle_catches_holes_and_notches_beyond_the_segment_end(shape):
    raw = _board(pours=(_pour(fills=(shape,)),))
    _snapshot(_run(raw))
    item = _issue(_run(raw, return_band_m=_DECLARED_RECTANGLE), "PLANE_GAP",
                  ids=("copper", "p-line", "n-line"))
    assert "declared board return rectangle" in item.message


@needs_geometry
def test_valid_rectangle_cannot_reduce_the_existing_transverse_check():
    raw = _board(pours=(_pour(fills=(Polygon(_ring(-1, -0.11, 11, 0.61)),)),))
    narrow = (-0.0005, -0.000109, 0.0105, 0.000609)
    _snapshot(_run(raw, return_margin_m=0, return_band_m=narrow))
    item = _issue(_run(raw, return_band_m=narrow), "PLANE_GAP", ids=("p-line", "n-line"))
    assert item.message.startswith("s1: ref:GND:")


@pytest.mark.parametrize(("bounds", "path"), [
    ((0, 0, float("nan"), 1), "/overrides/return_band_m/2"),
    ((0, 0, 1, float("inf")), "/overrides/return_band_m/3"),
    ((1, 0, 0, 1), "/overrides/return_band_m"),
    ((0, 0, 0, 1), "/overrides/return_band_m"),
    ((0, 0, 1, 0), "/overrides/return_band_m"),
    ((0, 0, 1), "/overrides/return_band_m"),
])
def test_malformed_declared_return_rectangle_is_an_option_fault(bounds, path):
    _issue(_run(_board(), return_band_m=bounds), "INVALID_NORMALIZATION_OPTION", path=path)


@pytest.mark.parametrize("bounds", [
    (0.10, 0.10, 0.11, 0.11),              # disjoint
    (-0.001, -0.001, 0.011, 0.000501),     # N centerline included, but not N copper edge
    (-0.001, -0.001, 0.009, 0.001),        # part of longitudinal projection omitted
])
@needs_geometry
def test_declared_rectangle_must_enclose_the_full_routed_pair(bounds):
    _issue(_run(_board(), return_band_m=bounds), "INVALID_RETURN_BAND",
           path="/overrides/return_band_m", ids=("p-line", "n-line"))


@needs_geometry
def test_declared_rectangle_cannot_replace_unknown_evidence_or_skip_stripline_upper_plane():
    unresolved = _board(pours=(_pour(fills=(), status="unknown", outline=_PLANE.outline),))
    result = _run(unresolved, return_band_m=_DECLARED_RECTANGLE)
    _issue(result, "UNKNOWN_PLANE", ids=("p-line", "n-line", "copper"))
    assert any(i.code == "UNKNOWN_PLANE" and "declared board return rectangle" in i.message for i in result.items)
    strip = _stripline()
    upper, lower = strip.pours
    cut = Polygon(_PLANE.outline, (_ring(10.2, 0.15, 10.4, 0.28),))
    item = _issue(_run(replace(strip, pours=(replace(upper, fills=(cut,)), lower)),
                       return_band_m=_DECLARED_RECTANGLE), "PLANE_GAP", ids=("upper", "p-line", "n-line"))
    assert "declared board return rectangle" in item.message and "11:GND" in item.message


@needs_geometry
def test_rotated_return_band_uses_oriented_trace_sides_not_axis_aligned_extent():
    def oriented(ring):
        return tuple((0.6 * u - 0.8 * v, 0.8 * u + 0.6 * v) for u, v in ring)

    outer = oriented(_ring(-0.1, -0.25, 10.1, 0.75))
    direction = (((0, 0), (6, 8)), ((-0.4, 0.3), (5.6, 8.3)))
    raw = _board(direction=direction, pours=(_pour(fills=(Polygon(outer),)),))
    snap = _snapshot(_run(raw))
    assert snap.segments[0].gap_m == pytest.approx(0.0003)
    cut = oriented(_ring(4, -0.22, 6, -0.15))
    notched = _pour(fills=(Polygon(outer, (cut,)),))
    _issue(_run(replace(raw, pours=(notched,))), "PLANE_GAP")


def _exact_sloping_fixture():
    # Coordinates independently constructed with the 3-4-5 basis, device origin (9, 7) mm.
    # Local span is x in [0,10] mm and y in [-.2,.7] mm (trace half-width .1 + margin .1).
    direction = (((9, 7), (15, 15)), ((8.6, 7.3), (14.6, 15.3)))
    contour = ((9.16, 6.88), (15.16, 14.88), (14.44, 15.42), (8.44, 7.42))
    return _board(direction=direction, pours=(_pour(fills=(Polygon(contour),)),)), contour


@needs_geometry
def test_exact_sloping_common_edge_does_not_require_gap_filling_tolerance():
    raw, contour = _exact_sloping_fixture()
    assert isinstance(_run(raw), Snapshot)
    # Move only the P-side boundary inward by 0.1 µm; a real narrow gap cannot pass.
    slit = ((9.15992, 6.88006), (15.15992, 14.88006), *contour[2:])
    _issue(_run(replace(raw, pours=(_pour(fills=(Polygon(slit),)),))), "PLANE_GAP")


@pytest.mark.parametrize("split_sides", [("p",), ("n",), ("p", "n")])
@needs_geometry
def test_exact_common_edge_coverage_survives_physically_equivalent_resegmentation(split_sides):
    raw, contour = _exact_sloping_fixture()
    p, n = raw.lines
    p_split = (11.55, 10.4)  # local P x=4.25 mm
    n_split = (11.15, 10.7) if split_sides == ("n",) else (12.5, 12.5)  # N x=4.25 / 6.5 mm
    ps = ((replace(p, id="p-first", end=p_split), replace(p, id="p-last", start=p_split))
          if "p" in split_sides else (p,))
    ns = ((replace(n, id="n-first", start=n_split, locked=False), replace(n, id="n-last", end=n_split))
          if "n" in split_sides else (n,))
    resegmented = replace(raw, lines=(*ps, *ns))
    single, result = _run(raw), _run(resegmented)
    assert isinstance(single, Snapshot) and isinstance(result, Snapshot), result
    # v1 does not promise a bit-for-bit coordinate round-trip for arbitrary
    # projected floats. It must retain the original D03 evidence and identities.
    assert not validate_business(loads(Snapshot, dumps(result))).blocking
    expected = {
        ("p",): (("p-first", "n-line", True), ("p-last", "n-line", True)),
        ("n",): (("p-line", "n-first", False), ("p-line", "n-last", True)),
        ("p", "n"): (("p-first", "n-first", False), ("p-last", "n-first", False), ("p-last", "n-last", True)),
    }[split_sides]
    assert tuple((s.p.ids[0], s.n.ids[0], s.locked) for s in result.segments) == expected
    assert tuple(s.id for s in result.segments) == tuple(f"s{i}" for i in range(1, len(expected) + 1))
    assert all(s.plane == "verified" and "jointly covered by exact same-width band s1" in s.evidence
               for s in result.segments)
    assert result.segments[0].p.start_m == single.segments[0].p.start_m
    assert result.segments[-1].n.end_m == single.segments[0].n.end_m
    slit = ((9.15992, 6.88006), (15.15992, 14.88006), *contour[2:])
    _issue(_run(replace(resegmented, pours=(_pour(fills=(Polygon(slit),)),))), "PLANE_GAP")


@needs_geometry
def test_exact_same_width_proof_cannot_join_raw_seams_without_copper():
    raw, _ = _exact_sloping_fixture()
    p, n = raw.lines
    # The 0.01 µm gap is far below the node quantization tolerance but does
    # not disappear when establishing actual continuity of the route.
    p_first = replace(p, id="p-first", end=(11.55, 10.4))
    p_last = replace(p, id="p-last", start=(11.550006, 10.400008))
    result = _run(replace(raw, lines=(p_first, p_last, n)))
    assert isinstance(result, Diagnostics) and result.blocking
    assert any(i.code in {"PROJECTION_GAP", "UNPAIRED"} for i in result.items), result


@needs_geometry
def test_known_same_net_tiles_can_fill_a_local_polygon_hole_but_not_a_true_gap():
    left = _pour("left", parent="one-parent", fills=(Polygon(_ring(-1, -1, 5, 2)),))
    right = _pour("right", parent="one-parent", fills=(Polygon(_ring(5, -1, 11, 2)),))
    snap = _snapshot(_run(_board(pours=(left, right))))
    assert "POURED 'left'" in snap.segments[0].evidence
    assert "POURED 'right'" in snap.segments[0].evidence
    with_hole = _pour("known-hole", fills=(Polygon(_PLANE.outline, (_ring(4, 0.2, 6, 0.3),)),))
    positive_inside_hole = _pour("overlap", fills=(Polygon(_ring(4, 0.2, 6, 0.3)),))
    _snapshot(_run(_board(pours=(with_hole, positive_inside_hole))))
    incomplete = replace(positive_inside_hole, fills=(Polygon(_ring(4, 0.2, 5.9999, 0.3)),))
    _issue(_run(_board(pours=(with_hole, incomplete))), "PLANE_GAP", ids=("known-hole",))
    unknown = replace(positive_inside_hole, fill_status="unknown")
    _issue(_run(_board(pours=(with_hole, unknown))), "PLANE_GAP", ids=("known-hole",))


@needs_geometry
def test_other_net_overlapping_the_declared_band_is_not_a_reference_even_if_ground_covers():
    power = _pour("power", net="PWR", fills=(Polygon(_ring(4, 0.2, 6, 0.3)),))
    _issue(_run(_board(pours=(_pour(), power))), "REFERENCE_NET_MISMATCH",
           path="/pours/1/net", ids=("power", "p-line", "n-line"))
    remote = _pour("remote", net="PWR", fills=(Polygon(_ring(4, 1.3, 6, 1.8)),))
    _snapshot(_run(_board(pours=(_pour(), remote))))
    # An ordinary parent with two net associations is itself contradictory.
    ambiguous = replace(remote, parent_id="pour-copper")
    _issue(_run(_board(pours=(_pour(), ambiguous))), "AMBIGUOUS_FILL_PARENT")


@pytest.mark.parametrize(("status", "fills"), [("unknown", (_PLANE,)), ("unknown", ()), ("known", ())])
@needs_geometry
def test_outline_only_thermal_artwork_and_unverified_polygons_are_not_positive_copper(status, fills):
    raw = _board(pours=(_pour("artwork", fills=fills, status=status, outline=_PLANE.outline),))
    _issue(_run(raw), "UNKNOWN_PLANE", ids=("p-line", "n-line", "artwork"))


@needs_geometry
def test_invalid_bowtie_or_holes_off_outline_are_not_healed_into_copper():
    bowtie = Polygon(((0, -1), (10, 2), (10, -1), (0, 2)))
    outside_hole = Polygon(_PLANE.outline, (_ring(20, 20, 21, 21),))
    for broken in (bowtie, outside_hole):
        raw = _board(pours=(_pour(fills=(_PLANE, broken)),))
        _issue(_run(raw), "INVALID_FILL_GEOMETRY", path="/pours/0/fills/1", ids=("copper",))


def _candidate_plane(**changes):
    return replace(_board(pours=(_pour(status="unknown"),)), input_sha256=_SHA, **changes)


def _attest(raw, **overrides):
    return {"ref": {"source": "reviewed fixture artwork source", "board_id": raw.board_id,
                    "revision": raw.revision, "input_sha256": raw.input_sha256,
                    "raw_sha256": sha256(dumps(raw, indent=None).encode("utf-8")).hexdigest(),
                    "net": "GND", "parent_ids": ("pour-copper",)} | overrides}


@needs_geometry
def test_confirmation_is_scoped_to_existing_candidate_copper_not_a_proof_by_name():
    raw = _candidate_plane()
    _issue(_run(raw), "UNKNOWN_PLANE")
    snap = _snapshot(_run(raw, confirmed_planes=_attest(raw)))
    assert snap.segments[0].plane == "user-confirmed"
    assert "reviewed fixture artwork source" in snap.segments[0].evidence
    assert snap.source.input_sha256 == _SHA
    assert raw.pours[0].fill_status == "unknown"  # the input is not modified


@pytest.mark.parametrize("changes", [
    {"board_id": "different-board"}, {"revision": "stale"}, {"input_sha256": "b" * 64},
    {"raw_sha256": "c" * 64},
    {"net": "PWR"}, {"parent_ids": ("other",)}, {"parent_ids": ("pour-copper", "other")},
])
@needs_geometry
def test_confirmation_cannot_be_replayed_against_different_evidence(changes):
    raw = _candidate_plane()
    _issue(_run(raw, confirmed_planes=_attest(raw, **changes)), "INVALID_PLANE_CONFIRMATION")


@needs_geometry
def test_confirmation_cannot_be_replayed_after_replacing_candidate_geometry_with_same_capture_hash():
    raw = _candidate_plane()
    previous = _attest(raw)
    changed = replace(raw, pours=(replace(raw.pours[0], fills=(Polygon(_ring(-2, -2, 12, 3)),)),))
    assert changed.input_sha256 == raw.input_sha256
    _issue(_run(changed, confirmed_planes=previous), "INVALID_PLANE_CONFIRMATION")


@needs_geometry
def test_blank_source_added_polygons_and_empty_captured_fills_are_not_confirmation():
    raw = _candidate_plane()
    for changes, field in (({"source": " \n "}, "source"), ({"fills": (_PLANE,)}, "fills")):
        _issue(_run(raw, confirmed_planes=_attest(raw, **changes)), "INVALID_NORMALIZATION_OPTION",
               path=f"/overrides/confirmed_planes/ref/{field}")
    empty = replace(raw, pours=(replace(raw.pours[0], fills=(), outline=_PLANE.outline),))
    _issue(_run(empty, confirmed_planes=_attest(empty)), "INVALID_PLANE_CONFIRMATION")


@needs_geometry
def test_no_confirmation_can_cover_known_gap_or_create_copper_inside_candidate_hole():
    raw = _candidate_plane()
    hole = Polygon(_PLANE.outline, (_ring(4, 0.2, 6, 0.3),))
    for status in ("known", "unknown"):
        cut = replace(raw, pours=(replace(raw.pours[0], fill_status=status, fills=(hole,)),))
        result = _run(cut, confirmed_planes=_attest(cut))
        _issue(result, "PLANE_GAP", ids=("p-line", "n-line", "copper"))
        if status == "known":
            _issue(result, "INVALID_PLANE_CONFIRMATION")

    with_hole = replace(raw.pours[0], fills=(hole,))
    plug = _pour("plug", fills=(Polygon(hole.holes[0]),), status="unknown")
    mixed = replace(raw, pours=(replace(with_hole, fill_status="known"), plug))
    refused = _run(mixed, confirmed_planes=_attest(mixed, parent_ids=("pour-plug",)))
    _issue(refused, "INVALID_PLANE_CONFIRMATION")
    _issue(refused, "PLANE_GAP", ids=("copper",))
    all_candidates = replace(raw, pours=(with_hole, plug))
    _issue(_run(all_candidates, confirmed_planes=_attest(all_candidates, parent_ids=("pour-copper", "pour-plug"))),
           "PLANE_GAP", ids=("copper",))


@needs_geometry
def test_capture_freshness_and_unverified_native_geometry_are_not_superseded():
    warnings = Diagnostics((
        Diagnostic(Stage.CAPTURE, "UNKNOWN_FRESHNESS", "/pours", "No calibrated cache age", False, ("copper",)),
        Diagnostic(Stage.CAPTURE, "UNVERIFIED_FILL_GEOMETRY", "/pours", "Native path is not verified",
                   False, ("native-region-not-a-raw-pour-id",)),
    ))
    raw = _candidate_plane(kind="jlceda-cli", editor_version="fixture-only", diagnostics=warnings)
    coat = {"source": "fixture-only known bare", "thickness_m": 0}
    result = _run(raw, confirmed_planes=_attest(raw), coat=coat)
    _issue(result, "INVALID_PLANE_CONFIRMATION")
    _issue(result, "UNKNOWN_PLANE", ids=("native-region-not-a-raw-pour-id", "p-line", "n-line"))
    # Even falsely switching the raw flag to "known" cannot silence the actual warning.
    promoted = replace(raw, pours=(replace(raw.pours[0], fill_status="known"),))
    _issue(_run(promoted, coat=coat), "UNKNOWN_PLANE", ids=("copper",))


def _board_with_capture_warning(path, ids, *, code="UNKNOWN_FRESHNESS", candidate=False):
    """Synthetic v1 input: reference on ref, unrelated artwork on the signal layer."""
    warning = Diagnostic(Stage.CAPTURE, code, path, "Synthetic copper warning", False, ids)
    raw = _board(pours=(_pour(status="unknown" if candidate else "known"),
                        _pour("remote", layer="top", net="PWR")))
    raw = replace(raw, input_sha256=_SHA, diagnostics=Diagnostics((warning,)))
    return loads(RawBoard, dumps(raw))


@pytest.mark.parametrize(("path", "ids"), [
    ("/pours/0/fill_status", ("remote",)),
    ("/pours/0", ("pour-remote",)),
    ("/layers/2/id", ("remote",)),
    ("/pours/1/net", ("copper",)),
    ("/layers/0/id", ("pour-copper",)),
    ("/pours/1", ("remote", "unknown-region")),
    ("/pours/00", ("remote",)),
    ("/pours/19/fills", ("remote",)),
    ("/pours/-1", ("remote",)),
    pytest.param("/pours/" + "9" * 5000, ("remote",), id="overlong-index"),
    ("/layers/1", ("remote",)),  # dielectric, not a copper layer
    ("/unexpected", ("copper",)),
    ("", ()),
])
@pytest.mark.parametrize("candidate", [False, True])
@needs_geometry
def test_capture_warning_cannot_hide_a_reference_conflict_by_pointing_elsewhere(path, ids, candidate):
    raw = _board_with_capture_warning(path, ids, candidate=candidate)
    before = dumps(raw)
    options = {"confirmed_planes": _attest(raw)} if candidate else {}
    result = _run(raw, return_band_m=_DECLARED_RECTANGLE, **options)
    _issue(result, "UNKNOWN_PLANE", ids=("p-line", "n-line", "copper", *ids))
    assert raw.diagnostics.items[0] in result.items
    blockers = [item for item in result.items if item.blocking and item.code == "UNKNOWN_PLANE"]
    assert len(blockers) == 2
    assert any(item.message.startswith("s1:") for item in blockers)
    assert any(item.message.startswith("declared board return rectangle") for item in blockers)
    if candidate:
        _issue(result, "INVALID_PLANE_CONFIRMATION")
    assert dumps(raw) == before


@pytest.mark.parametrize(("path", "ids"), [
    ("/pours", ("remote",)),
    ("/pours/1", ("pour-remote",)),
    ("/pours/1/fill_status", ("remote", "pour-remote")),
    ("/layers/0/id", ("remote",)),
    ("/layers/0/id", ("top",)),
    ("/layers/0", ("top", "remote")),
])
@pytest.mark.parametrize("candidate", [False, True])
@needs_geometry
def test_capture_warning_consistently_scoped_to_another_layer_is_not_a_local_blocker(path, ids, candidate):
    raw = _board_with_capture_warning(path, ids, candidate=candidate)
    options = {"confirmed_planes": _attest(raw)} if candidate else {}
    snap = _snapshot(_run(raw, return_band_m=_DECLARED_RECTANGLE, **options))
    assert snap.segments[0].plane == ("user-confirmed" if candidate else "verified")
    assert snap.pair == raw.selection.pair


@pytest.mark.parametrize(("path", "key", "remote_change"), [
    pytest.param("/layers/0/id", "ref", {"parent_id": "ref"}, id="layer-vs-foreign-parent"),
    pytest.param("/layers/0/id", "ref", {"id": "ref"}, id="layer-vs-foreign-pour"),
    pytest.param("/layers/0/id", "d", {"parent_id": "d"}, id="dielectric-vs-foreign-parent"),
    pytest.param("/pours", "ref", {"parent_id": "ref"}, id="collection-collision"),
    pytest.param("/pours/1/fill_status", "ref", {"parent_id": "ref"}, id="pour-row-collision"),
    pytest.param("/layers/0/id", '["LAYER_FILL","ref"]',
                 {"parent_id": '["LAYER_FILL","ref"]'}, id="contradictory-native-parent"),
    pytest.param("/pours", "remote", {"parent_id": '["LAYER_FILL","ref"]'},
                 id="pour-id-with-contradictory-parent"),
    pytest.param("/pours/1/fill_status", "remote", {"parent_id": '["LAYER_FILL","top"'},
                 id="pour-id-with-malformed-parent"),
    pytest.param("/pours", "top", {}, id="bare-layer-id-cannot-locate-a-pour"),
])
@pytest.mark.parametrize("candidate", [False, True])
@needs_geometry
def test_capture_warning_requires_unambiguous_layer_and_pour_identity(path, key, remote_change, candidate):
    raw = _board_with_capture_warning(path, (key,), candidate=candidate)
    local, remote = raw.pours
    raw = loads(RawBoard, dumps(replace(raw, pours=(local, replace(remote, **remote_change)))))
    options = {"confirmed_planes": _attest(raw)} if candidate else {}
    result = _run(raw, return_band_m=_DECLARED_RECTANGLE, **options)
    _issue(result, "UNKNOWN_PLANE", ids=("copper", key))
    assert raw.diagnostics.items[0] in result.items
    assert len([i for i in result.items if i.code == "UNKNOWN_PLANE" and i.blocking]) == 2
    if candidate:
        _issue(result, "INVALID_PLANE_CONFIRMATION")


@pytest.mark.parametrize(("path", "key"), [
    pytest.param("/pours", '["LAYER_FILL","ref"]', id="native-reference-key"),
    pytest.param("/layers/0/id", '["LAYER_FILL","ref"]', id="layer-path-vs-native-key"),
    pytest.param("/pours/1/fill_status", '["LAYER_FILL","ref"]', id="row-path-vs-native-key"),
    pytest.param("/pours", '["LAYER_FILL","top"]', id="ordinary-row-is-not-native-parent"),
    pytest.param("/pours", '["LAYER_FILL","top"', id="malformed-native-key"),
    pytest.param("/pours", r'["LAYER_F\u0049LL","top"', id="escaped-malformed-native-key"),
    pytest.param("/pours", '["LAYER_FILL",true]', id="non-layer-native-key"),
])
@pytest.mark.parametrize("candidate", [False, True])
@needs_geometry
def test_capture_warning_native_layer_key_cannot_be_shadowed_by_ordinary_pour_id(path, key, candidate):
    raw = _board_with_capture_warning(path, (key,), code="UNKNOWN_PLANE", candidate=candidate)
    local, remote = raw.pours
    raw = loads(RawBoard, dumps(replace(raw, pours=(local, replace(remote, id=key)))))
    options = {"confirmed_planes": _attest(raw)} if candidate else {}
    result = _run(raw, return_band_m=_DECLARED_RECTANGLE, **options)
    _issue(result, "UNKNOWN_PLANE", ids=("copper", key))
    assert raw.diagnostics.items[0] in result.items
    if candidate:
        _issue(result, "INVALID_PLANE_CONFIRMATION")


@pytest.mark.parametrize("candidate", [False, True])
@needs_geometry
def test_capture_warning_native_key_bound_to_another_layer_parent_is_local_to_that_layer(candidate):
    key = '["LAYER_FILL","top"]'
    raw = _board_with_capture_warning("/pours", (key,), code="UNKNOWN_PLANE", candidate=candidate)
    local, remote = raw.pours
    raw = loads(RawBoard, dumps(replace(raw, pours=(local, replace(remote, parent_id=key)))))
    options = {"confirmed_planes": _attest(raw)} if candidate else {}
    snapshot = _snapshot(_run(raw, return_band_m=_DECLARED_RECTANGLE, **options))
    assert snapshot.segments[0].plane == ("user-confirmed" if candidate else "verified")


@needs_geometry
def test_capture_warning_native_key_without_its_own_row_still_blocks_stripline_with_an_alias():
    key = '["LAYER_FILL",13]'
    raw = _stripline()
    upper, lower = raw.pours
    warning = Diagnostic(Stage.CAPTURE, "UNKNOWN_PLANE", "/pours",
                         "Inner layer polarity and freshness unverified", False, (key,))
    raw = replace(raw, pours=(upper, replace(lower, parent_id="independent-positive-lower")),
                  diagnostics=Diagnostics((warning,)))
    alias = _pour(key, layer="12", net="PWR")
    for specimen in (raw, replace(raw, pours=(*raw.pours, alias))):
        result = _run(loads(RawBoard, dumps(specimen)))
        _issue(result, "UNKNOWN_PLANE", ids=("upper", key))
        _issue(result, "UNKNOWN_PLANE", ids=("lower", key))
        assert warning in result.items


@pytest.mark.parametrize("alias", ["no-alias", "ordinary-parent", "native-child"])
@needs_geometry
def test_capture_warning_unlinked_region_blocks_both_references_with_complete_warning_set(alias):
    raw = _stripline()
    key = '["LAYER_FILL",12]'
    unlinked = "conflicting-region"
    ordinary_parent = unlinked if alias == "ordinary-parent" else "ordinary-parent"
    linked = unlinked if alias == "native-child" else "linked-region"
    remote = (
        _pour("remote-ordinary", parent=ordinary_parent, layer="12", net="PWR", status="unknown", fills=()),
        _pour(linked, parent=key, layer="12", net="PWR", status="unknown", fills=()),
    )
    # Match D01's collection warnings when a native region on layer 13
    # cannot be projected under the layer 12 parent. The warning survives
    # even if its unprojected region ID happens to match a projected ID.
    warnings = tuple(Diagnostic(Stage.CAPTURE, code, "/pours", "Synthetic collection warning", False, (id_,))
                     for code, id_ in (("UNKNOWN_FRESHNESS", "remote-ordinary"), ("UNKNOWN_PLANE", key),
                                       ("UNVERIFIED_FILL_GEOMETRY", linked), ("AMBIGUOUS_FILL", unlinked)))
    raw = loads(RawBoard, dumps(replace(raw, pours=(*raw.pours, *remote), diagnostics=Diagnostics(warnings))))
    result = _run(raw)
    _issue(result, "UNKNOWN_PLANE", ids=("upper", unlinked))
    _issue(result, "UNKNOWN_PLANE", ids=("lower", unlinked))
    assert all(warning in result.items for warning in warnings)


@pytest.mark.parametrize(("code", "id_", "remote_change"), [
    pytest.param("AMBIGUOUS_FILL", "remote", {}, id="unbound-region-same-as-row"),
    pytest.param("UNVERIFIED_FILL_GEOMETRY", "pour-remote", {}, id="geometry-same-as-ordinary-parent"),
    pytest.param("UNVERIFIED_FILL_GEOMETRY", "remote", {"parent_id": '["LAYER_FILL","top"]'},
                 id="geometry-same-as-native-child"),
    pytest.param("UNKNOWN_FRESHNESS", "pour-remote", {}, id="freshness-needs-ordinary-row-id"),
    pytest.param("UNKNOWN_FRESHNESS", "remote", {"parent_id": '["LAYER_FILL","top"]'},
                 id="freshness-is-not-native-child-evidence"),
    pytest.param("UNKNOWN_PLANE", "remote", {}, id="unknown-plane-needs-native-parent"),
    pytest.param("PLANE_GAP", "remote", {}, id="gap-needs-row-scope"),
])
@pytest.mark.parametrize("candidate", [False, True])
@needs_geometry
def test_capture_warning_collection_requires_a_projected_identity_of_the_right_kind(
    code, id_, remote_change, candidate,
):
    raw = _board_with_capture_warning("/pours", (id_,), code=code, candidate=candidate)
    local, remote = raw.pours
    raw = loads(RawBoard, dumps(replace(raw, pours=(local, replace(remote, **remote_change)))))
    options = {"confirmed_planes": _attest(raw)} if candidate else {}
    result = _run(raw, **options)
    _issue(result, "UNKNOWN_PLANE", ids=("copper", id_))
    assert raw.diagnostics.items[0] in result.items
    if candidate:
        _issue(result, "INVALID_PLANE_CONFIRMATION")


@needs_geometry
def test_capture_warning_can_use_another_layer_id_without_any_pour_on_that_layer():
    raw = _board_with_capture_warning("/layers/0/id", ("top",))
    raw = loads(RawBoard, dumps(replace(raw, pours=raw.pours[:1])))
    assert _snapshot(_run(raw)).segments[0].plane == "verified"


@needs_geometry
def test_capture_warning_same_layer_alias_does_not_create_cross_layer_ambiguity():
    raw = _board_with_capture_warning("/layers/0/id", ("top", "remote"))
    local, remote = raw.pours
    raw = loads(RawBoard, dumps(replace(raw, pours=(local, replace(remote, parent_id="top")))))
    assert _snapshot(_run(raw)).segments[0].plane == "verified"


@pytest.mark.parametrize(("group", "alias"), [
    ("pads", RawPad("alias", "X.1", "GND", ("ref",), (0, 2))),
    ("lines", RawLine("alias", "GND", "ref", (0, 2), (3, 2), 0.2, False)),
    ("arcs", RawArc("alias", "GND", "ref", (0, 2), (2, 2), (1, 2),
                   clockwise=False, width=0.2, locked=False)),
    ("vias", RawVia("alias", "GND", "top", "ref", (0, 2), drill=0.1, diameter=0.2, locked=False)),
])
@needs_geometry
def test_capture_warning_parent_alias_cannot_hide_a_primitive_on_the_reference(group, alias):
    raw = _board_with_capture_warning("/pours/1/fill_status", (alias.id,))
    local, remote = raw.pours
    raw = loads(RawBoard, dumps(replace(raw, pours=(local, replace(remote, parent_id=alias.id)),
                                       **{group: (*getattr(raw, group), alias)})))
    _issue(_run(raw), "UNKNOWN_PLANE", ids=("copper", alias.id))


@needs_geometry
def test_capture_warning_layer_id_on_one_stripline_reference_does_not_block_the_other():
    raw = _stripline()
    warning = Diagnostic(Stage.CAPTURE, "UNKNOWN_FRESHNESS", "/layers/0/id",
                         "Synthetic upper layer warning", False, ("11",))
    raw = loads(RawBoard, dumps(replace(raw, diagnostics=Diagnostics((warning,)))))
    result = _run(raw)
    _issue(result, "UNKNOWN_PLANE", ids=("upper", "11"))
    assert warning in result.items
    assert len([i for i in result.items if i.blocking]) == 1


@pytest.mark.parametrize("code", [
    "AMBIGUOUS_FILL", "UNKNOWN_PLANE", "UNVERIFIED_FILL_GEOMETRY", "UNKNOWN_FRESHNESS", "PLANE_GAP",
])
@needs_geometry
def test_capture_warning_on_reference_layer_cannot_be_overridden_by_confirmation(code):
    raw = _board_with_capture_warning("/layers/2/id", ("copper",), code=code, candidate=True)
    result = _run(raw, confirmed_planes=_attest(raw))
    _issue(result, "INVALID_PLANE_CONFIRMATION", ids=("copper",))
    _issue(result, "UNKNOWN_PLANE", ids=("p-line", "n-line", "copper"))
    assert raw.diagnostics.items[0] in result.items


@needs_geometry
def test_capture_warning_known_gap_is_not_overruled_by_a_positive_polygon():
    raw = _board_with_capture_warning("/pours/0/fills", ("copper",), code="PLANE_GAP")
    result = _run(raw)
    _issue(result, "UNKNOWN_PLANE", ids=("p-line", "n-line", "copper"))
    assert raw.diagnostics.items[0] in result.items


@needs_geometry
def test_capture_warning_stripline_checks_each_plane_without_losing_contradictory_pointers():
    raw = _stripline()
    warning = Diagnostic(Stage.CAPTURE, "UNVERIFIED_FILL_GEOMETRY", "/pours/0/fills",
                         "Synthetic upper layer warning", False, ("upper",))
    scoped = _run(replace(raw, diagnostics=Diagnostics((warning,))))
    _issue(scoped, "UNKNOWN_PLANE", ids=("upper",))
    assert len([i for i in scoped.items if i.blocking]) == 1
    contradictory = replace(warning, primitive_ids=("lower",))
    result = _run(replace(raw, diagnostics=Diagnostics((contradictory,))))
    _issue(result, "UNKNOWN_PLANE", ids=("upper", "lower"))
    assert len([i for i in result.items if i.blocking]) == 2


@needs_geometry
def test_capture_warning_needs_an_unambiguous_layer_even_for_a_shared_parent():
    raw = _board_with_capture_warning("/pours/1", ("pour-remote",))
    extra = _pour("tile", parent="pour-remote", layer="top", net="PWR")
    _snapshot(_run(replace(raw, pours=(*raw.pours, extra))))

    layers = (*raw.layers, RawLayer("spacer", "dielectric", 0.1, er=3.4), RawLayer("bottom", "copper", 0.02))
    ambiguous = replace(raw, layers=layers, pours=(*raw.pours, replace(extra, layer="bottom")))
    _issue(_run(ambiguous), "UNKNOWN_PLANE", ids=("copper", "pour-remote"))


@needs_geometry
def test_capture_warning_unrelated_notice_does_not_change_coverage():
    raw = _board_with_capture_warning("/pours/0", ("copper",), code="TEST_DOUBLE_DISPLAY_ONLY")
    _snapshot(_run(raw))


@pytest.mark.parametrize(("er", "code"), [(0, "MISSING_DK"), (None, "MISSING_DK"), (0.8, "INVALID_DK")])
@needs_geometry
def test_used_dk_needs_a_range_valid_sourced_value(er, code):
    raw = _board()
    raw = replace(raw, layers=(raw.layers[0], replace(raw.layers[1], er=er), raw.layers[2]))
    _issue(_run(raw), code, path="/layers/1/er")
    _issue(_run(raw, layer_overrides={"d": {"er": 3.55, "source": " \n "}}),
           "INVALID_NORMALIZATION_OPTION", path="/overrides/layer_overrides/d/source")
    snap = _snapshot(_run(raw, layer_overrides={"d": {"er": 3.55, "source": "fixture material card"}}))
    assert snap.stack.er == 3.55
    assert "fixture material card" in snap.stack.provenance
    assert raw.layers[1].er == er


@needs_geometry
def test_sourced_necessary_thickness_and_no_override_of_valid_thickness_or_dk():
    raw = _board()
    broken = replace(raw, layers=(replace(raw.layers[0], thickness=0),
                                  replace(raw.layers[1], thickness=None), raw.layers[2]))
    result = _run(broken)
    for i in (0, 1):
        _issue(result, "MISSING_THICKNESS", path=f"/layers/{i}/thickness")
    materials = {"top": {"source": "fixture copper spec", "thickness_m": 32e-6},
                 "d": {"source": "fixture section measurement", "thickness_m": 95e-6}}
    stack = _snapshot(_run(broken, layer_overrides=materials)).stack
    assert stack.trace_m == 32e-6 and stack.lower_m == 95e-6
    assert "fixture section measurement" in stack.provenance and "fixture copper spec" in stack.provenance
    _issue(_run(raw, layer_overrides=materials), "OVERRIDE_CONFLICT", path="/layers/1/thickness")
    _issue(_run(raw, layer_overrides={"d": {"source": "another card", "er": 4}}),
           "OVERRIDE_CONFLICT", path="/layers/1/er")


@needs_geometry
def test_multiple_dielectric_values_and_no_unsourced_real_bare_surface_assumption():
    raw = _board()
    heterogeneous = replace(raw, layers=(RawLayer("mask", "dielectric", 0.02, er=3.7), *raw.layers))
    _issue(_run(heterogeneous), "UNSUPPORTED_DK_STACK")
    real_kind_fixture = replace(raw, kind="jlceda-cli", editor_version="fixture-only", input_sha256=_SHA)
    _issue(_run(real_kind_fixture), "MISSING_COATING")
    coat = {"source": "synthetic confirmation of bare surface", "thickness_m": 0}
    snap = _snapshot(_run(real_kind_fixture, coat=coat))
    assert snap.stack.coat_m == 0 and "synthetic confirmation of bare surface" in snap.stack.provenance
    assert snap.source.editor_version == "fixture-only" and snap.source.input_sha256 == _SHA


@needs_geometry
def test_explicit_zero_exterior_is_not_missing_or_a_zero_internal_dielectric():
    raw = _board()
    outer = RawLayer("mask", "dielectric", 0, "fixture absent coating", 4.8, 0)
    real_kind_fixture = replace(raw, kind="jlceda-cli", editor_version="fixture-only",
                                input_sha256=_SHA, layers=(outer, *raw.layers))
    snap = _snapshot(_run(real_kind_fixture))
    assert snap.stack.coat_m == 0 and snap.stack.er == 3.4
    assert "observed zero exterior thickness" in snap.stack.provenance
    assert snap.stack.trace_m == pytest.approx(35e-6)
    missing = replace(real_kind_fixture, layers=(replace(outer, thickness=None), *raw.layers))
    _issue(_run(missing), "MISSING_THICKNESS", path="/layers/0/thickness")
    internal = replace(raw, layers=(raw.layers[0], replace(raw.layers[1], thickness=0), raw.layers[2]))
    _issue(_run(internal), "MISSING_THICKNESS", path="/layers/1/thickness")


@needs_geometry
def test_d03_branch_failure_cannot_become_a_successful_partial_snapshot():
    raw = _board()
    branch = RawLine("branch", "P", "top", (5, 0), (5, 2), 0.2, False)
    _issue(_run(replace(raw, lines=(*raw.lines, branch))), "BRANCH", ids=("branch", "p-line"))
