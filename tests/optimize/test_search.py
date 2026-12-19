"""O02 state/ordering contracts and a public synthetic N04+C01 integration."""

from dataclasses import replace
from importlib import import_module
from itertools import product
from math import log10, nextafter, sqrt
from pathlib import Path

import pytest

from jlceda_sipi.channel.network import evaluate
from jlceda_sipi.contracts import (
    BandLimit, CandidateStatus, ContractError, CoverageIssue, Decision, DecisionStatus, Diagnostic,
    Diagnostics, FrequencyResponse, FrequencySweep, Limits, MeshLevel, Response, SectionResult,
    SectionStatus, SectionValues, Setup, Snapshot, Stage, dumps, loads, validate_business,
)
from jlceda_sipi.field.cache import SectionCache
from jlceda_sipi.optimize import DEFAULT_MESH_POLICY, search, search_with_evidence


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
SEARCH_MODULE = import_module("jlceda_sipi.optimize.search")


@pytest.fixture
def example():
    return (
        loads(Snapshot, (EXAMPLES / "design/neck.snapshot.json").read_bytes()),
        loads(Setup, (EXAMPLES / "contracts/setup.v1.json").read_bytes()),
        loads(Limits, (EXAMPLES / "contracts/limits.v1.json").read_bytes()),
    )


@pytest.fixture
def compact(example):
    snapshot, setup, limits = example
    return snapshot, replace(setup, frequency=FrequencySweep(0, 3e9, 1e9)), limits


@pytest.fixture
def install_section_test_double(monkeypatch):
    """Assign controlled impedance values for orchestration, not physical reference data."""
    def install(impedances):
        calls = []

        def section_test_double(section, mesh, *, refine, cache):
            assert refine
            calls.append((section, mesh, cache))
            z = impedances[round(section.width_m * 1e9)]
            if z is None:
                return SectionResult(
                    "0" * 64, "o02-test-double", section, mesh, SectionStatus.NOT_CONVERGED, (), (),
                    diagnostics=Diagnostics((Diagnostic(Stage.FIELD, "TEST_REFINEMENT_FAILED",
                                                        "/levels", "Numerical failure test double"),)),
                )
            delay = 6e-9
            cap, ind = 2 * delay / z, z * delay / 2
            c = ((cap, 0.0), (0.0, cap))
            return SectionResult(
                "0" * 64, "o02-test-double", section, mesh, SectionStatus.CONVERGED,
                (MeshLevel(1, "base", 1e-6, 100, 1, 0, 0, z, delay),
                 MeshLevel(2, "base", 5e-7, 200, 1, 0, 0, z, delay)),
                ("Test double, not a reference solution",),
                SectionValues(c, c, ((ind, 0.0), (0.0, ind)), z, delay),
            )

        monkeypatch.setattr(SEARCH_MODULE, "solve", section_test_double)
        return calls

    return install


def _frequency_response_test_double(setup, reflections, axis=(0.0, 1e9, 2e9, 3e9)):
    """Supply analytic magnitudes but deliberately uninformative finite display columns."""
    raw = tuple(map(complex, reflections))
    transmission = tuple(complex(sqrt(1 - abs(value)**2)) for value in raw)
    return Response(setup.model, FrequencyResponse(
        axis, raw, transmission, tuple(t / 2 for t in transmission), raw, (0.0,) * len(axis),
        tuple(None if v == 0 else 99.0 for v in raw), tuple(v == 0 for v in raw),
    ))


def _assert_wire(decision):
    assert not validate_business(decision).blocking
    assert loads(Decision, dumps(decision)) == decision


def _unexpected_channel(*args):
    pytest.fail("unqualified input/sections reached the channel")


