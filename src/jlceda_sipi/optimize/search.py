"""Exhaustive O02 search on one continuous interval, with whole-path predictions."""

from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from math import isfinite, log10
from sys import float_info

from jlceda_sipi.channel.network import _sweep_axis, _validate_setup, evaluate
from jlceda_sipi.contracts import (
    Candidate, CandidateStatus, ContractError, Decision, DecisionStatus, Diagnostic, Diagnostics,
    Limits, MeshPolicy, Response, Score, Section, SectionResult, SectionStatus, Segment, Setup,
    Snapshot, Stage, to_document, validate_business,
)
from jlceda_sipi.field import solve
from jlceda_sipi.field.cache import SectionCache

from .constraints import _interval, _nm, _screen, normalize_limits
from .enumerate import enumerate_candidates


Channel = Callable[[Snapshot, Mapping[str, SectionResult], Setup], Response]

# The public v1 mesh-policy example. Baseline and all candidates use the same
# policy, which can be supplied explicitly by the caller.
DEFAULT_MESH_POLICY = MeshPolicy(
    initial_step_m=8.89e-6, far_extent_factor=8, max_expansion_ratio=1.25,
    max_levels=4, max_dof=100_000, max_memory_bytes=536_870_912, max_elapsed_s=30,
    residual_tolerance=1e-9, refinement_rtol=0.01, far_boundary_rtol=0.005,
)


@dataclass(frozen=True, slots=True)
class SegmentEvidence:
    segment: Segment
    section: SectionResult | None
    impedance_rel_error: float | None


@dataclass(frozen=True, slots=True)
class BandEvidence:
    """Extrema over discrete samples only; a null return loss means exact zero reflection."""

    start_hz: float
    stop_hz: float
    sample_count: int
    worst_sdd11_abs: float
    worst_sdd11_hz: float
    min_return_loss_db: float | None
    worst_sdd21_abs: float
    worst_sdd21_hz: float
    max_insertion_loss_db: float


@dataclass(frozen=True, slots=True)
class PathEvidence:
    """A baseline or prediction. A missing band or blocking diagnostic is not a pass."""

    segments: tuple[SegmentEvidence, ...]
    worst_segment: SegmentEvidence | None
    band: BandEvidence | None
    reasons: tuple[str, ...]
    diagnostics: Diagnostics


@dataclass(frozen=True, slots=True)
class CandidateEvidence:
    changed_segments: int
    total_delta_nm: int
    path: PathEvidence | None = None
    diagnostics: Diagnostics = Diagnostics()


@dataclass(frozen=True, slots=True)
class SearchResult:
    """Application evidence, separate from the unchanged K02 Decision wire format.

    ``candidate_evidence[i]`` describes ``decision.candidates[i]``. Selected
    segment IDs and modeled path evidence retain TX-to-RX order. Predictions
    assume the snapshot's stack and reference planes; they do not verify DRC,
    new copper coverage, pad contact or an actual edit.
    """

    decision: Decision
    baseline: PathEvidence | None = None
    candidate_evidence: tuple[CandidateEvidence, ...] = ()
    selected_segment_ids: tuple[str, ...] = ()

    @property
    def rejection_counts(self) -> tuple[tuple[str, int], ...]:
        """Group explicit rejections by reason code, counting a candidate once per code."""
        counts = Counter(
            code
            for candidate in self.decision.candidates if candidate.status == CandidateStatus.REJECTED
            for code in {reason.split(":", 1)[0] for reason in candidate.reasons}
        )
        return tuple(sorted(counts.items()))


def _error(code: str, path: str, message: str) -> ContractError:
    return ContractError(Diagnostics((Diagnostic(Stage.OPTIMIZE, code, path, message),)))


def _validate(record: Snapshot | MeshPolicy | SectionResult | Response) -> None:
    try:
        to_document(record)
    except TypeError as exc:
        raise _error("INVALID_CONTRACT_RECORD", "", str(exc)) from exc
    diagnostics = validate_business(record)
    if diagnostics.blocking:
        raise ContractError(diagnostics)


