"""Synthetic RawBoard routes; expected dimensions come from the fixture geometry."""

from dataclasses import replace
from importlib.util import find_spec
import math
from pathlib import Path
import sys

import pytest

from jlceda_sipi.contracts import (
    CandidateStatus, ContractError, Diagnostic, Diagnostics, Limits, Pair, Polygon, PortLeg,
    RawArc, RawBoard, RawLayer, RawLine, RawPad, RawVia, Segment, Selection, Snapshot,
    SnapshotSource, Stack, Stage, loads, to_document,
)
from jlceda_sipi.geometry.pairing import pair_routes
from jlceda_sipi.geometry.topology import board_coordinates, reconstruct
from jlceda_sipi.optimize.enumerate import enumerate_candidates


needs_geometry = pytest.mark.skipif(
    find_spec("shapely") is None,
    reason="requires the optional geometry extra",
)


def _rect(x, y, w=0.2, h=0.2):
    return Polygon(((x - w / 2, y - h / 2), (x + w / 2, y - h / 2),
                    (x + w / 2, y + h / 2), (x - w / 2, y + h / 2)))


def _pad(pin, end, net, xy, layer):
    return RawPad(f"{end.lower()}-{net}", f"{end}.{pin}", net, (layer,), xy, (_rect(*xy),))


def _line(id_, net, a, b, *, layer="top", width=0.2, locked=False):
    return RawLine(id_, net, layer, a, b, width, locked)


def _board(p=(((0, 0), "top"), ((10, 0), "top")),
           n=(((0, 0.5), "top"), ((10, 0.5), "top")), *,
           lines=None, arcs=(), vias=(), x_positive="right", y_positive="up"):
    pads = tuple(_pad(pin, end, net, xy, layer)
                 for pin, net, endpoints in ((1, "P", p), (2, "N", n))
                 for end, (xy, layer) in zip(("TX", "RX"), endpoints, strict=True))
    if lines is None:
        lines = (_line("p-line", "P", p[0][0], p[1][0], layer=p[0][1]),
                 _line("n-line", "N", n[1][0], n[0][0], layer=n[0][1]))
    return RawBoard(
        kind="synthetic", board_id="d03", revision="test", coordinates_unit="mm", stack_unit="mm",
        x_positive=x_positive, y_positive=y_positive,
        selection=Selection(Pair(PortLeg("P", "TX.1", "RX.1"), PortLeg("N", "TX.2", "RX.2"))),
        layers=(RawLayer("top", "copper", 0.035), RawLayer("d", "dielectric", 0.1),
                RawLayer("inner", "copper", 0.035), RawLayer("d2", "dielectric", 0.1),
                RawLayer("bottom", "copper", 0.035)),
        pads=pads, lines=lines, arcs=arcs, vias=vias, pours=(),
    )


def _diagnoses(result, code, *ids):
    return any(issue.code == code and set(ids) <= set(issue.primitive_ids)
               for issue in result.diagnostics.items)


def _only_segment(result):
    (section,), = result.runs
    return section


def _optimizer_snapshot_stub(result, *, original_unit="mm"):
    """Put synthetic D03 geometry into the v1 O01 input, without running D04."""
    assert result.full_geometry_supported
    sections, = result.runs
    return Snapshot(
        SnapshotSource("synthetic", "d03-nm-grid", "test", original_unit),
        result.pair,
        Stack("microstrip", sections[0].layer, "inner:GND", 1e-4, 3.5e-5, 3.4,
              "synthetic optimizer fixture", coat_m=0),
        tuple(Segment(s.id, s.p, s.n, s.width_m, s.gap_m, s.locked,
                      "verified", "synthetic plane stub") for s in sections),
        (),
    )


def _optimizer_limits(snapshot):
    example = Path(__file__).resolve().parents[2] / "examples/contracts/limits.v1.json"
    return replace(loads(Limits, example.read_bytes()), segment_ids=tuple(s.id for s in snapshot.segments))


def _horizontal_pair(p_y, n_y, width=0.127):
    p_endpoints, n_endpoints = ((5, p_y), (65, p_y)), ((5, n_y), (65, n_y))
    return _board(p=tuple((xy, "top") for xy in p_endpoints),
                  n=tuple((xy, "top") for xy in n_endpoints),
                  lines=(_line("p-nm", "P", *p_endpoints, width=width),
                         _line("n-nm", "N", *reversed(n_endpoints), width=width)))


@pytest.mark.parametrize("origin_y", [0, 5, 50, -50])
@needs_geometry
def test_translated_routes_feed_exact_nanometre_grid_to_optimizer(origin_y):
    result = pair_routes(_horizontal_pair(origin_y + 0.127, origin_y - 0.127))
    snapshot = _optimizer_snapshot_stub(result)
    limits = _optimizer_limits(snapshot)
    for total, expected in ((381_000, [(85_000, 169_000), (100_000, 154_000), (127_000, 127_000)]),
                            (290_000, [])):
        candidates = enumerate_candidates(snapshot, replace(limits, max_total_width_nm=total))
        assert len(candidates) == 9
        assert [(c.width_nm, c.gap_nm) for c in candidates if c.status == CandidateStatus.UNKNOWN] == expected
    assert _only_segment(result).width_m == _only_segment(result).gap_m == 0.000127