def test_neck_real_n04_c01_whole_chain_and_each_rejection(example):
    snapshot, setup, limits = example
    before = tuple(map(dumps, example))
    calls = []
    cache = SectionCache()

    def inspecting_c01(path, sections, injected_setup):
        assert path.pair is snapshot.pair and path.stack is snapshot.stack
        assert path.segments[0] is snapshot.segments[0] and path.segments[2] is snapshot.segments[2]
        assert path.segments[1].p is snapshot.segments[1].p
        assert path.segments[1].n is snapshot.segments[1].n
        assert tuple(sections) == ("in", "neck", "out")
        assert injected_setup is setup
        assert all(result.mesh is DEFAULT_MESH_POLICY for result in sections.values())
        assert all(result.solver_version == "fv2d-n04-v1" for result in sections.values())
        if calls:
            assert sections["in"] is calls[0][1]["in"] and sections["out"] is calls[0][1]["out"]
        calls.append((path, sections))
        return evaluate(path, sections, injected_setup)

    result = search_with_evidence(snapshot, setup, limits, channel=inspecting_c01, cache=cache)
    decision, base = result.decision, result.baseline
    assert decision.status == DecisionStatus.CHANGE and decision.complete and decision.preferred_index == 0
    assert len(calls) == len(cache) == 3  # baseline + two distinct fixed-centerline changes
    assert calls[0][0] is snapshot
    assert result.selected_segment_ids == ("neck",)
    assert base.worst_segment.segment.id == "neck"
    assert base.worst_segment.segment.p.ids + base.worst_segment.segment.n.ids == ("P2", "N2")
    assert base.worst_segment.impedance_rel_error == pytest.approx(0.147067320524663, abs=1e-8)
    assert base.band.sample_count == 1191 and base.band.worst_sdd11_hz == 4.47e9
    assert base.band.worst_sdd11_abs == pytest.approx(0.200636465708965, abs=1e-8)
    assert [(c.width_nm, c.gap_nm) for c in decision.candidates[:2]] == [(127_000, 127_000), (100_000, 154_000)]
    first, second = decision.candidates[:2]
    assert first.score.worst_impedance_rel_error == pytest.approx(0.064044477842221, abs=1e-8)
    assert first.score.worst_sdd11_abs == pytest.approx(0.0660908044104943, abs=1e-8)
    assert first.score.changed_segments == 1 and first.score.total_delta_nm == 84_000
    assert second.score.worst_impedance_rel_error == pytest.approx(0.065742658724478, abs=1e-8)
    assert second.score.worst_sdd11_abs == pytest.approx(0.146204109451733, abs=1e-8)
    assert result.candidate_evidence[0].path.worst_segment.segment.id in ("in", "neck", "out")
    assert result.rejection_counts == (
        ("FIXED_CENTERLINES", 6), ("IMPEDANCE_TOLERANCE_EXCEEDED", 1), ("TOTAL_WIDTH_EXCEEDED", 2),
    )
    print(f"\nSynthetic neck baseline: {base.worst_segment.segment.id}, "
          f"relative error={base.worst_segment.impedance_rel_error:.12g}, "
          f"max |SDD11|={base.band.worst_sdd11_abs:.12g} at {base.band.worst_sdd11_hz:g} Hz")
    for c in decision.candidates:
        print(f"  {c.width_nm}/{c.gap_nm} nm: {c.status}, {c.score or ', '.join(c.reasons)}")
    assert before == tuple(map(dumps, example))
    _assert_wire(decision)


def test_keep_baseline_outside_axes_but_inside_process(compact, install_section_test_double):
    snapshot, setup, limits = compact
    calls = install_section_test_double({85_000: 100.0, 127_000: 100.0})
    result = search_with_evidence(snapshot, setup, replace(limits, width_nm=(100_000,), gap_nm=(154_000,)))
    assert result.decision.status == DecisionStatus.KEEP and result.decision.preferred_index is None
    assert not result.decision.complete and not result.decision.candidates
    assert not result.baseline.reasons and len(calls) == 2
    _assert_wire(result.decision)


