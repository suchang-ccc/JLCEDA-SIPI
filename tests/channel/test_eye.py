"""Public T3 and explicitly synthetic checks of the loaded receive eye."""

from collections.abc import Mapping
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from jlceda_sipi.channel import eye, tdr
from jlceda_sipi.channel.stimulus import prbs7
from jlceda_sipi.channel.timebase import rfft_frequency_hz
from jlceda_sipi.contracts import (
    ContractError, MeshLevel, MeshPolicy, Response, Section, SectionResult, SectionStatus, SectionValues,
    Setup, Snapshot, Stage, dumps, loads, validate_business,
)

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL = ROOT / "benchmarks" / "protocol"


@pytest.fixture
def make_eye_path_test_double():
    base = loads(Snapshot, (ROOT / "examples/design/neck.snapshot.json").read_bytes())
    setup = loads(Setup, (ROOT / "examples/contracts/setup.v1.json").read_bytes())
    mesh = loads(MeshPolicy, (ROOT / "examples/contracts/mesh-policy.v1.json").read_bytes())
    stack = base.stack
    delay_per_m = 5e-9

    def make(impedances, delays_ps, *, source=100, load=100, full_edge_ps=20, **sampling):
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
                section_key="0" * 64, solver_version="eye-test-double", section=section, mesh=mesh,
                status=SectionStatus.CONVERGED,
                values=SectionValues(c, c, ((ind, 0.0), (0.0, ind)), z, delay_per_m),
                levels=(MeshLevel(0, "base", 1e-6, 50, 1, 0.0, 0.0, z, delay_per_m),
                        MeshLevel(1, "base", 5e-7, 100, 1, 0.0, 0.0, z, delay_per_m)),
                assumptions=("Analytically prescribed line, not a field-solver result",),
            )
            segments.append(segment)
            x = end
        return replace(base, segments=tuple(segments)), results, replace(
            setup, source_ohm=source, load_ohm=load,
            stimulus=replace(setup.stimulus, edge_s=full_edge_ps * 1e-12),
            sampling=replace(setup.sampling, **sampling),
        )

    return make


def _check_failure(error, code, path):
    diagnostic, = error.value.diagnostics.items
    assert (diagnostic.stage, diagnostic.code, diagnostic.path) == (Stage.CHANNEL, code, path)
    assert diagnostic.blocking


def _fft_calls(monkeypatch, module):
    calls = []
    actual_evaluate = module.evaluate_frequency

    def record(path, sections, setup, frequency_hz):
        calls.append(frequency_hz.copy())
        return actual_evaluate(path, sections, setup, frequency_hz)

    monkeypatch.setattr(module, "evaluate_frequency", record)
    return calls


def _check_fft_calls(calls, result):
    assert len(calls) >= 2
    for coarse, fine in zip(calls, calls[1:]):
        assert coarse[0] == fine[0] == 0
        assert coarse[-1] == fine[-1] > result.frequency.frequency_hz[-1]
        np.testing.assert_array_equal(coarse, fine[::2])
    np.testing.assert_array_equal(calls[-1], rfft_frequency_hz(result.timebase))