def _band_indices(axis: tuple[float, ...], limits: Limits) -> range:
    if limits.band is None:
        return range(len(axis))
    indices = []
    for name in ("start_hz", "stop_hz"):
        edge = getattr(limits.band, name)
        index = bisect_left(axis, edge)
        if index == len(axis) or axis[index] != edge:
            raise _error(
                "BAND_ENDPOINT_NOT_SAMPLED", f"/band/{name}",
                f"{edge:g} Hz is not on the actual display grid ({axis[0]:g} to {axis[-1]:g} Hz); "
                "choose a sweep that samples both band endpoints",
            )
        indices.append(index)
    return range(indices[0], indices[1] + 1)


def _band_metrics(
    response: Response, setup: Setup, axis: tuple[float, ...], indices: range, segment_count: int,
) -> BandEvidence:
    if type(response) is not Response:
        raise _error("INVALID_CHANNEL_RESPONSE", "/frequency", "Channel must return a v1 Response")
    _validate(response)
    if response.diagnostics.blocking:
        raise ContractError(response.diagnostics)
    if response.model != setup.model:
        raise _error("CHANNEL_MODEL_MISMATCH", "/model", "Response must use the setup's channel model")
    f = response.frequency
    if f.frequency_hz != axis:
        raise _error("CHANNEL_AXIS_MISMATCH", "/frequency/frequency_hz",
                     "Response must include every sample of the setup's display grid in order")

    # Use raw complex data, not potentially rounded display dB. Strict
    # extremum comparisons retain the earliest sample when tied.
    i11 = i21 = indices.start
    s11, s21 = -1.0, float("inf")
    roundoff = (128 * float_info.epsilon) * segment_count  # Same lossless tolerance as C01.
    for i, (reflection, transmission) in enumerate(zip(f.sdd11, f.sdd21, strict=True)):
        try:
            reflected, transmitted = abs(reflection), abs(transmission)
        except (OverflowError, TypeError):
            raise _error("UNREPRESENTABLE_BAND_METRIC", f"/frequency/frequency_hz/{i}",
                         "Channel must provide usable raw complex samples") from None
        if max(reflected, transmitted) > 1 + roundoff or transmitted == 0:
            raise _error("UNQUALIFIED_CHANNEL_MAGNITUDE", f"/frequency/frequency_hz/{i}",
                         f"Invalid passive-cascade magnitude or zero transmission at {axis[i]:g} Hz")
        if abs(reflected * reflected + transmitted * transmitted - 1) > roundoff:
            raise _error("CHANNEL_POWER_IMBALANCE", f"/frequency/frequency_hz/{i}",
                         f"The v1 lossless two-port does not conserve incident power at {axis[i]:g} Hz")
        if i in indices:
            if reflected > s11:
                i11, s11 = i, reflected
            if transmitted < s21:
                i21, s21 = i, transmitted
    return BandEvidence(
        axis[indices[0]], axis[indices[-1]], len(indices), s11, axis[i11],
        max(0.0, -20 * log10(s11)) if s11 else None, s21, axis[i21], max(0.0, -20 * log10(s21)),
    )


def _section(path: Snapshot, segment: Segment) -> Section:
    stack = path.stack
    return Section(
        kind=stack.kind, width_m=segment.width_m, gap_m=segment.gap_m, trace_m=stack.trace_m,
        lower_m=stack.lower_m, er=stack.er, upper_m=stack.upper_m, coat_m=stack.coat_m,
    )