def test_infeasible_preserves_explicit_geometry_and_base_failure(compact, install_section_test_double):
    snapshot, setup, limits = compact
    calls = install_section_test_double({85_000: 100.0, 127_000: 100.0})
    result = search_with_evidence(snapshot, setup, replace(limits, max_total_width_nm=290_000))
    assert result.decision.status == DecisionStatus.INFEASIBLE and result.decision.complete
    assert result.baseline.reasons == ("TOTAL_WIDTH_EXCEEDED:neck",)
    assert len(result.decision.candidates) == 9 and len(calls) == 2
    assert all(c.status == CandidateStatus.REJECTED and "TOTAL_WIDTH_EXCEEDED" in c.reasons
               for c in result.decision.candidates)
    assert ("TOTAL_WIDTH_EXCEEDED", 9) in result.rejection_counts
    _assert_wire(result.decision)


def test_unselected_electrical_failure_blocks_whole_path(compact, install_section_test_double):
    snapshot, setup, limits = compact
    install_section_test_double({85_000: 125.0, 100_000: 100.0, 127_000: 115.0})
    only_mid = replace(limits, width_nm=(100_000,), gap_nm=(154_000,))
    result = search_with_evidence(snapshot, setup, only_mid)
    assert result.decision.status == DecisionStatus.INFEASIBLE
    item, = result.decision.candidates
    assert item.reasons == ("IMPEDANCE_TOLERANCE_EXCEEDED:in", "IMPEDANCE_TOLERANCE_EXCEEDED:out")
    assert result.candidate_evidence[0].path.worst_segment.segment.id == "in"
    assert result.rejection_counts == (("IMPEDANCE_TOLERANCE_EXCEEDED", 1),)
    _assert_wire(result.decision)


@pytest.mark.parametrize("with_feasible", [False, True])
def test_nonconverged_is_unknown_never_a_violation(compact, install_section_test_double, with_feasible):
    snapshot, setup, limits = compact
    install_section_test_double({85_000: 120.0, 100_000: None, 127_000: 100.0})
    w, g = ((100_000, 127_000), (154_000, 127_000)) if with_feasible else ((100_000,), (154_000,))
    result = search_with_evidence(snapshot, setup, replace(limits, width_nm=w, gap_nm=g))
    decision = result.decision
    assert decision.status == (DecisionStatus.CHANGE if with_feasible else DecisionStatus.INSUFFICIENT)
    assert decision.complete and decision.diagnostics.blocking != with_feasible
    i, = (i for i, c in enumerate(decision.candidates) if c.status == CandidateStatus.UNKNOWN)
    assert decision.candidates[i].reasons == ("SECTION_NOT_CONVERGED:neck",)
    trial = result.candidate_evidence[i].path
    assert trial.band is None
    assert trial.segments[1].section.status == SectionStatus.NOT_CONVERGED
    assert any(d.code == "TEST_REFINEMENT_FAILED" and d.primitive_ids == ("P2", "N2")
               for d in trial.diagnostics.items)
    note, = decision.diagnostics.items
    assert note.code == "SEARCH_HAS_UNKNOWN"
    assert ("best verified" in note.message) == with_feasible
    _assert_wire(decision)


def test_baseline_solve_failure_stops_search(compact):
    snapshot, setup, limits = compact
    result = search_with_evidence(snapshot, setup, limits, mesh=replace(DEFAULT_MESH_POLICY, max_dof=1),
                                  channel=_unexpected_channel)
    assert result.decision.status == DecisionStatus.INSUFFICIENT and not result.decision.complete
    assert not result.decision.candidates and result.baseline.band is None
    assert all(item.section.status != SectionStatus.CONVERGED for item in result.baseline.segments)
    _assert_wire(result.decision)


