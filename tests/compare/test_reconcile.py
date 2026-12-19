"""R01 from saved manifests through rewrite alignment; no real editor is used."""

from dataclasses import replace
from json import dumps as json_dumps

import pytest

from jlceda_sipi.compare import comparison_key, reconcile
from jlceda_sipi.contracts import (
    BandLimit, CandidateStatus, ContractError, Decision, DecisionStatus, Diagnostic, Diagnostics,
    Diff, DiffStatus, SectionStatus, SegmentMatch, Stage, dumps, loads, validate_business,
)
from jlceda_sipi.field import solve
from jlceda_sipi.field.cache import SectionCache
from jlceda_sipi.optimize import DEFAULT_MESH_POLICY, search_with_evidence


def _run(fixture, before, plan, after, *, expected_key=None):
    key = expected_key or fixture.key(before)
    a, b = fixture.role("original-role", before, key), fixture.role("actual-role", after, key)
    result = reconcile(a, plan, b, normalize=fixture.normalize_synthetic_test_double)
    assert not validate_business(result).blocking
    assert loads(Diff, dumps(result)) == result
    return result


def _triple(fixture, actual_snapshot, *, base_snapshot=None, actual_options=None):
    before = fixture.publish_analysis("before", base_snapshot or fixture.base)
    key = fixture.key(before)
    plan = fixture.plan(before, key)
    actual = fixture.publish_analysis("actual", actual_snapshot, **(actual_options or {}))
    return _run(fixture, before, plan, actual, expected_key=key)


def _blocked(value, code):
    assert value.status == DiffStatus.INCOMPARABLE
    assert code in {issue.code for issue in value.diagnostics.items if issue.blocking}
    assert value.actual_improvement_frac is value.predicted_improvement_frac is None
    assert value.baseline_worst_rel_error is value.predicted_worst_rel_error is value.actual_worst_rel_error is None


def _actual(fixture, width=127_000):
    return fixture.revision(fixture.set_neck_width(fixture.base, width), "B1")


def test_live_shaped_synthetic_manifest_chain_exact_plan_and_split(synthetic_k04):
    f = synthetic_k04
    before = f.publish_analysis("before", f.base)
    key = f.key(before)
    prediction = f.plan(before, key)
    after = _actual(f)
    head, neck, tail = after.segments
    after = replace(after, segments=(
        f.new_cut(head, "new-in", 0, 20), f.new_cut(neck, "new-a", 20, 23),
        f.new_cut(neck, "new-b", 23, 30), f.new_cut(tail, "new-out", 30, 60),
    ))
    actual = f.publish_analysis("actual", after)
    assert f.key(actual, baseline=f.base) == key
    assert before.analysis.ref.comparison_key != actual.analysis.ref.comparison_key != key
    diff = _run(f, before, prediction, actual)
    assert diff.status == DiffStatus.COMPARABLE
    assert diff.matches == (
        SegmentMatch(("in",), ("new-in",)),
        SegmentMatch(("neck",), ("new-a", "new-b")),
        SegmentMatch(("out",), ("new-out",)),
    )
    assert diff.baseline_worst_rel_error == pytest.approx(0.2)
    assert diff.predicted_worst_rel_error == diff.actual_worst_rel_error == 0
    assert diff.predicted_improvement_frac == diff.actual_improvement_frac == 1
    assert before.analysis.ref.id not in (diff.before.id, diff.prediction.id, diff.after.id)
    assert len({diff.before.manifest_sha256, diff.prediction.manifest_sha256, diff.after.manifest_sha256}) == 3


@pytest.mark.parametrize("cuts,expected", [((20, 30), ("new-0",)), ((20, 26, 30), ("new-0", "new-1"))])
def test_merge_and_many_to_many_recut(synthetic_k04, cuts, expected):
    f = synthetic_k04
    h, m, t = f.base.segments
    f.base = replace(f.base, segments=(h, f.new_cut(m, "neck-a", 20, 25), f.new_cut(m, "neck-b", 25, 30), t))
    f.limits = replace(f.limits, segment_ids=("neck-a", "neck-b"))
    actual = _actual(f)
    actual = replace(actual, segments=(h, *(
        f.new_cut(actual.segments[1], f"new-{i}", a, b)
        for i, (a, b) in enumerate(zip(cuts, cuts[1:]))
    ), t))
    value = _triple(f, actual)
    assert value.status == DiffStatus.COMPARABLE
    assert value.matches[1] == SegmentMatch(("neck-a", "neck-b"), expected)


