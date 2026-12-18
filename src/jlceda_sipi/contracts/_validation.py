"""Cross-field checks, separate from the v1 wire schema and from physical solvers."""

from collections.abc import Iterable
from math import dist, hypot, isclose, isfinite, ulp
from ntpath import isreserved

from .models import (
    CandidateStatus, Decision, DecisionStatus, Diagnostic, Diagnostics, Diff, DiffStatus,
    Limits, MeshPolicy, RawBoard, Response, Run, RunStatus, Section, SectionResult,
    SectionStatus, Selection, Setup, Snapshot, Stage,
)


# TDD 3.2 topology/coordinate tolerance, not the acceptance tolerances in G01.
POSITION_TOLERANCE_M = 1e-6


def pointer(path):
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in path)


class _Checks:
    def __init__(self):
        self.items = []

    def add(self, path, code, message, primitive_ids=()):
        self.items.append(Diagnostic(Stage.BUSINESS, code, pointer(path), message,
                                     primitive_ids=primitive_ids))

    def nonempty(self, path, values):
        if not values:
            self.add(path, "EMPTY", "At least one item is required")

    def unique(self, path, values, field=None):
        seen = set()
        for i, item in enumerate(values):
            value = getattr(item, field) if field else item
            if value in seen:
                at = (*path, i, field) if field else (*path, i)
                self.add(at, "DUPLICATE_ID" if isinstance(value, str) else "DUPLICATE_VALUE",
                         f"Repeated value: {value}")
            seen.add(value)
        return seen


def _pair(pair, c, path):
    if pair.p.net == pair.n.net:
        c.add((*path, "n", "net"), "SAME_NET", "P and N must be on distinct nets")
    seen = set()
    for side in ("p", "n"):
        leg = getattr(pair, side)
        for field in ("from_pad", "to_pad"):
            pad = getattr(leg, field)
            if pad in seen:
                c.add((*path, side, field), "SHARED_ENDPOINT", "The four endpoint pads must be distinct")
            seen.add(pad)


def _selection(value, c, path):
    _pair(value.pair, c, (*path, "pair"))


def _raw(value, c, path):
    _selection(value.selection, c, (*path, "selection"))
    if value.kind == "jlceda-cli":
        for field in ("editor_version", "input_sha256"):
            if getattr(value, field) is None:
                c.add((*path, field), "MISSING_PROVENANCE", "Real captures require this provenance")
    c.nonempty((*path, "layers"), value.layers)
    c.unique((*path, "layers"), value.layers, "id")
    copper = {layer.id for layer in value.layers if layer.kind == "copper"}
    pads_by_endpoint = {}
    for pad in value.pads:
        pads_by_endpoint.setdefault(pad.endpoint, []).append(pad)
    for side in ("p", "n"):
        leg = getattr(value.selection.pair, side)
        for field in ("from_pad", "to_pad"):
            pads = pads_by_endpoint.get(getattr(leg, field), [])
            if len(pads) != 1 or pads[0].net != leg.net:
                c.add((*path, "selection", "pair", side, field), "INVALID_ENDPOINT",
                      "Expected exactly one captured pad on the selected net")
    ids = set()
    for group in ("pads", "lines", "arcs", "vias", "pours"):
        for i, primitive in enumerate(getattr(value, group)):
            at = (*path, group, i)
            if primitive.id in ids:
                c.add((*at, "id"), "DUPLICATE_ID", f"Repeated primitive: {primitive.id}", (primitive.id,))
            ids.add(primitive.id)
            if group == "pads":
                c.unique((*at, "layers"), primitive.layers)
                layer_fields = [(("layers", j), layer) for j, layer in enumerate(primitive.layers)]
            elif group == "vias":
                layer_fields = [
                    (("start_layer",), primitive.start_layer), (("end_layer",), primitive.end_layer),
                ]
                if primitive.start_layer == primitive.end_layer:
                    c.add((*at, "end_layer"), "ILLEGAL_LAYER", "A via must span distinct copper layers")
                if primitive.drill > primitive.diameter:
                    c.add((*at, "drill"), "DRILL_EXCEEDS_PAD", "Drill exceeds the via copper diameter")
            else:
                layer_fields = [(("layer",), primitive.layer)]
            for field_path, layer in layer_fields:
                if layer not in copper:
                    c.add((*at, *field_path), "ILLEGAL_LAYER", f"Unknown copper layer: {layer}", (primitive.id,))
    if value.diagnostics.blocking:
        c.add((*path, "diagnostics"), "CAPTURE_INCOMPLETE", "Capture contains blocking diagnostics")