@pytest.mark.parametrize(("p_y", "width", "field"), [
    (5.1270005, 0.127, "gap"),
    (5.127, 0.1270005, "width"),
])
@needs_geometry
def test_captured_half_nanometre_dimensions_are_not_rounded_onto_grid(p_y, width, field):
    result = pair_routes(_horizontal_pair(p_y, 4.873, width=width))
    snapshot = _optimizer_snapshot_stub(result)
    with pytest.raises(ContractError, match="OFF_NM_GRID") as exc:
        enumerate_candidates(snapshot, _optimizer_limits(snapshot))
    assert exc.value.diagnostics.items[0].path == f"/segments/0/{field}_mm"
    assert getattr(_only_segment(result), f"{field}_m") == 0.0001270005


@needs_geometry
def test_noninteger_mil_vertical_dimensions_survive_reflection_and_opposite_raw_orientations():
    p, n, w = -10, -20.25, 5.125
    raw = _board(p=(((p, 60), "top"), ((p, 0), "top")),
                 n=(((n, 60), "top"), ((n, 0), "top")),
                 lines=(
                     _line("p-long", "P", (p, 0), (p, 60), width=w),
                     _line("n-first", "N", (n, 30.25), (n, 60), width=w),
                     _line("n-last", "N", (n, 30.25), (n, 0), width=w),
                 ), x_positive="left", y_positive="down")
    result = pair_routes(replace(raw, coordinates_unit="mil"))
    snapshot = _optimizer_snapshot_stub(result, original_unit="mil")
    first, last = result.runs[0]
    assert first.p.ids == last.p.ids == ("p-long",)
    assert (first.n.ids, last.n.ids) == (("n-first",), ("n-last",))
    # Width and gap both independently equal 5.125 mil × 25400 nm/mil.
    assert first.gap_m == last.gap_m == first.width_m == last.width_m == 0.000130175
    # Deliberately choose synthetic limits for these dimensions, not the
    # public neck case's 127000 nm maximum width.
    limits = replace(_optimizer_limits(snapshot), width_nm=(130_175,), gap_nm=(130_175,),
                     max_width_nm=130_175, max_total_width_nm=390_525)
    candidate, = enumerate_candidates(snapshot, limits)
    assert candidate.status == CandidateStatus.UNKNOWN


@needs_geometry
def test_only_provably_rational_diagonal_pitch_is_emitted_exactly():
    def diagonal(p, n):
        return pair_routes(_board(p=tuple((xy, "top") for xy in p),
                                  n=tuple((xy, "top") for xy in n),
                                  lines=(_line("p", "P", *p, width=0.127),
                                         _line("n", "N", *n, width=0.127))))

    # 30-40-50 triangle; N is shifted 0.254 mm along (-4/5, 3/5).
    rational = diagonal(((8, 11), (38, 51)), ((7.7968, 11.1524), (37.7968, 51.1524)))
    assert rational.full_geometry_supported
    assert _only_segment(rational).gap_m == 0.000127
    # Normal distance is sqrt(2) * 0.3 mm, not an integer number of nm.
    irrational = diagonal(((5, 5), (65, 65)), ((4.7, 5.3), (64.7, 65.3)))
    assert _only_segment(irrational).gap_m == pytest.approx(
        (math.sqrt(2) * 0.3 - 0.127) * 1e-3, rel=0, abs=1e-16,
    )
    snapshot = _optimizer_snapshot_stub(irrational)
    with pytest.raises(ContractError, match="OFF_NM_GRID") as exc:
        enumerate_candidates(snapshot, _optimizer_limits(snapshot))
    assert exc.value.diagnostics.items[0].path == "/segments/0/gap_mm"


def _short_diagonal(x, *, n_end_y=0.73):
    p = ((x, 0), (x + 0.23, 0.23))
    n = ((x - 0.5, 0.5), (x - 0.27, n_end_y))
    return _board(p=tuple((xy, "top") for xy in p),
                  n=tuple((xy, "top") for xy in n),
                  lines=(_line("p-diagonal", "P", *p, width=0.127),
                         _line("n-diagonal", "N", *reversed(n), width=0.127)))


@pytest.mark.parametrize("x", [0, 300, -300])
@needs_geometry
def test_short_diagonal_pair_keeps_its_direction_far_from_board_origin(x):
    result = pair_routes(_short_diagonal(x))
    assert result.full_geometry_supported
    section = _only_segment(result)
    assert section.p.ids == ("p-diagonal",)
    assert section.n.ids == ("n-diagonal",)
    assert section.length_m == pytest.approx(0.23e-3 * math.sqrt(2), rel=0, abs=1e-16)
    assert section.gap_m == pytest.approx((math.sqrt(0.5) - 0.127) * 1e-3, rel=0, abs=1e-16)


@needs_geometry
def test_translated_short_diagonal_with_real_spacing_change_is_not_parallel():
    result = pair_routes(_short_diagonal(300, n_end_y=0.7300000001))
    assert not result.full_geometry_supported
    assert _diagnoses(result, "UNPAIRED", "p-diagonal")
    assert not result.runs