def test_translated_diagonal_route_keeps_position_overlap_and_pn(synthetic_k04):
    f = synthetic_k04

    def point(p):
        x, y = p
        return 0.12 + 0.6 * x - 0.8 * y, -0.03 + 0.8 * x + 0.6 * y

    def trace(t):
        return replace(t, start_m=point(t.start_m), end_m=point(t.end_m))

    def transform(s):
        return replace(s, segments=tuple(replace(seg, p=trace(seg.p), n=trace(seg.n)) for seg in s.segments))

    original = f.base
    after = _actual(f)
    h, m, t = after.segments
    split = (h, f.new_cut(m, "new-a", 20, 27), f.new_cut(m, "new-b", 27, 30), t)
    value = _triple(f, transform(replace(after, segments=split)), base_snapshot=transform(original))
    assert value.status == DiffStatus.COMPARABLE, value.diagnostics
    assert value.matches[1] == SegmentMatch(("neck",), ("new-a", "new-b"))


@pytest.mark.parametrize("width,expected_gain", [(100_000, 0.5), (125_000, -0.5)])
def test_wrong_dimensions_retain_distinct_actual_gain(synthetic_k04, width, expected_gain):
    f = synthetic_k04
    observed = _actual(f, width)
    value = _triple(f, observed)
    assert value.status == DiffStatus.PLAN_MISMATCH
    assert value.predicted_improvement_frac == 1
    assert value.actual_improvement_frac == pytest.approx(expected_gain)
    assert [(d.path, d.blocking) for d in value.diagnostics.items] == [
        ("/after/segments/1/width_mm", False), ("/after/segments/1/gap_mm", False),
    ]
    assert value.diagnostics.items[0].primitive_ids == ("P2", "N2")


def test_merged_wrong_interval_maps_both_original_sizes_and_reports_only_changed_cells(synthetic_k04):
    f = synthetic_k04
    h, m, t = f.base.segments
    f.base = replace(f.base, segments=(h, f.new_cut(m, "neck-a", 20, 25), f.new_cut(m, "neck-b", 25, 30), t))
    f.limits = replace(f.limits, segment_ids=("neck-a", "neck-b"))
    actual = _actual(f, 100_000)
    a = f.new_cut(actual.segments[1], "merged", 20, 30)
    value = _triple(f, replace(actual, segments=(h, a, t)))
    assert value.status == DiffStatus.PLAN_MISMATCH
    assert value.matches[1] == SegmentMatch(("neck-a", "neck-b"), ("merged",))
    assert len(value.diagnostics.items) == 4
    assert "20–25 mm" in value.diagnostics.items[0].message
    assert "25–30 mm" in value.diagnostics.items[2].message


def test_zero_baseline_and_keep_never_divide(synthetic_k04):
    f = synthetic_k04
    f.base = f.set_neck_width(f.base, 127_000)
    before = f.publish_analysis("before", f.base)
    prediction = f.plan(before, f.key(before), predicted=f.base, decision=Decision(DecisionStatus.KEEP, (), False))
    actual = f.publish_analysis("actual", _actual(f, 100_000))
    value = _run(f, before, prediction, actual)
    assert value.status == DiffStatus.PLAN_MISMATCH
    assert value.baseline_worst_rel_error == 0
    assert value.predicted_worst_rel_error == 0
    assert value.actual_worst_rel_error == pytest.approx(0.1)
    assert value.actual_improvement_frac is value.predicted_improvement_frac is None
    assert "zero" in value.improvement_unavailable_reason


