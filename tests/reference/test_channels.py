"""V03: measure the serialized C01–C03 curves against the public V01 controls."""

from dataclasses import replace
import json
from pathlib import Path
import runpy

import numpy as np
import pytest

from jlceda_sipi.channel.eye import evaluate_eye
from jlceda_sipi.channel.tdr import evaluate_tdr
from jlceda_sipi.contracts import (
    ContractError, FrequencySweep, MeshLevel, MeshPolicy, Section, SectionResult,
    SectionStatus, SectionValues, Setup, Snapshot, loads, to_document,
)

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL = ROOT / "benchmarks/protocol"
LIMITS = json.loads((PROTOCOL / "tolerances-v1.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def analytic():
    return runpy.run_path(str(PROTOCOL / "analytic.py"))


def _ideal_line_section_test_double(impedances, delays_ps, *, sweep, load, edge_ps):
    """Supply prescribed Z and delay, not a solved or measured board cross section."""
    path = loads(Snapshot, (ROOT / "examples/design/neck.snapshot.json").read_bytes())
    setup = loads(Setup, (ROOT / "examples/contracts/setup.v1.json").read_bytes())
    mesh = loads(MeshPolicy, (ROOT / "examples/contracts/mesh-policy.v1.json").read_bytes())
    steps, results, x = [], {}, 0.0
    delay_per_m = 5e-9
    for old, z, delay in zip(path.segments[:len(impedances)], impedances, delays_ps, strict=True):
        end = x + delay * 1e-12 / delay_per_m

        def leg(line):
            y = line.start_m[1]
            return replace(line, start_m=(x, y), end_m=(end, y))

        segment = replace(old, p=leg(old.p), n=leg(old.n))
        section = Section(path.stack.kind, segment.width_m, segment.gap_m, path.stack.trace_m,
                          path.stack.lower_m, path.stack.er, coat_m=path.stack.coat_m)
        cap, ind = 2 * delay_per_m / z, z * delay_per_m / 2
        c = ((cap, 0.0), (0.0, cap))
        results[segment.id] = SectionResult(
            f"{len(steps) + 1:064x}", "v03-ideal-line-test-double", section, mesh, SectionStatus.CONVERGED,
            (MeshLevel(0, "base", 1e-6, 50, 1, 0, 0, z, delay_per_m),
             MeshLevel(1, "base", 5e-7, 100, 1, 0, 0, z, delay_per_m)),
            ("Analytically prescribed ideal lossless line; not a field or board result",),
            SectionValues(c, c, ((ind, 0.0), (0.0, ind)), z, delay_per_m),
        )
        steps.append(segment)
        x = end
    return replace(path, segments=tuple(steps)), results, replace(
        setup, frequency=sweep, load_ohm=load, stimulus=replace(setup.stimulus, edge_s=edge_ps * 1e-12),
    )


@pytest.fixture(scope="module")
def v01_sweep(analytic):
    setup = analytic["t1"]()["setup"]
    return FrequencySweep(*(setup[f"frequency_{piece}_hz"] for piece in ("start", "stop", "step")))


@pytest.fixture(scope="module")
def matched_inputs(analytic, v01_sweep):
    t1, t3 = analytic["t1"]()["setup"], analytic["t3"]()["setup"]
    # Split the matched T1/T3 line at a non-integer sample delay.
    path, sections, setup = _ideal_line_section_test_double(
        [t1["line_zdiff_ohm"]] * 2, [155, t1["one_way_delay_ps"] - 155],
        sweep=v01_sweep, load=t3["load_zdiff_ohm"], edge_ps=t3["edge_full_ps"],
    )
    seed = int("".join(map(str, t3["seed_in_tx_order"])), 2)
    return path, sections, replace(
        setup, source_ohm=t3["source_zdiff_ohm"], reference_ohm=t1["tx_rx_reference_zdiff_ohm"][0],
        stimulus=replace(setup.stimulus, seed=seed, bit_rate_bps=t3["bit_rate_bps"],
                         open_peak_v=2 * t3["level_at_matched_rx_v"][1]),
    )


@pytest.fixture(scope="module")
def matched_wire(matched_inputs):
    return to_document(evaluate_eye(*matched_inputs))


def test_t1_full_complex_curve_and_refitted_delay(analytic, matched_wire):
    expected = np.asarray(analytic["t1"](curves=True)["curve"]["rows"])
    measured = matched_wire["frequency"]
    axis = np.asarray(measured["frequency_hz"])
    transmitted = np.asarray(measured["sdd21"]) @ np.array([1, 1j])
    reflected = np.asarray(measured["sdd11"]) @ np.array([1, 1j])
    limit = LIMITS["T1"]
    np.testing.assert_array_equal(axis, expected[:, 0])
    assert len(axis) == limit["frequency_points"]
    np.testing.assert_allclose(transmitted, expected[:, 1] + 1j * expected[:, 2], atol=1e-12, rtol=0)
    loss_db = np.max(np.abs(20 * np.log10(np.abs(transmitted))))
    reflection = np.max(np.abs(reflected))
    centered_hz = axis - axis.mean()
    fitted_delay_ps = -1e12 * np.dot(centered_hz, np.unwrap(np.angle(transmitted))) / (
        2 * np.pi * np.dot(centered_hz, centered_hz)
    )
    assert loss_db <= limit["sdd21_abs_deviation_from_zero_db_max"]
    assert reflection <= limit["sdd11_linear_magnitude_max"]
    assert abs(fitted_delay_ps - limit["fitted_delay_target_ps"]) <= limit["fitted_delay_abs_error_ps_max"]
    print(f"T1: {len(axis)} frequencies; max |gain| {loss_db:.3g} dB; |SDD11|max {reflection:.3g}; "
          f"refitted delay {fitted_delay_ps:.9f} ps")


def _first_upward_crossing(axis, values, level):
    i = np.flatnonzero((values[:-1] < level) & (values[1:] >= level))[0]
    return np.interp(level, values[i:i + 2], axis[i:i + 2])


@pytest.mark.parametrize("negative", [False, True], ids=["T2-up", "reverse-polarity-control"])
def test_t2_signed_reflection_from_rho_and_independent_impedance(analytic, v01_sweep, negative):
    public = analytic["t2"](curves=True)
    s, limit = public["setup"], LIMITS["T2"]
    z_near = s["first_segment_zdiff_ohm"]
    z_far = 2 * z_near - s["second_segment_zdiff_ohm"] if negative else s["second_segment_zdiff_ohm"]
    edge_ps = s["incident_linear_full_edge_ps"]
    expected_rho = (z_far - z_near) / (z_far + z_near)
    exact = limit["ideal_reflection_coefficient"]
    positive_rho = exact["numerator"] / exact["denominator"]
    inputs = _ideal_line_section_test_double(
        [z_near, z_far], [s["first_segment_one_way_delay_ps"], 200],
        sweep=v01_sweep, load=z_far, edge_ps=edge_ps,
    )
    result = to_document(evaluate_tdr(*inputs))
    trace = result["tdr"]
    time_ps, rho = np.asarray(trace["time_s"]) * 1e12, np.asarray(trace["rho"])
    start, end = limit["plateau_window_ps"]
    settled = (time_ps >= start) & (time_ps <= end)
    assert settled.any() and 0 in time_ps
    measured_rho = np.mean(rho[settled])
    assert ("negative" if measured_rho < 0 else "positive") == (
        "negative" if negative else limit["first_reflection_sign"]
    )
    # Signed normalization also lets a negative reflection define its own half height.
    arrival_ps = _first_upward_crossing(time_ps, rho / measured_rho, 0.5)
    reconstructed_z = z_near * (1 + rho) / (1 - rho)
    plateau = np.mean(reconstructed_z[settled])
    expected_plateau = z_far if negative else limit["plateau_average_target_ohm"]
    assert abs(arrival_ps - limit["first_reflection_half_amplitude_target_ps"]) <= (
        limit["first_reflection_half_amplitude_abs_error_ps_max"]
    )
    assert abs(plateau - expected_plateau) <= limit["plateau_average_abs_error_ohm_max"]
    assert measured_rho == pytest.approx(expected_rho, abs=1e-6)
    np.testing.assert_allclose(trace["impedance_ohm"], reconstructed_z, atol=1e-11, rtol=0)
    # Compare to the V01 linear ramp, allowing a one-time-sample change on its slope.
    rows = np.asarray(public["curve"]["rows"])
    overlap = (time_ps >= rows[0, 0]) & (time_ps <= rows[-1, 0])
    reference = np.interp(time_ps[overlap], rows[:, 0], rows[:, 2]) * (expected_rho / positive_rho)
    step_ps = result["timebase"]["step_s"] * 1e12
    np.testing.assert_allclose(rho[overlap], reference, atol=abs(expected_rho) * step_ps / edge_ps, rtol=0)
    print(f"T2 {'negative control' if negative else 'positive'}: rho={measured_rho:+.9f}; "
          f"half height {arrival_ps:.6f} ps; reconstructed plateau {plateau:.6f} ohm")


def _rail_interval_at_center(phase, signed_trace, threshold):
    """Clip one linearly interpolated raw trace, then keep the component through center."""
    center = phase[-1] / 2
    assert np.interp(center, phase, signed_trace) > threshold
    outside = signed_trace <= threshold
    left, right = np.flatnonzero(outside & (phase < center)), np.flatnonzero(outside & (phase > center))

    def crossing(i, j):
        return np.interp(threshold, signed_trace[[i, j]], phase[[i, j]])

    return (crossing(left[-1], left[-1] + 1) if len(left) else phase[0],
            crossing(right[0], right[0] - 1) if len(right) else phase[-1])


def test_t3_raw_retained_prbs7_voltage_and_eye_remeasured(analytic, matched_wire):
    case, limit = analytic["t3"](curves=True), LIMITS["T3"]
    s = case["setup"]
    eye = matched_wire["eye"]
    phase_ps, traces = np.asarray(eye["phase_s"]) * 1e12, np.asarray(eye["traces_v"])
    step_ps = matched_wire["timebase"]["step_s"] * 1e12
    period = np.asarray(case["tx_period_bits"])
    assert len(period) == limit["prbs_period_ui"]
    assert phase_ps[0] == 0 and phase_ps[-1] == pytest.approx(limit["ui_ps"])
    assert 0 < step_ps <= s["edge_full_ps"] / 20
    np.testing.assert_allclose(np.diff(phase_ps), step_ps, atol=1e-10, rtol=0)
    assert len(phase_ps) - 1 >= limit["samples_per_ui_min"]
    assert traces.shape == (len(traces), len(phase_ps))
    assert len(traces) // len(period) >= limit["retained_complete_periods_min"]
    train_periods = limit["discard_complete_periods"] + limit["retained_complete_periods_min"]
    assert step_ps * matched_wire["timebase"]["fft_size"] > train_periods * len(period) * limit["ui_ps"]
    assert eye["phase_reference_s"] * 1e12 == pytest.approx(s["rx_phase_origin_ps"], abs=1e-9)

    # Evaluate the V01 analytic waveform at the product's actual phase grid, not
    # at a rounded UI index or an assumed sample density. No production PRBS/FFT.
    kept = limit["discard_complete_periods"] * len(period) + np.arange(len(traces))
    levels = np.asarray(s["level_at_matched_rx_v"])[period]
    previous, symbol, following = (levels[(kept[:, None] + i) % len(period)] for i in (-1, 0, 1))
    edge = s["edge_full_ps"]
    analytic_voltage = (symbol + (previous - symbol) * np.maximum(0.5 - phase_ps / edge, 0)
                        + (following - symbol) * np.maximum(0.5 - (limit["ui_ps"] - phase_ps) / edge, 0))
    peak_error = np.max(np.abs(traces - analytic_voltage))
    assert peak_error <= 2e-6

    ones = period[kept % len(period)] == 1
    center_v = np.asarray([np.interp(limit["ui_ps"] / 2, phase_ps, row) for row in traces])
    height = min(center_v[ones]) - max(center_v[~ones])
    lo, hi = limit["rail_thresholds_v"]
    bounds = [_rail_interval_at_center(phase_ps, row if bit else -row, hi if bit else -lo)
              for row, bit in zip(traces, ones, strict=True)]
    opening = max(left for left, _ in bounds), min(right for _, right in bounds)
    width = opening[1] - opening[0]
    assert abs(height - limit["eye_height_target_v"]) <= limit["eye_height_abs_error_v_max"]
    assert abs(width - limit["eye_width_target_ps"]) <= limit["eye_width_abs_error_ps_max"]
    assert opening == pytest.approx(case["summary"]["opening_bounds_phase_ps"], abs=step_ps)
    # Summaries are outputs under test, never inputs to the independent measurement.
    assert eye["height_v"] == pytest.approx(height, abs=1e-10)
    assert eye["width_s"] * 1e12 == pytest.approx(width, abs=1e-6)
    assert [-eye["threshold_v"], eye["threshold_v"]] == [lo, hi]
    assert eye.get("closed_reason") is None
    print(f"T3: {len(phase_ps) - 1} samples/UI; {len(traces)} retained UI; "
          f"independent height {height:.9f} V; width {width:.9f} ps; "
          f"opening [{opening[0]:.6f}, {opening[1]:.6f}] ps; max raw voltage delta {peak_error:.3g} V")


def test_frequency_display_band_does_not_qualify_the_t3_edge(matched_inputs):
    with pytest.raises(ContractError) as exc:
        evaluate_eye(*matched_inputs, model_max_hz=matched_inputs[2].frequency.stop_hz)
    issue, = exc.value.diagnostics.items
    assert issue.blocking and (issue.code, issue.path) == ("INSUFFICIENT_MODEL_BANDWIDTH", "/timebase/model_max_hz")