@needs_geometry
def test_tx_to_rx_projection_splits_at_both_legs_edges_preserves_identity_and_union_of_locks():
    raw = _board(lines=(
        _line("pn-tail", "P", (10, 0), (7, 0), locked=True),
        _line("p-trunk", "P", (7, 0), (0, 0)),
        _line("n-tail", "N", (4, 0.5), (10, 0.5)),
        _line("n-trunk", "N", (4, 0.5), (0, 0.5), locked=True),
    ))
    result = pair_routes(raw)
    assert result.full_geometry_supported
    assert result.pair == raw.selection.pair
    assert (result.p.endpoint_ids, result.n.endpoint_ids) == (("tx-P", "rx-P"), ("tx-N", "rx-N"))
    assert result.diagnostics == Diagnostics()
    s1, s2, s3 = result.runs[0]
    assert [(s.p.ids, s.n.ids) for s in (s1, s2, s3)] == [
        (("p-trunk",), ("n-trunk",)), (("p-trunk",), ("n-tail",)), (("pn-tail",), ("n-tail",)),
    ]
    assert [s.locked for s in (s1, s2, s3)] == [True, False, True]
    assert [s.length_m for s in (s1, s2, s3)] == pytest.approx([0.004, 0.003, 0.003])
    assert all(s.layer == "top" for s in (s1, s2, s3))
    assert [s.width_m for s in (s1, s2, s3)] == pytest.approx([0.0002] * 3)
    assert [s.gap_m for s in (s1, s2, s3)] == pytest.approx([0.0003] * 3)
    assert s1.p.start_m == (0, 0)
    assert s1.p.end_m == s2.p.start_m == (0.004, 0)
    assert s1.n.end_m == s2.n.start_m == (0.004, 0.0005)
    assert s3.p.end_m == (0.010, 0)
    assert s3.n.end_m == (0.010, 0.0005)
    for route in (result.p, result.n):
        assert route.path_lengths == route.inventory
        assert route.path_lengths.line_count == 2
        assert route.path_lengths.line_length_m == pytest.approx(0.010)
        assert route.path_lengths.arc_count == route.path_lengths.via_count == 0
    assert result.modelable_length_m == pytest.approx(0.010)
    assert pair_routes(replace(raw, lines=tuple(reversed(raw.lines)))).runs == result.runs


@needs_geometry
def test_mil_reflected_axes_are_converted_to_right_and_up_si_not_stack_units():
    example = Path(__file__).resolve().parents[2] / "examples/contracts/raw-board.v1.json"
    raw = loads(RawBoard, example.read_bytes())
    proven = tuple(replace(p, copper=(_rect(*p.center, w=3, h=3),)) for p in raw.pads)
    raw = replace(raw, pads=proven, x_positive="left")
    result = pair_routes(raw)
    assert result.full_geometry_supported
    section = _only_segment(result)
    assert section.width_m == section.gap_m == pytest.approx(0.000127)
    assert section.length_m == pytest.approx(0.00254)
    assert section.p.start_m == pytest.approx((0.0, -0.000127))
    assert section.n.end_m == pytest.approx((-0.00254, 0.000127))
    assert board_coordinates(raw).point((100, -5)) == section.n.end_m
    assert raw.layers[0].thickness == 0.03556  # stack_unit remains mm.


@needs_geometry
def test_rotated_neck_sections_preserve_per_segment_edge_gap():
    # Rotate a 4+6 mm neck about an unrelated board origin. Expected gaps
    # are independent of the orientation or projection arithmetic.
    def rotated(x, y):
        return (1 + (x - y) / math.sqrt(2), -3 + (x + y) / math.sqrt(2))

    raw = _board(p=((rotated(0, 0), "top"), (rotated(10, 0), "top")),
                 n=((rotated(0, 0.5), "top"), (rotated(10, 0.5), "top")),
                 lines=tuple(_line(f"{net}{i}", net, rotated(a, y), rotated(b, y), width=w)
                             for net, y in (("P", 0), ("N", 0.5))
                             for i, (a, b, w) in enumerate(((0, 4, 0.2), (4, 10, 0.1)))))
    result = pair_routes(raw)
    assert result.full_geometry_supported
    assert [s.length_m for s in result.runs[0]] == pytest.approx([0.004, 0.006])
    assert [s.gap_m for s in result.runs[0]] == pytest.approx([0.0003, 0.0004])