def test_t3_against_independent_public_oracle(make_eye_path_test_double, monkeypatch):
    oracle = subprocess.run(
        [sys.executable, "-B", str(PROTOCOL / "run_v01.py"), "analytic", "--case", "T3", "--curves"],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    public = json.loads(oracle.stdout)["cases"]["T3"]
    inputs = public["setup"]
    limits = json.loads((PROTOCOL / "tolerances-v1.json").read_text(encoding="utf-8"))["T3"]
    assert inputs["source_zdiff_ohm"] == inputs["load_zdiff_ohm"]
    path, sections, setup = make_eye_path_test_double(
        [inputs["source_zdiff_ohm"]], [inputs["rx_phase_origin_ps"]],
        load=inputs["load_zdiff_ohm"], full_edge_ps=inputs["edge_full_ps"],
    )
    assert setup.stimulus.bit_rate_bps == inputs["bit_rate_bps"]
    assert setup.stimulus.open_peak_v == 2 * inputs["level_at_matched_rx_v"][1]
    assert tuple(prbs7(setup.stimulus.seed)) == tuple(public["tx_period_bits"])

    calls = _fft_calls(monkeypatch, eye)
    result = eye.evaluate_eye(path, sections, setup)
    output = result.eye
    samples = len(output.phase_s) - 1  # UI boundary is included on both adjacent traces
    assert samples >= limits["samples_per_ui_min"]
    assert len(output.traces_v) >= limits["retained_complete_periods_min"] * limits["prbs_period_ui"]
    assert result.timebase.fft_size * result.timebase.step_s > 3 * limits["prbs_period_ui"] * output.phase_s[-1]
    assert output.phase_s[-1] * 1e12 == pytest.approx(limits["ui_ps"])
    assert output.phase_reference_s * 1e12 == pytest.approx(inputs["rx_phase_origin_ps"], abs=1e-10)
    assert [-output.threshold_v, output.threshold_v] == limits["rail_thresholds_v"]
    assert abs(output.height_v - limits["eye_height_target_v"]) <= limits["eye_height_abs_error_v_max"]
    assert abs(output.width_s * 1e12 - limits["eye_width_target_ps"]) <= limits["eye_width_abs_error_ps_max"]
    assert output.closed_reason is None and not result.diagnostics.items

    # Raw product rows must correspond to the retained V01 bit order as well
    # as the right aggregate metrics. Recover absolute RX time from setup,
    # phase origin, row index and phase, with the first period discarded.
    raw = np.asarray(public["rx_waveform"]["rows"])
    valid = raw[raw[:, 5] == 1]
    observed = np.asarray(output.traces_v)
    ui_index = len(public["tx_period_bits"]) + np.arange(len(observed))
    phase = np.asarray(output.phase_s)[:-1]
    assert observed.shape == (254, 129)
    np.testing.assert_allclose(phase * 1e12, valid[:samples, 2], atol=1e-10, rtol=0)
    np.testing.assert_allclose(
        (output.phase_reference_s + ui_index[:, None] * output.phase_s[-1] + phase) * 1e12,
        valid[:, 0].reshape(len(observed), samples), atol=1e-9, rtol=0,
    )
    np.testing.assert_array_equal(observed[:-1, -1], observed[1:, 0])
    delta = np.max(np.abs(observed[:, :-1].ravel() - valid[:, 3]))
    assert delta < 2e-6
    print(f"T3: {samples} samples/UI, {len(observed)} retained UI; "
          f"phase origin {output.phase_reference_s * 1e12:.9f} ps; "
          f"height {output.height_v:.9f} V, width {output.width_s * 1e12:.9f} ps; "
          f"max raw difference {delta:.3g} V; FFT size {result.timebase.fft_size}")
    _check_fft_calls(calls, result)
    assert result.tdr is None and not validate_business(result).blocking
    evidence = dumps(result)
    assert "NaN" not in evidence and "Infinity" not in evidence and "ber" not in evidence
    assert loads(Response, evidence) == result


@pytest.mark.parametrize("seed", [1, 42, 64, 127])
def test_prbs7_seed_and_wrap_recurrence(seed):
    bits = prbs7(seed)
    assert bits[:7] == tuple(int(b) for b in f"{seed:07b}")
    assert len(bits) == 127 and sum(bits) == 64
    assert len({bits[i:] + bits[:i] for i in range(127)}) == 127
    assert all(bits[(i + 7) % 127] == bits[(i + 6) % 127] ^ bits[i] for i in range(127))


@pytest.mark.parametrize("seed", [False, 0, -1, 128, 127.0])
def test_invalid_prbs7_seed_is_not_truncated(seed):
    with pytest.raises(ContractError) as error:
        prbs7(seed)
    _check_failure(error, "INVALID_PRBS7_SEED", "/stimulus/seed")


def test_fractional_delay_and_odd_density_do_not_shift_the_folding(make_eye_path_test_double):
    path, sections, setup = make_eye_path_test_double([100], [600], samples_per_ui=129, retained_ui=1)
    setup = replace(setup, stimulus=replace(setup.stimulus, seed=42, open_peak_v=0.8))
    result = eye.evaluate_eye(path, sections, setup)
    moved_path, moved_sections, _ = make_eye_path_test_double([100, 100], [217.41, 603.22], samples_per_ui=129)
    shifted = eye.evaluate_eye(moved_path, moved_sections, setup)
    assert result.eye.phase_reference_s * 1e12 == pytest.approx(600, abs=1e-10)
    assert shifted.eye.phase_reference_s * 1e12 == pytest.approx(820.63, abs=1e-10)
    delta = (shifted.eye.phase_reference_s - result.eye.phase_reference_s) / shifted.timebase.step_s
    assert abs(delta - round(delta)) > 0.1  # not an integer shift
    assert len(result.eye.phase_s) == 130
    assert len(result.eye.traces_v) == 254  # enforce two full periods even when requesting fewer
    np.testing.assert_allclose(shifted.eye.traces_v, result.eye.traces_v, rtol=0, atol=2e-12)
    assert shifted.eye.height_v == pytest.approx(0.8, abs=1e-12)
    assert shifted.eye.width_s * 1e12 == pytest.approx(125 - 20 * (0.25 / 0.4), abs=1e-8)
    centers = np.asarray(shifted.eye.traces_v)[:7, 64]
    np.testing.assert_allclose(centers, [-0.4, 0.4, -0.4, 0.4, -0.4, 0.4, -0.4], atol=1e-12)


def test_load_voltage_is_not_sdd21_and_custom_threshold_can_open_eye(make_eye_path_test_double):
    path, sections, setup = make_eye_path_test_double([100], [603.17], load=25, retained_ui=256)
    closed = eye.evaluate_eye(path, sections, setup)
    opened = eye.evaluate_eye(path, sections, setup, threshold_v=0.1)
    assert len(closed.eye.traces_v) == 256
    assert abs(closed.frequency.sdd21[0]) == pytest.approx(1)
    assert abs(closed.frequency.load_over_open[0]) == pytest.approx(0.2)
    assert closed.eye.height_v == pytest.approx(0.4, abs=1e-12)
    assert closed.eye.width_s == 0 and closed.eye.closed_reason == "RX_CENTER_BELOW_THRESHOLD"
    assert opened.eye.width_s * 1e12 == pytest.approx(115, abs=1e-7)
    assert opened.eye.closed_reason is None


def test_inverted_transfer_test_double_preserves_tx_bit_labels(make_eye_path_test_double, monkeypatch):
    actual_evaluate = eye.evaluate_frequency

    def inverted_transfer_test_double(*args):
        response = actual_evaluate(*args)
        inverted = replace(response.frequency, load_over_open=tuple(-v for v in response.frequency.load_over_open))
        return replace(response, frequency=inverted)

    monkeypatch.setattr(eye, "evaluate_frequency", inverted_transfer_test_double)
    result = eye.evaluate_eye(*make_eye_path_test_double([100], [600]))
    assert result.eye.height_v == pytest.approx(-1)
    assert result.eye.width_s == 0 and result.eye.closed_reason == "RX_POLARITY_INVERTED"
    assert result.eye.traces_v[0][64] == pytest.approx(-0.5)  # first TX symbol remains logical one
    diagnostic, = result.diagnostics.items
    assert diagnostic.code == "EYE_POLARITY_INVERTED" and not diagnostic.blocking


def test_width_uses_only_center_interval_and_interpolates_both_rails():
    phase = np.arange(9, dtype=float) * 1e-12
    traces = np.array([[.5, .5, .15, .55, .5, .4, .2, .5, .5],
                       [-.5, -.5, -.05, -.45, -.5, -.6, -.2, -.5, -.5]])
    opening = eye._opening(phase, traces, np.array([True, False]), .25)
    assert opening.height_v == 1
    assert opening.width_s * 1e12 == pytest.approx(5.75 - 2.5)
    assert opening.closed_reason is None


def test_center_interpolates_each_trace_before_taking_signed_rails():
    phase = np.arange(4, dtype=float) * 1e-12
    traces = np.array([[.4, .1, .9, .4], [.4, .9, .1, .4], [-.5, -.5, -.5, -.5]])
    opening = eye._opening(phase, traces, np.array([True, True, False]), .25)
    assert opening.height_v == 1
    assert opening.width_s * 1e12 == pytest.approx(.625)


def test_closed_overlapping_rails_do_not_imply_global_inversion():
    phase = np.arange(3, dtype=float) * 1e-12
    traces = np.array([[.4, -.3, .4], [.4, .3, .4], [-.5, -.1, -.5]])
    opening = eye._opening(phase, traces, np.array([True, True, False]), .25)
    assert opening.height_v == pytest.approx(-.2)
    assert opening.width_s == 0 and opening.closed_reason == "RX_CENTER_RAILS_OVERLAP"
    assert not opening.inverted


def test_echoes_force_fresh_doubled_windows_and_match_analytic_series(make_eye_path_test_double, monkeypatch):
    # Uniform 300-ohm line with 100-ohm ends: A=3/8, q=1/4, echoes
    # separated by 2 ns (16 UI). Model, not a monkeypatched spectrum.
    inputs = make_eye_path_test_double([300], [1000])
    calls = _fft_calls(monkeypatch, eye)
    with pytest.raises(ContractError) as error:
        eye.evaluate_eye(*inputs, max_fft_size=131_072)
    _check_failure(error, "EYE_WINDOW_NOT_CONVERGED", "/timebase/fft_size")
    assert len(calls) == 2
    calls.clear()
    result = eye.evaluate_eye(*inputs)
    _check_fft_calls(calls, result)
    assert len(calls) >= 3
    assert result.timebase.fft_size > 131_072
    period = np.asarray(prbs7(127))
    ui = np.arange(len(result.eye.traces_v))[:, None]
    phase = np.asarray(result.eye.phase_s)
    expected = np.zeros((len(ui), len(phase)))
    for echo in range(13):
        k = ui - 16 * echo
        prev, bit, following = (2 * period[(k + delta) % 127] - 1 for delta in (-1, 0, 1))
        local = (bit + (prev - bit) * np.maximum(0.5 - phase / 20e-12, 0)
                 + (following - bit) * np.maximum(0.5 - (125e-12 - phase) / 20e-12, 0))
        expected += (3 / 8) * (1 / 4)**echo * local
    np.testing.assert_allclose(result.eye.traces_v, expected, rtol=0, atol=1e-5)


def test_fractional_echo_series_against_continuous_time(make_eye_path_test_double):
    z, load, source, delay_ps = 225, 130, 100, 612.37
    result = eye.evaluate_eye(*make_eye_path_test_double([z], [delay_ps], source=source, load=load))
    source_refl, load_refl = (source - z) / (source + z), (load - z) / (load + z)
    amplitude = z / (source + z) * (1 + load_refl)
    q = source_refl * load_refl
    period = np.asarray(prbs7(127))
    phase_ps = np.asarray(result.eye.phase_s) * 1e12
    receive_ps = np.arange(len(result.eye.traces_v))[:, None] * 125 + phase_ps
    expected = np.zeros_like(receive_ps)
    for echo in range(10):
        emission_ps = receive_ps - 2 * echo * delay_ps
        k = np.floor(emission_ps / 125).astype(int)
        p = emission_ps - k * 125
        prev, bit, following = (2 * period[(k + delta) % 127] - 1 for delta in (-1, 0, 1))
        levels = np.where(p < 10, prev + (bit - prev) * (0.5 + p / 20), bit)
        levels = np.where(p > 115, bit + (following - bit) * (0.5 - (125 - p) / 20), levels)
        expected += amplitude * q**echo * levels
    # The echo fractions are not on the sample grid; a band-limited discrete
    # kernel may differ slightly from a continuous linear ramp at its corners.
    np.testing.assert_allclose(result.eye.traces_v, expected, rtol=0, atol=2e-3)


def test_unsettled_first_retained_period_is_not_published(make_eye_path_test_double):
    # q=.36. Echoes remain significant beyond the discarded 127 UI even
    # when the coarse/fine frequency windows no longer materially wrap.
    with pytest.raises(ContractError) as error:
        eye.evaluate_eye(*make_eye_path_test_double([400], [1000]), max_fft_size=262_144)
    _check_failure(error, "EYE_WINDOW_NOT_CONVERGED", "/timebase/fft_size")


def test_shared_timebase_really_recalculates_tdr_with_one_view_of_sections(make_eye_path_test_double, monkeypatch):
    path, sections, setup = make_eye_path_test_double([100, 120], [300, 200], load=120)
    standalone = tdr.evaluate_tdr(path, sections, setup)
    eye_axes = _fft_calls(monkeypatch, eye)
    tdr_axes = _fft_calls(monkeypatch, tdr)
    used_ids = []

    class OneReadSectionTestDouble(Mapping):
        def __getitem__(self, key):
            assert key not in used_ids
            used_ids.append(key)
            return sections[key]

        def __iter__(self):
            pytest.fail("Only selected segments should be read")

        def __len__(self):
            return len(sections)

    result = eye.evaluate_eye(path, OneReadSectionTestDouble(), setup, include_tdr=True)
    assert result.eye is not None and result.tdr is not None and result.timebase != standalone.timebase
    assert used_ids == [segment.id for segment in path.segments]
    _check_fft_calls(eye_axes, result)
    assert len(eye_axes) == len(tdr_axes)
    for tx_rx, tx_tx in zip(eye_axes, tdr_axes, strict=True):
        np.testing.assert_array_equal(tx_rx, tx_tx)
    assert result.tdr.windows == standalone.tdr.windows
    assert result.tdr.time_s == standalone.tdr.time_s
    np.testing.assert_allclose(result.tdr.rho, standalone.tdr.rho, rtol=0, atol=1e-5)
    assert result.eye.height_v == pytest.approx(2 * (120 / 220), abs=1e-10)
    assert result.diagnostics == standalone.diagnostics


@pytest.mark.parametrize(("options", "code", "path"), [
    ({"model_max_hz": 12e9}, "INSUFFICIENT_MODEL_BANDWIDTH", "/timebase/model_max_hz"),
    ({"max_fft_size": 1024}, "TIMEBASE_FFT_BUDGET", "/timebase/fft_size"),
    ({"max_fft_size": 65_536}, "EYE_DOUBLED_WINDOW_BUDGET", "/timebase/fft_size"),
    ({"threshold_v": float("nan")}, "INVALID_TIMEBASE_INPUT", "/eye/threshold_v"),
    ({"observation_s": 3e-9}, "EYE_TDR_NOT_REQUESTED", "/tdr/observation_s"),
    ({"include_tdr": True, "observation_s": 1e-9}, "TDR_OBSERVATION_TOO_SHORT", "/tdr/observation_s"),
])
def test_invalid_eye_options_stop_before_fft(make_eye_path_test_double, monkeypatch, options, code, path):
    inputs = make_eye_path_test_double([100], [600])

    def must_not_evaluate(*_args):
        pytest.fail("Invalid inputs should fail before the time-domain frequency evaluation")

    monkeypatch.setattr(eye, "evaluate_frequency", must_not_evaluate)
    with pytest.raises(ContractError) as error:
        eye.evaluate_eye(*inputs, **options)
    _check_failure(error, code, path)


def test_overlap_edge_and_excessive_retention_are_not_silently_reduced(make_eye_path_test_double):
    with pytest.raises(ContractError) as error:
        eye.evaluate_eye(*make_eye_path_test_double([100], [600], full_edge_ps=126))
    _check_failure(error, "EYE_EDGE_EXCEEDS_UI", "/stimulus/edge_s")
    with pytest.raises(ContractError) as error:
        eye.evaluate_eye(*make_eye_path_test_double([100], [600], retained_ui=1_000_000_000))
    _check_failure(error, "TIMEBASE_FFT_BUDGET", "/timebase/fft_size")


def test_display_cannot_exceed_declared_model_bandwidth(make_eye_path_test_double, monkeypatch):
    path, sections, setup = make_eye_path_test_double([100], [600])
    setup = replace(setup, frequency=replace(setup.frequency, stop_hz=700e9))

    def must_not_evaluate(*_args):
        pytest.fail("Invalid display band should fail before the time-domain frequency evaluation")

    monkeypatch.setattr(eye, "evaluate_frequency", must_not_evaluate)
    with pytest.raises(ContractError) as error:
        eye.evaluate_eye(path, sections, setup, model_max_hz=600e9)
    _check_failure(error, "DISPLAY_EXCEEDS_MODEL_BANDWIDTH", "/frequency/stop_hz")


def test_eye_can_use_nonmatched_source_but_c02_tdr_cannot(make_eye_path_test_double):
    inputs = make_eye_path_test_double([100], [600], source=50)
    result = eye.evaluate_eye(*inputs)
    assert result.eye.height_v == pytest.approx(4 / 3, abs=1e-12)
    with pytest.raises(ContractError) as error:
        eye.evaluate_eye(*inputs, include_tdr=True)
    _check_failure(error, "TDR_SOURCE_NOT_MATCHED", "/source_ohm")