@dataclass(frozen=True, slots=True)
class _Evaluator:
    setup: Setup
    limits: Limits
    mesh: MeshPolicy
    cache: SectionCache
    channel: Channel
    axis: tuple[float, ...]
    indices: range

    def assess(
        self, path: Snapshot, *, baseline: PathEvidence | None = None, reasons: tuple[str, ...] = (),
    ) -> PathEvidence:
        # Retain the exact converged section records for any unchanged geometry.
        # Resolve a new unique cross section once within this path.
        solved: dict[Section, SectionResult | Diagnostics] = {
            item.section.section: item.section
            for item in (baseline.segments if baseline else ()) if item.section is not None
        }
        diagnostics = []
        findings = list(reasons)
        segments = []
        for i, segment in enumerate(path.segments):
            section = _section(path, segment)
            if section not in solved:
                try:
                    solved[section] = solve(section, self.mesh, refine=True, cache=self.cache)
                except ContractError as exc:
                    solved[section] = exc.diagnostics
            outcome = solved[section]
            location, ids = f"/segments/{i}", segment.p.ids + segment.n.ids
            result = outcome if isinstance(outcome, SectionResult) else None
            error = None
            if result is None:
                findings.append(f"SECTION_FAILED:{segment.id}")
                diagnostics.append(Diagnostic(Stage.OPTIMIZE, "SECTION_FAILED", location,
                                              f"No section result for {segment.id}", primitive_ids=ids))
                diagnostics.extend(replace(item, primitive_ids=ids) for item in outcome.items)
            elif result.status != SectionStatus.CONVERGED or result.values is None:
                code = "SECTION_NOT_CONVERGED" if result.status == SectionStatus.NOT_CONVERGED else "SECTION_FAILED"
                findings.append(f"{code}:{segment.id}")
                diagnostics.append(Diagnostic(Stage.OPTIMIZE, code, location,
                                              f"No converged values for {segment.id}", primitive_ids=ids))
                diagnostics.extend(replace(item, primitive_ids=ids) for item in result.diagnostics.items)
            else:
                try:
                    _validate(result)
                    if result.section != section or result.mesh != self.mesh:
                        raise _error("SECTION_INPUT_MISMATCH", location,
                                     f"Section record does not match geometry or mesh for {segment.id}")
                    error = abs(result.values.zdiff_ohm - self.limits.target_ohm) / self.limits.target_ohm
                    if not isfinite(error):
                        raise _error("UNREPRESENTABLE_IMPEDANCE_ERROR", location,
                                     f"Relative impedance error overflows for {segment.id}")
                except ContractError as exc:
                    error = None
                    findings.append(f"UNQUALIFIED_SECTION:{segment.id}")
                    diagnostics.extend(replace(item, primitive_ids=ids) for item in exc.diagnostics.items)
                else:
                    if error > self.limits.max_impedance_rel_error:
                        findings.append(f"IMPEDANCE_TOLERANCE_EXCEEDED:{segment.id}")
            segments.append(SegmentEvidence(segment, result, error))

        worst = max((item for item in segments if item.impedance_rel_error is not None),
                    key=lambda item: item.impedance_rel_error, default=None)
        metrics = None
        if not any(item.blocking for item in diagnostics):
            sections = {item.segment.id: item.section for item in segments}
            try:
                response = self.channel(path, sections, self.setup)
                metrics = _band_metrics(response, self.setup, self.axis, self.indices, len(segments))
            except ContractError as exc:
                issues = exc.diagnostics.items
                if not exc.diagnostics.blocking:
                    issues += (Diagnostic(Stage.OPTIMIZE, "CHANNEL_EVALUATION_FAILED", "/frequency",
                                          "The channel did not return usable frequency evidence"),)
                findings.extend(dict.fromkeys(item.code for item in issues if item.blocking))
                diagnostics.extend(issues)
            else:
                diagnostics.extend(response.diagnostics.items)
                band = self.limits.band
                if band is not None:
                    if (band.min_return_loss_db is not None and metrics.min_return_loss_db is not None
                            and metrics.min_return_loss_db < band.min_return_loss_db):
                        findings.append("RETURN_LOSS_BELOW_MINIMUM")
                    if (band.max_insertion_loss_db is not None
                            and metrics.max_insertion_loss_db > band.max_insertion_loss_db):
                        findings.append("INSERTION_LOSS_ABOVE_MAXIMUM")
        return PathEvidence(tuple(segments), worst, metrics, tuple(findings), Diagnostics(tuple(diagnostics)))