@pytest.mark.parametrize("turn", [-1, 1])
@pytest.mark.parametrize("reflected", [False, True])
@needs_geometry
def test_independent_quarter_arcs_preserve_real_length_and_direction_but_break_model(turn, reflected):
    # Two concentric quarter circles, specified by center/radii, not a chord formula.
    center = (3, turn * 2)
    lines, arcs, pads = [], [], []
    for net, y in (("P", 0), ("N", 0.5)):
        radius = abs(center[1] - y)
        a, b = (3, y), (3 + radius, center[1])
        source, sink = (0, y), (b[0], center[1] + 3 * turn)
        lines.extend((_line(f"{net}-in", net, a, source), _line(f"{net}-out", net, b, sink)))
        if net == "P":  # raw P arc recorded backwards, independently of its neighboring lines
            arcs.append(RawArc(f"{net}-bend", net, "top", b, a, center, turn > 0, 0.2, True))
        else:
            arcs.append(RawArc(f"{net}-bend", net, "top", a, b, center, turn < 0, 0.2, False))
        pads.append(((source, "top"), (sink, "top")))
    result = pair_routes(_board(*pads, lines=tuple(lines), arcs=tuple(arcs),
                                y_positive="down" if reflected else "up"))
    assert not result.full_geometry_supported
    assert _diagnoses(result, "ARC", "P-bend")
    assert _diagnoses(result, "ARC", "N-bend")
    for route, radius in ((result.p, 2), (result.n, 2 - turn * 0.5)):
        first, arc, last = route.pieces
        assert (first.kind, arc.kind, last.kind) == ("line", "arc", "line")
        assert arc.start_m == first.end_m
        assert arc.end_m == last.start_m
        assert arc.sweep_rad == pytest.approx(turn * (-1 if reflected else 1) * math.pi / 2)
        assert route.path_lengths.planar_length_m == pytest.approx((6 + math.pi * radius / 2) * 1e-3)
        assert route.inventory.arc_length_m == pytest.approx(math.pi * radius / 2 * 1e-3)
        assert route.inventory.line_length_m == pytest.approx(0.006)
    assert len(result.runs) == 2
    assert result.modelable_length_m == pytest.approx(0.006)
    assert result.runs[0][0].p.ids == ("P-in",)
    assert result.runs[1][0].p.ids == ("P-out",)
    assert _diagnoses(result, "ROUTE_BREAK", "P-in", "P-out")


@needs_geometry
def test_major_arc_uses_270_degrees_not_the_shorter_arc_or_chord():
    r = 2.0
    raw = _board(p=(((r, 0), "top"), ((0, r), "top")),
                 lines=(_line("n-line", "N", (0, 0.5), (10, 0.5)),),
                 arcs=(RawArc("major", "P", "top", (r, 0), (0, r), (0, 0), True, 0.2, False),))
    result = pair_routes(raw)
    assert result.p.path_lengths.arc_length_m == pytest.approx(r * 3 * math.pi / 2 * 1e-3)
    assert result.p.pieces[0].sweep_rad == pytest.approx(-3 * math.pi / 2)
    assert result.p.path_lengths.line_length_m == 0
    assert not result.full_geometry_supported


@pytest.mark.parametrize(
    "start,end,center",
    [((2, 0), (2, 0), (0, 0)), ((2, 0), (0, 3), (0, 0)),
     ((2, 0), (3, 0), (0, 0)), ((0, 0), (2, 0), (0, 0)),
     ((2, 0), (0, 2), (float("nan"), 0))],
)
@needs_geometry
def test_invalid_arc_has_id_and_original_field_path_no_fallback_to_chord(start, end, center):
    raw = _board(arcs=(RawArc("illegal", "P", "top", start, end, center, False, 0.2, False),))
    result = pair_routes(raw)
    (bad,) = [issue for issue in result.diagnostics.items if issue.code == "INVALID_ARC"]
    assert bad.primitive_ids == ("illegal",)
    assert bad.path == "/arcs/0"
    assert not result.full_geometry_supported
    assert result.p.inventory.arc_count == 0
    assert result.p.inventory.arc_length_m == 0
    assert result.p.inventory.line_length_m == pytest.approx(0.010)
    assert to_document(result.diagnostics)["items"]


@pytest.mark.parametrize("touches_arc", [True, False])
@needs_geometry
def test_same_net_middle_contact_uses_analytic_arc_not_its_chord(touches_arc):
    edge = math.sqrt(2) if touches_arc else 1
    raw = _board(p=(((2, 0), "top"), ((0, 2), "top")),
                 lines=(_line("n-line", "N", (0, 0.5), (10, 0.5)),
                        _line("probe", "P", (0.5, 0.5), (edge, edge))),
                 arcs=(RawArc("quarter", "P", "top", (2, 0), (0, 2), (0, 0), False, 0.2, False),))
    result = pair_routes(raw)
    assert result.p.path_lengths.arc_count == 1
    assert result.p.path_lengths.arc_length_m == pytest.approx(math.pi * 1e-3)
    if touches_arc:
        assert _diagnoses(result, "BRANCH", "quarter", "probe")
        assert len(result.p.pieces) == 2
    else:
        assert _diagnoses(result, "DISCONNECTED", "probe")
        assert not _diagnoses(result, "BRANCH", "quarter", "probe")
        assert len(result.p.pieces) == 1
    assert not result.full_geometry_supported


@needs_geometry
def test_tangent_straight_and_arc_make_one_junction_not_a_small_loop():
    x = math.sqrt(2)
    raw = _board(p=(((2, 0), "top"), ((0, 2), "top")),
                 lines=(_line("n", "N", (0, 0.5), (10, 0.5)),
                        _line("tangent", "P", (x + 0.5, x - 0.5), (x - 0.5, x + 0.5))),
                 arcs=(RawArc("quarter", "P", "top", (2, 0), (0, 2), (0, 0), False, 0.2, False),))
    result = pair_routes(raw)
    assert _diagnoses(result, "BRANCH", "quarter", "tangent")
    assert not _diagnoses(result, "LOOP")
    assert result.p.path_lengths.arc_count == 1
    assert len(result.p.pieces) == 2