def test_keep_status_still_requires_legal_process_size(synthetic_k04):
    f = synthetic_k04
    f.base = f.set_neck_width(f.base, 127_000)
    f.limits = replace(f.limits, max_total_width_nm=380_000)
    before = f.publish_analysis("before", f.base)
    key = f.key(before)
    plan = f.plan(before, key, predicted=f.base, decision=Decision(DecisionStatus.KEEP, (), False))
    actual = f.publish_analysis("actual", _actual(f, 100_000))
    _blocked(_run(f, before, plan, actual, expected_key=key), "KEEP_PROCESS_MISMATCH")


@pytest.mark.parametrize("change", ["stimulus", "termination", "model", "sampling", "comparison-algorithm",
                                    "mesh", "raw-material", "stack", "plane", "signal-layer"])
def test_electrical_and_source_conditions_are_semantic_not_only_a_claimed_key(synthetic_k04, change):
    f = synthetic_k04
    snap = _actual(f)
    setup, args, code = f.setup, {}, "SETUP_CHANGED"
    if change == "stimulus":
        setup = replace(setup, stimulus=replace(setup.stimulus, seed=126))
    elif change == "termination":
        setup = replace(setup, load_ohm=90)
    elif change == "sampling":
        setup = replace(setup, sampling=replace(setup.sampling, samples_per_ui=256))
    elif change == "model":
        setup = replace(setup, model=replace(setup.model, version="changed"))
        code = "UNSUPPORTED_CHANNEL_MODEL"
    elif change == "comparison-algorithm":
        args["condition_mutation"] = lambda x: x["algorithms"].update(channel="not-the-original")
        code = "ANALYSIS_SETTINGS_CHANGED"
    elif change == "mesh":
        args["mesh"] = replace(DEFAULT_MESH_POLICY, max_dof=99_000)
        code = "ANALYSIS_SETTINGS_CHANGED"
    elif change == "raw-material":
        args["raw_mutation"] = lambda raw: replace(raw, layers=(
            raw.layers[0], replace(raw.layers[1], df=0.01), raw.layers[2],
        ))
        code = "BOARD_CONDITIONS_CHANGED"
    elif change == "stack":
        snap = replace(snap, stack=replace(snap.stack, er=3.7))
        code = "BOARD_CONDITIONS_CHANGED"
    elif change == "plane":
        a, b, c = snap.segments
        snap = replace(snap, segments=(a, replace(b, plane="user-confirmed", evidence="Different assumption"), c))
        code = "REFERENCE_EVIDENCE_CHANGED"
    else:
        snap = replace(snap, stack=replace(snap.stack, signal="L3"))
        code = "SIGNAL_LAYER_CHANGED"
    _blocked(_triple(f, snap, actual_options={"setup": setup, **args}), code)


def test_recomputed_keys_cover_criteria_and_actual_edit_does_not_change_key(synthetic_k04):
    f = synthetic_k04
    before = f.publish_analysis("before", f.base)
    after = f.publish_analysis("actual", _actual(f, 100_000))
    k = f.key(before)
    assert k == f.key(after, baseline=f.base)
    for limits in (
        replace(f.limits, target_ohm=99),
        replace(f.limits, max_total_width_nm=380_000),
        replace(f.limits, move_centerlines=True),
        replace(f.limits, max_impedance_rel_error=0.09),
    ):
        assert f.key(before, limits=limits) != k
    fake = "a" * 64
    _blocked(_run(f, before, f.plan(before, fake), after, expected_key=fake), "COMPARISON_KEY_MISMATCH")


def test_rate_targets_limits_not_s_parameter_reference(synthetic_k04):
    f = synthetic_k04
    f.limits = replace(f.limits, target_ohm=101)
    value = _triple(f, _actual(f, 100_000))
    assert value.baseline_worst_rel_error == pytest.approx(19 / 101)
    assert value.predicted_worst_rel_error == pytest.approx(1 / 101)
    assert value.actual_worst_rel_error == pytest.approx(9 / 101)
    assert value.actual_improvement_frac == pytest.approx(10 / 19)