def validate_normalization_dk(raw: RawBoard, *, layer_indices: Iterable[int]) -> Diagnostics:
    """Validate Dk only for layers selected for normalization.

    Indices address the validated RawBoard's layer list. Copper has no
    dielectric Dk requirement; unselected layers do not block a local section.
    An index outside that list is a caller error.
    """
    items = []
    for i in sorted(set(layer_indices)):
        if not 0 <= i < len(raw.layers):
            raise IndexError(f"Raw layer index out of range: {i}")
        layer = raw.layers[i]
        if layer.kind != "dielectric":
            continue
        er = layer.er
        if er is None or er == 0:
            code, message = "MISSING_DK", f"No usable Dk for dielectric layer {layer.id}"
        elif not isfinite(er) or er < 1:
            code, message = "INVALID_DK", f"Dielectric layer {layer.id} requires a finite Dk of at least 1"
        else:
            continue
        items.append(Diagnostic(Stage.NORMALIZE, code, pointer(("layers", i, "er")), message,
                                hint="Supply a valid Dk with material provenance"))
    return Diagnostics(tuple(items))


def _stack(value, c, path):
    # Snapshot v1 allows an unqualified layer or a layer reference of the form "L2:GND".
    lower, _, lower_net = value.lower_plane.partition(":")
    signal = value.signal.partition(":")[0]
    if not signal.strip():
        c.add((*path, "signal"), "ILLEGAL_LAYER", "Expected a nonempty signal layer")
    if not lower.strip() or lower == signal:
        c.add((*path, "lower_plane"), "ILLEGAL_LAYER", "Lower plane needs a distinct nonempty layer")
    if value.upper_plane is not None:
        upper, _, upper_net = value.upper_plane.partition(":")
        if not upper.strip() or upper in (lower, signal):
            c.add((*path, "upper_plane"), "ILLEGAL_LAYER", "Upper plane must be a third copper layer")
        elif lower_net and upper_net and lower_net != upper_net:
            c.add((*path, "upper_plane"), "PLANE_NET_MISMATCH", "Reference planes use different nets")


def _direction(trace):
    x, y = (end - start for start, end in zip(trace.start_m, trace.end_m, strict=True))
    length = hypot(x, y)
    return (x / length, y / length) if isfinite(length) and length > 0 else None


def _segment_geometry(segment, c, at):
    p, n = _direction(segment.p), _direction(segment.n)
    for side, direction in (("p", p), ("n", n)):
        if direction is None:
            c.add((*at, side, "end_mm"), "INVALID_LENGTH", "Segment must have positive finite length")
    if p is None or n is None:
        return
    if p[0] * n[0] + p[1] * n[1] <= 0:
        c.add((*at, "n", "end_mm"), "LEG_DIRECTION", "P and N must both point from TX to RX")
        return
    offsets = []
    for field in ("start", "end"):
        p_xy, n_xy = (getattr(leg, field + "_m") for leg in (segment.p, segment.n))
        dx, dy = n_xy[0] - p_xy[0], n_xy[1] - p_xy[1]
        along, across = p[0] * dx + p[1] * dy, p[0] * dy - p[1] * dx
        if not isfinite(along) or abs(along) > POSITION_TOLERANCE_M:
            c.add((*at, "n", field + "_mm"), "UNALIGNED_LEGS", "P and N endpoints must align by projection")
        offsets.append(across)
    if (any(not isfinite(o) or abs(o) <= segment.width_m or
            abs(abs(o) - segment.width_m - segment.gap_m) > POSITION_TOLERANCE_M for o in offsets)
            or (offsets[0] > 0) != (offsets[1] > 0)):
        c.add((*at, "gap_mm"), "GAP_MISMATCH", "Legs must keep the declared positive edge-to-edge gap")
        return None
    return offsets[0] > 0