@needs_geometry
def test_two_vias_are_counted_once_per_leg_and_never_join_candidate_runs():
    lines, vias = [], []
    for net, y in (("P", 0), ("N", 0.5)):
        lines += [_line(f"{net}-in", net, (4, y), (0, y)),
                  _line(f"{net}-out", net, (4, y), (10, y), layer="bottom")]
        vias.append(RawVia(f"{net}-via", net, "top", "bottom", (4, y), 0.15, 0.4, False))
    result = pair_routes(_board(p=(((0, 0), "top"), ((10, 0), "bottom")),
                                n=(((0, 0.5), "top"), ((10, 0.5), "bottom")),
                                lines=tuple(lines), vias=tuple(vias)))
    assert not result.full_geometry_supported
    assert _diagnoses(result, "VIA", "P-via")
    assert _diagnoses(result, "VIA", "N-via")
    for route in (result.p, result.n):
        assert [piece.kind for piece in route.pieces] == ["line", "via", "line"]
        assert route.path_lengths.via_count == route.inventory.via_count == 1
        assert route.path_lengths.planar_length_m == pytest.approx(0.010)
        assert route.pieces[1].length_m == 0
    assert result.modelable_length_m == pytest.approx(0.010)
    assert [run[0].layer for run in result.runs] == ["top", "bottom"]


@needs_geometry
def test_via_span_does_not_assert_an_intermediate_copper_landing():
    raw = _board(p=(((0, 0), "top"), ((10, 0), "inner")),
                 lines=(_line("top-p", "P", (0, 0), (4, 0)),
                        _line("inner-p", "P", (4, 0), (10, 0), layer="inner"),
                        _line("n", "N", (0, 0.5), (10, 0.5))),
                 vias=(RawVia("P-via", "P", "top", "bottom", (4, 0), 0.15, 0.4, False),))
    result = pair_routes(raw)
    assert _diagnoses(result, "VIA", "P-via")
    assert _diagnoses(result, "DANGLING", "P-via")
    assert _diagnoses(result, "DISCONNECTED", "inner-p")
    assert result.p.path_lengths is None
    assert not result.runs


@needs_geometry
def test_coincident_endpoints_on_different_layers_are_not_connected():
    raw = _board(p=(((0, 0), "top"), ((10, 0), "bottom")),
                 lines=(_line("p-top", "P", (0, 0), (3, 0)),
                        _line("p-bot", "P", (3, 0), (10, 0), layer="bottom"),
                        _line("n", "N", (0, 0.5), (10, 0.5))))
    result = pair_routes(raw)
    assert _diagnoses(result, "DISCONNECTED", "p-bot")
    assert result.p.path_lengths is None
    assert not result.runs


@needs_geometry
def test_parallel_routes_on_different_layers_are_not_paired():
    result = pair_routes(_board(n=(((0, 0.5), "bottom"), ((10, 0.5), "bottom"))))
    assert _diagnoses(result, "LAYER_MISMATCH", "p-line", "n-line")
    assert result.p.path_lengths and result.n.path_lengths
    assert not result.runs
    assert not result.full_geometry_supported


@needs_geometry
def test_graph_cuts_at_a_t_contact_and_does_not_model_through_branch():
    raw = _board()
    raw = replace(raw, lines=(*raw.lines, _line("stub", "P", (4, -1.5), (4, 0))))
    result = pair_routes(raw)
    assert not result.full_geometry_supported
    assert _diagnoses(result, "BRANCH", "p-line", "stub")
    assert _diagnoses(result, "DANGLING", "stub")
    assert len(result.runs) == 2
    left, right = result.runs[0][0], result.runs[1][0]
    assert left.p.ids == right.p.ids == ("p-line",)
    assert left.p.end_m == right.p.start_m == (0.004, 0)
    assert result.p.inventory.line_count == 2
    assert result.p.inventory.line_length_m == pytest.approx(0.0115)
    assert result.p.path_lengths.line_count == 1
    assert result.p.path_lengths.line_length_m == pytest.approx(0.010)


@needs_geometry
def test_ring_does_not_pick_shortest_route():
    raw = _board(lines=(
        _line("lead", "P", (0, 0), (2, 0)), _line("short", "P", (2, 0), (8, 0)),
        _line("a", "P", (2, 0), (2, -2)), _line("b", "P", (2, -2), (8, -2)),
        _line("c", "P", (8, -2), (8, 0)), _line("tail", "P", (8, 0), (10, 0)),
        _line("n", "N", (0, 0.5), (10, 0.5)),
    ))
    result = pair_routes(raw)
    (loop,) = [issue for issue in result.diagnostics.items if issue.code == "LOOP"]
    assert set(loop.primitive_ids) == {"a", "b", "c", "short"}
    assert not result.runs
    assert result.p.inventory.line_count == 6
    assert result.p.path_lengths is None


@needs_geometry
def test_isolated_selected_net_segment_blocks_without_counting_as_directed_route():
    raw = _board()
    result = pair_routes(replace(raw, lines=(*raw.lines, _line("stray", "N", (0, 3), (1, 3)))))
    assert _diagnoses(result, "DISCONNECTED", "stray")
    assert _diagnoses(result, "DANGLING", "stray")
    assert result.n.inventory.line_length_m == pytest.approx(0.011)
    assert result.n.path_lengths.line_length_m == pytest.approx(0.010)
    assert result.modelable_length_m == pytest.approx(0.010)
    assert not result.full_geometry_supported