@pytest.mark.parametrize("additions", [{"return_margin_m": 1e-8}, {"return_band_m": [-0.01, -0.01, 0.07, 0.01]}])
def test_same_snapshot_cannot_hide_changed_reference_copper_check_policy(synthetic_k04, additions):
    f = synthetic_k04
    before = f.publish_analysis("before", f.base)
    opts = {"reference_net": "GND", "return_margin_m": 0.00001, **additions}
    after = f.publish_analysis("actual", _actual(f), overrides=json_dumps(opts).encode())
    key = f.key(before)
    assert key != f.key(after, baseline=f.base)
    _blocked(_run(f, before, f.plan(before, key), after, expected_key=key), "NORMALIZATION_POLICY_CHANGED")


def test_confirmation_rebinds_to_new_revision_without_keying_its_tokens(synthetic_k04):
    f = synthetic_k04
    a, b, c = f.base.segments
    f.base = replace(f.base, segments=(a, replace(b, plane="user-confirmed", evidence="Original capture fills"), c))

    def options(s, label):
        return json_dumps({
            "reference_net": "GND", "return_margin_m": 0.00001,
            "confirmed_planes": {"L2": {
                "source": "Same approved board note", "net": "GND", "board_id": s.source.board_id,
                "revision": s.source.revision, "input_sha256": s.source.input_sha256,
                "raw_sha256": f.digest(label), "parent_ids": [label + "-fill"],
            }},
        }).encode()

    before = f.publish_analysis("before", f.base, overrides=options(f.base, "old"))
    after = _actual(f)
    a, b, c = after.segments
    after = replace(after, segments=(a, replace(b, evidence="New capture fills"), c))
    after_bundle = f.publish_analysis("actual", after, overrides=options(after, "new"))
    key = f.key(before)
    assert f.key(after_bundle, baseline=f.base) == key
    assert _run(f, before, f.plan(before, key), after_bundle, expected_key=key).status == DiffStatus.COMPARABLE


def test_reversed_order_or_pn_is_not_a_remapping(synthetic_k04):
    f = synthetic_k04
    a = _actual(f)
    pair = replace(a.pair, p=a.pair.n, n=a.pair.p)
    segments = tuple(replace(s, p=s.n, n=s.p) for s in a.segments)
    _blocked(_triple(f, replace(a, pair=pair, segments=segments)), "PORT_SELECTION_CHANGED")


def test_swapped_tx_rx_is_not_same_range(synthetic_k04):
    f = synthetic_k04
    a = _actual(f)
    p, n = a.pair.p, a.pair.n
    pair = replace(a.pair, p=replace(p, from_pad=p.to_pad, to_pad=p.from_pad),
                   n=replace(n, from_pad=n.to_pad, to_pad=n.from_pad))
    reverse = lambda t: replace(t, start_m=t.end_m, end_m=t.start_m)
    segments = tuple(replace(s, p=reverse(s.p), n=reverse(s.n)) for s in reversed(a.segments))
    _blocked(_triple(f, replace(a, pair=pair, segments=segments)), "PORT_SELECTION_CHANGED")


@pytest.mark.parametrize("start", [19.9995, 20.0005])
def test_tol_allowed_by_topology_cannot_hide_overlap_or_missing_copper(synthetic_k04, start):
    f = synthetic_k04
    a = _actual(f)
    h, m, t = a.segments
    a = replace(a, segments=(h, f.new_cut(m, "overlap-or-gap", start, 30), t))
    assert not validate_business(a).blocking
    _blocked(_triple(f, a), "AMBIGUOUS_ROUTE_COVERAGE")


@pytest.mark.parametrize("change,code", [
    ("locked-size", "FIXED_GEOMETRY_CHANGED"), ("non-editable-size", "FIXED_GEOMETRY_CHANGED"),
    ("unlocked", "LOCK_STATE_CHANGED"), ("physical-length", "ROUTE_RANGE_CHANGED"),
])
def test_unapproved_or_unaligned_change_cannot_compare(synthetic_k04, change, code):
    f = synthetic_k04
    if change == "non-editable-size":
        h, m, t = f.base.segments
        f.base = replace(f.base, segments=(replace(h, locked=False), m, t))
    a = _actual(f)
    h, m, t = a.segments
    if change.endswith("-size"):
        h = f.change_width(h, 125_000)
    elif change == "unlocked":
        h = replace(h, locked=False)
    else:
        t = f.new_cut(t, "shorter", 30, 59)
    _blocked(_triple(f, replace(a, segments=(h, m, t))), code)


