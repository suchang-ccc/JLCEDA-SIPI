"""Public T2 and analytic lossless-line checks; no field-solver or board evidence."""

from collections.abc import Mapping
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from jlceda_sipi.channel import tdr
from jlceda_sipi.channel.timebase import build_timebase, rfft_frequency_hz
from jlceda_sipi.contracts import (
    ContractError, MeshLevel, MeshPolicy, Response, Section, SectionResult, SectionStatus, SectionValues,
    Setup, Snapshot, Stage, Timebase, dumps, loads, validate_business,
)

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL = ROOT / "benchmarks" / "protocol"


@pytest.fixture
def make_tdr_path_test_double():
    base = loads(Snapshot, (ROOT / "examples/design/neck.snapshot.json").read_bytes())
    setup = loads(Setup, (ROOT / "examples/contracts/setup.v1.json").read_bytes())
    mesh = loads(MeshPolicy, (ROOT / "examples/contracts/mesh-policy.v1.json").read_bytes())
    stack = base.stack
    delay_per_m = 5e-9

    def make(impedances, delays_ps, *, load, full_edge_ps=62.5, guard_s=0):
        x = 0.0
        segments, results = [], {}
        for i, (z, delay) in enumerate(zip(impedances, delays_ps, strict=True)):
            old = base.segments[i]
            end = x + delay * 1e-12 / delay_per_m
            segment = replace(
                old,
                p=replace(old.p, start_m=(x, old.p.start_m[1]), end_m=(end, old.p.end_m[1])),
                n=replace(old.n, start_m=(x, old.n.start_m[1]), end_m=(end, old.n.end_m[1])),
            )
            section = Section(
                kind=stack.kind, width_m=segment.width_m, gap_m=segment.gap_m,
                trace_m=stack.trace_m, lower_m=stack.lower_m, er=stack.er,
                upper_m=stack.upper_m, coat_m=stack.coat_m,
            )
            cap, ind = 2 * delay_per_m / z, z * delay_per_m / 2
            c = ((cap, 0.0), (0.0, cap))
            results[segment.id] = SectionResult(
                section_key="0" * 64, solver_version="tdr-test-double", section=section, mesh=mesh,
                status=SectionStatus.CONVERGED,
                values=SectionValues(c, c, ((ind, 0.0), (0.0, ind)), z, delay_per_m),
                levels=(MeshLevel(0, "base", 1e-6, 50, 1, 0.0, 0.0, z, delay_per_m),
                        MeshLevel(1, "base", 5e-7, 100, 1, 0.0, 0.0, z, delay_per_m)),
                assumptions=("Analytically prescribed line, not a field-solver result",),
            )
            segments.append(segment)
            x = end
        return replace(base, segments=tuple(segments)), results, replace(
            setup, load_ohm=load, stimulus=replace(setup.stimulus, edge_s=full_edge_ps * 1e-12),
            sampling=replace(setup.sampling, guard_s=guard_s),
        )

    return make


def _ramp(time_ps, arrival_ps, edge_ps):
    return np.clip(0.5 + (time_ps - arrival_ps) / edge_ps, 0, 1)


def _half_crossing(time_ps, rho, amplitude):
    # Linear interpolation of the first rising crossing in signed-normalized
    # units, also valid for a negative reflection.
    normalized = rho / amplitude
    i = np.flatnonzero(normalized >= 0.5)[0]
    return np.interp(0.5, normalized[i - 1:i + 1], time_ps[i - 1:i + 1])


def _check_failure(error, code, path):
    diagnostic, = error.value.diagnostics.items
    assert (diagnostic.stage, diagnostic.code, diagnostic.path) == (Stage.CHANNEL, code, path)
    assert diagnostic.blocking