def _snapshot(value, c, path):
    _pair(value.pair, c, (*path, "pair"))
    _stack(value.stack, c, (*path, "stack"))
    if value.source.input_sha256 is not None and len(value.source.input_sha256) != 64:
        c.add((*path, "source", "input_sha256"), "INVALID_DIGEST", "Expected exactly 64 lowercase hex digits")
    c.unique((*path, "segments"), value.segments, "id")
    sides = {}
    previous = None
    pair_side = None
    for i, segment in enumerate(value.segments):
        at = (*path, "segments", i)
        side = _segment_geometry(segment, c, at)
        if pair_side is None:
            pair_side = side
        elif side is not None and side != pair_side:
            c.add((*at, "n", "end_mm"), "PAIR_SIDE_REVERSAL",
                  "The directed path reverses the P/N side; reselect a continuous route",
                  segment.p.ids + segment.n.ids)
        for side in ("p", "n"):
            trace = getattr(segment, side)
            if previous is not None and dist(getattr(previous, side).end_m, trace.start_m) > POSITION_TOLERANCE_M:
                c.add((*at, side, "start_mm"), "DISCONTINUITY", "Segments must be in contiguous TX-to-RX order")
            for j, primitive_id in enumerate(trace.ids):
                if sides.setdefault(primitive_id, side) != side:
                    c.add((*at, side, "ids", j), "SHARED_PRIMITIVE",
                          "A primitive cannot belong to both P and N", (primitive_id,))
        if segment.plane in ("unknown", "gap"):
            c.add((*at, "plane"), "REFERENCE_NOT_CONTINUOUS", "Missing or discontinuous reference plane",
                  segment.p.ids + segment.n.ids)
        previous = segment
    for i, issue in enumerate(value.issues):
        c.add((*path, "issues", i, "code"), "INCOMPLETE_COVERAGE", issue.message, issue.primitive_ids)


def _section(value, c, path):
    required, forbidden = ("upper_m", "coat_m") if value.kind == "stripline" else ("coat_m", "upper_m")
    if getattr(value, required) is None:
        c.add((*path, required), "MISSING_FIELD", f"Required for {value.kind}")
    if getattr(value, forbidden) is not None:
        c.add((*path, forbidden), "ILLEGAL_FIELD", f"Not allowed for {value.kind}")


def _mesh(value, c, path):
    if not 1 <= value.max_expansion_ratio <= 1.25:
        c.add((*path, "max_expansion_ratio"), "MESH_RATIO", "Neighbor expansion ratio must be in [1, 1.25]")


_REFINEMENT_METRICS = ("zdiff_ohm", "delay_s_per_m")


def _index_mesh_levels(levels, c, path):
    indexed = {}
    for i, row in enumerate(levels):
        indexed.setdefault((row.boundary, row.level), []).append((i, row))
    for (boundary, level), entries in indexed.items():
        if len(entries) > 1:
            for i, _ in entries:
                c.add((*path, i, "level"), "DUPLICATE_MESH_LEVEL",
                      f"Mesh level {level} occurs more than once for boundary {boundary}")
    return indexed


def _check_mesh_budget(indexed, mesh, c, path):
    # Expanded-boundary runs have the same per-run DOF cap, but are not
    # additional base refinements.
    base_count = sum(boundary == "base" for boundary, _ in indexed)
    if base_count > mesh.max_levels:
        c.add(path, "LEVEL_BUDGET_EXCEEDED",
              f"Recorded {base_count} distinct base levels; mesh.max_levels is {mesh.max_levels}")
    for entries in indexed.values():
        for i, row in entries:
            if row.dof > mesh.max_dof:
                c.add((*path, i, "dof"), "DOF_BUDGET_EXCEEDED",
                      f"Recorded {row.dof} degrees of freedom; mesh.max_dof is {mesh.max_dof}")