def test_new_run_id_cannot_turn_the_same_observation_into_an_actual(synthetic_k04):
    # Distinct K03 run IDs and manifests, but the retained revision and raw
    # source content are the original, not a saved board change.
    f = synthetic_k04
    _blocked(_triple(f, f.base), "ACTUAL_NOT_INDEPENDENT")


@pytest.mark.parametrize("kind,code", [
    ("offline", "ANALYSIS_CAPTURE_REQUIRED"), ("synthetic", "CAPTURE_PROVENANCE_MISMATCH"),
    ("unstable", "CAPTURE_SOURCE_UNSTABLE"), ("marker-digest", "CAPTURE_PROVENANCE_MISMATCH"),
    ("unbound-board", "BOARD_IDENTITY_CHANGED"), ("conditions-geometry", "ANALYSIS_CONDITIONS_MISMATCH"),
    ("setup-input", "ANALYSIS_SETUP_MISMATCH"), ("mesh-input", "ANALYSIS_MESH_MISMATCH"),
])
def test_artifact_roles_and_capture_source_are_checked(synthetic_k04, kind, code):
    f = synthetic_k04
    a, options = _actual(f), {}
    if kind == "offline":
        options["mode"] = "raw"
    elif kind == "synthetic":
        a = replace(a, source=replace(a.source, kind="synthetic"))
    elif kind == "unstable":
        options["cap_mutation"] = lambda x: x["after"].update(board_sha256="5" * 64)
    elif kind == "marker-digest":
        options["cap_mutation"] = lambda x: x.update(input_sha256="4" * 64)
    elif kind == "unbound-board":
        options["cap_mutation"] = lambda x: x.update(board_uuid="different-document")
    elif kind == "setup-input":
        options["original_setup"] = replace(f.setup, load_ohm=90.0)
    elif kind == "mesh-input":
        options["original_mesh"] = replace(DEFAULT_MESH_POLICY, max_dof=99_500)
    else:
        options["condition_mutation"] = lambda x: x["geometry"][0].update(width_mm=0.5)
    _blocked(_triple(f, a, actual_options=options), code)


def test_requires_operational_normalizer_and_retains_its_failure(synthetic_k04):
    f = synthetic_k04
    before = f.publish_analysis("before", f.base)
    b = f.publish_analysis("actual", _actual(f))
    key = f.key(before)
    a_role, b_role = f.role("before-role", before, key), f.role("actual-role", b, key)
    p = f.plan(before, key)
    _blocked(reconcile(a_role, p, b_role), "NORMALIZATION_REPLAY_REQUIRED")
    mismatch = replace(b.snapshot, segments=f.set_neck_width(b.snapshot, 125_000).segments)
    f.replayed[b.snapshot.source.input_sha256] = mismatch
    _blocked(reconcile(a_role, p, b_role, normalize=f.normalize_synthetic_test_double),
             "CAPTURE_NORMALIZATION_MISMATCH")
    f.replayed[b.snapshot.source.input_sha256] = Diagnostics((
        Diagnostic(Stage.NORMALIZE, "TEST_UNKNOWN_PLANE", "/pours", "Synthetic missing return copper"),
    ))
    value = reconcile(a_role, p, b_role, normalize=f.normalize_synthetic_test_double)
    _blocked(value, "TEST_UNKNOWN_PLANE")
    assert value.diagnostics.items[0].path == "/after/capture/normalize/pours"
    with pytest.raises(ContractError, match="NORMALIZATION_REPLAY_REQUIRED"):
        comparison_key(b.analysis, b.capture, f.limits, baseline=f.base)


