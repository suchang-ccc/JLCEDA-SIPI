"""Distinguish an O02 calculation from a newly observed engineering revision."""

from bisect import bisect_left
from dataclasses import replace
from math import isfinite, log10

from jlceda_sipi.contracts import (
    Candidate, CandidateStatus, ContractError, Decision, DecisionStatus, Diagnostic, Diagnostics,
    Diff, DiffStatus, FrequencyResponse, Limits, MeshPolicy, RunRef, SectionResult, Setup, Snapshot,
    Stage, to_document,
)
from jlceda_sipi.optimize.constraints import _interval, _screen, normalize_limits
from jlceda_sipi.optimize.enumerate import enumerate_candidates
from jlceda_sipi.storage import LoadedRun, StorageError, comparison_key as storage_key, load_run

from ._evidence import (
    Analysis, AnalysisEvidence, NormalizationReplay, analysis, error_by_segment, is_sha, present,
    record, replay_frequency, sections,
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


def _verified_comparison_input(run: LoadedRun, path: str) -> LoadedRun:
    verified = _verified(run, path)
    if any(item.path.rsplit("/", 1)[-1].casefold() == "copper-witness.json" for item in verified.run.artifacts):
        fail("COPPER_WITNESS_NOT_COMPARABLE", path + "/copper-witness",
             "Native copper attachments are failure evidence, not inputs to a completed comparison")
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
    observed = analysis(_verified_comparison_input(analysis_run, "/analysis"), _verified(capture_run, "/capture"),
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


def _band(frequency: FrequencyResponse, limits: Limits) -> tuple[float, bool]:
    # O02 derives extrema and dB limits from unrounded C01 complex values.
    band = limits.band
    axis = frequency.frequency_hz
    start, stop = 0, len(axis) - 1
    if band is not None:
        edges = band.start_hz, band.stop_hz
        start, stop = (bisect_left(axis, edge) for edge in edges)
        if any(i == len(axis) or axis[i] != edge
               for i, edge in zip((start, stop), edges, strict=True)):
            fail("PLAN_BAND_MISMATCH", "/prediction/limits/band", "Prediction band edges must be sampled")
    reflected = max(abs(frequency.sdd11[i]) for i in range(start, stop + 1))
    if band is None:
        return reflected, True
    transmitted = min(abs(frequency.sdd21[i]) for i in range(start, stop + 1))
    rl = None if reflected == 0 else max(0.0, -20 * log10(reflected))
    il = max(0.0, -20 * log10(transmitted))  # C01 rejects zero transmission.
    return reflected, not (
        (band.min_return_loss_db is not None and rl is not None and rl < band.min_return_loss_db)
        or (band.max_insertion_loss_db is not None and il > band.max_insertion_loss_db)
    )


def _check_baseline(
    before: Analysis, limits: Limits, decision: Decision,
) -> tuple[tuple[int, int], ...]:
    # Exactly O01/O02's per-original-segment test; original dimensions need
    # not be members of the search axes when assessing KEEP.
    interval = _interval(before.snapshot, limits)
    process_passes = all(
        _screen((row,), limits, row.width_nm, row.gap_nm).status != CandidateStatus.REJECTED
        for row in interval
    )
    impedance = max(error_by_segment(before.sections, limits.target_ohm, "/before"))
    impedance_passes = impedance <= limits.max_impedance_rel_error
    _, band_passes = _band(before.frequency, limits)
    if decision.status == DecisionStatus.CHANGE:
        if process_passes and impedance_passes and band_passes:
            fail("BASELINE_REQUIRES_KEEP", "/prediction/decision",
                 "The verified original satisfies the process, impedance and band limits")
    elif not process_passes:
        fail("KEEP_PROCESS_MISMATCH", "/prediction/limits", "The kept interval violates its fixed process limits")
    elif not impedance_passes:
        fail("KEEP_IMPEDANCE_MISMATCH", "/prediction/limits", "The kept route violates the impedance limit")
    elif not band_passes:
        fail("KEEP_BAND_MISMATCH", "/prediction/limits/band", "The kept route violates its band limits")
    return tuple((row.width_nm, row.gap_nm) for row in interval)


def _rank(candidate: Candidate) -> tuple:
    score = candidate.score
    return (score.worst_impedance_rel_error, score.worst_sdd11_abs, score.changed_segments,
            score.total_delta_nm, candidate.width_nm, candidate.gap_nm)


def _preferred(
    original: Snapshot, limits: Limits, decision: Decision, dimensions: tuple[tuple[int, int], ...],
) -> tuple[Candidate, tuple[Diagnostic, ...]]:
    path = "/prediction/decision"
    screen = {(c.width_nm, c.gap_nm): c for c in enumerate_candidates(original, limits)}
    recorded_pairs = {(c.width_nm, c.gap_nm) for c in decision.candidates}
    if not decision.complete or len(recorded_pairs) != len(decision.candidates) or recorded_pairs != screen.keys():
        fail("PLAN_CANDIDATE_COVERAGE", path + "/candidates",
             "A complete CHANGE must record each O01 grid pair exactly once")
    feasible = []
    unknown = 0
    for i, candidate in enumerate(decision.candidates):
        w, g = candidate.width_nm, candidate.gap_nm
        check = screen[w, g]
        at = f"{path}/candidates/{i}"
        if check.status == CandidateStatus.REJECTED and candidate.status != CandidateStatus.REJECTED:
            fail("PLAN_CANDIDATE_PROCESS_MISMATCH", at, "A geometry rejection cannot be feasible or unknown")
        manual = any(reason.startswith("MANUAL_REVIEW:") for reason in check.reasons)
        if manual and candidate.status != CandidateStatus.UNKNOWN:
            fail("PLAN_CANDIDATE_PROCESS_MISMATCH", at, "Unmodeled centerline movement must remain unknown")
        if candidate.status == CandidateStatus.UNKNOWN:
            if "PENDING_ELECTRICAL" in candidate.reasons:
                fail("PLAN_CANDIDATE_UNFINISHED", at, "An unevaluated O01 seed does not complete the O02 search")
            unknown += 1
        if candidate.status == CandidateStatus.FEASIBLE:
            costs = tuple(abs(old_w - w) + abs(old_g - g) for old_w, old_g in dimensions)
            score = candidate.score
            if (candidate.reasons or not any(costs) or score.worst_impedance_rel_error > limits.max_impedance_rel_error
                    or score.changed_segments != sum(v > 0 for v in costs) or score.total_delta_nm != sum(costs)):
                fail("PLAN_CANDIDATE_SCORE_MISMATCH", at, "Candidate score violates fixed bounds or its exact edit costs")
            feasible.append(candidate)
    preferred = decision.candidates[decision.preferred_index]
    if preferred != min(feasible, key=_rank):
        fail("PLAN_PREFERRED_NOT_BEST", path + "/preferred_index",
             "Preferred dimensions are not first under O02's recorded unrounded feasible scores")
    notes = ()
    if unknown:
        notes = (Diagnostic(
            Stage.COMPARE, "PLAN_HAS_UNKNOWN_CANDIDATES", path + "/candidates",
            f"{unknown} candidate(s) remain unknown; the recommendation is best among verified scores only",
            blocking=False,
        ),)
    return preferred, notes


def _plan(
    run: LoadedRun, before: Analysis, limits: Limits,
) -> tuple[Snapshot, tuple[SectionResult, ...], float, tuple[Diagnostic, ...]]:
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
    notes = ()
    dimensions = _check_baseline(before, limits, decision)
    if decision.status == DecisionStatus.CHANGE:
        candidate, notes = _preferred(original, limits, decision, dimensions)
        w, g = candidate.width_nm, candidate.gap_nm
        selected = set(limits.segment_ids)
        expected = replace(original, segments=tuple(
            replace(segment, width_m=w / 1_000_000_000, gap_m=g / 1_000_000_000)
            if segment.id in selected else segment for segment in original.segments
        ))
    if predicted != expected:
        fail("PREDICTION_GEOMETRY_MISMATCH", path + "/snapshot",
             "Prediction must be the original route with only the preferred O02 dimensions applied")
    results = sections(run, predicted, before.mesh, before.solver, path)
    deviations = error_by_segment(results, limits.target_ohm, path)
    _verify_worst(run, predicted, results, deviations, path)
    worst = max(deviations)
    if worst > limits.max_impedance_rel_error:
        fail("PLAN_IMPEDANCE_MISMATCH", path + "/decision", "Predicted impedance violates the plan's own tolerance")
    reflected, band_passes = _band(replay_frequency(predicted, results, setup, path + "/response"), limits)
    if not band_passes:
        fail("PLAN_BAND_MISMATCH", path + "/limits/band", "Preferred plan violates its own band limits")
    if candidate is not None:
        score = candidate.score
        if (not same_dimension(worst, score.worst_impedance_rel_error)
                or not same_dimension(reflected, score.worst_sdd11_abs)):
            fail("PREDICTION_SCORE_MISMATCH", path + "/decision", "Preferred score is not supported by its path evidence")
    return predicted, results, worst, notes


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
        before = AnalysisEvidence(
            _verified_comparison_input(before.role, "/before"),
            _verified_comparison_input(before.analysis, "/before/analysis"),
            _verified(before.capture, "/before/capture"),
        )
        after = AnalysisEvidence(
            _verified_comparison_input(after.role, "/after"),
            _verified_comparison_input(after.analysis, "/after/analysis"),
            _verified(after.capture, "/after/capture"),
        )
        prediction = _verified_comparison_input(prediction, "/prediction")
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
        predicted, plan_sections, predicted_error, plan_notes = _plan(prediction, base, limits)
        _verify_repeated_sections(("/before", base.sections), ("/prediction", plan_sections), ("/after", actual.sections))
        _verify_worst(base.run, base.snapshot, base.sections,
                      error_by_segment(base.sections, base.setup.reference_ohm, "/before"), "/before")
        _verify_worst(actual.run, actual.snapshot, actual.sections,
                      error_by_segment(actual.sections, actual.setup.reference_ohm, "/after"), "/after")
        d0 = max(error_by_segment(base.sections, limits.target_ohm, "/before"))
        observed_error = max(error_by_segment(actual.sections, limits.target_ohm, "/after"))
        mismatches = _differences(predicted, observed)
        status = DiffStatus.PLAN_MISMATCH if mismatches.items else DiffStatus.COMPARABLE
        diagnostics = Diagnostics((*plan_notes, *mismatches.items))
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
