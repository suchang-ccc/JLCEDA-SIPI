"""Distinguish an O02 calculation from a newly observed engineering revision."""

from bisect import bisect_left
from dataclasses import replace
from fractions import Fraction
from math import isfinite

from jlceda_sipi.channel.network import evaluate
from jlceda_sipi.contracts import (
    CandidateStatus, ContractError, Decision, DecisionStatus, Diagnostic, Diagnostics, Diff,
    DiffStatus, Limits, MeshPolicy, RunRef, Setup, Snapshot, Stage, to_document,
)
from jlceda_sipi.optimize.constraints import normalize_limits
from jlceda_sipi.optimize.enumerate import enumerate_candidates
from jlceda_sipi.storage import LoadedRun, StorageError, comparison_key as storage_key, load_run

from ._evidence import (
    Analysis, AnalysisEvidence, NormalizationReplay, analysis, error_by_segment, is_sha, present, record, sections,
)
from ._geometry import (
    Alignment, align, check_fixed, checked, editable_segments, fail, ids, invariant_geometry,
    same_dimension,
)


def _ref(run: LoadedRun, path: str) -> RunRef:
    if type(run) is not LoadedRun:
        fail("VERIFIED_RUN_REQUIRED", path, "Expected a K03 LoadedRun")
    try:
        ref = run.ref
    except StorageError:
        fail("COMPLETE_RUN_REQUIRED", path, "Incomplete runs have no usable v1 RunRef")
    if (not isinstance(ref.id, str) or not ref.id.strip()
            or not is_sha(ref.manifest_sha256) or not is_sha(ref.comparison_key)):
        fail("INVALID_RUN_REFERENCE", path, "Expected a manifest digest and a comparison key")
    return ref


def _verified(run: LoadedRun, path: str) -> LoadedRun:
    ref = _ref(run, path)
    try:
        verified = load_run(run.directory, expected=ref)
    except StorageError:
        fail("RUN_EVIDENCE_INVALID", path, "The provided run no longer matches its verified K03 identity")
    # LoadedRun is a dataclass, not a proof token. Only accept metadata read
    # from the pinned manifest/run.json pair, not replacements in memory.
    if verified.run != run.run:
        fail("RUN_METADATA_MISMATCH", path, "In-memory metadata differs from the pinned K03 run")
    return verified


def _limits(run: LoadedRun, path: str) -> Limits:
    original = record(run, "inputs/limits.json", Limits, path + "/inputs/limits")
    if present(run, "limits.json") and original != record(run, "limits.json", Limits, path + "/limits"):
        fail("PLAN_LIMITS_MISMATCH", path + "/limits", "Published plan limits differ from the original inputs")
    return normalize_limits(original)


def _key(state: Analysis, limits: Limits, aligned: Alignment, editable: frozenset[int]) -> str:
    return storage_key({
        "scope": "r01-aligned-comparison-v1",
        "run_scope": state.run.run.scope,
        "adapter_version": state.run.run.adapter_version,
        "board_id": state.snapshot.source.board_id,
        "board": state.capture.physical_conditions(),
        "normalization_policy": state.capture.policy,
        "stack": to_document(state.snapshot)["stack"],
        "setup": to_document(state.setup),
        "mesh": to_document(state.mesh),
        "algorithms": state.algorithms,
        "analysis_criteria": state.criteria,
        "fixed_process_and_criteria": {
            name: value for name, value in to_document(limits).items() if name != "segment_ids"
        },
        "aligned_geometry": invariant_geometry(aligned, editable, limits),
    })


def comparison_key(
    analysis_run: LoadedRun, capture_run: LoadedRun, limits: Limits, *,
    baseline: Snapshot | None = None, normalize: NormalizationReplay | None = None,
) -> str:
    """Build the R01 key from K04 analysis, live capture and the original plan's limits.

    Pass the original ``Snapshot`` as ``baseline`` for the actual role. Before
    and prediction use the original analysis, without ``baseline``. Incompatible
    geometry raises ``ContractError`` instead of yielding a permissive key.
    """
    observed = analysis(_verified(analysis_run, "/analysis"), _verified(capture_run, "/capture"),
                        "/analysis", normalize)
    limits = normalize_limits(limits)
    base = observed.snapshot if baseline is None else baseline
    checked(base, "/before")
    editable = editable_segments(base, limits)
    aligned = align(base, observed.snapshot, "/after")
    check_fixed(aligned, editable, limits, "/after")
    return _key(observed, limits, aligned, editable)