def _prediction(snapshot: Snapshot, changed: frozenset[str], width_nm: int, gap_nm: int) -> Snapshot:
    try:
        width_m, gap_m = width_nm / 1_000_000_000, gap_nm / 1_000_000_000
        exact = _nm(width_m, "/width_nm") == width_nm and _nm(gap_m, "/gap_nm") == gap_nm
    except (ContractError, OverflowError):
        exact = False
    if not exact:
        raise _error("UNREPRESENTABLE_CANDIDATE_DIMENSION", "/segment_ids",
                     "Candidate dimensions do not round-trip from integer nm to float64 SI")
    # O01 already guaranteed unchanged center distances. Do not move points,
    # invent junctions, reassign primitive IDs, or replace unchanged Segment objects.
    path = replace(snapshot, segments=tuple(
        replace(segment, width_m=width_m, gap_m=gap_m) if segment.id in changed else segment
        for segment in snapshot.segments
    ))
    _validate(path)
    return path


def _order(item: tuple[Candidate, CandidateEvidence]) -> tuple:
    candidate, _ = item
    score = candidate.score
    if score is None:
        return (1, candidate.width_nm, candidate.gap_nm)
    return (
        0, score.worst_impedance_rel_error, score.worst_sdd11_abs, score.changed_segments,
        score.total_delta_nm, candidate.width_nm, candidate.gap_nm,
    )