@pytest.mark.parametrize("case, code", [
    ("budget", "CANDIDATE_BUDGET_EXCEEDED"), ("bounds", "REVERSED_LIMIT"),
    ("plane", "REFERENCE_NOT_CONTINUOUS"), ("unsupported", "INCOMPLETE_COVERAGE"),
    ("reverse", "CHANNEL_PORT_MISMATCH"), ("swap", "CHANNEL_PORT_MISMATCH"),
    ("off_grid", "OFF_NM_GRID"), ("interval", "NONCONTIGUOUS_INTERVAL"),
    ("model", "UNSUPPORTED_CHANNEL_MODEL"), ("mutable", "INVALID_OPTIMIZATION_INPUT"),
])
def test_invalid_inputs_fail_before_solve(compact, monkeypatch, case, code):
    snapshot, setup, limits = compact
    start, neck, end = snapshot.segments
    if case == "budget":
        limits = replace(limits, max_candidates=8)
    elif case == "bounds":
        limits = replace(limits, min_gap_nm=169_001)
    elif case == "plane":
        snapshot = replace(snapshot, segments=(start, replace(neck, plane="gap"), end))
    elif case == "unsupported":
        snapshot = replace(snapshot, issues=(CoverageIssue("VIA", ("P2",), "Unmodeled via"),))
    elif case == "reverse":
        pair = setup.selection.pair
        p = replace(pair.p, from_pad=pair.p.to_pad, to_pad=pair.p.from_pad)
        setup = replace(setup, selection=replace(setup.selection, pair=replace(pair, p=p)))
    elif case == "swap":
        pair = setup.selection.pair
        setup = replace(setup, selection=replace(setup.selection, pair=replace(pair, p=pair.n, n=pair.p)))
    elif case == "off_grid":
        snapshot = replace(snapshot, segments=(start, replace(neck, width_m=neck.width_m + 0.5e-9), end))
    elif case == "interval":
        limits = replace(limits, segment_ids=("in", "out"))
    elif case == "model":
        setup = replace(setup, model=replace(setup.model, version="unrecognized"))
    elif case == "mutable":
        limits = replace(limits, width_nm=list(limits.width_nm))
    monkeypatch.setattr(SEARCH_MODULE, "solve", lambda *args, **kwargs: pytest.fail("unqualified input reached N04"))
    decision = search(snapshot, setup, limits, channel=_unexpected_channel)
    assert decision.status == DecisionStatus.INSUFFICIENT and not decision.complete and not decision.candidates
    assert code in {item.code for item in decision.diagnostics.items}
    _assert_wire(decision)


def test_signed_centerline_shift_is_review_only(compact, install_section_test_double):
    snapshot, setup, limits = compact
    calls = install_section_test_double({85_000: 120.0, 127_000: 100.0})
    result = search_with_evidence(snapshot, setup, replace(
        limits, width_nm=(100_000,), gap_nm=(154_001,), move_centerlines=True,
    ))
    assert result.decision.status == DecisionStatus.INSUFFICIENT and result.decision.complete
    item, = result.decision.candidates
    assert item.status == CandidateStatus.UNKNOWN
    assert item.reasons == ("MANUAL_REVIEW:P_nm=1/2,N_nm=-1/2:neck", "UNMODELED_CENTERLINE_TRANSITION")
    evidence, = result.candidate_evidence
    assert evidence.path is None and evidence.diagnostics.blocking
    assert (evidence.changed_segments, evidence.total_delta_nm, len(calls)) == (1, 29_999, 2)
    _assert_wire(result.decision)


