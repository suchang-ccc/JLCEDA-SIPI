"""C01 checks with synthetic section-result doubles and the independent V01 T1 oracle."""

from collections.abc import Mapping
from dataclasses import replace
import json
from math import log10, nextafter
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from jlceda_sipi.channel.network import MODEL, evaluate, evaluate_frequency
from jlceda_sipi.contracts import (
    ContractError, Diagnostic, Diagnostics, FrequencySweep, MeshLevel, MeshPolicy, Response,
    Section, SectionResult, SectionStatus, SectionValues, Setup, Snapshot, Stage, dumps,
    loads, validate_business,
)

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
PROTOCOL = ROOT / "benchmarks" / "protocol"


def section_result_test_double(section, mesh, z, delay):
    """Build a valid contract record; these values are not field-solver output."""
    cap, ind = 2 * delay / z, z * delay / 2
    c = ((cap, 0.0), (0.0, cap))
    values = SectionValues(c, c, ((ind, 0.0), (0.0, ind)), z, delay)
    return SectionResult(
        section_key="0" * 64, solver_version="network-test-double", section=section, mesh=mesh,
        status=SectionStatus.CONVERGED, values=values,
        levels=(MeshLevel(0, "base", 1e-6, 50, 1, 0.0, 0.0, z, delay),
                MeshLevel(1, "base", 5e-7, 100, 1, 0.0, 0.0, z, delay)),
        assumptions=("Analytically prescribed transmission line; not a field-solver result",),
    )


@pytest.fixture
def make_path_test_double():
    base = loads(Snapshot, (EXAMPLES / "design" / "neck.snapshot.json").read_bytes())
    setup = loads(Setup, (EXAMPLES / "contracts" / "setup.v1.json").read_bytes())
    mesh = loads(MeshPolicy, (EXAMPLES / "contracts" / "mesh-policy.v1.json").read_bytes())

    def make(impedances, lengths_m=None, delay=5e-9):
        if lengths_m is None:
            lengths_m = [0.05] * len(impedances)
        segments, results = [], {}
        x = 0.0
        for i, (z, length) in enumerate(zip(impedances, lengths_m, strict=True)):
            template = base.segments[i]
            end = x + length
            segment = replace(
                template,
                p=replace(template.p, start_m=(x, template.p.start_m[1]), end_m=(end, template.p.end_m[1])),
                n=replace(template.n, start_m=(x, template.n.start_m[1]), end_m=(end, template.n.end_m[1])),
            )
            section = Section(
                kind=base.stack.kind, width_m=segment.width_m, gap_m=segment.gap_m,
                trace_m=base.stack.trace_m, lower_m=base.stack.lower_m, er=base.stack.er,
                upper_m=base.stack.upper_m, coat_m=base.stack.coat_m,
            )
            segments.append(segment)
            results[segment.id] = section_result_test_double(section, mesh, z, delay)
            x = end
        return replace(base, segments=tuple(segments)), results, setup

    return make