def _check_refinement(indexed, mesh, c, path):
    # Level numbers establish refinement order. List positions locate errors.
    base = [entries for (boundary, _), entries in sorted(indexed.items()) if boundary == "base"]
    if len(base) < 2:
        c.add(path, "MISSING_REFINEMENT", "A converged result needs at least two base levels")
    if any(len(entries) > 1 for entries in base):
        return None  # Never pick a winner among ambiguous base records.
    final = [entries[0] for entries in base[-2:]]
    for i, row in final:
        for name in ("residual", *_REFINEMENT_METRICS):
            if getattr(row, name) is None:
                c.add((*path, i, name), "MISSING_FIELD", "Record the convergence evidence for this level")
        if row.residual is not None and row.residual > mesh.residual_tolerance:
            c.add((*path, i, "residual"), "RESIDUAL_OUT_OF_POLICY", "Residual exceeds the declared mesh tolerance")
    if len(final) != 2:
        return None
    (_, coarse), (fine_index, fine) = final
    if fine.min_step_m >= coarse.min_step_m:
        c.add((*path, fine_index, "min_step_m"), "MESH_NOT_REFINED",
              "Finest base level must have a smaller minimum cell step")
    if fine.dof <= coarse.dof:
        c.add((*path, fine_index, "dof"), "MESH_NOT_REFINED",
              "Finest base level must have more degrees of freedom")
    for name in _REFINEMENT_METRICS:
        older, newer = getattr(coarse, name), getattr(fine, name)
        if older is not None and newer is not None and abs(newer - older) / newer > mesh.refinement_rtol:
            c.add((*path, fine_index, name), "REFINEMENT_OUT_OF_POLICY",
                  "Last two mesh levels differ more than the declared relative tolerance")
    return fine


def _section_result(value, c, path):
    _section(value.section, c, (*path, "section"))
    _mesh(value.mesh, c, (*path, "mesh"))
    levels_path = (*path, "levels")
    indexed = _index_mesh_levels(value.levels, c, levels_path)
    if value.status == SectionStatus.CONVERGED:
        _check_mesh_budget(indexed, value.mesh, c, levels_path)
        fine = _check_refinement(indexed, value.mesh, c, levels_path)
        if value.values is None:
            c.add((*path, "values"), "MISSING_FIELD", "A converged result needs final values")
        elif fine is not None:
            for name in _REFINEMENT_METRICS:
                recorded = getattr(fine, name)
                if recorded is not None and getattr(value.values, name) != recorded:
                    c.add((*path, "values", name), "FINAL_VALUE_MISMATCH",
                          f"Must equal the recorded {name} of finest base level {fine.level}")
        if value.diagnostics.blocking:
            c.add((*path, "status"), "BLOCKED_SUCCESS", "Blocking diagnostics forbid CONVERGED")
        c.nonempty((*path, "assumptions"), value.assumptions)
    else:
        if value.values is not None:
            c.add((*path, "values"), "UNQUALIFIED_RESULT", "Keep provisional values in mesh history only")
        if not value.diagnostics.blocking:
            c.add((*path, "diagnostics"), "MISSING_FAILURE_EVIDENCE", "Explain why the result is not converged")


def _setup(value, c, path):
    _selection(value.selection, c, (*path, "selection"))
    if value.frequency.stop_hz < value.frequency.start_hz:
        c.add((*path, "frequency", "stop_hz"), "REVERSED_BAND", "Stop frequency precedes start")


def _limits(value, c, path):
    for name in ("segment_ids", "width_nm", "gap_nm"):
        values = getattr(value, name)
        c.nonempty((*path, name), values)
        c.unique((*path, name), values)
    for dimension in ("width", "gap"):
        minimum, maximum = f"min_{dimension}_nm", f"max_{dimension}_nm"
        if getattr(value, maximum) < getattr(value, minimum):
            c.add((*path, maximum), "REVERSED_LIMIT", "Maximum precedes minimum")
    if value.band is not None and value.band.stop_hz < value.band.start_hz:
        c.add((*path, "band", "stop_hz"), "REVERSED_BAND", "Stop frequency precedes start")


def _axis(axis, c, path):
    c.nonempty(path, axis)
    for i in range(1, len(axis)):
        if axis[i] <= axis[i - 1]:
            c.add((*path, i), "UNORDERED_AXIS", "Axis samples must be strictly increasing")


def _align_series(block, axis_name, columns, c, path):
    axis = getattr(block, axis_name)
    _axis(axis, c, (*path, axis_name))
    for name in columns:
        if len(getattr(block, name)) != len(axis):
            c.add((*path, name), "SHAPE_MISMATCH", f"Expected {len(axis)} samples to match {axis_name}")