def test_changed_loaded_metadata_and_changed_file_are_not_accepted(synthetic_k04):
    f = synthetic_k04
    before = f.publish_analysis("before", f.base)
    a = f.publish_analysis("actual", _actual(f))
    key = f.key(before)
    b, c, p = f.role("before-role", before, key), f.role("actual-role", a, key), f.plan(before, key)
    p_forged = replace(p, run=replace(p.run, decision=replace(p.run.decision, complete=False)))
    _blocked(reconcile(b, p_forged, c, normalize=f.normalize_synthetic_test_double), "RUN_METADATA_MISMATCH")
    (a.analysis.directory / "response.json").write_bytes(b"changed evidence")
    _blocked(reconcile(b, p, c, normalize=f.normalize_synthetic_test_double), "RUN_EVIDENCE_INVALID")


@pytest.mark.parametrize("kind,code", [
    ("parent", "PLAN_BASELINE_MISMATCH"), ("dimensions", "PREDICTION_GEOMETRY_MISMATCH"),
    ("candidate-copy", "PLAN_DECISION_MISMATCH"), ("score", "PREDICTION_SCORE_MISMATCH"),
    ("section-index", "INVALID_SECTION_INDEX"), ("not-converged", "SECTION_NOT_CONVERGED"),
])
def test_forged_prediction_and_unqualified_actual_have_no_gain(synthetic_k04, kind, code):
    f = synthetic_k04
    before = f.publish_analysis("before", f.base)
    actual, actual_args, plan_args = _actual(f), {}, {}
    key = f.key(before)
    if kind == "parent":
        plan_args["parent"] = before.capture.ref
    elif kind == "dimensions":
        plan_args["predicted"] = f.set_neck_width(f.base, 100_000)
    elif kind == "candidate-copy":
        plan_args["overwrite_candidate_file"] = Decision(DecisionStatus.KEEP, (), False)
    elif kind == "score":
        def falsify_score(decision):
            candidates = list(decision.candidates)
            c = candidates[decision.preferred_index]
            candidates[decision.preferred_index] = replace(c, score=replace(c.score, worst_impedance_rel_error=0.05))
            return replace(decision, candidates=tuple(candidates))
        plan_args["mutate_decision"] = falsify_score
    elif kind == "section-index":
        actual_args["mutate_index"] = lambda entries: entries[1].update(segment_id="unrelated")
    else:
        s, b, t = f.sections(actual)
        b = replace(b, status=SectionStatus.NOT_CONVERGED, values=None, diagnostics=Diagnostics((
            Diagnostic(Stage.FIELD, "TEST_NONCONVERGED", "/levels", "Synthetic unresolved mesh refinement"),
        )))
        actual_args["results"] = s, replace(b, section_key="f" * 64), t
    plan = f.plan(before, key, **plan_args)
    actual = f.publish_analysis("actual", actual, **actual_args)
    _blocked(_run(f, before, plan, actual), code)


_DISPLAY_COLUMNS = (
    "frequency_hz", "sdd11", "sdd21", "load_over_open", "gamma_in", "insertion_loss_db",
    "return_loss_db", "infinite_return_loss",
)


@pytest.mark.parametrize("column", ("truncated", "frequency_hz", "sdd11", "sdd21", "load_over_open", "gamma_in"))
def test_actual_response_must_match_the_full_unrounded_c01_sweep(synthetic_k04, column):
    f = synthetic_k04

    def corrupt(response):
        freq = response.frequency
        if column == "truncated":
            fields = {name: getattr(freq, name)[:1] for name in _DISPLAY_COLUMNS}
        else:
            data = list(getattr(freq, column))
            if column == "frequency_hz":
                data[1] += 1
            else:
                assert data[1] != 0
                data[1] *= 1j  # Change the phase without changing the displayed magnitude or dB.
            fields = {column: tuple(data)}
        return replace(response, frequency=replace(freq, **fields))

    value = _triple(f, _actual(f, 125_000), actual_options={"response_mutation": corrupt})
    _blocked(value, "ANALYSIS_RESPONSE_MISMATCH")
    expected = "frequency_hz" if column == "truncated" else column
    assert value.diagnostics.items[0].path.startswith(f"/after/response/frequency/{expected}")