def test_t1_full_complex_sweep_matches_independent_v01_oracle(make_path_test_double):
    path, sections, setup = make_path_test_double([100.0, 100.0, 100.0], [0.03, 0.02, 0.07])
    response = evaluate(path, sections, setup)
    trace = response.frequency
    oracle = subprocess.run(
        [sys.executable, "-B", str(PROTOCOL / "run_v01.py"), "analytic", "--case", "T1", "--curves"],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    rows = np.asarray(json.loads(oracle.stdout)["cases"]["T1"]["curve"]["rows"])
    limits = json.loads((PROTOCOL / "tolerances-v1.json").read_text(encoding="utf-8"))["T1"]
    assert len(trace.frequency_hz) == limits["frequency_points"]
    np.testing.assert_array_equal(trace.frequency_hz, rows[:, 0])
    np.testing.assert_allclose(trace.sdd21, rows[:, 1] + 1j * rows[:, 2], atol=1e-13, rtol=0)
    np.testing.assert_array_equal(trace.sdd11, rows[:, 3] + 1j * rows[:, 4])
    np.testing.assert_allclose(trace.load_over_open, 0.5 * np.asarray(trace.sdd21), atol=1e-15, rtol=0)
    np.testing.assert_array_equal(trace.gamma_in, trace.sdd11)

    magnitude_db = float(np.max(np.abs(20 * np.log10(np.abs(trace.sdd21)))))
    reflection = max(map(abs, trace.sdd11))
    phase = np.unwrap(np.angle(trace.sdd21))
    delay_ps = float(-np.polyfit(trace.frequency_hz, phase, 1)[0] / (2 * np.pi) * 1e12)
    assert magnitude_db <= limits["sdd21_abs_deviation_from_zero_db_max"]
    assert reflection <= limits["sdd11_linear_magnitude_max"]
    assert abs(delay_ps - limits["fitted_delay_target_ps"]) <= limits["fitted_delay_abs_error_ps_max"]
    print(f"T1: {len(rows)} points; max |SDD21| dB deviation {magnitude_db:.6g}; "
          f"max |SDD11| {reflection:.6g}; fitted delay {delay_ps:.12g} ps")

    assert response.model == MODEL
    assert response.timebase is response.tdr is response.eye is None
    assert not validate_business(response).blocking
    encoded = dumps(response)
    assert "NaN" not in encoded and "Infinity" not in encoded
    assert loads(Response, encoded) == response


def test_asymmetric_quarter_waves_use_path_order_and_real_terminations(make_path_test_double):
    path, sections, setup = make_path_test_double([75.0, 125.0])
    setup = replace(setup, source_ohm=50.0, load_ohm=200.0)
    # Input mapping order is deliberately RX→TX; path order is TX→RX.
    sections = dict(reversed(tuple(sections.items())))
    trace = evaluate_frequency(path, sections, setup, [0, 1e9]).frequency
    assert trace.frequency_hz == (0.0, 1e9)  # not clipped to the display sweep
    assert trace.sdd21[0] == 1
    assert trace.sdd11[0] == 0
    assert trace.load_over_open[0] == 0.8
    assert trace.gamma_in[0] == pytest.approx(1 / 3)

    # Two quarter-wave transformers in series yield Zin = (Z1/Z2)^2 * ZL.
    input_ref = (75.0 / 125.0) ** 2 * setup.reference_ohm
    input_loaded = (75.0 / 125.0) ** 2 * setup.load_ohm
    assert trace.sdd11[1] == pytest.approx((input_ref - setup.reference_ohm)
                                           / (input_ref + setup.reference_ohm))
    assert trace.gamma_in[1] == pytest.approx((input_loaded - setup.reference_ohm)
                                              / (input_loaded + setup.reference_ohm))
    assert trace.sdd21[1] == pytest.approx(-2 / (75.0 / 125.0 + 125.0 / 75.0))
    voltage_gain_from_input = -125.0 / 75.0
    assert trace.load_over_open[1] == pytest.approx(voltage_gain_from_input
                                                    * input_loaded / (setup.source_ohm + input_loaded))
    assert trace.return_loss_db[1] == pytest.approx(-20 * log10(abs(trace.sdd11[1])))
    assert trace.insertion_loss_db[1] == pytest.approx(-20 * log10(abs(trace.sdd21[1])))
    assert all(db >= 0 for db in trace.insertion_loss_db)

    flipped_path, flipped, _ = make_path_test_double([125.0, 75.0])
    reverse = evaluate_frequency(flipped_path, flipped, setup, np.asarray([1e9])).frequency
    assert reverse.sdd11[0] == pytest.approx(-trace.sdd11[1])
    assert reverse.sdd21[0] == pytest.approx(trace.sdd21[1])
    assert abs(reverse.gamma_in[0] - trace.gamma_in[1]) > 0.1


def test_near_zero_reflection_is_not_clipped_or_marked_infinite(make_path_test_double):
    z = nextafter(100.0, 101.0)
    path, sections, setup = make_path_test_double([z])
    result = evaluate_frequency(path, sections, setup, [0.0, 1e9])
    trace = result.frequency
    assert trace.sdd11[0] == 0
    assert 0 < abs(trace.sdd11[1]) < 1e-14
    assert trace.infinite_return_loss == (True, False)
    assert trace.return_loss_db[0] is None
    assert trace.return_loss_db[1] == pytest.approx(-20 * log10(abs(trace.sdd11[1])))
    wire = json.loads(dumps(result))["frequency"]
    assert wire["sdd11"][0] == [0, 0]
    assert wire["return_loss_db"][0] is None
    assert wire["infinite_return_loss"] == [True, False]
    assert loads(Response, dumps(result)) == result


def test_loaded_input_gamma_is_independent_of_source_resistance(make_path_test_double):
    path, sections, setup = make_path_test_double([100.0])
    matched = evaluate_frequency(path, sections, setup, [0.0, 1e9]).frequency
    other = evaluate_frequency(path, sections, replace(setup, source_ohm=300.0), [0.0, 1e9]).frequency
    assert other.sdd11 == matched.sdd11
    assert other.sdd21 == matched.sdd21
    assert other.gamma_in == matched.gamma_in
    np.testing.assert_allclose(other.load_over_open, 0.5 * np.asarray(matched.load_over_open))


def test_loaded_step_reflection_has_correct_round_trip_phase(make_path_test_double):
    path, sections, setup = make_path_test_double([100.0, 120.0], [0.06, 0.04])
    setup = replace(setup, load_ohm=120.0)
    axis = np.linspace(0.0, 512e9, 1001)
    trace = evaluate_frequency(path, sections, setup, axis).frequency
    # The second section is load-matched. Only the 100→120 Ω interface
    # reflects, after twice the first section's 300 ps one-way delay.
    expected = np.exp(-2j * np.pi * axis * 600e-12) / 11
    np.testing.assert_allclose(trace.gamma_in, expected, atol=1e-12, rtol=0)


@pytest.mark.parametrize(("sweep", "expected"), [
    (FrequencySweep(0.0, 0.3, 0.1), (0.0, 0.1, 0.2, 0.3)),
    (FrequencySweep(0.0, 2.5, 1.0), (0.0, 1.0, 2.0)),
    (FrequencySweep(0.0, 0.0, 1.0), (0.0,)),
    (FrequencySweep(2.0, 2.1, 1.0), (2.0,)),
])
def test_display_axis_uniform_no_unaligned_stop(make_path_test_double, sweep, expected):
    path, sections, setup = make_path_test_double([100.0])
    assert evaluate(path, sections, replace(setup, frequency=sweep)).frequency.frequency_hz == expected


@pytest.mark.parametrize(("axis", "code"), [
    ([], "INVALID_FREQUENCY_AXIS"), ([[0]], "INVALID_FREQUENCY_AXIS"),
    ([False], "INVALID_FREQUENCY_AXIS"), ([1j], "INVALID_FREQUENCY_AXIS"),
    ([0, -1], "INVALID_FREQUENCY_AXIS"), ([0, float("inf")], "INVALID_FREQUENCY_AXIS"),
    ([float("nan")], "INVALID_FREQUENCY_AXIS"), ([1, 0], "UNORDERED_FREQUENCY_AXIS"),
    ([0, 0], "UNORDERED_FREQUENCY_AXIS"),
])
def test_explicit_axis_rejects_invalid_inputs(make_path_test_double, axis, code):
    with pytest.raises(ContractError) as error:
        evaluate_frequency(*make_path_test_double([100.0]), axis)
    diagnostic, = error.value.diagnostics.items
    assert diagnostic.code == code
    assert diagnostic.stage == Stage.CHANNEL
    assert diagnostic.blocking


@pytest.mark.parametrize(("sweep", "code"), [
    (FrequencySweep(0, 10**12, 1), "FREQUENCY_BUDGET"),
    (FrequencySweep(1e16, 1e16 + 2, 1), "UNORDERED_FREQUENCY_AXIS"),
    (FrequencySweep(1, 0, 1), "REVERSED_BAND"),
])
def test_display_axis_rejects_unrepresentable_or_reversed_grids(make_path_test_double, sweep, code):
    path, sections, setup = make_path_test_double([100.0])
    with pytest.raises(ContractError) as error:
        evaluate(path, sections, replace(setup, frequency=sweep))
    assert error.value.diagnostics.items[0].code == code


@pytest.mark.parametrize(("problem", "code"), [
    ("missing", "MISSING_CHANNEL_SECTION"),
    ("not_converged", "CHANNEL_SECTION_NOT_CONVERGED"),
    ("invalid", "INVALID_CHANNEL_SECTION"),
    ("wrong_geometry", "CHANNEL_SECTION_MISMATCH"),
])
def test_section_failure_reports_the_problem_segment(make_path_test_double, problem, code):
    path, sections, setup = make_path_test_double([100.0, 80.0])
    segment = path.segments[1]
    result = sections[segment.id]
    if problem == "missing":
        del sections[segment.id]
    elif problem == "not_converged":
        sections[segment.id] = replace(
            result, status=SectionStatus.NOT_CONVERGED, values=None,
            diagnostics=Diagnostics((Diagnostic(Stage.FIELD, "MESH_FAILED", "/levels", "Test double only"),)),
        )
    elif problem == "invalid":
        sections[segment.id] = replace(result, levels=())
    else:
        sections[segment.id] = sections[path.segments[0].id]

    with pytest.raises(ContractError) as error:
        evaluate(path, sections, setup)
    diagnostic, = error.value.diagnostics.items
    assert (diagnostic.stage, diagnostic.code, diagnostic.path) == (Stage.CHANNEL, code, "/segments/1")
    assert diagnostic.blocking and diagnostic.primitive_ids == segment.p.ids + segment.n.ids
    loads(Diagnostics, dumps(error.value.diagnostics))


def test_lazy_mapping_validates_each_distinct_section_result(make_path_test_double):
    path, sections, setup = make_path_test_double([88.0])
    template, = path.segments
    valid = sections[template.id]

    def piece(trace, i):
        y = trace.start_m[1]
        return replace(trace, start_m=(i / 1000, y), end_m=((i + 1) / 1000, y))

    path = replace(path, segments=tuple(
        replace(template, id=str(i), p=piece(template.p, i), n=piece(template.n, i))
        for i in range(32)
    ))
    last = path.segments[-1]
    records = dict.fromkeys((s.id for s in path.segments), valid)
    records[last.id] = replace(valid, levels=())

    class LazySectionTestDouble(Mapping):
        def __iter__(self):
            return iter(records)

        def __len__(self):
            return len(records)

        def __getitem__(self, key):
            # A loader need not keep its previously returned instances alive.
            return replace(records[key])

    for source in (records, LazySectionTestDouble()):
        with pytest.raises(ContractError) as error:
            evaluate_frequency(path, source, setup, [0.0, 5e9])
        diagnostic, = error.value.diagnostics.items
        assert (diagnostic.code, diagnostic.path) == ("INVALID_CHANNEL_SECTION", "/segments/31")
        assert diagnostic.primitive_ids == last.p.ids + last.n.ids


def test_blocks_unverified_geometry_model_version_and_direction(make_path_test_double):
    path, sections, setup = make_path_test_double([100.0])
    unsupported_path = replace(path, segments=(replace(path.segments[0], plane="unknown"),))
    pair = setup.selection.pair
    reversed_selection = replace(setup.selection, pair=replace(
        pair, p=replace(pair.p, from_pad=pair.p.to_pad, to_pad=pair.p.from_pad),
        n=replace(pair.n, from_pad=pair.n.to_pad, to_pad=pair.n.from_pad),
    ))
    cases = (
        (unsupported_path, setup, "REFERENCE_NOT_CONTINUOUS"),
        (path, replace(setup, selection=reversed_selection), "CHANNEL_PORT_MISMATCH"),
        (path, replace(setup, model=replace(setup.model, version="future")), "UNSUPPORTED_CHANNEL_MODEL"),
    )
    for snapshot, settings, code in cases:
        with pytest.raises(ContractError) as error:
            evaluate(snapshot, sections, settings)
        assert error.value.diagnostics.items[0].code == code


def test_extreme_cascade_and_denominator_stop_with_finite_diagnostics(make_path_test_double):
    path, sections, setup = make_path_test_double([1e200, 1e-200])
    with pytest.raises(ContractError) as error:
        evaluate_frequency(path, sections, setup, [0.0, 1e9])
    diagnostic, = error.value.diagnostics.items
    assert (diagnostic.code, diagnostic.path) == ("CHANNEL_CASCADE_OVERFLOW", "/segments/1")
    assert diagnostic.primitive_ids == ("P2", "N2")

    path, sections, setup = make_path_test_double([2, 1])
    setup = replace(setup, reference_ohm=1.0, source_ohm=1.0, load_ohm=1.7e308)
    with pytest.raises(ContractError) as error:
        evaluate_frequency(path, sections, setup, [0.0, 1e9])
    diagnostic, = error.value.diagnostics.items
    assert (diagnostic.code, diagnostic.path) == ("UNUSABLE_CHANNEL_DENOMINATOR", "/frequency/gamma_in/1")
    loads(Diagnostics, dumps(error.value.diagnostics))


def test_zero_frequency_stays_identity_even_at_extreme_line_impedance(make_path_test_double):
    path, sections, setup = make_path_test_double([1e160])
    setup = replace(setup, reference_ohm=1e-160, source_ohm=1e-160, load_ohm=1e-160)
    trace = evaluate_frequency(path, sections, setup, [0.0]).frequency
    assert trace.sdd11 == trace.gamma_in == (0j,)
    assert trace.sdd21 == (1 + 0j,)
    assert trace.load_over_open == (0.5 + 0j,)
    with pytest.raises(ContractError) as error:
        evaluate_frequency(path, sections, setup, [0.0, 1e9])
    assert error.value.diagnostics.items[0].code == "UNREPRESENTABLE_CHANNEL_IMPEDANCE"