def _response(value, c, path):
    f_at = (*path, "frequency")
    f = value.frequency
    _align_series(f, "frequency_hz", ("sdd11", "sdd21", "load_over_open", "gamma_in",
                                     "insertion_loss_db", "return_loss_db", "infinite_return_loss"), c, f_at)
    for i, (s11, db, inf) in enumerate(zip(f.sdd11, f.return_loss_db, f.infinite_return_loss)):
        if inf != (s11 == 0) or (db is None) != inf:
            c.add((*f_at, "infinite_return_loss", i), "RETURN_LOSS_ENCODING",
                  "Only exact zero SDD11 has a null return loss and a true infinity flag")
    if (value.tdr is not None or value.eye is not None) and value.timebase is None:
        c.add((*path, "timebase"), "MISSING_FIELD", "Time-domain results need an independent FFT grid")
    if value.tdr is not None:
        at = (*path, "tdr")
        _align_series(value.tdr, "time_s", ("rho", "impedance_ohm"), c, at)
        for i, window in enumerate(value.tdr.windows):
            if window.end_s < window.start_s:
                c.add((*at, "windows", i, "end_s"), "REVERSED_WINDOW", "Window ends before its start")
    if value.eye is not None:
        at = (*path, "eye")
        _axis(value.eye.phase_s, c, (*at, "phase_s"))
        c.nonempty((*at, "traces_v"), value.eye.traces_v)
        for i, trace in enumerate(value.eye.traces_v):
            if len(trace) != len(value.eye.phase_s):
                c.add((*at, "traces_v", i), "SHAPE_MISMATCH", "An eye trace must match the phase axis")


def _decision(value, c, path):
    at = (*path, "candidates")
    seen = set()
    for i, candidate in enumerate(value.candidates):
        dimensions = candidate.width_nm, candidate.gap_nm
        if dimensions in seen:
            c.add((*at, i), "DUPLICATE_CANDIDATE", "Repeated width/gap combination")
        seen.add(dimensions)
        if candidate.status == CandidateStatus.FEASIBLE:
            if candidate.score is None:
                c.add((*at, i, "score"), "MISSING_FIELD", "Feasible candidates require a score")
        else:
            c.nonempty((*at, i, "reasons"), candidate.reasons)
            if candidate.score is not None:
                c.add((*at, i, "score"), "UNQUALIFIED_RESULT", "Only feasible candidates can be ranked")
    index = value.preferred_index
    if value.status == DecisionStatus.CHANGE:
        if index is None or not (0 <= index < len(value.candidates)) or value.candidates[index].status != CandidateStatus.FEASIBLE:
            c.add((*path, "preferred_index"), "INVALID_RECOMMENDATION", "CHANGE must point to a feasible candidate")
        if not value.complete:
            c.add((*path, "complete"), "TRUNCATED_SEARCH", "Do not recommend from a truncated enumeration")
    elif index is not None:
        c.add((*path, "preferred_index"), "INVALID_RECOMMENDATION", "Only CHANGE may recommend a candidate")
    if value.status == DecisionStatus.INFEASIBLE and (
        not value.complete or not value.candidates or
        any(item.status != CandidateStatus.REJECTED for item in value.candidates)
    ):
        c.add((*path, "status"), "UNPROVEN_INFEASIBLE", "INFEASIBLE requires full evaluation with all candidates rejected")
    if value.status != DecisionStatus.INSUFFICIENT and value.diagnostics.blocking:
        c.add((*path, "status"), "BLOCKED_SUCCESS", "Blocking diagnostics require INSUFFICIENT")
    if value.status == DecisionStatus.INSUFFICIENT and not value.diagnostics.blocking:
        c.add((*path, "diagnostics"), "MISSING_FAILURE_EVIDENCE", "Explain the evidence gap")