def _check_role(evidence: AnalysisEvidence, state: Analysis, path: str) -> None:
    role, parent = evidence.role.run, state.run.run
    if (role.parents != (state.run.ref,) or role.scope != parent.scope
            or role.selection != parent.selection or role.program_version != parent.program_version
            or role.adapter_version != parent.adapter_version or role.decision is not None):
        fail("COMPARE_ROLE_PARENT_MISMATCH", path, "This comparison role must refer to exactly its matching K04 analysis")
    for name, value in (("snapshot", state.snapshot), ("setup", state.setup), ("mesh", state.mesh)):
        file = f"{name}.json"
        if present(evidence.role, file) and record(evidence.role, file, type(value), f"{path}/{name}") != value:
            fail("COMPARE_ROLE_ARTIFACT_MISMATCH", f"{path}/{name}", "Role artifact differs from its verified analysis parent")


def _independent(before: Analysis, after: Analysis) -> None:
    a, b = before.capture, after.capture
    if (a.board_uuid, a.board_file, a.raw.board_id) != (b.board_uuid, b.board_file, b.raw.board_id):
        fail("BOARD_IDENTITY_CHANGED", "/after/capture", "The captures do not identify the same saved PCB")
    if (a.raw.revision == b.raw.revision or a.board_sha256 == b.board_sha256
            or a.raw.input_sha256 == b.raw.input_sha256 or a.raw_bytes_sha256 == b.raw_bytes_sha256):
        fail("ACTUAL_NOT_INDEPENDENT", "/after/capture",
             "The actual must come from a distinct captured board revision, not a replay of the baseline")


def _same_conditions(before: Analysis, after: Analysis) -> None:
    if before.setup != after.setup:
        fail("SETUP_CHANGED", "/after/setup", "Port, frequency, model, sampling, stimulus or termination differs")
    if (before.mesh != after.mesh or before.algorithms != after.algorithms
            or before.criteria != after.criteria or before.run.run.scope != after.run.run.scope
            or before.run.run.adapter_version != after.run.run.adapter_version):
        fail("ANALYSIS_SETTINGS_CHANGED", "/after/conditions", "Analysis algorithms, criteria, mesh or scope differ")
    if (before.snapshot.stack != after.snapshot.stack
            or before.capture.physical_conditions() != after.capture.physical_conditions()):
        fail("BOARD_CONDITIONS_CHANGED", "/after/capture", "Stack, board coordinates or physical pad conditions differ")
    if before.capture.policy != after.capture.policy:
        fail("NORMALIZATION_POLICY_CHANGED", "/after/capture/inputs/overrides",
             "Material overrides, reference checks or confirmation policy differ")


def _verify_worst(run: LoadedRun, snapshot: Snapshot, results, deviations: tuple[float, ...], path: str) -> None:
    worst = run.run.worst_point
    if worst is None:
        return  # The complete per-section evidence is authoritative.
    at = next((i for i, s in enumerate(snapshot.segments) if s.id == worst.segment_id), None)
    if (at is None or set(worst.primitive_ids) != set(ids(snapshot.segments[at]))
            or not same_dimension(worst.impedance_ohm, results[at].values.zdiff_ohm)
            or not same_dimension(worst.deviation_rel, deviations[at])
            or not same_dimension(deviations[at], max(deviations))):
        fail("WORST_POINT_MISMATCH", path + "/worst_point", "Worst point does not match the indexed section evidence")