def test_t2_against_independent_public_oracle(make_tdr_path_test_double, monkeypatch):
    oracle = subprocess.run(
        [sys.executable, "-B", str(PROTOCOL / "run_v01.py"), "analytic", "--case", "T2", "--curves"],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    public = json.loads(oracle.stdout)["cases"]["T2"]
    inputs, expected = public["setup"], public["summary"]
    limits = json.loads((PROTOCOL / "tolerances-v1.json").read_text(encoding="utf-8"))["T2"]
    z1, z2 = inputs["first_segment_zdiff_ohm"], inputs["second_segment_zdiff_ohm"]
    path, sections, setup = make_tdr_path_test_double(
        [z1, z2], [inputs["first_segment_one_way_delay_ps"], 200], load=inputs["load_zdiff_ohm"],
        full_edge_ps=inputs["incident_linear_full_edge_ps"],
    )
    calls = []
    actual_evaluate = tdr.evaluate_frequency

    def record_fft_axis(path, sections, setup, frequency_hz):
        calls.append(frequency_hz.copy())
        return actual_evaluate(path, sections, setup, frequency_hz)

    monkeypatch.setattr(tdr, "evaluate_frequency", record_fft_axis)
    result = tdr.evaluate_tdr(path, sections, setup)
    time_ps, rho = np.asarray(result.tdr.time_s) * 1e12, np.asarray(result.tdr.rho)
    start, end = limits["plateau_window_ps"]
    platform = (time_ps >= start) & (time_ps <= end)
    amplitude = np.mean(rho[platform])
    arrival = _half_crossing(time_ps, rho, expected["reflection_coefficient"])
    average_z = np.mean(np.asarray(result.tdr.impedance_ohm)[platform])
    assert ("positive" if amplitude > 0 else "negative") == limits["first_reflection_sign"]
    assert amplitude == pytest.approx(expected["reflection_coefficient"], abs=1e-6)
    assert abs(arrival - limits["first_reflection_half_amplitude_target_ps"]) <= (
        limits["first_reflection_half_amplitude_abs_error_ps_max"])
    assert abs(average_z - limits["plateau_average_target_ohm"]) <= limits["plateau_average_abs_error_ohm_max"]
    print(f"T2: first reflection positive; half-amplitude {arrival:.9f} ps; "
          f"mean Z(800-1000 ps) {average_z:.9f} ohm; mean rho {amplitude:.10f}")

    # Compare the transition shape too (50 ps 10–90%, not 50 ps full swing).
    rows = np.asarray(public["curve"]["rows"])
    overlap = (time_ps >= rows[0, 0]) & (time_ps <= rows[-1, 0])
    np.testing.assert_allclose(rho[overlap], np.interp(time_ps[overlap], rows[:, 0], rows[:, 2]),
                               atol=4e-4, rtol=0)
    assert 0 in result.tdr.time_s
    assert np.max(np.abs(rho[time_ps < 0])) < 1e-5
    window, = result.tdr.windows
    assert (window.start_s + window.end_s) / 2 == pytest.approx(600e-12, abs=1e-22)
    assert window.segment_ids == tuple(s.id for s in path.segments)

    assert len(calls) >= 2
    for coarse, fine in zip(calls, calls[1:]):
        assert coarse[0] == fine[0] == 0
        assert fine[-1] > setup.frequency.stop_hz
        np.testing.assert_array_equal(coarse, fine[::2])
    np.testing.assert_array_equal(calls[-1], rfft_frequency_hz(result.timebase))
    assert result.frequency.frequency_hz[0] == setup.frequency.start_hz
    assert result.frequency.frequency_hz[-1] == setup.frequency.stop_hz
    assert result.eye is None and not validate_business(result).blocking and not result.diagnostics.blocking
    encoded = dumps(result)
    assert "NaN" not in encoded and "Infinity" not in encoded
    assert loads(Response, encoded) == result


def test_negative_step_uses_full_swing_ramp_and_is_window_stable(make_tdr_path_test_double):
    path, sections, setup = make_tdr_path_test_double([100, 80], [302.3, 200], load=80)
    result = tdr.evaluate_tdr(path, sections, setup, observation_s=1.2e-9)
    # Grow only the quiet area: keep the exact requested observation and dt.
    larger_setup = replace(setup, sampling=replace(setup.sampling, guard_s=2.5e-9))
    larger = tdr.evaluate_tdr(path, sections, larger_setup, observation_s=1.2e-9)
    assert larger.timebase.fft_size == 2 * result.timebase.fft_size
    assert larger.timebase.step_s == result.timebase.step_s
    np.testing.assert_array_equal(larger.tdr.time_s, result.tdr.time_s)
    np.testing.assert_allclose(larger.tdr.rho, result.tdr.rho, atol=1e-5, rtol=0)
    time = np.asarray(result.tdr.time_s) * 1e12
    rho = np.asarray(result.tdr.rho)
    expected = -_ramp(time, 604.6, 62.5) / 9
    np.testing.assert_allclose(rho, expected, atol=4e-4, rtol=0)
    assert _half_crossing(time, rho, -1 / 9) == pytest.approx(604.6, abs=0.1)
    assert np.mean(np.asarray(result.tdr.impedance_ohm)[time > 900]) == pytest.approx(80, abs=1e-4)


def test_unmatched_load_reflects_at_far_end_even_if_sdd11_is_zero(make_tdr_path_test_double):
    path, sections, setup = make_tdr_path_test_double([100, 100], [200, 300], load=150)
    result = tdr.evaluate_tdr(path, sections, setup)
    assert set(result.frequency.sdd11) == {0j}
    time = np.asarray(result.tdr.time_s) * 1e12
    np.testing.assert_allclose(result.tdr.rho, 0.2 * _ramp(time, 1000, 62.5), atol=5e-4, rtol=0)
    assert np.mean(np.asarray(result.tdr.impedance_ohm)[time > 1400]) == pytest.approx(150, abs=1e-4)
    window, = result.tdr.windows
    assert (window.start_s + window.end_s) / 2 == pytest.approx(1e-9, abs=1e-22)
    assert window.segment_ids == (path.segments[-1].id,)


def test_matched_line_has_no_reflection_and_no_location_candidates(make_tdr_path_test_double):
    result = tdr.evaluate_tdr(*make_tdr_path_test_double([100, 100], [200, 300], load=100))
    assert set(result.tdr.rho) == {0}
    assert set(result.tdr.impedance_ohm) == {100}
    assert not result.tdr.windows and not result.diagnostics.items


def test_nearby_transitions_keep_all_candidate_ids(make_tdr_path_test_double):
    path, sections, setup = make_tdr_path_test_double([100, 120, 80], [300, 20, 200], load=80)
    result = tdr.evaluate_tdr(path, sections, setup)
    window, = result.tdr.windows
    assert window.start_s < 600e-12 < 640e-12 < window.end_s
    assert window.segment_ids == tuple(s.id for s in path.segments)
    diagnostic, = result.diagnostics.items
    assert not diagnostic.blocking
    assert diagnostic.code == "TDR_FIRST_ARRIVAL_CANDIDATES"


def test_multiple_echoes_expand_the_window_and_are_not_given_synthetic_locations(make_tdr_path_test_double):
    path, sections, setup = make_tdr_path_test_double([1_000], [300], load=200)
    with pytest.raises(ContractError) as error:
        tdr.evaluate_tdr(path, sections, setup, observation_s=2e-9, max_fft_size=32_768)
    _check_failure(error, "TDR_WINDOW_NOT_CONVERGED", "/timebase/fft_size")
    result = tdr.evaluate_tdr(path, sections, setup, observation_s=2e-9)
    assert result.timebase.fft_size > 32_768
    time = np.asarray(result.tdr.time_s) * 1e12
    r_tx = (1_000 - 100) / (1_000 + 100)
    r_rx = (200 - 1_000) / (200 + 1_000)
    expected = r_tx * _ramp(time, 0, 62.5)
    for order in range(1, 4):
        expected += (1 - r_tx**2) * r_rx * (-r_tx * r_rx)**(order - 1) * _ramp(time, 600 * order, 62.5)
    np.testing.assert_allclose(result.tdr.rho, expected, atol=0.002, rtol=0)
    assert len(result.tdr.windows) == 2  # launch and load, not the later repeated echoes
    assert result.tdr.windows[0].start_s < 0 < result.tdr.windows[0].end_s
    assert result.tdr.windows[-1].end_s < 1.2e-9


def test_near_open_response_retains_rho_but_serializes_unknown_impedance(make_tdr_path_test_double):
    response = tdr.evaluate_tdr(*make_tdr_path_test_double([100], [300], load=3e6))
    index = np.searchsorted(response.tdr.time_s, 1e-9)
    assert 0.9999 < response.tdr.rho[index] < 1.0001
    assert response.tdr.impedance_ohm[index] is None
    assert loads(Response, dumps(response)) == response


def test_grid_honors_integer_ui_requested_density_shortest_edge_and_dc(make_tdr_path_test_double):
    _, _, setup = make_tdr_path_test_double([100], [300], load=100, full_edge_ps=8)
    timebase = build_timebase(setup, window_s=2e-9)
    ui = 1 / setup.stimulus.bit_rate_bps
    assert timebase.step_s <= min(ui / 128, setup.stimulus.edge_s / 20)
    assert ui / timebase.step_s == pytest.approx(313)
    assert timebase.fft_size * timebase.step_s >= 2e-9
    axis = rfft_frequency_hz(timebase)
    assert len(axis) == 1 + timebase.fft_size // 2 and axis[0] == 0
    assert axis[-1] == pytest.approx(0.5 / timebase.step_s)
    np.testing.assert_allclose(np.diff(axis), 1 / (timebase.step_s * timebase.fft_size), rtol=1e-11)

    dense = replace(setup, sampling=replace(setup.sampling, samples_per_ui=400))
    dense_grid = build_timebase(dense, window_s=2e-9)
    assert ui / dense_grid.step_s == pytest.approx(400)
    assert build_timebase(dense, window_s=2e-9, model_max_hz=0.5 / dense_grid.step_s) == dense_grid


def test_explicit_insufficient_bandwidth_stops_before_any_fft(make_tdr_path_test_double, monkeypatch):
    path, sections, setup = make_tdr_path_test_double([100, 120], [300, 200], load=120)

    def must_not_evaluate(*_args):
        pytest.fail("The FFT axis would have exceeded the model's declared validity range")

    monkeypatch.setattr(tdr, "evaluate_frequency", must_not_evaluate)
    with pytest.raises(ContractError) as error:
        tdr.evaluate_tdr(path, sections, setup, model_max_hz=setup.frequency.stop_hz)
    _check_failure(error, "INSUFFICIENT_MODEL_BANDWIDTH", "/timebase/model_max_hz")

    invalid_display = replace(setup, frequency=replace(setup.frequency, stop_hz=700e9))
    with pytest.raises(ContractError) as error:
        tdr.evaluate_tdr(path, sections, invalid_display, model_max_hz=600e9)
    _check_failure(error, "DISPLAY_EXCEEDS_MODEL_BANDWIDTH", "/frequency/stop_hz")


def test_one_view_of_lazy_sections_feeds_tdr_and_display(make_tdr_path_test_double):
    path, sections, setup = make_tdr_path_test_double([100, 120], [300, 200], load=120)
    used_ids = []

    class OneReadSectionTestDouble(Mapping):
        def __getitem__(self, key):
            assert key not in used_ids
            used_ids.append(key)
            return sections[key]

        def __iter__(self):
            pytest.fail("The runner should need only the selected segments")

        def __len__(self):
            return len(sections)

    actual = tdr.evaluate_tdr(path, OneReadSectionTestDouble(), setup)
    expected = tdr.evaluate_tdr(path, sections, setup)
    assert used_ids == [segment.id for segment in path.segments]
    assert actual == expected


@pytest.mark.parametrize(("options", "code", "path"), [
    ({"max_fft_size": 32}, "TIMEBASE_FFT_BUDGET", "/timebase/fft_size"),
    ({"max_fft_size": 4096}, "TDR_DOUBLED_WINDOW_BUDGET", "/timebase/fft_size"),
    ({"model_max_hz": float("nan")}, "INVALID_TIMEBASE_INPUT", "/timebase/model_max_hz"),
    ({"observation_s": 450e-12}, "TDR_OBSERVATION_TOO_SHORT", "/tdr/observation_s"),
])
def test_invalid_limits_stop_without_a_partial_trace(make_tdr_path_test_double, options, code, path):
    inputs = make_tdr_path_test_double([100], [200], load=100)
    with pytest.raises(ContractError) as error:
        tdr.evaluate_tdr(*inputs, **options)
    _check_failure(error, code, path)


def test_nonmatched_source_and_missing_sections_block(make_tdr_path_test_double):
    path, sections, setup = make_tdr_path_test_double([100], [300], load=150)
    with pytest.raises(ContractError) as error:
        tdr.evaluate_tdr(path, sections, replace(setup, source_ohm=50))
    _check_failure(error, "TDR_SOURCE_NOT_MATCHED", "/source_ohm")
    with pytest.raises(ContractError) as error:
        tdr.evaluate_tdr(path, {}, setup)
    _check_failure(error, "MISSING_CHANNEL_SECTION", "/segments/0")


def test_unrepresentable_fft_axis_stops_with_contract_diagnostic():
    with pytest.raises(ContractError) as error:
        rfft_frequency_hz(Timebase(step_s=1e-320, fft_size=8))
    _check_failure(error, "UNREPRESENTABLE_TIMEBASE", "/timebase")