def search_with_evidence(
    snapshot: Snapshot, setup: Setup, limits: Limits, *, mesh: MeshPolicy = DEFAULT_MESH_POLICY,
    channel: Channel = evaluate, cache: SectionCache | None = None,
) -> SearchResult:
    """Search a finite O01 grid using converged N04 sections and a C01-compatible channel.

    The injected channel (e.g. C03's ``evaluate_eye``) must honor the same
    directed path, setup and C01 display grid. Explicit band endpoints must
    both equal actual float64 samples; score all grid points in that closed
    interval. Without a band, score the whole actual display sweep. No
    interpolation, extrapolation or continuous-band claim is made.

    Process bounds apply to the selected interval; impedance applies to the
    whole path. Baseline dimensions need not occur on the search axes. KEEP
    does not enumerate candidates. Oversized grids are refused, not truncated.
    """
    try:
        if (type(snapshot) is not Snapshot or type(setup) is not Setup or type(limits) is not Limits
                or type(mesh) is not MeshPolicy):
            raise _error("INVALID_OPTIMIZATION_INPUT", "", "Use a v1 Snapshot, Setup, Limits and MeshPolicy")
        limits = normalize_limits(limits)
        interval = _interval(snapshot, limits)
        _validate_setup(setup)
        if snapshot.pair != setup.selection.pair:
            raise _error("CHANNEL_PORT_MISMATCH", "/selection/pair",
                         "Use the snapshot's TX/RX direction and ordered P/N endpoints")
        _validate(mesh)
        axis = tuple(_sweep_axis(setup.frequency).tolist())
        indices = _band_indices(axis, limits)
    except (ContractError, TypeError) as exc:
        diagnostics = (exc.diagnostics if isinstance(exc, ContractError)
                       else _error("INVALID_OPTIMIZATION_INPUT", "", str(exc)).diagnostics)
        return SearchResult(Decision(DecisionStatus.INSUFFICIENT, (), False, diagnostics=diagnostics))

    selected = tuple(item.id for item in interval)
    evaluator = _Evaluator(setup, limits, mesh, cache if cache is not None else SectionCache(), channel, axis, indices)
    base_reasons = tuple(
        f"{reason}:{item.id}"
        for item in interval
        if (screen := _screen((item,), limits, item.width_nm, item.gap_nm)).status == CandidateStatus.REJECTED
        for reason in screen.reasons
    )
    baseline = evaluator.assess(snapshot, reasons=base_reasons)
    if baseline.diagnostics.blocking:
        decision = Decision(DecisionStatus.INSUFFICIENT, (), False, diagnostics=baseline.diagnostics)
        return SearchResult(decision, baseline, selected_segment_ids=selected)
    if not baseline.reasons:
        decision = Decision(DecisionStatus.KEEP, (), False, diagnostics=baseline.diagnostics)
        return SearchResult(decision, baseline, selected_segment_ids=selected)

    trials = []
    for candidate in enumerate_candidates(snapshot, limits):
        w, g = candidate.width_nm, candidate.gap_nm
        changed = frozenset(item.id for item in interval if (w, g) != (item.width_nm, item.gap_nm))
        cost = sum(abs(w - item.width_nm) + abs(g - item.gap_nm) for item in interval)
        evidence = CandidateEvidence(len(changed), cost)
        if candidate.status != CandidateStatus.REJECTED:
            reviews = tuple(reason for reason in candidate.reasons if reason.startswith("MANUAL_REVIEW:"))
            try:
                if reviews:
                    raise _error(
                        "UNMODELED_CENTERLINE_TRANSITION", "/segment_ids",
                        "v1 cannot verify moved centerlines at junctions and directed pads; redraw and re-extract",
                    )
                # Pure no-op candidates already have this exact whole-path evaluation.
                trial = (evaluator.assess(_prediction(snapshot, changed, w, g), baseline=baseline)
                         if changed else baseline)
            except ContractError as exc:
                evidence = replace(evidence, diagnostics=exc.diagnostics)
                candidate = replace(candidate, reasons=(*reviews, *(item.code for item in exc.diagnostics.items)))
            else:
                evidence = replace(evidence, path=trial, diagnostics=trial.diagnostics)
                if trial.diagnostics.blocking:
                    candidate = replace(candidate, reasons=trial.reasons)
                elif trial.reasons:
                    candidate = replace(candidate, status=CandidateStatus.REJECTED, reasons=trial.reasons)
                else:
                    score = Score(trial.worst_segment.impedance_rel_error, trial.band.worst_sdd11_abs,
                                  len(changed), cost)
                    candidate = replace(candidate, status=CandidateStatus.FEASIBLE, reasons=(), score=score)
        trials.append((candidate, evidence))

    trials.sort(key=_order)
    candidates = tuple(candidate for candidate, _ in trials)
    unknown = sum(candidate.status == CandidateStatus.UNKNOWN for candidate in candidates)
    if candidates[0].status == CandidateStatus.FEASIBLE:
        status, preferred = DecisionStatus.CHANGE, 0
    elif unknown:
        status, preferred = DecisionStatus.INSUFFICIENT, None
    else:
        status, preferred = DecisionStatus.INFEASIBLE, None
    notes = list(baseline.diagnostics.items)
    if unknown:
        message = (f"{unknown} candidate(s) could not be verified; "
                   + ("the recommendation is the best verified, not a proven global optimum"
                      if preferred is not None else "unknowns prevent an infeasibility conclusion"))
        notes.append(Diagnostic(Stage.OPTIMIZE, "SEARCH_HAS_UNKNOWN", "/candidates", message,
                                blocking=preferred is None))
    decision = Decision(status, candidates, True, preferred, Diagnostics(tuple(notes)))
    return SearchResult(decision, baseline, tuple(evidence for _, evidence in trials), selected)


def search(
    snapshot: Snapshot, setup: Setup, limits: Limits, *, mesh: MeshPolicy = DEFAULT_MESH_POLICY,
    channel: Channel = evaluate, cache: SectionCache | None = None,
) -> Decision:
    """Return the v1 Decision; use ``search_with_evidence`` for detailed results."""
    return search_with_evidence(snapshot, setup, limits, mesh=mesh, channel=channel, cache=cache).decision