def _verify_band(snapshot: Snapshot, results, setup: Setup, limits: Limits) -> float:
    # Only the C01 display band affects the O02 score. Do not synthesize a
    # predicted eye, or use a potentially rounded report/export for ranking.
    response = evaluate(snapshot, {s.id: r for s, r in zip(snapshot.segments, results, strict=True)}, setup)
    frequency = response.frequency
    band = limits.band
    if band is None:
        start, stop = 0, len(frequency.frequency_hz) - 1
    else:
        edges = (band.start_hz, band.stop_hz)
        start, stop = (bisect_left(frequency.frequency_hz, edge) for edge in edges)
        if any(i == len(frequency.frequency_hz) or frequency.frequency_hz[i] != edge
               for i, edge in zip((start, stop), edges, strict=True)):
            fail("PLAN_BAND_MISMATCH", "/prediction/limits/band", "Prediction band edges must be sampled")
        for i in range(start, stop + 1):
            rl, il = frequency.return_loss_db[i], frequency.insertion_loss_db[i]
            if ((band.min_return_loss_db is not None and rl is not None and rl < band.min_return_loss_db)
                    or (band.max_insertion_loss_db is not None and (il is None or il > band.max_insertion_loss_db))):
                fail("PLAN_BAND_MISMATCH", "/prediction/limits/band", "Preferred plan violates its own band limits")
    return max(abs(s) for s in frequency.sdd11[start:stop + 1])


def _dimension_pair_nm(segment) -> tuple[Fraction, Fraction]:
    # Use decimal SI input as O01 does; float subtraction followed by
    # rounding can hide a change or overflow for an extreme but finite input.
    return (Fraction(str(segment.width_m)) * 1_000_000_000,
            Fraction(str(segment.gap_m)) * 1_000_000_000)


def _plan(run: LoadedRun, before: Analysis, limits: Limits) -> tuple[Snapshot, tuple, float]:
    path = "/prediction"
    parent, metadata = before.run.run, run.run
    if (metadata.parents != (before.run.ref,) or metadata.scope != parent.scope
            or metadata.selection != parent.selection or metadata.program_version != parent.program_version
            or metadata.adapter_version != parent.adapter_version):
        fail("PLAN_BASELINE_MISMATCH", path, "The prediction must be derived from the exact verified original analysis")
    decision = metadata.decision
    if (decision is None or decision.status not in (DecisionStatus.CHANGE, DecisionStatus.KEEP)
            or (decision.status == DecisionStatus.KEEP and decision.candidates)):
        fail("PLAN_MISSING_DECISION", path + "/decision", "Expected a verified preferred change or a no-change plan")
    checked(decision, path + "/decision")
    if present(run, "candidates.json") and decision != record(run, "candidates.json", Decision, path + "/candidates"):
        fail("PLAN_DECISION_MISMATCH", path + "/candidates", "Candidate output differs from the published decision")
    predicted = record(run, "snapshot.json", Snapshot, path + "/snapshot")
    setup = record(run, "setup.json", Setup, path + "/setup")
    if (setup != before.setup
            or (present(run, "mesh.json") and record(run, "mesh.json", MeshPolicy, path + "/mesh") != before.mesh)):
        fail("PLAN_CONDITIONS_MISMATCH", path + "/setup", "O02 must use the original setup and mesh")
    original = before.snapshot
    expected = original
    candidate = None
    selected = set(limits.segment_ids)
    if decision.status == DecisionStatus.CHANGE:
        candidate = decision.candidates[decision.preferred_index]
        w, g = candidate.width_nm, candidate.gap_nm
        if w not in limits.width_nm or g not in limits.gap_nm:
            fail("PLAN_NOT_PERMITTED", path + "/decision", "Preferred dimensions are outside the fixed process grid")
        # Reuse O01's exact dimension, lock, centerline and manufacturing
        # screen for just the selected pair, not a second optimization.
        screened, = enumerate_candidates(original, replace(limits, width_nm=(w,), gap_nm=(g,)))
        if (screened.status == CandidateStatus.REJECTED
                or any(reason.startswith("MANUAL_REVIEW:") for reason in screened.reasons)):
            fail("PLAN_NOT_PERMITTED", path + "/decision", "Preferred plan violates the process or moves unmodeled centerlines")
        expected = replace(original, segments=tuple(
            replace(segment, width_m=w / 1_000_000_000, gap_m=g / 1_000_000_000)
            if segment.id in selected else segment for segment in original.segments
        ))
    else:
        for segment in (s for s in original.segments if s.id in selected):
            w, g = _dimension_pair_nm(segment)
            if w.denominator != 1 or g.denominator != 1:
                fail("KEEP_PROCESS_MISMATCH", path + "/limits", "The kept dimensions must lie on the integer-nm grid")
            screened, = enumerate_candidates(original, replace(
                limits, segment_ids=(segment.id,), width_nm=(int(w),), gap_nm=(int(g),),
            ))
            if screened.status == CandidateStatus.REJECTED:
                fail("KEEP_PROCESS_MISMATCH", path + "/limits", "The kept interval violates its fixed process limits")
    if predicted != expected:
        fail("PREDICTION_GEOMETRY_MISMATCH", path + "/snapshot",
             "Prediction must be the original route with only the preferred O02 dimensions applied")
    results = sections(run, predicted, before.mesh, before.solver, path)
    deviations = error_by_segment(results, limits.target_ohm, path)
    _verify_worst(run, predicted, results, deviations, path)
    worst = max(deviations)
    if worst > limits.max_impedance_rel_error:
        fail("PLAN_IMPEDANCE_MISMATCH", path + "/decision", "Predicted impedance violates the plan's own tolerance")
    reflected = _verify_band(predicted, results, setup, limits)
    if candidate is not None:
        cost = []
        for segment in original.segments:
            if segment.id in selected:
                old_w, old_g = _dimension_pair_nm(segment)
                cost.append(abs(old_w - candidate.width_nm) + abs(old_g - candidate.gap_nm))
        score = candidate.score
        if (not same_dimension(worst, score.worst_impedance_rel_error)
                or not same_dimension(reflected, score.worst_sdd11_abs)
                or sum(v > 0 for v in cost) != score.changed_segments or sum(cost) != score.total_delta_nm
                or not any(cost)):
            fail("PREDICTION_SCORE_MISMATCH", path + "/decision", "Preferred score is not supported by its path evidence")
    return predicted, results, worst