def _diff(value, c, path):
    evidence = (value.before, value.prediction, value.after)
    seen = {value.before.id}
    for name, ref in zip(("prediction", "after"), evidence[1:], strict=True):
        if ref.id in seen:
            c.add((*path, name, "id"), "DUPLICATE_ID", "Baseline, prediction and actual are distinct runs")
        seen.add(ref.id)
        if ref.comparison_key != value.before.comparison_key and value.status != DiffStatus.INCOMPARABLE:
            c.add((*path, name, "comparison_key"), "INCOMPARABLE", "Comparison keys must agree")
    if value.status == DiffStatus.INCOMPARABLE:
        if not value.diagnostics.blocking:
            c.add((*path, "diagnostics"), "MISSING_FAILURE_EVIDENCE", "Explain why the runs cannot be compared")
    else:
        c.nonempty((*path, "matches"), value.matches)
        if value.diagnostics.blocking:
            c.add((*path, "status"), "BLOCKED_SUCCESS", "Blocking diagnostics forbid direct comparison")
        for name in ("baseline_worst_rel_error", "predicted_worst_rel_error", "actual_worst_rel_error"):
            if getattr(value, name) is None:
                c.add((*path, name), "MISSING_FIELD", "Comparable runs require all three metrics")
        if value.baseline_worst_rel_error == 0 and value.improvement_unavailable_reason is None:
            c.add((*path, "improvement_unavailable_reason"), "MISSING_FIELD", "Explain the zero baseline")
    for i, match in enumerate(value.matches):
        for field in ("before_ids", "after_ids"):
            c.nonempty((*path, "matches", i, field), getattr(match, field))
            c.unique((*path, "matches", i, field), getattr(match, field))
    for role in ("predicted", "actual"):
        name = f"{role}_improvement_frac"
        baseline = value.baseline_worst_rel_error
        observed = getattr(value, f"{role}_worst_rel_error")
        improvement = getattr(value, name)
        defined = value.status != DiffStatus.INCOMPARABLE and baseline is not None and baseline > 0
        if improvement is not None and not defined:
            c.add((*path, name), "UNDEFINED_IMPROVEMENT", "No improvement rate for incomparable or zero/missing baseline")
        elif improvement is None and defined:
            c.add((*path, name), "MISSING_FIELD", "Report the improvement when the baseline is nonzero")
        elif defined and observed is not None:
            expected = (baseline - observed) / baseline
            rounding_tol = 8 * ulp(1.0)
            if not isclose(improvement, expected, rel_tol=rounding_tol, abs_tol=rounding_tol):
                c.add((*path, name), "IMPROVEMENT_MISMATCH",
                      "Improvement must equal (baseline worst error − new worst error) / baseline worst error")


def _run(value, c, path):
    seen = set()
    for i, artifact in enumerate(value.artifacts):
        at = (*path, "artifacts", i, "path")
        rel = artifact.path
        if "\\" in rel or any(part in ("", ".", "..") or isreserved(part) for part in rel.split("/")):
            c.add(at, "UNSAFE_PATH", "Use a run-relative POSIX path without traversal")
        if rel.casefold() in seen:
            c.add(at, "DUPLICATE_ID", "Artifact path is repeated")
        seen.add(rel.casefold())
    if value.selection is not None:
        _selection(value.selection, c, (*path, "selection"))
    c.unique((*path, "parents"), value.parents, "id")
    for i, parent in enumerate(value.parents):
        if parent.id == value.id:
            c.add((*path, "parents", i, "id"), "SELF_REFERENCE", "A run cannot be its own parent")
    if value.status == RunStatus.COMPLETE:
        c.nonempty((*path, "artifacts"), value.artifacts)
        for name in ("comparison_key", "selection"):
            if getattr(value, name) is None:
                c.add((*path, name), "MISSING_FIELD", "Completed runs need comparison conditions")
        if value.diagnostics.blocking:
            c.add((*path, "status"), "BLOCKED_SUCCESS", "Blocking diagnostics forbid COMPLETE")
    elif not value.diagnostics.blocking:
        c.add((*path, "diagnostics"), "MISSING_FAILURE_EVIDENCE", "Explain why the run is not complete")
    if value.decision is not None:
        _decision(value.decision, c, (*path, "decision"))
        if value.status != RunStatus.COMPLETE and value.decision.status != DecisionStatus.INSUFFICIENT:
            c.add((*path, "decision", "status"), "BLOCKED_SUCCESS", "An incomplete run cannot give a conclusive decision")


_RULES = {
    RawBoard: _raw, Selection: _selection, Snapshot: _snapshot, Section: _section,
    MeshPolicy: _mesh, SectionResult: _section_result, Setup: _setup, Limits: _limits,
    Response: _response, Decision: _decision, Diff: _diff, Run: _run,
}


def validate_business(record: object) -> Diagnostics:
    """Check relationships and readiness on a structurally valid domain object."""
    checks = _Checks()
    if type(record) in _RULES:
        _RULES[type(record)](record, checks, ())
    elif type(record) is not Diagnostics:
        raise TypeError(f"Not a registered v1 document: {type(record).__name__}")
    return Diagnostics(tuple(checks.items))
