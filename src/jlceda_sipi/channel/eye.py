"""Deterministic loaded receive eye on the independent channel timebase."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from math import ceil, isfinite, tau

import numpy as np
from numpy.typing import NDArray

from jlceda_sipi.channel import tdr
from jlceda_sipi.channel.network import _compile_path, _fail, _validate, _validate_setup, evaluate, evaluate_frequency
from jlceda_sipi.channel.stimulus import PRBS7_PERIOD, _sample_open_train, prbs7
from jlceda_sipi.channel.timebase import MAX_FFT_SIZE, _positive, build_timebase, rfft_frequency_hz
from jlceda_sipi.contracts import (
    Diagnostic, Diagnostics, Eye, Response, SectionResult, Setup, Snapshot, Stage, Tdr, Timebase,
)

_FloatArray = NDArray[np.float64]
_VOLTAGE_TOL = 1e-5  # numerical tail/window error, as a fraction of the open-circuit peak
_WIDTH_TOL_SAMPLES = 0.25  # stability tolerance, not an acceptance limit on the eye width


@dataclass(frozen=True)
class _Opening:
    height_v: float
    width_s: float = 0.0
    closed_reason: str | None = None
    inverted: bool = False


def _crossing(x0: float, x1: float, y0: float, y1: float, threshold: float) -> float:
    # y0 <= threshold < y1. Scale before subtracting for extreme finite rails.
    scale = max(abs(y0), abs(y1), threshold)
    delta0 = (threshold - y0) / scale if y0 >= 0 else threshold / scale - y0 / scale
    delta1 = (y1 - threshold) / scale
    return x0 + (x1 - x0) * (delta0 / (delta0 + delta1))


def _opening(phase_s: _FloatArray, traces: _FloatArray, ones: NDArray[np.bool_], threshold_v: float) -> _Opening:
    one, zero = traces[ones], traces[~ones]
    high, low = one.min(axis=0), zero.max(axis=0)
    per_ui = len(phase_s) - 1
    center = per_ui // 2
    one_mid, zero_mid = one[:, center], zero[:, center]
    if per_ui % 2:
        # The center need not lie on a sample. Interpolate each trace first;
        # the worst high/low at the two adjacent samples need not be the same trace.
        one_mid = 0.5 * one_mid + 0.5 * one[:, center + 1]
        zero_mid = 0.5 * zero_mid + 0.5 * zero[:, center + 1]
        center += 1
        phase_s = np.insert(phase_s, center, phase_s[-1] / 2)
        high = np.insert(high, center, one_mid.min())
        low = np.insert(low, center, zero_mid.max())

    height = float(high[center]) - float(low[center])
    if not isfinite(height):
        _fail("NONFINITE_EYE", "/eye/height_v", "Center eye height is outside float64 range")
    if one_mid.max() < zero_mid.min():
        return _Opening(height, closed_reason="RX_POLARITY_INVERTED", inverted=True)
    if height <= 0:
        return _Opening(height, closed_reason="RX_CENTER_RAILS_OVERLAP")

    opened = (high > threshold_v) & (low < -threshold_v)
    if not opened[center]:
        return _Opening(height, closed_reason="RX_CENTER_BELOW_THRESHOLD")
    closed = np.flatnonzero(~opened)
    split = np.searchsorted(closed, center)

    def boundary(outside: int, inside: int, *, left: bool) -> float:
        # Interpolate each offending rail separately. The opening starts at
        # the later crossing and ends at the earlier one.
        crossings = [_crossing(float(phase_s[outside]), float(phase_s[inside]),
                               float(rail[outside]), float(rail[inside]), threshold_v)
                     for rail in (high, -low) if rail[outside] <= threshold_v]
        return max(crossings) if left else min(crossings)

    left = boundary(closed[split - 1], closed[split - 1] + 1, left=True) if split else 0.0
    right = boundary(closed[split], closed[split] - 1, left=False) if split < len(closed) else float(phase_s[-1])
    if right <= left:
        return _Opening(height, closed_reason="RX_THRESHOLD_OPENING_UNRESOLVED")
    return _Opening(height, right - left)


def _receive(
    path: Snapshot, sections: Mapping[str, SectionResult], setup: Setup, timebase: Timebase, delay_s: float,
    source: _FloatArray, source_launch: int, per_ui: int, retained_ui: int,
) -> tuple[_FloatArray, float]:
    """Return the retained unit-open-peak samples and their tail/settling error."""
    n = timebase.fft_size
    axis = rfft_frequency_hz(timebase)
    transfer = np.asarray(evaluate_frequency(path, sections, setup, axis).frequency.load_over_open)
    # C01 includes exp(-j*w*delay) for the first arrival. Undo it before the
    # inverse FFT so RX phase zero is its *exact* arrival, not a rounded index.
    # After alignment, retain the negative-lag part of the band-limited kernel
    # as negative lags rather than treating it as a late physical echo.
    transfer *= np.exp(1j * ((axis * delay_s) * tau))
    # DC and Nyquist are their own conjugate bins in a real sampled waveform.
    transfer[0], transfer[-1] = transfer[0].real, transfer[-1].real
    impulse = np.fft.fftshift(np.fft.irfft(transfer, n=n))
    linear_size = source.size + n - 1
    padded = 1 << (linear_size - 1).bit_length()
    received = np.fft.irfft(np.fft.rfft(source, n=padded) * np.fft.rfft(impulse, n=padded), n=padded)[:linear_size]
    if not np.isfinite(received).all():
        _fail("NONFINITE_EYE", "/eye/traces_v", "Loaded receive waveform is outside float64 range")

    # Check both quiet wings of the zero-driven finite train; the early wing
    # catches energy wrapped to negative lags. Compare two observed complete
    # periods as well: a long echo must not leave the first retained period
    # dependent on how the excitation was launched.
    origin = n // 2
    quiet = max(np.max(np.abs(received[:origin - n // 8])),
                np.max(np.abs(received[origin + source.size - 1 + n // 8:])))
    period_samples = PRBS7_PERIOD * per_ui
    first = origin + source_launch + period_samples
    samples = received[first:first + retained_ui * per_ui + 1].copy()
    # Include the shared endpoint and cover all retained UIs, including
    # optional samples requested after the first two complete periods.
    unsettled = np.max(np.abs(samples[period_samples:] - samples[:-period_samples]))
    return samples, float(max(quiet, unsettled))


def _fold(samples: _FloatArray, per_ui: int, open_peak_v: float) -> _FloatArray:
    traces = np.empty(((len(samples) - 1) // per_ui, per_ui + 1))
    with np.errstate(over="ignore", invalid="ignore", under="ignore"):
        traces[:, :-1] = samples[:-1].reshape(-1, per_ui) * open_peak_v
        traces[:, -1] = samples[per_ui::per_ui] * open_peak_v
    if not np.isfinite(traces).all():
        _fail("NONFINITE_EYE", "/eye/traces_v", "Loaded receive voltage is outside float64 range")
    return traces


def _tdr_plan(setup: Setup, delay_s: float, observation_s: float | None) -> tuple[float, float]:
    # Match the C02 observation and minimum quiet-wing policy; the receive
    # train may require a larger window, but must not change the TDR crop.
    edge = setup.stimulus.edge_s
    round_trip = 2 * delay_s
    guard = max(round_trip, edge, setup.sampling.guard_s)
    observation = round_trip + guard if observation_s is None else _positive(observation_s, "/tdr/observation_s")
    window = max(4 * (observation + edge), 8 * guard)
    if not isfinite(window):
        _fail("UNREPRESENTABLE_TIMEBASE", "/timebase", "TDR propagation, observation or guard exceeds float64 range")
    if observation < round_trip + edge:
        _fail("TDR_OBSERVATION_TOO_SHORT", "/tdr/observation_s",
              "Observation must include the full-path round trip and the end of the excitation edge")
    return observation, window


@dataclass(frozen=True)
class _Run:
    samples: _FloatArray
    traces: _FloatArray
    eye: _Opening
    voltage_error: float
    rho: _FloatArray | None = None
    rho_error: float = 0.0


def evaluate_eye(
    path: Snapshot, sections: Mapping[str, SectionResult], setup: Setup, *,
    threshold_v: float = 0.25, include_tdr: bool = False, observation_s: float | None = None,
    model_max_hz: float | None = None, max_fft_size: int = MAX_FFT_SIZE,
) -> Response:
    """Return the display response plus a loaded PRBS7 receive eye, optionally with TDR.

    ``phase_reference_s`` is the one-way flight time from the first TX UI
    boundary, not an estimated optimum sampling point. Row zero is TX UI 127;
    later rows follow the emitted bit order. Each row spans one UI including
    both boundaries (adjacent rows share the boundary sample). The retained
    count is the requested count or two full periods, whichever is larger.

    Thresholds are ±``threshold_v`` in volts. Rails retain their TX bit labels:
    ``height_v`` can be negative and an inverted eye is closed, not relabeled.
    An unverified window or insufficient model bandwidth raises ContractError.
    With ``include_tdr=True`` the C02 matched-source restriction applies and
    both time-domain results are evaluated and checked on the reported grid.
    ``observation_s`` only applies to TDR; the display band is independent.
    """
    _validate_setup(setup)
    _validate(path)
    threshold = _positive(threshold_v, "/eye/threshold_v")
    if not include_tdr and observation_s is not None:
        _fail("EYE_TDR_NOT_REQUESTED", "/tdr/observation_s", "TDR observation requires include_tdr=True")
    if include_tdr and setup.source_ohm != setup.reference_ohm:
        _fail("TDR_SOURCE_NOT_MATCHED", "/source_ohm", "Matched-source TDR requires source_ohm == reference_ohm")
    # Snapshot a lazy Mapping once, in the directed path's order.
    records = {segment.id: result for segment in path.segments if (result := sections.get(segment.id)) is not None}
    compiled = _compile_path(path, records, setup)
    delay_s = sum(delay for _, delay in compiled)
    ui_s = 1 / float(setup.stimulus.bit_rate_bps)
    edge_s = float(setup.stimulus.edge_s)
    if not isfinite(ui_s) or not isfinite(delay_s):
        _fail("UNREPRESENTABLE_TIMEBASE", "/timebase", "UI or total path delay exceeds float64 range")
    if edge_s > ui_s:
        _fail("EYE_EDGE_EXCEEDS_UI", "/stimulus/edge_s", "Full-swing linear edges must not overlap adjacent UI")
    retained_ui = max(2 * PRBS7_PERIOD, setup.sampling.retained_ui)
    guard_s = max(delay_s, edge_s, setup.sampling.guard_s, ui_s)
    guard_ui = guard_s / ui_s
    if retained_ui > MAX_FFT_SIZE or guard_ui > MAX_FFT_SIZE:
        _fail("TIMEBASE_FFT_BUDGET", "/timebase/fft_size", "Requested retention or guard exceeds the FFT budget")
    # Drive unobserved bits through the guard before shutting off the finite
    # train. Budget separately for physical delay and quiet tail observation.
    tx_ui = PRBS7_PERIOD + retained_ui + ceil(guard_ui)
    window_s = max(tx_ui * ui_s + edge_s + delay_s + guard_s, 4 * guard_s + 2 * edge_s)
    observation = None
    if include_tdr:
        observation, tdr_window = _tdr_plan(setup, delay_s, observation_s)
        window_s = max(window_s, tdr_window)
    if not isfinite(window_s):
        _fail("UNREPRESENTABLE_TIMEBASE", "/timebase", "Propagation, train or guard exceeds float64 range")
    small = build_timebase(setup, window_s=window_s, model_max_hz=model_max_hz, max_fft_size=max_fft_size)
    if model_max_hz is not None and setup.frequency.stop_hz > float(model_max_hz):
        _fail("DISPLAY_EXCEEDS_MODEL_BANDWIDTH", "/frequency/stop_hz",
              "The requested display band also needs to lie within the declared model validity range")
    if 2 * small.fft_size > max_fft_size:
        _fail("EYE_DOUBLED_WINDOW_BUDGET", "/timebase/fft_size",
              f"Need {2 * small.fft_size} FFT points to verify the requested window")

    dt = small.step_s
    per_ui = round(ui_s / dt)
    phase_s = np.arange(per_ui + 1, dtype=np.float64) * dt
    phase_s[-1] = ui_s
    if observation is not None:
        before, last = ceil(edge_s / dt), ceil(observation / dt)
    period = prbs7(setup.stimulus.seed)
    ones = np.resize(np.asarray(period, dtype=np.bool_), retained_ui)
    source, launch = _sample_open_train(period, tx_ui, per_ui, edge_s / dt)
    peak_v = float(setup.stimulus.open_peak_v)

    def calculate(grid: Timebase) -> _Run:
        samples, voltage_error = _receive(path, records, setup, grid, delay_s, source, launch, per_ui, retained_ui)
        traces = _fold(samples, per_ui, peak_v)
        metrics = _opening(phase_s, traces, ones, threshold)
        if observation is None:
            return _Run(samples, traces, metrics, voltage_error)
        rho, rho_error = tdr._step_trace(path, records, setup, grid)
        incident = grid.fft_size // 4
        crop = rho[incident - before:incident + last + 1].copy()
        return _Run(samples, traces, metrics, voltage_error, crop, rho_error)

    coarse = calculate(small)
    while True:
        large = replace(small, fft_size=2 * small.fft_size)
        fine = calculate(large)
        voltage_error = max(coarse.voltage_error, fine.voltage_error,
                            float(np.max(np.abs(fine.samples - coarse.samples))))
        height_error = abs(fine.eye.height_v - coarse.eye.height_v) / peak_v
        width_error = abs(fine.eye.width_s - coarse.eye.width_s)
        eye_stable = (voltage_error <= _VOLTAGE_TOL and height_error <= 2 * _VOLTAGE_TOL
                      and width_error <= _WIDTH_TOL_SAMPLES * dt
                      and fine.eye.closed_reason == coarse.eye.closed_reason)
        tdr_stable = True
        if fine.rho is not None and coarse.rho is not None:
            rho_error = max(coarse.rho_error, fine.rho_error, float(np.max(np.abs(fine.rho - coarse.rho))))
            tdr_stable = rho_error <= tdr._RHO_TOL
        if eye_stable and tdr_stable:
            break
        small, coarse = large, fine
        if 2 * small.fft_size > max_fft_size:
            if not eye_stable:
                _fail("EYE_WINDOW_NOT_CONVERGED", "/timebase/fft_size",
                      f"Tail, periodic settling or eye metrics unstable at the {max_fft_size}-point FFT budget "
                      f"(normalized voltage error {voltage_error:g}; height change {height_error:g}; "
                      f"width change {width_error:g} s)")
            _fail("TDR_WINDOW_NOT_CONVERGED", "/timebase/fft_size",
                  f"Reflection wrap or tail error {rho_error:g} exceeds {tdr._RHO_TOL:g} "
                  f"at the {max_fft_size}-point FFT budget")

    display = evaluate(path, records, setup)
    diagnostics = list(display.diagnostics.items)
    reflection = None
    if fine.rho is not None:
        time_s = np.arange(-before, last + 1, dtype=np.float64) * dt
        windows = tdr._reflection_windows(path, compiled, setup, (edge_s + dt) / 2)
        reflection = Tdr(tuple(time_s.tolist()), tuple(fine.rho.tolist()),
                         tdr._impedance(fine.rho, setup.reference_ohm), windows)
        if windows:
            diagnostics.append(Diagnostic(
                Stage.CHANNEL, "TDR_FIRST_ARRIVAL_CANDIDATES", "/tdr/windows",
                "Windows index possible direct-reflection interfaces; overlapping echoes need not have a unique location",
                blocking=False,
            ))
    if fine.eye.inverted:
        diagnostics.append(Diagnostic(
            Stage.CHANNEL, "EYE_POLARITY_INVERTED", "/eye",
            "Every logical-one center voltage is below every logical-zero center voltage; rails were not swapped",
            blocking=False,
        ))
    eye = Eye(tuple(phase_s.tolist()), tuple(tuple(row) for row in fine.traces.tolist()), threshold,
              fine.eye.height_v, fine.eye.width_s, delay_s, fine.eye.closed_reason)
    return replace(display, timebase=large, tdr=reflection, eye=eye, diagnostics=Diagnostics(tuple(diagnostics)))