def _verify_repeated_sections(*groups) -> None:
    seen = {}
    for path, results in groups:
        for result in results:
            values = result.values
            if result.section in seen:
                previous = seen[result.section]
                if (not same_dimension(values.zdiff_ohm, previous.zdiff_ohm)
                        or not same_dimension(values.delay_s_per_m, previous.delay_s_per_m)):
                    fail("SECTION_VALUE_CONFLICT", path + "/section-index",
                         "The same section and solver conditions have incompatible converged values")
            else:
                seen[result.section] = values


def _differences(predicted: Snapshot, aligned: Alignment) -> Diagnostics:
    items = []
    for interval in aligned.overlaps:
        plan = predicted.segments[interval.before]
        actual = aligned.after[interval.after].segment
        for field in ("width", "gap"):
            dim = f"{field}_m"
            want, observed = getattr(plan, dim), getattr(actual, dim)
            if not same_dimension(want, observed):
                items.append(Diagnostic(
                    Stage.COMPARE, "ACTUAL_DIMENSION_DIFFERS_FROM_PLAN",
                    f"/after/segments/{interval.after}/{field}_mm",
                    (f"{actual.id} vs {plan.id} over {interval.lo * 1e3:.12g}–{interval.hi * 1e3:.12g} mm: "
                     f"expected {want * 1e3:.12g} mm, read {observed * 1e3:.12g} mm"),
                    blocking=False, primitive_ids=tuple(dict.fromkeys(ids(plan) + ids(actual))),
                ))
    return Diagnostics(tuple(items))