def test_multisegment_cost_and_reordering_are_deterministic(compact, install_section_test_double):
    snapshot, setup, limits = compact
    start, neck, end = snapshot.segments
    snapshot = replace(snapshot, segments=(replace(start, locked=False), neck, end))
    install_section_test_double({85_000: 100.0, 100_000: 100.0, 127_000: 100.0})
    limits = replace(limits, segment_ids=("neck", "in"), min_width_nm=90_000, max_gap_nm=164_000)
    result = search_with_evidence(snapshot, setup, limits)
    reversed_axes = replace(
        limits, segment_ids=tuple(reversed(limits.segment_ids)), width_nm=tuple(reversed(limits.width_nm)),
        gap_nm=(*reversed(limits.gap_nm), 154_000),
    )
    assert result == search_with_evidence(snapshot, setup, reversed_axes)
    assert result.selected_segment_ids == ("in", "neck")
    first, second = result.decision.candidates[:2]
    assert (first.width_nm, second.width_nm) == (127_000, 100_000)
    assert first.score.worst_impedance_rel_error == second.score.worst_impedance_rel_error
    assert first.score.worst_sdd11_abs == second.score.worst_sdd11_abs
    assert (first.score.changed_segments, second.score.changed_segments) == (1, 2)
    assert first.score.total_delta_nm == second.score.total_delta_nm == 84_000
    assert result.candidate_evidence[0].path.segments[0].segment is snapshot.segments[0]
    _assert_wire(result.decision)


@pytest.mark.parametrize("priority", ["impedance", "reflection", "cost", "width"])
def test_lexicographic_order_matches_independent_small_grid(compact, install_section_test_double, priority):
    snapshot, setup, limits = compact
    start, neck, end = snapshot.segments
    snapshot = replace(snapshot, segments=(start, replace(neck, width_m=100e-6, gap_m=154e-6), end))
    # Widths on either side of the baseline have identical modification cost.
    w_small, w_large = 90_000, (105_000 if priority == "cost" else 110_000)
    widths, gaps = (w_large, w_small), (254_000 - w_small, 254_000 - w_large)
    limits = replace(limits, width_nm=widths, gap_nm=gaps)
    z = {w_small: nextafter(100.0, 101.0) if priority == "impedance" else 100.0, w_large: 100.0}
    gamma = {w_small: 0.05, w_large: nextafter(0.05, 0) if priority == "reflection" else 0.05}
    install_section_test_double({85_000: 120.0, 100_000: 120.0, 127_000: 100.0, **z})

    def reflection_test_double(path, sections, injected_setup):
        width = round(path.segments[1].width_m * 1e9)
        return _frequency_response_test_double(injected_setup, (0.0, gamma.get(width, 0.25) * 1j, 0.0, 0.0))

    result = search_with_evidence(snapshot, setup, limits, channel=reflection_test_double)
    expected = sorted(
        (abs(z[w] - 100) / 100, gamma[w], 1, abs(w - 100_000) + abs(g - 154_000), w, g)
        for w, g in product(widths, gaps) if w + g == 254_000 and 2 * w + g <= 381_000
    )
    actual = [(c.score.worst_impedance_rel_error, c.score.worst_sdd11_abs, c.score.changed_segments,
               c.score.total_delta_nm, c.width_nm, c.gap_nm)
              for c in result.decision.candidates if c.status == CandidateStatus.FEASIBLE]
    assert actual == expected and result.decision.preferred_index == 0
    assert actual[0][-2] == (w_small if priority == "width" else w_large)
    _assert_wire(result.decision)