@needs_geometry
def test_mid_trace_intersection_does_not_connect_different_nets():
    raw = _board()
    foreign = _line("other-net", "GND", (4, -1), (4, 0))
    result = pair_routes(replace(raw, lines=(*raw.lines, foreign)))
    assert result.full_geometry_supported
    assert result.p.pieces[0].primitive_id == "p-line"
    assert result.p.inventory.line_count == 1


@pytest.mark.parametrize("gap_mm,graph_connected", [(0.0005, True), (0.00101, False)])
@needs_geometry
def test_node_quantization_never_fills_a_projected_gap(gap_mm, graph_connected):
    raw = _board(lines=(
        _line("p-a", "P", (0, 0), (6, 0)), _line("p-b", "P", (6 + gap_mm, 0), (10, 0)),
        _line("n", "N", (0, 0.5), (10, 0.5)),
    ))
    result = pair_routes(raw)
    assert not result.full_geometry_supported
    assert bool(result.p.path_lengths) is graph_connected
    if graph_connected:
        assert len(result.runs) == 2
        assert _diagnoses(result, "PROJECTION_GAP", "p-a", "p-b")
        assert result.modelable_length_m == pytest.approx((10 - gap_mm) * 1e-3)
        assert result.runs[0][0].p.end_m[0] < result.runs[1][0].p.start_m[0]
    else:
        assert not result.runs
        assert _diagnoses(result, "DISCONNECTED", "p-b")


@needs_geometry
def test_quantization_does_not_chain_merge_two_distinct_candidates():
    raw = _board(lines=(
        _line("a", "P", (0, 0), (3, 0)),
        _line("b", "P", (3.0007, 0), (3.0007, -2)),
        _line("c", "P", (3.0014, 0), (10, 0)),
        _line("n", "N", (0, 0.5), (10, 0.5)),
    ))
    result = pair_routes(raw)
    assert _diagnoses(result, "AMBIGUOUS_JUNCTION", "a", "b", "c")
    assert not result.full_geometry_supported


@pytest.mark.parametrize("source_y,connected", [(0.080, True), (0.1005, False)])
@needs_geometry
def test_real_pad_copper_can_contact_trace_edge_but_pad_gap_never_snaps(source_y, connected):
    raw = _board()
    pad = replace(raw.pads[0], center=(9.7, -19.3),
                  copper=(_rect(0, source_y + 0.01, w=0.04, h=0.02),))
    result = pair_routes(replace(raw, pads=(pad, *raw.pads[1:])))
    assert result.full_geometry_supported is connected
    assert _diagnoses(result, "PAD_NOT_CONNECTED", pad.id) is not connected
    if connected:
        assert _only_segment(result).p.start_m == (0, 0)


@needs_geometry
def test_pad_center_inside_drill_void_does_not_connect_to_surrounding_copper():
    raw = _board()
    outer = _rect(5, 0, w=12, h=2)
    hole = _rect(5, 0, w=11, h=1)
    pad = replace(raw.pads[0], copper=(replace(outer, holes=(hole.outline,)),))
    result = pair_routes(replace(raw, pads=(pad, *raw.pads[1:])))
    assert _diagnoses(result, "PAD_NOT_CONNECTED", pad.id)
    assert not result.p.path_lengths
    assert not result.runs


@needs_geometry
def test_invalid_pad_outline_is_not_repaired_into_contact_evidence():
    raw = _board()
    outline = Polygon(((-0.5, -0.5), (0.5, 0.5), (0.5, -0.5), (-0.5, 0.5)))
    pad = replace(raw.pads[0], copper=(outline,))
    result = pair_routes(replace(raw, pads=(pad, *raw.pads[1:])))
    assert _diagnoses(result, "INVALID_PAD_COPPER", pad.id)
    assert not result.runs


@needs_geometry
def test_missing_pad_copper_blocks_even_with_coincident_center():
    raw = _board()
    pad = replace(raw.pads[0], copper=())
    result = pair_routes(replace(raw, pads=(pad, *raw.pads[1:])))
    assert _diagnoses(result, "MISSING_PAD_COPPER", pad.id)
    assert not result.p.path_lengths
    assert not result.runs
    assert result.modelable_length_m == 0


@needs_geometry
def test_pad_contact_must_be_on_its_captured_layer_and_net():
    raw = _board()
    pad = replace(raw.pads[0], layers=("bottom",))
    wrong_layer = pair_routes(replace(raw, pads=(pad, *raw.pads[1:])))
    wrong_net = pair_routes(replace(raw, pads=(replace(pad, net="N"), *raw.pads[1:])))
    assert _diagnoses(wrong_layer, "PAD_NOT_CONNECTED", pad.id)
    assert _diagnoses(wrong_net, "INVALID_ENDPOINT", pad.id)
    assert not wrong_layer.runs and not wrong_net.runs


@needs_geometry
def test_pad_touching_trace_interior_leaves_an_explicit_branch_not_an_implicit_truncation():
    raw = _board()
    pad = replace(raw.pads[0], center=(5, 0), copper=(_rect(5, 0),))
    result = pair_routes(replace(raw, pads=(pad, *raw.pads[1:])))
    assert _diagnoses(result, "BRANCH", pad.id, "p-line")
    assert _diagnoses(result, "DANGLING", "p-line")
    assert not result.full_geometry_supported
    assert 0 < result.p.path_lengths.line_length_m < result.p.inventory.line_length_m
    assert result.pair.p.from_pad == raw.selection.pair.p.from_pad