def reconcile(
    before: AnalysisEvidence, prediction: LoadedRun, after: AnalysisEvidence, *,
    normalize: NormalizationReplay | None = None,
) -> Diff:
    """Reconcile an original analysis, its O02 plan and a distinct live re-read.

    Return INCOMPARABLE for valid references with blocking evidence issues.
    A duplicate role ID or an incomplete run has no representable v1 Diff;
    reject such inputs with ContractError. ``normalize`` must replay the
    captured RawBoard and exact override bytes through the same offline D04
    adapter for both revisions. No files are written.
    """
    if type(before) is not AnalysisEvidence or type(after) is not AnalysisEvidence:
        fail("ANALYSIS_EVIDENCE_REQUIRED", "", "Pass the before and after comparison role/analysis/capture chain")
    refs = (
        _ref(before.role, "/before"), _ref(prediction, "/prediction"), _ref(after.role, "/after"),
    )
    if len({ref.id for ref in refs}) != 3:
        fail("DUPLICATE_COMPARISON_RUN", "", "v1 requires three different comparison run IDs")
    matches = ()
    try:
        ancestors = tuple(_ref(run, path) for run, path in (
            (before.analysis, "/before/analysis"), (before.capture, "/before/capture"),
            (after.analysis, "/after/analysis"), (after.capture, "/after/capture"),
        ))
        all_refs = refs + ancestors
        if (len({item.id for item in all_refs}) != len(all_refs)
                or len({item.manifest_sha256 for item in all_refs}) != len(all_refs)):
            fail("ACTUAL_NOT_INDEPENDENT", "/after", "Comparison roles and capture/analysis runs must be distinct")
        before = AnalysisEvidence(_verified(before.role, "/before"), _verified(before.analysis, "/before/analysis"),
                                  _verified(before.capture, "/before/capture"))
        after = AnalysisEvidence(_verified(after.role, "/after"), _verified(after.analysis, "/after/analysis"),
                                 _verified(after.capture, "/after/capture"))
        prediction = _verified(prediction, "/prediction")
        base = analysis(before.analysis, before.capture, "/before", normalize)
        actual = analysis(after.analysis, after.capture, "/after", normalize)
        _check_role(before, base, "/before")
        _check_role(after, actual, "/after")
        _independent(base, actual)
        limits = _limits(prediction, "/prediction")
        editable = editable_segments(base.snapshot, limits)
        observed = align(base.snapshot, actual.snapshot, "/after")
        matches = observed.matches
        check_fixed(observed, editable, limits, "/after")
        _same_conditions(base, actual)
        expected_keys = (_key(base, limits, align(base.snapshot, base.snapshot, "/before"), editable),)
        expected_keys += (expected_keys[0], _key(actual, limits, observed, editable))
        for ref, expected, path in zip(refs, expected_keys, ("/before", "/prediction", "/after"), strict=True):
            if ref.comparison_key != expected or expected != expected_keys[0]:
                fail("COMPARISON_KEY_MISMATCH", path + "/comparison_key",
                     "The declared key does not match the verified aligned comparison conditions")
        predicted, plan_sections, predicted_error = _plan(prediction, base, limits)
        _verify_repeated_sections(("/before", base.sections), ("/prediction", plan_sections), ("/after", actual.sections))
        _verify_worst(base.run, base.snapshot, base.sections,
                      error_by_segment(base.sections, base.setup.reference_ohm, "/before"), "/before")
        _verify_worst(actual.run, actual.snapshot, actual.sections,
                      error_by_segment(actual.sections, actual.setup.reference_ohm, "/after"), "/after")
        d0 = max(error_by_segment(base.sections, limits.target_ohm, "/before"))
        observed_error = max(error_by_segment(actual.sections, limits.target_ohm, "/after"))
        diagnostics = _differences(predicted, observed)
        status = DiffStatus.PLAN_MISMATCH if diagnostics.items else DiffStatus.COMPARABLE
        if d0 == 0:
            return Diff(status, *refs, matches, d0, predicted_error, observed_error,
                        improvement_unavailable_reason="Baseline worst relative impedance deviation is zero.",
                        diagnostics=diagnostics)
        predicted_gain, observed_gain = (d0 - predicted_error) / d0, (d0 - observed_error) / d0
        if not (isfinite(predicted_gain) and isfinite(observed_gain)):
            fail("IMPROVEMENT_UNREPRESENTABLE", "", "Improvement fraction is not representable as finite float64")
        return Diff(status, *refs, matches, d0, predicted_error, observed_error,
                    predicted_gain, observed_gain, diagnostics=diagnostics)
    except ContractError as exc:
        return Diff(DiffStatus.INCOMPARABLE, *refs, matches, diagnostics=exc.diagnostics)
