"""Matched-source reflectometry for the lossless, loaded differential network."""

from collections.abc import Mapping
from dataclasses import replace
from math import ceil, isfinite

import numpy as np
from numpy.typing import NDArray

from jlceda_sipi.channel.network import _compile_path, _fail, _validate, _validate_setup, evaluate, evaluate_frequency
from jlceda_sipi.channel.timebase import MAX_FFT_SIZE, _positive, build_timebase, rfft_frequency_hz
from jlceda_sipi.contracts import (
    Diagnostic, Diagnostics, ReflectionWindow, Response, SectionResult, Setup, Snapshot, Stage, Tdr, Timebase,
)

_RHO_TOL = 1e-5  # absolute reflected-wave ratio; applies to time wrap, not model/board accuracy
_MIN_IMPEDANCE_DENOM = 10 * _RHO_TOL


def _step_trace(
    path: Snapshot, sections: Mapping[str, SectionResult], setup: Setup, timebase: Timebase,
) -> tuple[NDArray[np.float64], float]:
    n = timebase.fft_size
    response = evaluate_frequency(path, sections, setup, rfft_frequency_hz(timebase))
    gamma = np.asarray(response.frequency.gamma_in)
    # Fourier series of a periodic, unit-plateau trapezoid. Its incident
    # half-amplitude points are at N/4 (rise) and 3N/4 (fall). Differentiating
    # gives two opposite rectangular pulses of width edge_s; their integrals
    # give the odd-harmonic coefficients below. DC is the mean of 1/2.
    # An even Nyquist bin is exactly zero; there is no discarded complex bin.
    k = np.arange(1, n // 2, 2)
    sign = np.where(k % 4 == 1, -1, 1)
    edge_fraction = setup.stimulus.edge_s / (n * timebase.step_s)
    spectrum = np.zeros(gamma.shape, dtype=np.complex128)
    spectrum[0] = n / 2
    spectrum[k] = n * sign * np.sinc(k * edge_fraction) / (np.pi * k)
    trace = np.fft.irfft(spectrum * gamma, n=n)
    if not np.isfinite(trace).all():
        _fail("NONFINITE_TDR", "/tdr/rho", "Reflected step is outside float64 range")
    # Two late, intact regions should approach the pre-launch equilibrium (0)
    # and the DC-reflected plateau. Use the maximum error, not an average that
    # could hide a narrow echo. The caller also compares the active interval
    # against a fresh frequency evaluation on the doubled window.
    quiet = max(np.max(np.abs(trace[:n // 8])),
                np.max(np.abs(trace[n // 2:5 * n // 8] - gamma[0].real)))
    return trace, float(quiet)


def _reflection_windows(
    path: Snapshot, sections: tuple[tuple[float, float], ...], setup: Setup,
    radius_s: float,
) -> tuple[ReflectionWindow, ...]:
    """Index geometric first arrivals, without attributing observed peaks."""
    windows: list[ReflectionWindow] = []
    ids = tuple(segment.id for segment in path.segments)

    def add(t: float, candidates: tuple[str, ...]) -> None:
        start, end = t - radius_s, t + radius_s
        if windows and start <= windows[-1].end_s:
            previous = windows[-1]
            joined = tuple(dict.fromkeys((*previous.segment_ids, *candidates)))
            windows[-1] = ReflectionWindow(previous.start_s, end, joined)
        else:
            windows.append(ReflectionWindow(start, end, candidates))

    delay_s = 0.0
    left_z = setup.reference_ohm
    for i, (z, delay) in enumerate(sections):
        if z != left_z:
            add(2 * delay_s, ids[max(0, i - 1):i + 1])
        left_z = z
        delay_s += delay
    if setup.load_ohm != left_z:
        add(2 * delay_s, ids[-1:])
    return tuple(windows)


def _impedance(
    rho: NDArray[np.float64], reference_ohm: float,
) -> tuple[float | None, ...]:
    denominator = 1 - rho
    # Do not clip rho or invent an impedance where perturbations at the
    # wrap-check tolerance can dominate the denominator, or where Z would be
    # negative. Keep the actual band-limited rho in the response.
    regular = (denominator > _MIN_IMPEDANCE_DENOM) & (rho >= -1)
    impedance = np.full(rho.shape, np.nan)
    with np.errstate(over="ignore", under="ignore"):
        impedance[regular] = reference_ohm * ((1 + rho[regular]) / denominator[regular])
    return tuple(float(z) if isfinite(z) else None for z in impedance)


def evaluate_tdr(
    path: Snapshot, sections: Mapping[str, SectionResult], setup: Setup, *,
    observation_s: float | None = None, model_max_hz: float | None = None,
    max_fft_size: int = MAX_FFT_SIZE,
) -> Response:
    """Return the C01 display response plus an independently computed TDR.

    The source must equal the differential reference impedance. The actual
    load can differ. ``edge_s`` is the full linear rise duration, and time zero
    is the incident half-amplitude sample. ``observation_s`` is the requested
    duration after launch, at least the full-path round trip plus one edge;
    by default, also include a margin of at least one round trip and the
    requested guard duration. ``model_max_hz`` is independent of the display
    band. Budgets or unresolved circular wrap raise blocking diagnostics.

    Localization windows are model-derived direct arrivals, not detected peak
    assignments. They include both sides of an internal interface, and merged
    windows retain every candidate in TX-to-RX order.
    """
    _validate_setup(setup)
    if setup.source_ohm != setup.reference_ohm:
        _fail("TDR_SOURCE_NOT_MATCHED", "/source_ohm", "Matched-source TDR requires source_ohm == reference_ohm")

    # Keep one view of the input section records for sizing, both FFTs, and the
    # display sweep, including when the caller supplies a lazy Mapping.
    _validate(path)
    records = {segment.id: result for segment in path.segments if (result := sections.get(segment.id)) is not None}
    compiled = _compile_path(path, records, setup)
    edge = float(setup.stimulus.edge_s)
    round_trip = 2 * sum(delay for _, delay in compiled)
    if not isfinite(round_trip):
        _fail("UNREPRESENTABLE_TIMEBASE", "/segments", "Total round-trip delay exceeds float64 range")
    latest = round_trip + edge
    guard = max(round_trip, edge, setup.sampling.guard_s)
    observation = round_trip + guard if observation_s is None else _positive(observation_s, "/tdr/observation_s")
    window_s = max(4 * (observation + edge), 8 * guard)
    if not isfinite(window_s):
        _fail("UNREPRESENTABLE_TIMEBASE", "/timebase", "Propagation, observation or guard exceeds float64 range")
    if observation < latest:
        _fail("TDR_OBSERVATION_TOO_SHORT", "/tdr/observation_s",
              "Observation must include the full-path round trip and the end of the excitation edge")
    small = build_timebase(setup, window_s=window_s, model_max_hz=model_max_hz, max_fft_size=max_fft_size)
    if model_max_hz is not None and setup.frequency.stop_hz > float(model_max_hz):
        _fail("DISPLAY_EXCEEDS_MODEL_BANDWIDTH", "/frequency/stop_hz",
              "The requested display band also needs to lie within the declared model validity range")
    dt = small.step_s
    before, last = ceil(edge / dt), ceil(observation / dt)

    def crop(trace: NDArray[np.float64]) -> NDArray[np.float64]:
        launch = trace.size // 4
        return trace[launch - before:launch + last + 1]

    if 2 * small.fft_size > max_fft_size:
        _fail("TDR_DOUBLED_WINDOW_BUDGET", "/timebase/fft_size",
              f"Need {2 * small.fft_size} FFT points to verify the requested window")
    raw, quiet = _step_trace(path, records, setup, small)
    while True:
        large = replace(small, fft_size=2 * small.fft_size)
        expanded, quiet_large = _step_trace(path, records, setup, large)
        rho = crop(expanded)
        delta = float(np.max(np.abs(rho - crop(raw))))
        wrap_error = max(quiet, quiet_large, delta)
        if wrap_error <= _RHO_TOL:
            break
        small, raw, quiet = large, expanded, quiet_large
        if 2 * small.fft_size > max_fft_size:
            _fail("TDR_WINDOW_NOT_CONVERGED", "/timebase/fft_size",
                  f"Wrap or tail error {wrap_error:g} exceeds {_RHO_TOL:g} "
                  f"at the {max_fft_size}-point FFT budget")

    time = np.arange(-before, last + 1, dtype=np.float64) * dt
    windows = _reflection_windows(path, compiled, setup, (edge + dt) / 2)
    diagnostics = ()
    if windows:
        diagnostics = (Diagnostic(
            Stage.CHANNEL, "TDR_FIRST_ARRIVAL_CANDIDATES", "/tdr/windows",
            "Windows index possible direct-reflection interfaces; overlapping echoes need not have a unique location",
            blocking=False,
        ),)
    display = evaluate(path, records, setup)
    return replace(display, timebase=large, tdr=Tdr(
        tuple(time.tolist()), tuple(rho.tolist()), _impedance(rho, setup.reference_ohm), windows,
    ), diagnostics=Diagnostics(display.diagnostics.items + diagnostics))