def test_changed_isolated_section_cannot_borrow_the_old_c01_response(synthetic_k04):
    f = synthetic_k04
    actual = _actual(f, 125_000)
    old_results = f.sections(actual)
    forged_results = f.sections(actual, overrides={125_000: 101.0})
    assert old_results[1].values.zdiff_ohm == 130.0
    assert forged_results[1].values.zdiff_ohm == 101.0
    # Index, geometry, mesh, both convergence levels and locally consistent
    # matrices all agree, but the output is not the one those sections give.
    value = _triple(f, actual, actual_options={"results": forged_results, "sweep_sections": old_results})
    _blocked(value, "ANALYSIS_RESPONSE_MISMATCH")
    assert value.diagnostics.items[0].path.startswith("/after/response/frequency/sdd11")


def test_before_response_is_equally_bound_to_its_analysis(synthetic_k04):
    f = synthetic_k04
    verified = f.publish_analysis("base-reference", f.base)
    key = f.key(verified)
    before = f.publish_analysis("before", f.base, results=f.sections(f.base, overrides={85_000: 122.0}),
                                sweep_sections=verified.results)
    plan = f.plan(before, key)
    actual = f.publish_analysis("actual", _actual(f))
    value = _run(f, before, plan, actual, expected_key=key)
    _blocked(value, "ANALYSIS_RESPONSE_MISMATCH")
    assert value.diagnostics.items[0].path.startswith("/before/response/frequency/sdd11")


def test_declared_complete_plan_cannot_hide_the_other_eight_pairs(synthetic_k04):
    f = synthetic_k04
    before = f.publish_analysis("before", f.base)
    key = f.key(before)

    def keep_only_preferred(decision):
        return replace(decision, candidates=(decision.candidates[decision.preferred_index],), preferred_index=0)

    plan = f.plan(before, key, width=100_000, mutate_decision=keep_only_preferred)
    actual = f.publish_analysis("actual", _actual(f))
    _blocked(_run(f, before, plan, actual, expected_key=key), "PLAN_CANDIDATE_COVERAGE")


def test_declared_complete_plan_cannot_repeat_a_grid_pair(synthetic_k04):
    f = synthetic_k04
    before = f.publish_analysis("before", f.base)
    key = f.key(before)

    def duplicate(decision):
        return replace(decision, candidates=(*decision.candidates, decision.candidates[0]))

    # A malformed duplicate is refused by K02 before even becoming a K03 plan.
    with pytest.raises(ContractError, match="DUPLICATE_CANDIDATE"):
        f.plan(before, key, mutate_decision=duplicate)


def test_preferred_must_rank_first_among_full_recorded_feasible_scores(synthetic_k04):
    f = synthetic_k04
    before = f.publish_analysis("before", f.base)
    key = f.key(before)
    plan = f.plan(before, key, width=100_000)
    assert len(plan.run.decision.candidates) == 9
    actual = f.publish_analysis("actual", _actual(f))
    _blocked(_run(f, before, plan, actual, expected_key=key), "PLAN_PREFERRED_NOT_BEST")


@pytest.mark.parametrize("reason", ("SECTION_NOT_CONVERGED:neck", "PENDING_ELECTRICAL"))
def test_unknown_is_not_a_global_optimum_or_an_unevaluated_grid_seed(synthetic_k04, reason):
    f = synthetic_k04
    before = f.publish_analysis("before", f.base)
    key = f.key(before)

    def add_unknown(decision):
        return replace(decision, candidates=tuple(
            replace(c, status=CandidateStatus.UNKNOWN, score=None, reasons=(reason,))
            if (c.width_nm, c.gap_nm) == (100_000, 154_000) else c for c in decision.candidates
        ))

    plan = f.plan(before, key, mutate_decision=add_unknown)
    actual = f.publish_analysis("actual", _actual(f))
    value = _run(f, before, plan, actual, expected_key=key)
    if reason == "PENDING_ELECTRICAL":
        _blocked(value, "PLAN_CANDIDATE_UNFINISHED")
    else:
        assert value.status == DiffStatus.COMPARABLE
        assert value.actual_improvement_frac == 1
        assert [(d.code, d.blocking) for d in value.diagnostics.items] == [("PLAN_HAS_UNKNOWN_CANDIDATES", False)]