@needs_geometry
def test_pad_multiple_distinct_contacts_are_diagnostic_with_real_ids():
    raw = _board()
    pad = replace(raw.pads[0], copper=(_rect(0, 0.3, w=0.4, h=0.8),))
    spur = _line("spur", "P", (0, 0.6), (4, 0.6))
    result = pair_routes(replace(raw, pads=(pad, *raw.pads[1:]), lines=(*raw.lines, spur)))
    assert _diagnoses(result, "AMBIGUOUS_PAD_CONTACT", pad.id, "p-line", spur.id)
    assert not result.full_geometry_supported


@needs_geometry
def test_concave_pad_touching_the_same_trace_twice_blocks_the_pad_bypass():
    raw = _board()
    # The pad remains connected along y=0.2..0.3, outside the track copper
    # at y=-0.1..0.1, leaving two separate contacts around x=0 and x=4.
    copper = Polygon(((-0.2, -0.2), (0.2, -0.2), (0.2, 0.2), (3.8, 0.2),
                      (3.8, -0.2), (4.2, -0.2), (4.2, 0.3), (-0.2, 0.3)))
    pad = replace(raw.pads[0], copper=(copper,))
    result = pair_routes(replace(raw, pads=(pad, *raw.pads[1:])))
    assert _diagnoses(result, "AMBIGUOUS_PAD_CONTACT", pad.id, "p-line")
    assert _diagnoses(result, "LOOP", pad.id, "p-line")
    assert result.p.path_lengths is None
    assert not result.full_geometry_supported


@pytest.mark.parametrize(("hole_center_y", "hole_height", "separated"), [(0, 0.4, True), (0.07, 0.10, False)])
@needs_geometry
def test_pad_hole_only_splits_contacts_when_it_separates_the_actual_copper(hole_center_y, hole_height, separated):
    raw = _board()
    outline = _rect(2, 0, w=4.4, h=0.8)
    hole = _rect(2, hole_center_y, w=3.4, h=hole_height)
    pad = replace(raw.pads[0], copper=(replace(outline, holes=(hole.outline,)),))
    result = pair_routes(replace(raw, pads=(pad, *raw.pads[1:])))
    assert _diagnoses(result, "AMBIGUOUS_PAD_CONTACT", pad.id, "p-line") is separated
    assert result.full_geometry_supported is not separated


@needs_geometry
def test_two_disconnected_pad_contacts_can_share_their_longitudinal_projection():
    raw = _board()
    # Both fingers touch the round TX end, but the bridge connecting the
    # fingers lies entirely outside the trace capsule.
    copper = Polygon(((-0.4, -0.22), (0.24, -0.22), (0.24, -0.075), (-0.22, -0.075),
                      (-0.22, 0.075), (0.24, 0.075), (0.24, 0.22), (-0.4, 0.22)))
    pad = replace(raw.pads[0], copper=(copper,))
    result = pair_routes(replace(raw, pads=(pad, *raw.pads[1:])))
    assert _diagnoses(result, "AMBIGUOUS_PAD_CONTACT", pad.id, "p-line")
    assert not result.full_geometry_supported


@needs_geometry
def test_one_continuous_pad_contact_spanning_both_ends_is_not_two_contacts():
    raw = _board()
    pad = replace(raw.pads[0], copper=(_rect(5, 0, w=10.4, h=0.25),))
    result = pair_routes(replace(raw, pads=(pad, *raw.pads[1:])))
    assert _diagnoses(result, "PAD_SPANS_TRACE", pad.id, "p-line")
    assert not _diagnoses(result, "AMBIGUOUS_PAD_CONTACT", pad.id, "p-line")
    assert not result.full_geometry_supported


@pytest.mark.parametrize(("center", "connected"), [((-0.077, 0.06), True), ((-0.092, 0.092), False)])
@needs_geometry
def test_contact_at_track_tip_uses_round_copper_not_a_square_bound(center, connected):
    raw = _board()
    pad = replace(raw.pads[0], copper=(_rect(*center, w=0.006, h=0.006),))
    result = pair_routes(replace(raw, pads=(pad, *raw.pads[1:])))
    assert result.full_geometry_supported is connected
    assert _diagnoses(result, "PAD_NOT_CONNECTED", pad.id) is not connected


@needs_geometry
def test_pad_on_arc_chord_does_not_touch_the_actual_swept_arc():
    arc = RawArc("quarter", "P", "top", (2, 0), (0, 2), (0, 0), False, 0.2, False)
    raw = _board(p=(((1, 1), "top"), ((0, 2), "top")),
                 lines=(_line("n", "N", (0, 0.5), (10, 0.5)),), arcs=(arc,))
    result = pair_routes(raw)
    assert _diagnoses(result, "ARC", arc.id)
    assert _diagnoses(result, "PAD_NOT_CONNECTED", "tx-P")
    assert result.p.path_lengths is None
    assert result.p.inventory.arc_length_m == pytest.approx(math.pi * 1e-3)