def test_closed_band_scores_raw_data_and_threshold_equality(compact, install_section_test_double):
    snapshot, setup, limits = compact
    install_section_test_double({85_000: 100.0, 100_000: 100.0, 127_000: 100.0})

    def band_response_test_double(path, sections, injected_setup):
        return _frequency_response_test_double(injected_setup, (0.91, 0.1j, -0.2, -0.9j))

    band_only = BandLimit(1e9, 2e9)
    limited = replace(limits, width_nm=(100_000,), gap_nm=(154_000,), band=band_only)
    result = search_with_evidence(snapshot, setup, limited, channel=band_response_test_double)
    assert result.decision.status == DecisionStatus.KEEP
    band = result.baseline.band
    assert (band.start_hz, band.stop_hz, band.sample_count) == (1e9, 2e9, 2)
    assert band.worst_sdd11_abs == 0.2 and band.worst_sdd11_hz == 2e9
    assert band.min_return_loss_db == -20 * log10(0.2)
    assert band.max_insertion_loss_db == -20 * log10(sqrt(1 - 0.2**2))
    exact = replace(band_only, min_return_loss_db=band.min_return_loss_db,
                    max_insertion_loss_db=band.max_insertion_loss_db)
    assert search(snapshot, setup, replace(limited, band=exact),
                  channel=band_response_test_double).status == DecisionStatus.KEEP
    strict = replace(exact, min_return_loss_db=nextafter(exact.min_return_loss_db, float("inf")),
                     max_insertion_loss_db=nextafter(exact.max_insertion_loss_db, 0))
    result = search_with_evidence(snapshot, setup, replace(limited, band=strict), channel=band_response_test_double)
    assert result.decision.status == DecisionStatus.INFEASIBLE
    reasons = ("RETURN_LOSS_BELOW_MINIMUM", "INSERTION_LOSS_ABOVE_MAXIMUM")
    assert result.baseline.reasons == result.decision.candidates[0].reasons == reasons
    assert result.candidate_evidence[0].path.band == band
    _assert_wire(result.decision)


def test_exact_zero_reflection_and_unaligned_default_stop(compact, install_section_test_double):
    snapshot, setup, limits = compact
    install_section_test_double({85_000: 100.0, 127_000: 100.0})
    setup = replace(setup, frequency=FrequencySweep(0, 3.1e9, 1e9))

    def matched_response_test_double(path, sections, injected_setup):
        return _frequency_response_test_double(injected_setup, (0.0,) * 4)

    result = search_with_evidence(snapshot, setup, limits, channel=matched_response_test_double)
    assert result.decision.status == DecisionStatus.KEEP
    assert result.baseline.band.stop_hz == 3e9
    strict = BandLimit(1e9, 3e9, min_return_loss_db=1000, max_insertion_loss_db=0)
    result = search_with_evidence(snapshot, setup, replace(limits, band=strict), channel=matched_response_test_double)
    band = result.baseline.band
    assert result.decision.status == DecisionStatus.KEEP
    assert band.worst_sdd11_abs == 0 and band.min_return_loss_db is None and band.worst_sdd11_hz == 1e9
    assert band.worst_sdd21_abs == 1 and band.max_insertion_loss_db == 0
    _assert_wire(result.decision)


@pytest.mark.parametrize("start, stop, edge", [(0.5e9, 2e9, "start_hz"), (0, 3.1e9, "stop_hz"),
                                              (0, 4e9, "stop_hz")])
def test_explicit_band_endpoints_must_be_covered(compact, start, stop, edge):
    snapshot, setup, limits = compact
    setup = replace(setup, frequency=FrequencySweep(0, 3.1e9, 1e9))
    decision = search(snapshot, setup, replace(limits, band=BandLimit(start, stop)), channel=_unexpected_channel)
    assert decision.status == DecisionStatus.INSUFFICIENT and not decision.complete
    issue, = decision.diagnostics.items
    assert (issue.code, issue.path) == ("BAND_ENDPOINT_NOT_SAMPLED", f"/band/{edge}")
    _assert_wire(decision)