@pytest.mark.parametrize("baseline_ohm", (100.0, 110.0))
def test_baseline_that_meets_every_hard_limit_must_keep(synthetic_k04, baseline_ohm):
    f = synthetic_k04
    f.base = f.set_neck_width(f.base, 100_000)
    before = f.publish_analysis("before", f.base, results=f.sections(f.base, overrides={100_000: baseline_ohm}))
    key = f.key(before)
    plan = f.plan(before, key)
    actual = f.publish_analysis("actual", _actual(f))
    _blocked(_run(f, before, plan, actual, expected_key=key), "BASELINE_REQUIRES_KEEP")


def test_zero_deviation_does_not_prevent_a_needed_process_fix(synthetic_k04):
    f = synthetic_k04
    f.limits = replace(f.limits, min_width_nm=100_000)
    before = f.publish_analysis("before", f.base, results=f.sections(f.base, overrides={85_000: 100.0}))
    key = f.key(before)
    plan = f.plan(before, key)
    actual = f.publish_analysis("actual", _actual(f))
    value = _run(f, before, plan, actual, expected_key=key)
    assert value.status == DiffStatus.COMPARABLE
    assert value.baseline_worst_rel_error == value.actual_worst_rel_error == 0
    assert value.predicted_improvement_frac is value.actual_improvement_frac is None


@pytest.mark.parametrize("keep", [False, True])
def test_original_band_limit_is_part_of_keep_decision(synthetic_k04, keep):
    f = synthetic_k04
    f.base = f.set_neck_width(f.base, 100_000)
    f.limits = replace(f.limits, band=BandLimit(0.0, 3e9, min_return_loss_db=40.0))
    before = f.publish_analysis("before", f.base)
    key = f.key(before)
    plan = (f.plan(before, key, predicted=f.base, decision=Decision(DecisionStatus.KEEP, (), False))
            if keep else f.plan(before, key))
    actual = f.publish_analysis("actual", _actual(f))
    value = _run(f, before, plan, actual, expected_key=key)
    if keep:
        _blocked(value, "KEEP_BAND_MISMATCH")
    else:
        assert value.status == DiffStatus.COMPARABLE
        assert value.actual_improvement_frac == 1


def test_v1_duplicate_role_ids_cannot_be_encoded(synthetic_k04):
    f = synthetic_k04
    before = f.publish_analysis("before", f.base)
    key = f.key(before)
    role = f.role("before-role", before, key)
    with pytest.raises(ContractError, match="DUPLICATE_COMPARISON_RUN"):
        reconcile(role, f.plan(before, key), role, normalize=f.normalize_synthetic_test_double)


def test_real_o02_prediction_and_independent_n04_recalculation_on_public_synthetic_neck(synthetic_k04):
    f = synthetic_k04
    search = search_with_evidence(f.base, f.setup, f.limits)
    decision = search.decision
    assert decision.status == DecisionStatus.CHANGE
    trial = search.candidate_evidence[decision.preferred_index].path
    before = f.publish_analysis("before", f.base, results=tuple(s.section for s in search.baseline.segments))
    key = f.key(before)
    predicted = replace(f.base, segments=tuple(s.segment for s in trial.segments))
    plan = f.plan(before, key, predicted=predicted, results=tuple(s.section for s in trial.segments), decision=decision)
    actual_snapshot = _actual(f, 100_000)
    actual_cache = SectionCache()  # Fresh actual run; no reuse of baseline or candidate solves.
    actual_results = tuple(solve(r.section, DEFAULT_MESH_POLICY, refine=True, cache=actual_cache)
                           for r in f.sections(actual_snapshot))
    actual = f.publish_analysis("actual", actual_snapshot, results=actual_results)
    value = _run(f, before, plan, actual)
    assert value.status == DiffStatus.PLAN_MISMATCH
    assert value.baseline_worst_rel_error == pytest.approx(0.147067320524663, abs=1e-8)
    assert value.predicted_worst_rel_error == pytest.approx(0.064044477842221, abs=1e-8)
    assert value.actual_worst_rel_error == pytest.approx(0.065742658724478, abs=1e-8)
    assert value.predicted_improvement_frac > value.actual_improvement_frac > 0