@needs_geometry
def test_unpaired_projection_and_asymmetric_width_and_overlapping_copper_are_not_supported():
    raw = _board()
    n = raw.lines[1]
    unequal = pair_routes(replace(raw, lines=(raw.lines[0], replace(n, width=0.201))))
    assert _diagnoses(unequal, "ASYMMETRIC_WIDTH", "p-line", "n-line")
    assert not unequal.runs
    crossing_gap = pair_routes(_board(n=(((0, 0.2), "top"), ((10, 0.2), "top"))))
    assert _diagnoses(crossing_gap, "NONPOSITIVE_GAP", "p-line", "n-line")
    assert not crossing_gap.runs
    clipped = pair_routes(_board(n=(((2, 0.5), "top"), ((9, 0.5), "top"))))
    assert _diagnoses(clipped, "UNPAIRED", "p-line")
    assert not clipped.full_geometry_supported
    assert clipped.modelable_length_m == pytest.approx(0.007)
    segment = _only_segment(clipped)
    assert segment.p.start_m[0] == pytest.approx(0.002)
    assert segment.p.end_m[0] == pytest.approx(0.009)
    assert clipped.pair == raw.selection.pair


@needs_geometry
def test_swapping_n_ports_is_not_equivalent_to_reversing_raw_line_order():
    raw = _board()
    p, n = raw.selection.pair.p, raw.selection.pair.n
    raw = replace(raw, selection=Selection(Pair(p, PortLeg(n.net, n.to_pad, n.from_pad))))
    result = pair_routes(raw)
    assert _diagnoses(result, "OPPOSED_DIRECTION", "p-line", "n-line")
    assert not result.runs
    assert result.n.pieces[0].start_m[0] == pytest.approx(0.010)
    assert result.n.endpoint_ids == ("rx-N", "tx-N")


@needs_geometry
def test_relative_p_n_side_cannot_flip_between_projected_intervals():
    raw = _board(n=(((0, 0.5), "top"), ((10, -0.5), "top")),
                 lines=(
                     _line("p", "P", (0, 0), (10, 0)),
                     _line("n-first", "N", (0, 0.5), (5, 0.5)),
                     _line("n-cross", "N", (5, 0.5), (5, -0.5)),
                     _line("n-last", "N", (5, -0.5), (10, -0.5)),
                 ))
    result = pair_routes(raw)
    assert _diagnoses(result, "PAIR_SIDE_REVERSAL", "p", "n-first", "n-last")
    assert not result.full_geometry_supported
    assert [s.n.ids for run in result.runs for s in run] == [("n-first",), ("n-last",)]


@needs_geometry
def test_hard_line_corner_is_a_boundary_even_when_each_side_has_local_overlap():
    raw = _board(p=(((0, 0), "top"), ((5, 5), "top")),
                 n=(((0, 0.5), "top"), ((4.5, 5), "top")),
                 lines=(
                     _line("p-x", "P", (0, 0), (5, 0)), _line("p-y", "P", (5, 0), (5, 5)),
                     _line("n-x", "N", (0, 0.5), (4.5, 0.5)),
                     _line("n-y", "N", (4.5, 0.5), (4.5, 5)),
                 ))
    result = pair_routes(raw)
    assert _diagnoses(result, "BEND", "p-x", "p-y")
    assert len(result.runs) == 2
    assert not result.full_geometry_supported


@needs_geometry
def test_projection_does_not_choose_between_two_same_direction_passes():
    raw = _board(n=(((0, 0.5), "top"), ((10, 2.5), "top")),
                 lines=(
                     _line("p", "P", (0, 0), (10, 0)),
                     _line("n-first", "N", (0, 0.5), (10, 0.5)),
                     _line("n-rise1", "N", (10, 0.5), (10, 1.5)),
                     _line("n-return", "N", (10, 1.5), (0, 1.5)),
                     _line("n-rise2", "N", (0, 1.5), (0, 2.5)),
                     _line("n-second", "N", (0, 2.5), (10, 2.5)),
                 ))
    result = pair_routes(raw)
    assert _diagnoses(result, "AMBIGUOUS_PAIRING", "p", "n-first", "n-second")
    assert result.n.path_lengths is not None
    assert not result.runs


@needs_geometry
def test_capture_warning_is_not_plane_evidence_and_blocking_capture_stops_d03():
    raw = _board()
    warning = Diagnostic(Stage.CAPTURE, "UNKNOWN_PLANE", "/pours", "Provenance missing", False)
    coarse_only = pair_routes(replace(raw, diagnostics=Diagnostics((warning,))))
    assert coarse_only.full_geometry_supported
    assert _diagnoses(coarse_only, "UNKNOWN_PLANE")
    assert not hasattr(_only_segment(coarse_only), "plane")
    failed = pair_routes(replace(raw, diagnostics=Diagnostics((replace(warning, blocking=True),))))
    assert not failed.runs
    assert _diagnoses(failed, "CAPTURE_INCOMPLETE")


def test_import_and_failure_with_no_geometry_extra(monkeypatch):
    # Importing the D03 modules above did not require Shapely. Simulate absence
    # at the call site even when the locked optional extra is installed.
    monkeypatch.setitem(sys.modules, "shapely", None)
    result = reconstruct(_board())
    assert _diagnoses(result, "MISSING_GEOMETRY_EXTRA")
    assert result.diagnostics.blocking