@pytest.mark.parametrize("stage", ["baseline", "candidate"])
@pytest.mark.parametrize("malformed, code", [
    ("short_axis", "CHANNEL_AXIS_MISMATCH"), ("wrong_axis", "CHANNEL_AXIS_MISMATCH"),
    ("short_column", "SHAPE_MISMATCH"), ("wrong_model", "CHANNEL_MODEL_MISMATCH"),
    ("mutable_series", "INVALID_CONTRACT_RECORD"), ("nonpassive", "UNQUALIFIED_CHANNEL_MAGNITUDE"),
    ("zero_s21", "UNQUALIFIED_CHANNEL_MAGNITUDE"), ("power_imbalance", "CHANNEL_POWER_IMBALANCE"),
    ("blocked", "TEST_BAD_CHANNEL"),
    ("empty_exception", "CHANNEL_EVALUATION_FAILED"), ("nonblocking_exception", "CHANNEL_EVALUATION_FAILED"),
])
def test_unusable_channel_evidence_is_not_a_pass(compact, install_section_test_double, stage, malformed, code):
    snapshot, setup, limits = compact
    z_neck = 100.0 if malformed == "power_imbalance" and stage == "baseline" else 120.0
    install_section_test_double({85_000: z_neck, 100_000: 100.0, 127_000: 100.0})
    limits = replace(limits, width_nm=(100_000,), gap_nm=(154_000,))
    if malformed == "power_imbalance":
        limits = replace(limits, band=BandLimit(1e9, 1e9, min_return_loss_db=10, max_insertion_loss_db=0.1))
    notes = Diagnostics((Diagnostic(Stage.CHANNEL, "TEST_BAD_CHANNEL", "/frequency", "Test-only diagnostic",
                                    blocking=malformed != "nonblocking_exception"),))

    def malformed_response_test_double(path, sections, injected_setup):
        real = evaluate(path, sections, injected_setup)
        if (path is snapshot) != (stage == "baseline"):
            return real
        f = real.frequency
        if malformed == "short_axis":
            return _frequency_response_test_double(setup, (0.0, 0.0), (0, 3e9))
        if malformed == "wrong_axis":
            return replace(real, frequency=replace(f, frequency_hz=(0, 1e9, 2.25e9, 3e9)))
        if malformed == "short_column":
            return replace(real, frequency=replace(f, sdd11=f.sdd11[:-1]))
        if malformed == "wrong_model":
            return replace(real, model=replace(real.model, version="wrong"))
        if malformed == "mutable_series":
            return replace(real, frequency=replace(f, sdd21=list(f.sdd21)))
        if malformed == "nonpassive":
            return replace(real, frequency=replace(f, sdd21=(1.01 + 0j, *f.sdd21[1:])))
        if malformed == "zero_s21":
            return replace(real, frequency=replace(f, sdd21=(0j, *f.sdd21[1:])))
        if malformed == "power_imbalance":
            # 0.18 reflection passes the return loss threshold. The physical
            # paired transmission fails insertion loss; a forged unity SDD21
            # would conceal that failure without exceeding 1 individually.
            physical = _frequency_response_test_double(setup, (0j, 0.18j, 0j, 0j))
            f = physical.frequency
            assert -20 * log10(abs(f.sdd11[1])) >= limits.band.min_return_loss_db
            assert -20 * log10(abs(f.sdd21[1])) > limits.band.max_insertion_loss_db
            return replace(physical, frequency=replace(f, sdd21=(f.sdd21[0], 1 + 0j, *f.sdd21[2:])))
        if malformed == "empty_exception":
            raise ContractError(Diagnostics())
        if malformed == "nonblocking_exception":
            raise ContractError(notes)
        return replace(real, diagnostics=notes)

    result = search_with_evidence(snapshot, setup, limits, channel=malformed_response_test_double)
    assert result.decision.status == DecisionStatus.INSUFFICIENT
    assert result.decision.complete == (stage == "candidate")
    if stage == "candidate":
        trial, = result.candidate_evidence
        assert result.decision.candidates[0].status == CandidateStatus.UNKNOWN
        assert not result.rejection_counts
        path = trial.path
    else:
        assert not result.decision.candidates
        path = result.baseline
    assert path.band is None and code in {d.code for d in path.diagnostics.items}
    if malformed == "power_imbalance":
        issue, = path.diagnostics.items
        assert issue.path == "/frequency/frequency_hz/1" and issue.blocking
    if malformed == "nonblocking_exception":
        assert notes.items[0] in path.diagnostics.items
    _assert_wire(result.decision)
